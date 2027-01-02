"""Deterministic manual identity claims and permission-safe human resolution."""

from hive.enterprise.records import current_user, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_governance_contract import (
    ENTITIES,
    ENTITY_LINKS,
    IDENTITY_CANDIDATES,
    IDENTITY_HEADS,
    IDENTITY_RESOLUTIONS,
    REGISTRATIONS,
)
from hive.store import AccessError, ConflictError


def prepared(records=(), facts=(), suppliers=(), display=None, computed=None):
    return {
        "record_ids": set(records),
        "fact_refs": list(facts),
        "supplier_ids": set(suppliers),
        "display": display or {},
        "computed": computed or {},
    }


def audience(source_scope, records, *, private_contact=False):
    for row in records:
        if source_scope == "team" and row["scope"] != "team":
            raise AccessError("团队治理依据不能传播私有业务资料。")
        if not private_contact and row.get("object_key") == "supplier" and source_scope != row["scope"]:
            raise AccessError("正式治理决定须与供应商主档具有相同可见范围。")


class SupplierIdentityService:
    def __init__(self, state):
        self.state = state
        self.base = state.base

    @staticmethod
    def digest(data):
        # The declared manual rule does not case-fold or invent a legal checksum.
        return stable_id(
            "manual_exact_v1", data.jurisdiction, data.identity_scheme, data.identity_value.strip()
        )

    def prepare(self, c, user, data, scope):
        if data.operation == "registration":
            from hive.enterprise.supplier_state import today

            if data.submitted_date > today():
                raise ValueError("原始提交日期不能伪写未来发生。")
            supplier = self.state.supplier(c, user, data.supplier_id)
            audience(scope, [supplier])
            self.base.approved(c, user, supplier)
            responsible = current_user(
                self.base.store, ReadProjection(c), self.base.store.principal(data.responsible_user_id)
            )
            if responsible.tenant_id != user.tenant_id:
                raise AccessError("内部接收责任人须为本团队当前有效成员。")
            if self.state.link(c, user, supplier["id"]):
                raise ConflictError("此运营主档已有正式法定实体连接；不能借重复注册改换主体。")
            return prepared(
                [supplier["id"]],
                suppliers=[supplier["id"]],
                display={
                    "supplier_name": supplier["values"].get("company_name", supplier["title"]),
                    "submission": "内部代录",
                    "verification": "人工资料，未联网官方认证",
                },
                computed={"identity_digest": self.digest(data)},
            )
        candidate = self.state.basis(c, user, IDENTITY_CANDIDATES, data.candidate_id)
        if self.base.rows(c, user, IDENTITY_RESOLUTIONS, "candidate_id", candidate["id"]):
            raise ConflictError("此身份候选已有正式裁决。")
        heads = self.base.rows(c, user, IDENTITY_HEADS, "identity_digest", candidate["identity_digest"])
        if len(heads) != 1:
            raise ConflictError("待裁决身份缺少唯一稳定占位。")
        entity = self.state.basis(c, user, ENTITIES, heads[0]["entity_id"])
        supplier = self.state.supplier(c, user, candidate["supplier_id"])
        existing = self.state.supplier(c, user, entity["primary_supplier_id"])
        audience(scope, [supplier, existing])
        if self.state.link(c, user, supplier["id"]):
            raise ConflictError("候选运营主档已连接其他实体，不能重写原主体。")
        return prepared(
            [supplier["id"], existing["id"]],
            [(IDENTITY_CANDIDATES, candidate["id"]), (ENTITIES, entity["id"])],
            [supplier["id"], existing["id"]],
            {
                "supplier_name": supplier["values"].get("company_name", supplier["title"]),
                "existing_supplier_name": existing["values"].get("company_name", existing["title"]),
                "decision": data.decision,
                "financial_effect": "仅建立主体连接，不合并旧应付或现金",
            },
            {"candidate": candidate, "entity": entity, "identity_digest": candidate["identity_digest"]},
        )

    def apply(self, c, user, source, data, ready, material):
        facts = ready["fact_refs"]
        records = ready["record_ids"]
        digest = ready["computed"]["identity_digest"]

        def fact(kind, suffix, values, refs=None):
            return self.base.fact(
                c,
                user,
                kind,
                stable_id(source["id"], suffix),
                source,
                values,
                records,
                facts if refs is None else refs,
                material,
            )

        if data.operation == "registration":
            heads = self.base.rows(c, user, IDENTITY_HEADS, "identity_digest", digest)
            if len(heads) > 1:
                raise ConflictError("身份稳定占位不唯一。")
            values = {
                **data.model_dump(),
                "identity_digest": digest,
                "submitted_by": user.user_id,
                "identity_verification": "manual_rule_v1",
                "official_verification": "not_connected",
            }
            registration = fact(
                REGISTRATIONS,
                "registration",
                {
                    **values,
                    **({"candidate_id": stable_id(source["id"], "candidate")} if heads else {}),
                    "status": "needs_responsible_review" if heads else "linked",
                },
            )
            if heads:
                candidate = fact(
                    IDENTITY_CANDIDATES,
                    "candidate",
                    {
                        "supplier_id": data.supplier_id,
                        "registration_id": registration["id"],
                        "identity_digest": digest,
                        "status": "needs_responsible_review",
                        "message": "需负责人员核对资料；未授予其他主档访问权。",
                    },
                    [(REGISTRATIONS, registration["id"])],
                )
                return REGISTRATIONS, {**registration, "candidate_id": candidate["id"]}
            entity = fact(
                ENTITIES,
                "entity",
                {
                    "identity_digest": digest,
                    "jurisdiction": data.jurisdiction,
                    "identity_scheme": data.identity_scheme,
                    "legal_name": data.legal_name,
                    "aliases": data.aliases,
                    "primary_supplier_id": data.supplier_id,
                    "registration_id": registration["id"],
                    "verification": "manual_rule_v1",
                    "external_verified": False,
                },
                [(REGISTRATIONS, registration["id"])],
            )
            fact(
                IDENTITY_HEADS,
                "identity-head",
                {"identity_digest": digest, "entity_id": entity["id"]},
                [(ENTITIES, entity["id"])],
            )
            fact(
                ENTITY_LINKS,
                "entity-link",
                {
                    "supplier_id": data.supplier_id,
                    "entity_id": entity["id"],
                    "registration_id": registration["id"],
                    "connection": "original_claim",
                },
                [(ENTITIES, entity["id"])],
            )
            return REGISTRATIONS, registration
        entity = ready["computed"]["entity"]
        candidate = ready["computed"]["candidate"]
        result = fact(
            IDENTITY_RESOLUTIONS,
            "identity-resolution",
            {
                **data.model_dump(),
                "supplier_id": candidate["supplier_id"],
                "entity_id": entity["id"],
                "actual_reviewers": data.reviewer_user_ids,
                "historical_balances_merged": False,
            },
        )
        if data.decision == "link_existing":
            fact(
                ENTITY_LINKS,
                "entity-link",
                {
                    "supplier_id": candidate["supplier_id"],
                    "entity_id": entity["id"],
                    "resolution_id": result["id"],
                    "connection": "approved_duplicate_link",
                },
                [(IDENTITY_RESOLUTIONS, result["id"]), (ENTITIES, entity["id"])],
            )
        return IDENTITY_RESOLUTIONS, result
