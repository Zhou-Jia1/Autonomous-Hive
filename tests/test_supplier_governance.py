"""Standalone actual supplier governance, unrelated to any purchase fixture."""

import json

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

from hive.enterprise.supplier_governance_contract import (
    ADMISSIONS,
    APPLY_ACTION,
    CATEGORIES,
    CREATE_ACTION,
    ENTITIES,
    ENTITY_LINKS,
    IDENTITY_CANDIDATES,
    IDENTITY_HEADS,
    POLICIES,
    REGISTRATIONS,
)
from hive.store import ConflictError

supplier_context = supplier_fixture


def test_standalone_real_registration_has_unique_entity_no_purchase_and_original_key_recovery(
    supplier_context,
):
    c = supplier_context
    registered = register_supplier(c, identity="  Declared-Manual-42  ")
    assert registered.result["result_kind"] == REGISTRATIONS
    assert registered.result["result"]["status"] == "linked"
    assert registered.result["result"]["identity_value"] == "  Declared-Manual-42  "
    assert (
        len(c.store.list(ENTITIES, c.user))
        == len(c.store.list(IDENTITY_HEADS, c.user))
        == len(c.store.list(ENTITY_LINKS, c.user))
        == 1
    )
    assert c.governance.create(c.user, registered.create_body)["replayed"]
    assert c.governance.apply(c.user, registered.source["id"], registered.apply_body)["replayed"]
    summary = c.governance.summary(c.user, c.supplier["id"])
    assert summary["legacy_status"] == "identity_linked_not_automatically_admitted"
    assert summary["admissions"] == []
    assert not [
        r for r in c.store.list("enterprise_records", c.user) if r["object_key"] == "purchase_request"
    ]
    status = c.governance.command_status(
        c.user, None, CREATE_ACTION, registered.create_body["idempotency_key"]
    )
    assert status["result_kind"] == "enterprise_records"
    assert (
        c.governance.command_status(
            c.user, registered.source["id"], APPLY_ACTION, registered.apply_body["idempotency_key"]
        )["result"]["id"]
        == registered.result["result"]["id"]
    )


def test_collision_is_candidate_then_real_review_links_without_merging_operating_records(supplier_context):
    c = supplier_context
    register_supplier(c, identity="SAME-MANUAL-IDENTITY")
    second = c.new_supplier(name="同法定资料的另一运营主档")
    duplicate = register_supplier(c, second, identity=" SAME-MANUAL-IDENTITY ")
    assert duplicate.result["result"]["status"] == "needs_responsible_review"
    assert len(c.store.list(ENTITIES, c.user)) == 1
    candidate = c.store.list(IDENTITY_CANDIDATES, c.user)[0]
    assert "entity_id" not in duplicate.result["result"]
    resolved = c.gov_applied(
        {
            "operation": "identity_resolution",
            "candidate_id": candidate["id"],
            "decision": "link_existing",
            "reviewer_user_ids": [c.user.user_id],
            "review_basis": "本人实际对照两份原始登记资料，批准只建立法定实体连接",
        }
    )
    assert resolved.result["result"]["historical_balances_merged"] is False
    links = c.store.list(ENTITY_LINKS, c.user)
    assert len(links) == 2 and len({r["entity_id"] for r in links}) == 1
    assert c.records.get(c.user, c.supplier["id"])["id"] != c.records.get(c.user, second["id"])["id"]
    assert (
        c.governance.apply(c.user, duplicate.source["id"], duplicate.apply_body)["result"]
        == duplicate.result["result"]
    )


def test_actual_unit_policy_and_reviewed_admission_do_not_infer_a_purchase_scope(supplier_context):
    c = supplier_context
    category, policy = establish_scope(c)
    assert category["organization_unit_id"] == c.unit["id"] and policy["category_id"] == category["id"]
    assert len(c.store.list(CATEGORIES, c.user)) == len(c.store.list(POLICIES, c.user)) == 1
    register_supplier(c)
    admitted = c.gov_applied(
        {
            "operation": "admission",
            "supplier_id": c.supplier["id"],
            "policy_id": policy["id"],
            "decision": "admitted",
            "grade": "A",
            "rule_version": "manual_admission_v1",
            "valid_from": c.today,
            "valid_until": c.until,
            "review_due": c.until,
            "reviewer_user_ids": [c.user.user_id],
            "review_basis": "真实法定实体及本范围实际资料审核通过",
        }
    )
    assert admitted.result["result_kind"] == ADMISSIONS
    assert admitted.result["result"]["actual_approval_actor_ids"] == [c.user.user_id]
    assert c.store.list("enterprise_supplier_origin_scopes", c.user) == []
    assert c.governance.options(c.user)["boundary"]["official_registry"] == "not_connected"


def test_generated_draft_can_recover_before_first_file_and_corrupt_actual_original_closes_committed_recovery(
    supplier_context,
):
    c = supplier_context
    created, body = c.gov_source(
        {
            "operation": "registration",
            "supplier_id": c.supplier["id"],
            "jurisdiction": "declared-local",
            "identity_value": "REAL-REPLAY-ORIGINAL",
            "legal_name": "本地实际核对主体",
            "submitted_date": c.today,
            "responsible_user_id": c.user.user_id,
        }
    )
    assert c.governance.create(c.user, body)["replayed"]
    material = c.gov_file(created["record"])
    source = c.gov_approve(created["record"])
    apply = {"version": source["version"], "material_id": material["id"], "idempotency_key": key()}
    c.governance.apply(c.user, source["id"], apply)
    raw = c.materials._path(c.materials.verify(c.user, material["id"]))
    raw.write_bytes(b"negative only: deliberately corrupt actual synthetic evidence")
    with pytest.raises(ConflictError):
        c.governance.apply(c.user, source["id"], apply)
    with pytest.raises(ConflictError):
        c.governance.command_status(c.user, source["id"], APPLY_ACTION, apply["idempotency_key"])
    with pytest.raises(ConflictError):
        c.governance.create(c.user, body)


def test_typed_envelope_and_different_complete_request_cannot_reuse_original_key(supplier_context):
    c = supplier_context
    created = register_supplier(c)
    source = c.records.get(c.user, created.source["id"])
    envelope = json.loads(source["values"]["supplier_data"])
    assert set(envelope) == {"format_version", "protocol", "record_ids", "fact_refs", "data"}
    assert (
        envelope["protocol"] == "supplier_governance_v1"
        and envelope["data"]["payload_type"] == "registration_v1"
    )
    with pytest.raises(ConflictError, match="不同完整"):
        c.governance.create(c.user, {**created.create_body, "reason": "改变完整原请求"})
