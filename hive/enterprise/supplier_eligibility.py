"""Atomic new-commitment gate; historical fulfilment never calls this gate."""

from decimal import Decimal

from hive.enterprise.organisation import OrganisationService
from hive.enterprise.procurement import exact_sum
from hive.enterprise.procurement_time import local_day, validate_as_of
from hive.enterprise.records import lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_governance_contract import (
    BOUNDARY,
    CATEGORIES,
    EXITS,
    NEW_OPERATIONS,
    POLICIES,
    RISKS,
)
from hive.enterprise.supplier_issue_basis import gate_origin_mappings, issue_basis
from hive.enterprise.supplier_state import SupplierState, current, effective_current, on_day, today
from hive.store import AccessError, ConflictError, NotFoundError


def risk_state(rows, at=None):
    at = at or today()
    head = current(rows, "previous_risk_id")
    by_id = {r["id"]: r for r in rows}
    cursor = effective_current(rows, "previous_risk_id", at)
    while cursor and (cursor["decision"] == "report" or cursor["valid_from"] > at):
        cursor = by_id.get(cursor.get("previous_risk_id"))
    return head, cursor


class SupplierEligibilityService:
    def __init__(self, store, materials=None):
        self.store = store
        self.state = SupplierState(store, materials)
        self.base = self.state.base

    def lock_new_business(self, c, user, supplier_ids):
        lock_key(self.store, c, stable_id(user.tenant_id, "supplier-governance-policy-lock"))
        for identifier in sorted(set(supplier_ids)):
            lock_key(
                self.store, c, stable_id(user.tenant_id, "supplier-governance-supplier-lock", identifier)
            )

    def _global_enforced(self, c, user, at):
        groups = {}
        for row in self.base.rows(c, user, POLICIES):
            if local_day(row) <= at:
                groups.setdefault(row["scope_key"], []).append(row)
        for rows in groups.values():
            head = effective_current(rows, "previous_policy_id", at)
            if head is None:
                continue
            if any(
                r["enabled"] and r["enforcement"] == "all_new_commitments" and r["valid_from"] <= at
                for r in rows
            ):
                self.base.context(c, user, fact_refs=[(POLICIES, head["id"])])
            if head["enabled"] and head["enforcement"] == "all_new_commitments":
                self.base.context(c, user, fact_refs=[(POLICIES, head["id"])])
                return True
        return False

    def evaluate(self, c, user, supplier_id, purchase_ids, operation, commitments=(), at=None):
        if operation not in NEW_OPERATIONS:
            raise ValueError("此守卫仅适用于明确的新增业务承诺。")
        validate_as_of(at)
        at = today() if at is None else at
        supplier = self.state.supplier(c, user, supplier_id)
        if not purchase_ids or len(set(purchase_ids)) != len(purchase_ids):
            raise ValueError("新增承诺须列出不重复的实际原采购需求。")
        reasons = []
        scopes = []

        def deny(code, message):
            reasons.append({"code": code, "message": message})

        governed = {}
        for purchase_id in sorted(purchase_ids):
            purchase = self.base.record(c, user, purchase_id)
            if purchase["object_key"] != "purchase_request":
                raise ValueError("新增承诺须引用真实原需求。")
            mapping = self.state.mapping(c, user, purchase_id, at)
            if mapping is None:
                if self._global_enforced(c, user, at):
                    deny("unmapped_scope", "原需求尚无批准的组织与品类范围映射。")
                continue
            policy = self.state.policy(c, user, mapping["policy_id"])
            policy = self.state.current_policy(c, user, policy, at)
            if policy is None or not policy["enabled"]:
                continue
            if not on_day(policy, at):
                deny("policy_not_effective", "治理范围规则尚未生效或已到期，须正式复审。")
                continue
            OrganisationService(self.store)._active_unit(
                ReadProjection(c), policy["organization_unit_id"], user
            )
            category = self.state.category(c, user, policy["category_id"])
            category_head = current(
                self.state.events(c, user, CATEGORIES, "category_key", category["category_key"], at),
                "previous_category_id",
            )
            if not category_head or category_head["id"] != category["id"]:
                deny("category_rule_changed", "适用品类规则已换版，须重新批准范围依据。")
                continue
            entry = governed.setdefault(
                policy["scope_key"], {"policy": policy, "purchase_ids": [], "origin_mappings": []}
            )
            entry["purchase_ids"].append(purchase_id)
            entry["origin_mappings"].append({"purchase_id": purchase_id, "mapping_id": mapping["id"]})
        if governed:
            self.base.approved(c, user, supplier)
        for scope_key, entry in governed.items():
            policy = entry["policy"]
            descriptor = {
                "scope_key": scope_key,
                "policy_id": policy["id"],
                "policy_version": policy["policy_version"],
                "purchase_ids": entry["purchase_ids"],
                "origin_mappings": entry["origin_mappings"],
                "display": policy["display"],
                "status": "legacy_unreviewed",
            }
            scopes.append(descriptor)
            link = self.state.link(c, user, supplier["id"], at)
            if link is None:
                deny("identity_unreviewed", "供应商法定身份仍待正式资料核对。")
                continue
            admission = self.state.admission(c, user, supplier["id"], scope_key, at)
            if admission is None:
                deny("legacy_unreviewed", "本范围未有正式准入；主档批准不自动取得准入。")
                continue
            descriptor.update(
                admission_id=admission["id"], status=admission["decision"], grade=admission["grade"]
            )
            if admission["policy_id"] != policy["id"]:
                deny("policy_review_required", "治理规则已换版，须正式复审准入。")
            if admission["decision"] == "rejected":
                deny("admission_rejected", "本范围准入已驳回。")
            if not on_day(admission, at):
                deny("admission_not_effective", "本范围准入尚未生效或已到期。")
            if admission["review_due"] < at:
                deny("admission_review_due", "本范围已到复审期限。")
            if admission["grade"] not in policy["allowed_grades"]:
                deny("grade_not_allowed", "准入等级不符合当前范围规则。")
            qualifications = [
                self.state.qualification(c, user, i, at) for i in admission["qualification_ids"]
            ]
            effective = [
                q
                for q in qualifications
                if q["effective"] and q["supplier_id"] == supplier_id and policy["id"] in q["policy_ids"]
            ]
            if len(effective) != len(qualifications) or set(policy["required_qualification_types"]) - {
                q["qualification_type"] for q in effective
            }:
                deny("qualification_not_effective", "所依据逐证版本已换版、撤回、未生效或到期。")
            risks = [
                r
                for r in self.base.rows(c, user, RISKS, "supplier_id", supplier_id)
                if r["scope_key"] == scope_key and local_day(r) <= at
            ]
            _, restriction = risk_state(risks, at)
            effective_risk = effective_current(risks, "previous_risk_id", at)
            if effective_risk:
                self.base.context(c, user, fact_refs=[(RISKS, effective_risk["id"])])
            if restriction and restriction["decision"] == "suspend":
                descriptor["status"] = "suspended"
                deny("supplier_suspended", "本范围已正式暂停，须有真实整改与批准恢复依据。")
            exits = self.state.events(
                c,
                user,
                EXITS,
                "supplier_id",
                supplier_id,
                at,
                predicate=lambda r, scope_key=scope_key: (
                    scope_key in r["scope_keys"] and r["exit_date"] <= at
                ),
            )
            if exits:
                descriptor["status"] = "exited"
                deny("supplier_exited", "本范围已正式退出；历史未结义务继续保留。")
            if admission["decision"] == "conditional":
                relevant = [v for v in commitments if v.get("purchase_id") in entry["purchase_ids"]]
                if {v.get("purchase_id") for v in relevant} != set(entry["purchase_ids"]):
                    deny("conditional_details_required", "附条件准入须核对本次实际承诺的逐原需求金额和币种。")
                else:
                    totals = {}
                    for value in relevant:
                        from hive.enterprise.decimal_values import decimal_value

                        amount = decimal_value(value.get("amount"))
                        if amount < 0:
                            raise ValueError("本次实际承诺金额不能为负。")
                        currency = value.get("currency")
                        totals.setdefault(currency, []).append(amount)
                    for currency, amounts in totals.items():
                        limit = next(
                            (
                                v
                                for v in admission["limits"]
                                if v["operation"] == operation and v["currency"] == currency
                            ),
                            None,
                        )
                        if limit is None or exact_sum(amounts) > Decimal(limit["maximum_amount"]):
                            deny("conditional_limit", "本次操作或实际同币种承诺超过附条件准入范围。")
        return {
            "eligible": not reasons,
            "status": ("eligible" if governed else "governance_not_enabled") if not reasons else "blocked",
            "reasons": reasons,
            "scopes": scopes,
            "origin_mappings": gate_origin_mappings(purchase_ids, scopes),
            "issue_basis": issue_basis(supplier_id, purchase_ids, scopes) if not reasons else None,
            "boundary": BOUNDARY,
            "as_of": at,
        }

    def require_new_business(self, c, user, supplier_id, purchase_ids, operation, commitments=()):
        self.lock_new_business(c, user, [supplier_id])
        result = self.evaluate(c, user, supplier_id, purchase_ids, operation, commitments, at=today())
        if not result["eligible"]:
            raise ConflictError("；".join(dict.fromkeys(r["message"] for r in result["reasons"])))
        return result

    def eligibility(self, user, supplier_id, purchase_ids, operation, commitments=(), at=None):
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            try:
                return self.evaluate(c, user, supplier_id, purchase_ids, operation, commitments, at)
            except (AccessError, NotFoundError):
                return {
                    "eligible": False,
                    "status": "authority_unavailable",
                    "scopes": [],
                    "origin_mappings": [],
                    "issue_basis": None,
                    "reasons": [
                        {
                            "code": "authority_unavailable",
                            "message": "当前无权完整核对治理依据，请由负责人员处理。",
                        }
                    ],
                    "boundary": BOUNDARY,
                }
