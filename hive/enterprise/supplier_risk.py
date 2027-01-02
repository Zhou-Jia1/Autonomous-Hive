"""Approved scoped risk, explicit restoration and fact-based local exit closure."""

from hive.enterprise.records import current_user, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_admission import reviewers
from hive.enterprise.supplier_eligibility import risk_state
from hive.enterprise.supplier_governance_contract import EXIT_CLOSURES, EXITS, POLICIES, RISKS
from hive.enterprise.supplier_identity import audience, prepared
from hive.enterprise.supplier_obligations import ScopeMappingRequired, SupplierObligations
from hive.enterprise.supplier_state import today
from hive.store import AccessError, ConflictError


class SupplierRiskService:
    def __init__(self, state):
        self.state = state
        self.base = state.base

    def obligations(self, c, user, supplier_id, scope_keys=None, *, allow_pending=False):
        try:
            return SupplierObligations(self.state).calculate(c, user, supplier_id, scope_keys=scope_keys)
        except (AccessError, ScopeMappingRequired):
            if not allow_pending:
                raise
            public = {
                "authority_complete": False,
                "scope_keys": sorted(set(scope_keys)) if scope_keys is not None else None,
                "items": [],
                "local_financial_balances": [],
                "locally_closed": False,
                "bank_status": "not_connected",
                "external_accounting_status": "not_connected",
                "statement": "当前不能完整核对本范围原始责任与未结依据，须由负责人员沿实际来源处理。",
            }
            return {**public, "digest": stable_id(public), "_record_ids": {supplier_id}, "_fact_refs": []}

    def _current_policies(self, c, user, identifiers):
        result = []
        for identifier in identifiers:
            original = self.state.policy(c, user, identifier)
            policy = self.state.current_policy(c, user, original)
            if policy is None:
                raise ConflictError("退出范围须有实际当前正式规则。")
            result.append(policy)
        return result

    def prepare(self, c, user, data, scope):
        if data.operation == "risk":
            supplier = self.state.supplier(c, user, data.supplier_id)
            audience(scope, [supplier], private_contact=True)
            policy = self.state.policy(c, user, data.policy_id)
            self.state.require_predecessor(
                self.state.current_policy(c, user, policy), policy["id"], "治理范围规则"
            )
            reviewers(data, [policy])
            rows = self.state.events(
                c,
                user,
                RISKS,
                "supplier_id",
                supplier["id"],
                predicate=lambda r: r["scope_key"] == policy["scope_key"],
            )
            head, restriction = risk_state(rows)
            self.state.require_predecessor(head, data.previous_risk_id, "风险事件")
            if data.evidence_date > today():
                raise ValueError("风险依据日期不能伪写未来事实。")
            if data.decision == "restore" and (restriction is None or restriction["decision"] != "suspend"):
                raise ConflictError("只有实际暂停后才能批准恢复，报告本身不等于暂停。")
            refs = [(POLICIES, policy["id"])] + ([(RISKS, head["id"])] if head else [])
            return prepared(
                [supplier["id"]],
                refs,
                [supplier["id"]],
                {
                    "supplier_name": supplier["values"].get("company_name", supplier["title"]),
                    "scope": policy["display"],
                    "decision": data.decision,
                    "category": data.category,
                    "history_preserved": True,
                },
                {
                    "scope_key": policy["scope_key"],
                    "private_proposal": scope == "private" and supplier["scope"] == "team",
                },
            )
        if data.operation == "exit_close":
            original = self.state.basis(c, user, EXITS, data.exit_id)
            supplier = self.state.supplier(c, user, original["supplier_id"])
            audience(scope, [supplier])
            policies = self._current_policies(c, user, original["policy_ids"])
            reviewers(data, policies)
            if self.base.rows(c, user, EXIT_CLOSURES, "exit_id", original["id"]):
                raise ConflictError("此退出已形成真实本地闭合回执。")
            if original["exit_date"] > today():
                raise ConflictError("尚未到实际退出日。")
            obligations = self.obligations(c, user, supplier["id"], original["scope_keys"])
            if not obligations["locally_closed"]:
                raise ConflictError("仍有真实未结事项，不能用退出备注宣称闭合。")
            refs = [(EXITS, original["id"])] + [(POLICIES, policy["id"]) for policy in policies]
            computed = {"supplier_id": supplier["id"], "scope_keys": original["scope_keys"]}
        else:
            supplier = self.state.supplier(c, user, data.supplier_id)
            audience(scope, [supplier])
            policies = [self.state.policy(c, user, i) for i in data.policy_ids]
            for policy in policies:
                self.state.require_predecessor(
                    self.state.current_policy(c, user, policy), policy["id"], "退出范围规则"
                )
            reviewers(data, policies)
            selected = {policy["scope_key"] for policy in policies}
            existing = self.state.events(
                c,
                user,
                EXITS,
                "supplier_id",
                supplier["id"],
                predicate=lambda row: bool(set(row["scope_keys"]) & selected),
            )
            if existing:
                raise ConflictError("所选范围已有正式退出，须继续原未结事项而非重复退出。")
            responsible = current_user(
                self.base.store, ReadProjection(c), self.base.store.principal(data.handling_owner_id)
            )
            if responsible.tenant_id != user.tenant_id:
                raise AccessError("未结事项责任人须为本团队当前成员。")
            if data.handling_due < data.exit_date:
                raise ValueError("未结事项处置期限不能早于退出日。")
            obligations = self.obligations(c, user, supplier["id"], selected, allow_pending=True)
            refs = [(POLICIES, p["id"]) for p in policies]
            computed = {"scope_keys": [p["scope_key"] for p in policies]}
        records = obligations.pop("_record_ids")
        refs.extend(obligations.pop("_fact_refs"))
        return prepared(
            records,
            refs,
            [supplier["id"]],
            {
                "supplier_name": supplier["values"].get("company_name", supplier["title"]),
                "obligations": obligations,
                "history_preserved": True,
            },
            computed,
        )

    def apply(self, c, user, source, data, ready, material):
        if ready["computed"].get("private_proposal"):
            raise ConflictError("私有风险提案须另建正式团队来源并实际批准，不能直接改变公共合作状态。")
        kind = {"risk": RISKS, "exit": EXITS, "exit_close": EXIT_CLOSURES}[data.operation]
        values = {
            **data.model_dump(),
            **ready["computed"],
            "display": ready["display"],
            "actual_reviewers": data.reviewer_user_ids,
        }
        if data.operation == "exit":
            values["status"] = "exited_pending_obligations"
            values["obligations_at_exit"] = ready["display"]["obligations"]
        elif data.operation == "exit_close":
            values["status"] = "exited_closed_local"
            values["closure_snapshot"] = ready["display"]["obligations"]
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
