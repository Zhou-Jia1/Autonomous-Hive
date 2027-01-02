"""Individually approved certificate versions and additive withdrawals."""

from hive.enterprise.records import stable_id
from hive.enterprise.supplier_admission import reviewers
from hive.enterprise.supplier_governance_contract import (
    ENTITY_LINKS,
    POLICIES,
    QUALIFICATION_WITHDRAWALS,
    QUALIFICATIONS,
)
from hive.enterprise.supplier_identity import audience, prepared
from hive.enterprise.supplier_state import current, today
from hive.store import ConflictError


class SupplierQualificationService:
    def __init__(self, state):
        self.state = state
        self.base = state.base

    def prepare(self, c, user, data, scope):
        if data.operation == "qualification_withdrawal":
            original = self.state.basis(c, user, QUALIFICATIONS, data.qualification_id)
            supplier = self.state.supplier(c, user, original["supplier_id"])
            audience(scope, [supplier])
            if self.base.rows(c, user, QUALIFICATION_WITHDRAWALS, "qualification_id", original["id"]):
                raise ConflictError("本逐证版本已撤回。")
            policies = [self.state.policy(c, user, i) for i in original["policy_ids"]]
            reviewers(data, policies)
            if data.withdrawal_date > today():
                raise ValueError("撤回事实不能伪写未来发生日。")
            return prepared(
                [supplier["id"]],
                [(QUALIFICATIONS, original["id"])],
                [supplier["id"]],
                {
                    "qualification_type": original["qualification_type"],
                    "certificate_reference": original["certificate_reference"],
                },
                {"supplier_id": supplier["id"], "policy_ids": original["policy_ids"]},
            )
        supplier = self.state.supplier(c, user, data.supplier_id)
        audience(scope, [supplier])
        link = self.state.link(c, user, supplier["id"])
        if not link:
            raise ConflictError("逐证资料须先完成真实法定实体连接。")
        policies = [self.state.policy(c, user, i) for i in data.policy_ids]
        reviewers(data, policies)
        if data.information_date > today():
            raise ValueError("资料截至日不能伪写未来核对。")
        certificate_key = stable_id(supplier["id"], data.qualification_type, data.certificate_reference)
        lineage = self.state.events(c, user, QUALIFICATIONS, "certificate_key", certificate_key)
        head = current(lineage, "previous_qualification_id")
        self.state.require_predecessor(head, data.previous_qualification_id, "逐证资料")
        if head and data.valid_from < head["valid_from"]:
            raise ValueError("续证版本不能倒写为比原逐证版本更早生效。")
        refs = [(ENTITY_LINKS, link["id"])] + [(POLICIES, p["id"]) for p in policies]
        if head:
            refs.append((QUALIFICATIONS, head["id"]))
        return prepared(
            [supplier["id"]],
            refs,
            [supplier["id"]],
            {
                "supplier_name": supplier["values"].get("company_name", supplier["title"]),
                "qualification_type": data.qualification_type,
                "certificate_reference": data.certificate_reference,
                "declared_issuer": data.declared_issuer,
                "registry": "not_connected",
            },
            {"certificate_key": certificate_key, "entity_id": link["entity_id"]},
        )

    def apply(self, c, user, source, data, ready, material):
        kind = QUALIFICATIONS if data.operation == "qualification" else QUALIFICATION_WITHDRAWALS
        result = self.base.fact(
            c,
            user,
            kind,
            stable_id(source["id"], data.operation),
            source,
            {
                **data.model_dump(),
                **ready["computed"],
                "display": ready["display"],
                "actual_reviewers": list(data.reviewer_user_ids),
                "official_registry": "not_connected",
            },
            ready["record_ids"],
            ready["fact_refs"],
            material,
        )
        return kind, result
