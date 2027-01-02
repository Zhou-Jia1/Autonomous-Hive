"""Dated, reviewed supplier capacity claims; no inferred quote-to-capacity upgrade."""

from hive.enterprise.records import stable_id
from hive.enterprise.supplier_admission import reviewers
from hive.enterprise.supplier_governance_contract import CAPABILITIES, ENTITY_LINKS, POLICIES
from hive.enterprise.supplier_identity import audience, prepared
from hive.enterprise.supplier_state import current, today
from hive.store import ConflictError


class SupplierCapabilityService:
    def __init__(self, state):
        self.state = state
        self.base = state.base

    def prepare(self, c, user, data, scope):
        supplier = self.state.supplier(c, user, data.supplier_id)
        audience(scope, [supplier])
        link = self.state.link(c, user, supplier["id"])
        if not link:
            raise ConflictError("能力档案须先建立真实法定实体连接。")
        policies = [self.state.policy(c, user, i) for i in data.policy_ids]
        reviewers(data, policies)
        if set(data.delivery_regions) - {p["region"] for p in policies}:
            raise ValueError("交付地域须来自实际批准的适用范围，不能从说明文字扩成其他地区。")
        if data.information_date > today():
            raise ValueError("能力信息截至日不能伪写未来核对。")
        series_key = stable_id(supplier["id"], sorted(p["scope_key"] for p in policies), data.capacity_unit)
        profile_key = stable_id(series_key, data.period_start, data.period_end)
        rows = self.state.events(c, user, CAPABILITIES, "profile_key", profile_key)
        head = current(rows, "previous_capability_id")
        self.state.require_predecessor(head, data.previous_capability_id, "供应能力")
        refs = [(ENTITY_LINKS, link["id"])] + [(POLICIES, p["id"]) for p in policies]
        if head:
            refs.append((CAPABILITIES, head["id"]))
        return prepared(
            [supplier["id"]],
            refs,
            [supplier["id"]],
            {
                "supplier_name": supplier["values"].get("company_name", supplier["title"]),
                "capacity": data.capacity,
                "unit": data.capacity_unit,
                "period_start": data.period_start,
                "period_end": data.period_end,
                "information_date": data.information_date,
                "delivery_regions": data.delivery_regions,
                "verification": "actual_human_document_review",
            },
            {"profile_key": profile_key, "series_key": series_key, "entity_id": link["entity_id"]},
        )

    def apply(self, c, user, source, data, ready, material):
        result = self.base.fact(
            c,
            user,
            CAPABILITIES,
            stable_id(source["id"], "capability"),
            source,
            {
                **data.model_dump(),
                **ready["computed"],
                "actual_reviewers": data.reviewer_user_ids,
                "display": ready["display"],
                "external_certified": False,
            },
            ready["record_ids"],
            ready["fact_refs"],
            material,
        )
        return CAPABILITIES, result
