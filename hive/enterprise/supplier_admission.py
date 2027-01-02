"""Real organisation/category mappings, explicit enabling and reviewed admission."""

from hive.enterprise.organisation import UNITS, OrganisationService
from hive.enterprise.records import current_user, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_governance_contract import (
    ADMISSIONS,
    CATEGORIES,
    ENTITY_LINKS,
    ORIGIN_SCOPES,
    POLICIES,
    QUALIFICATIONS,
)
from hive.enterprise.supplier_identity import audience, prepared
from hive.enterprise.supplier_state import current, on_day, today
from hive.store import AccessError, ConflictError


def reviewers(data, policies):
    actual = set(data.reviewer_user_ids)
    allowed = set().union(*(set(p["reviewer_user_ids"]) for p in policies))
    if not actual <= allowed or any(not actual & set(p["reviewer_user_ids"]) for p in policies):
        raise AccessError("评审人须来自每个适用范围已批准的实际评审人员。")


class SupplierAdmissionService:
    def __init__(self, state):
        self.state = state
        self.base = state.base

    def _unit(self, c, user, identifier):
        return OrganisationService(self.base.store)._active_unit(ReadProjection(c), identifier, user)

    def prepare(self, c, user, data, scope):
        operation = data.operation
        if operation in {"category_define", "scope_policy"}:
            if user.role != "admin" or scope != "team":
                raise AccessError("治理分类与启用规则须由当前管理员通过团队正式来源办理。")
            unit = self._unit(c, user, data.organization_unit_id)
            facts = [(UNITS, unit["id"])]
            for identifier in getattr(data, "reviewer_user_ids", []):
                reviewer = current_user(
                    self.base.store, ReadProjection(c), self.base.store.principal(identifier)
                )
                if reviewer.tenant_id != user.tenant_id:
                    raise AccessError("规则评审人须为本团队当前成员。")
            if operation == "category_define":
                category_key = stable_id(unit["id"], data.code)
                rows = self.state.events(c, user, CATEGORIES, "category_key", category_key)
                head = current(rows, "previous_category_id")
                self.state.require_predecessor(head, data.previous_category_id, "分类")
                if head:
                    facts.append((CATEGORIES, head["id"]))
                return prepared(
                    facts=facts,
                    display={
                        "organization": unit["name"],
                        "category": data.label,
                        "code": data.code,
                        "rule_version": data.rule_version,
                    },
                    computed={"category_key": category_key},
                )
            category = self.state.category(c, user, data.category_id)
            if category["organization_unit_id"] != unit["id"]:
                raise ConflictError("品类须来自所选实际组织的批准分类。")
            head = current(
                self.state.events(c, user, CATEGORIES, "category_key", category["category_key"]),
                "previous_category_id",
            )
            self.state.require_predecessor(head, category["id"], "分类")
            facts.append((CATEGORIES, category["id"]))
            if data.buyer_id:
                facts.append(("enterprise_finance_buyer_entities", data.buyer_id))
            self.base.context(c, user, fact_refs=facts)
            scope_key = self.state.scope_key({**data.model_dump(), "category_key": category["category_key"]})
            rows = self.state.events(c, user, POLICIES, "scope_key", scope_key)
            head = current(rows, "previous_policy_id")
            self.state.require_predecessor(head, data.previous_policy_id, "治理范围规则")
            if head:
                facts.append((POLICIES, head["id"]))
            return prepared(
                facts=facts,
                display={
                    "organization": unit["name"],
                    "category": category["label"],
                    "category_code": category["code"],
                    "region": data.region,
                    "enabled": data.enabled,
                    "enforcement": data.enforcement,
                    "legacy_strategy": data.legacy_strategy,
                },
                computed={"scope_key": scope_key, "category_key": category["category_key"]},
            )
        if operation == "origin_mapping":
            purchase = self.base.record(c, user, data.purchase_id, write=False)
            if purchase["object_key"] != "purchase_request":
                raise ValueError("范围映射须选实际原采购需求。")
            self.base.records.policy.require(ReadProjection(c), user, purchase, "domain", full=True)
            if scope != purchase["scope"]:
                raise AccessError("需求范围映射须保留原需求真实可见范围。")
            policy = self.state.policy(c, user, data.policy_id)
            head = self.state.current_policy(c, user, policy)
            self.state.require_predecessor(head, data.policy_id, "治理范围规则")
            mapping = self.state.mapping(c, user, purchase["id"])
            self.state.require_predecessor(mapping, data.previous_mapping_id, "原需求范围映射")
            facts = [(POLICIES, policy["id"])] + ([(ORIGIN_SCOPES, mapping["id"])] if mapping else [])
            return prepared(
                [purchase["id"]],
                facts,
                display={"purchase_title": purchase["title"], "scope": policy["display"]},
                computed={"scope_key": policy["scope_key"]},
            )
        supplier = self.state.supplier(c, user, data.supplier_id)
        audience(scope, [supplier])
        self.base.approved(c, user, supplier)
        link = self.state.link(c, user, supplier["id"])
        if not link:
            raise ConflictError("供应商仍待法定实体资料核对，旧主档批准不代表准入。")
        policy = self.state.policy(c, user, data.policy_id)
        head = self.state.current_policy(c, user, policy)
        self.state.require_predecessor(head, policy["id"], "治理范围规则")
        self._unit(c, user, policy["organization_unit_id"])
        if not policy["enabled"] or not on_day(policy, today()):
            raise ConflictError("本范围治理规则尚未生效、已停用或已过期。")
        reviewers(data, [policy])
        if data.grade not in policy["allowed_grades"]:
            raise ValueError("等级须采用本范围批准的分级词汇。")
        qualifications = [self.state.qualification(c, user, i) for i in data.qualification_ids]
        for qualification in qualifications:
            if (
                qualification["supplier_id"] != supplier["id"]
                or policy["id"] not in qualification["policy_ids"]
                or not qualification["effective"]
            ):
                raise ConflictError("准入须引用本供应商本范围当前有效的逐证版本。")
        if data.decision != "rejected" and set(policy["required_qualification_types"]) - {
            q["qualification_type"] for q in qualifications
        }:
            raise ConflictError("准入缺少本范围规定的实际有效资质类型。")
        admission = self.state.admission(c, user, supplier["id"], policy["scope_key"])
        self.state.require_predecessor(admission, data.previous_admission_id, "准入决定")
        facts = [(POLICIES, policy["id"]), (ENTITY_LINKS, link["id"])] + [
            (QUALIFICATIONS, q["id"]) for q in qualifications
        ]
        if admission:
            facts.append((ADMISSIONS, admission["id"]))
        return prepared(
            [supplier["id"]],
            facts,
            [supplier["id"]],
            {
                "supplier_name": supplier["values"].get("company_name", supplier["title"]),
                "scope": policy["display"],
                "decision": data.decision,
                "grade": data.grade,
                "reviewers": data.reviewer_user_ids,
            },
            {"scope_key": policy["scope_key"], "entity_id": link["entity_id"]},
        )

    def check_approval(self, c, user, source, data):
        if data.operation == "origin_mapping":
            policy = self.state.policy(c, user, data.policy_id)
            _, actual = self.base.approved(c, user, source)
            if not set(actual) & set(policy["reviewer_user_ids"]):
                raise ConflictError("需求组织与品类范围映射须由本范围批准的评审人员实际审核。")

    def apply(self, c, user, source, data, ready, material):
        self.check_approval(c, user, source, data)
        kind = {
            "category_define": CATEGORIES,
            "scope_policy": POLICIES,
            "origin_mapping": ORIGIN_SCOPES,
            "admission": ADMISSIONS,
        }[data.operation]
        values = {**data.model_dump(), **ready["computed"], "display": ready["display"]}
        if hasattr(data, "reviewer_user_ids"):
            values["actual_reviewers"] = list(data.reviewer_user_ids)
        result = self.base.fact(
            c,
            user,
            kind,
            stable_id(source["id"], data.operation),
            source,
            values,
            ready["record_ids"],
            ready["fact_refs"],
            material,
        )
        return kind, result
