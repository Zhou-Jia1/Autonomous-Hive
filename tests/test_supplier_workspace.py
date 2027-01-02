"""Actual read DTOs, no-write workspace reads and source-owner continuation."""

import hashlib
import json
from datetime import date, timedelta

import pytest
from test_supplier_support import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    establish_scope,
    key,
    register_supplier,
)
from test_supplier_support import (
    supplier_context as supplier_fixture,
)

from hive.auth import Auth
from hive.enterprise.lifecycle import LifecycleService
from hive.enterprise.supplier_governance_contract import APPLY_ACTION, CAPABILITIES
from hive.enterprise.supplier_governance_maintenance import SupplierGovernanceMaintenance
from hive.store import AccessError

supplier_context = supplier_fixture


def snapshot(c):
    with c.store._read_snapshot() as con:
        return {
            table: [dict(r) for r in con.execute("SELECT * FROM " + table + " ORDER BY id")]
            for table in ("documents", "events")
        }


def expired_capacity(c, policy, actor=None):
    yesterday = (date.fromisoformat(c.today) - timedelta(days=1)).isoformat()
    return c.gov_applied(
        {
            "operation": "capability",
            "supplier_id": c.supplier["id"],
            "policy_ids": [policy["id"]],
            "capacity": "12.50",
            "capacity_unit": "台",
            "period_start": yesterday,
            "period_end": yesterday,
            "delivery_regions": [policy["region"]],
            "information_date": yesterday,
            "declared_by": "按实际原件人工代录并保留原日期",
            "valid_from": yesterday,
            "valid_until": c.until,
            "reviewer_user_ids": [c.user.user_id],
        },
        actor=actor,
        reviewers=[c.user],
    )


def test_real_workspace_DTO_source_actions_and_preview_are_complete_and_write_free(supplier_context, tmp_path):
    c = supplier_context
    _, policy = establish_scope(c)
    register_supplier(c)
    capability = expired_capacity(c, policy)
    maintenance = SupplierGovernanceMaintenance(c.store, c.materials)
    case = maintenance.maintain(c.user, [capability.source["id"]])["created"][0]
    before = snapshot(c)
    options = c.governance.options(c.user, c.supplier["id"])
    source = c.governance.source(c.user, capability.source["id"])
    draft = {
        "scope": "team",
        "reason": "只读办理预览不写事实",
        "idempotency_key": key(),
        "data": {
            "operation": "contact_change",
            "supplier_id": c.supplier["id"],
            "purpose": "order_delivery",
            "name": "真实资料联系人",
            "channel_type": "email",
            "channel": "person@actual.example",
            "visibility": "team",
            "valid_from": c.today,
            "valid_until": c.until,
            "reviewer_user_ids": [c.user.user_id],
        },
    }
    preview = c.governance.preview(c.user, draft)
    assert snapshot(c) == before
    expected = {
        "suppliers",
        "organizations",
        "categories",
        "policies",
        "reviewers",
        "buyers",
        "orders",
        "origin_mappings",
        "cases",
        "selected_supplier",
        "boundary",
        "operations",
        "purchases",
        "capacity_units",
    }
    assert set(options) == expected
    selected = options["selected_supplier"]
    assert selected["finance_profiles"] == [] and len(selected["cases"]) == 1
    assert selected["cases"][0]["id"] == case["id"]
    assert selected["cases"][0]["actions"] == {"acknowledge": True, "resolve": False}
    assert selected["capabilities"][0]["expired"] and not selected["capabilities"][0]["effective"]
    assert source["actions"][APPLY_ACTION] is False and len(source["applied_results"]) == 1
    assert preview["request"]["data"] == draft["data"] | {"previous_contact_id": None}
    assert all(row["current"] for row in options["categories"] + options["policies"])
    evidence = {
        "options": options,
        "source": source,
        "preview": preview,
        "documents_events_sha256": hashlib.sha256(
            json.dumps(before, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest(),
    }
    backend = "postgres" if hasattr(c.store, "pool") else "sqlite"
    (tmp_path / ("DTO-" + backend + ".json")).write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def test_disabled_source_owner_is_not_impersonated_and_normal_team_handover_resumes_maintenance(
    supplier_context,
):
    c = supplier_context
    auth = Auth(c.store)
    member, _ = auth.register(
        key() + "@supplier-owner.test",
        "isolated current member password",
        "真实原经办",
        invite_token=auth.invite(c.user),
    )
    c.supplier = c.new_supplier(actor=member)
    _, policy = establish_scope(c)
    register_supplier(c)
    capability = expired_capacity(c, policy, actor=member)
    original_actor = capability.result["result"]["actor_id"]
    assert original_actor == member.user_id
    auth.set_member_status(
        c.user, member.user_id, {"version": 0, "enabled": False, "reason": "真实离岗停止经办"}
    )
    maintenance = SupplierGovernanceMaintenance(c.store, c.materials)
    with pytest.raises(AccessError):
        maintenance.maintain(member, [capability.source["id"]])
    with pytest.raises(AccessError):
        maintenance.maintain(c.user, [capability.source["id"]])
    current = c.records.get(c.user, capability.source["id"])
    LifecycleService(c.store).handover(
        c.user,
        {
            "source_user_id": member.user_id,
            "target_user_id": c.user.user_id,
            "records": [{"record_id": current["id"], "version": current["version"]}],
            "reason": "经正式团队责任交接接续过期资料",
            "idempotency_key": key(),
        },
    )
    result = maintenance.maintain(c.user, [current["id"]])
    assert result["new_case_count"] == 1 and result["created"][0]["actor_id"] == c.user.user_id
    assert c.store.get(CAPABILITIES, capability.result["result"]["id"], c.user)["actor_id"] == original_actor
    assert maintenance.maintain(c.user, [current["id"]])["new_case_count"] == 0
