"""Independent version fence, not authority validation or invented business facts."""

import hashlib
import json
from pathlib import Path

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture
from test_supplier_support import supplier_context as supplier_fixture

from scripts import check_release_compatibility as gate

CAPABILITY = "enterprise-tool-bridge-v1"
OWNED_KINDS = {
    "enterprise_task_delegations", "enterprise_tool_intents", "enterprise_tool_resource_bindings",
    "enterprise_tool_result_refs", "enterprise_tool_review_watches", "enterprise_proposal_mappings",
    "enterprise_tool_proposals",
}
TASK_TAGS = ("enterprise_protection_protocol", "enterprise_delegation_id", "enterprise_root_task_id")
N7_CAPABILITIES = {
    "member-states-v1", "enterprise-materials-v1", "enterprise-revenue-v1", "enterprise-decimal-v1",
    "enterprise-fulfillment-v1", "enterprise-project-cost-v1", "enterprise-reconciliation-v1",
    "enterprise-project-execution-v1", "enterprise-project-review-v1", "enterprise-procurement-operations-v1",
    "enterprise-procurement-command-pointers-v1", "enterprise-procurement-sourcing-v1",
    "enterprise-procurement-planning-v1", "enterprise-procurement-settlement-v1",
    "enterprise-procurement-purpose-corrections-v1", "enterprise-supplier-governance-v1",
}
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
supplier_context = supplier_fixture


def marker():
    return {"protocol": "enterprise_tool_source_v1", "origin_digest": "a" * 64}


@pytest.mark.parametrize("kind", ["tasks", "operations", "future_task_summary_kind"])
@pytest.mark.parametrize("field", TASK_TAGS)
@pytest.mark.parametrize("value", [None, False, "", {"protocol": "unknown"}, "incomplete-reference"])
def test_reserved_task_metadata_is_a_fence_even_if_unknown_or_incomplete(kind, field, value):
    assert gate.enterprise_tool_bridge_document(kind, {field: value})


@pytest.mark.parametrize("kind,field", [
    ("enterprise_records", "bridge_origin_required"), ("enterprise_records", "execution_origin"),
    ("enterprise_record_revisions", "bridge_origin_required"),
    ("enterprise_record_revisions", "execution_origin"),
    ("enterprise_record_materials", "execution_origin"),
    ("enterprise_processes", "record_bridge_origin_required"),
    ("enterprise_processes", "record_execution_origin"), ("enterprise_processes", "execution_origin"),
])
@pytest.mark.parametrize("value", [None, {}, {"protocol": "unknown"}])
def test_reserved_business_metadata_cannot_fall_back_to_old_plain_sources(kind, field, value):
    assert gate.enterprise_tool_bridge_document(kind, {field: value})


@pytest.mark.parametrize("reference", [None, {}, {"protocol": "enterprise_receipt_v1", "protected": True}])
def test_server_receipt_reference_slot_is_a_fence_even_when_partial(reference):
    assert gate.enterprise_tool_bridge_document("operations", {"receipt": {"enterprise_reference": reference}})


@pytest.mark.parametrize("payload", [None, {}, {"protocol": "unknown"}])
def test_exact_server_event_slot_is_a_fence_even_when_partial(payload):
    assert gate.enterprise_tool_bridge_event({"_enterprise_task_protection": payload})


@pytest.mark.parametrize("kind,document", [
    ("tasks", {"goal": '{"enterprise_protection_protocol":"enterprise_task_protection_v1"}'}),
    ("tasks", {"values": {"enterprise_delegation_id": "example"}}),
    ("operations", {"arguments": {"receipt": {"enterprise_reference": {"protocol": "enterprise_receipt_v1"}}}}),
    ("operations", {"receipt": {"result": {"enterprise_reference": {"protocol": "enterprise_receipt_v1"}}}}),
    ("enterprise_records", {"values": {"bridge_origin_required": marker()}}),
    ("enterprise_record_revisions", {"values": {"execution_origin": {"protocol": "enterprise_invocation_v1"}}}),
    ("enterprise_processes", {"snapshot": {"record_bridge_origin_required": marker()}}),
    ("ordinary_notes", {"execution_origin": {"protocol": "enterprise_invocation_v1"}}),
    ("ordinary_notes", {"metadata": {"enterprise_root_task_id": "quoted-not-authority"}}),
])
def test_user_values_arguments_snapshots_and_prose_are_not_server_metadata(kind, document):
    assert not gate.enterprise_tool_bridge_document(kind, document)
    assert not gate.enterprise_tool_bridge_event({"notes": {"_enterprise_task_protection": marker()}})


def test_bridge_vocabulary_is_unchanged_when_later_contracts_are_added():
    assert gate.FACT_CAPABILITIES[CAPABILITY] == OWNED_KINDS
    current = json.loads((Path(gate.__file__).parents[1] / "hive/runtime_contract.json").read_text("utf-8"))
    proposal_contracts = {gate.PROPOSAL_RUNTIME_CAPABILITY, gate.PROPOSAL_HANDOVER_CAPABILITY, gate.PROPOSAL_MEMORY_CAPABILITY}
    assert set(current["capabilities"]) == N7_CAPABILITIES | {CAPABILITY, gate.WORK_ITEMS_CAPABILITY, gate.WORK_VIEWS_CAPABILITY, gate.WORKFORCE_PRIVACY_CAPABILITY} | proposal_contracts
    assert len(current["capabilities"]) == len(N7_CAPABILITIES) + 4 + len(proposal_contracts)
    assert not OWNED_KINDS & set().union(*(v for k, v in gate.FACT_CAPABILITIES.items() if k != CAPABILITY))


def test_storage_protection_slots_match_the_independent_classifier():
    from hive.enterprise.tool_read_access import EVENT_TAG, TAG_FIELDS

    assert gate.ENTERPRISE_TOOL_TASK_TAGS == TAG_FIELDS
    assert gate.enterprise_tool_bridge_event({EVENT_TAG: {"protocol": "unknown"}})


def snapshot(store):
    with store._read_snapshot() as connection:
        return {table: [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")]
                for table in ("documents", "events")}


def release(directory, capabilities):
    root = directory / ("bridge" if CAPABILITY in capabilities else "N7")
    target = root / "hive/runtime_contract.json"
    target.parent.mkdir(parents=True)
    data = json.dumps({"schema_version": 1, "capabilities": sorted(capabilities)}).encode()
    target.write_bytes(data)
    manifest = root / "release.json"
    manifest.write_text(json.dumps({"capabilities": sorted(capabilities),
        "files": {"hive/runtime_contract.json": hashlib.sha256(data).hexdigest()}}), encoding="utf-8")
    return manifest


def require_old_refused_new_accepted(store, tmp_path):
    old = release(tmp_path, N7_CAPABILITIES)
    # Bootstrapping the application also creates work items, work views and
    # workforce tables. Even empty tables require their format capability.
    # Compare the shipped declaration with an otherwise identical runtime
    # that lacks only the bridge, independently of the older N7 baseline.
    current = json.loads((Path(gate.__file__).parents[1] / "hive/runtime_contract.json").read_bytes())
    capabilities = set(current["capabilities"])
    assert CAPABILITY in capabilities
    missing_bridge = release(tmp_path / "without-bridge", capabilities - {CAPABILITY})
    new = release(tmp_path, capabilities)
    before = snapshot(store)
    sqlite_file = Path(store.data_dir) / "hive.db"
    sqlite_before = (hashlib.sha256(sqlite_file.read_bytes()).hexdigest()
                     if not getattr(store, "database_url", None) else None)
    with pytest.raises(ValueError, match=CAPABILITY):
        gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))
    with pytest.raises(ValueError, match=CAPABILITY):
        gate.check_compatibility(missing_bridge, store.data_dir, getattr(store, "database_url", None))
    result = gate.check_compatibility(new, store.data_dir, getattr(store, "database_url", None))
    assert CAPABILITY in result["required_capabilities"] and result["compatible"]
    assert snapshot(store) == before
    if sqlite_before is not None:
        assert hashlib.sha256(sqlite_file.read_bytes()).hexdigest() == sqlite_before


@pytest.mark.parametrize("kind", sorted(OWNED_KINDS))
def test_owned_kind_history_fences_old_release_without_claiming_future_feature_execution(decimal_case, tmp_path, kind):
    store, user, _ = decimal_case
    # Deliberate historical-format marker: never a fabricated approved positive.
    row = store.create("release_gate_marker", {"historical_format_only": True}, user)
    with store._transaction() as connection:
        connection.execute("UPDATE documents SET kind=? WHERE kind=? AND id=?", (kind, "release_gate_marker", row["id"]))
    require_old_refused_new_accepted(store, tmp_path)


@pytest.mark.parametrize("kind,fields", [
    ("tasks", {"enterprise_delegation_id": None}),
    ("artifacts", {"enterprise_root_task_id": "orphan-root"}),
    ("operations", {"receipt": {"enterprise_reference": {"protocol": "enterprise_receipt_v1", "protected": True}}}),
    ("enterprise_records", {"bridge_origin_required": marker()}),
    ("enterprise_record_revisions", {"execution_origin": {"protocol": "enterprise_invocation_v1"}}),
    ("enterprise_processes", {"record_bridge_origin_required": marker()}),
    ("enterprise_record_materials", {"execution_origin": {"protocol": "unknown"}}),
])
def test_orphan_exact_server_carrier_requires_bridge_without_any_owned_kind(decimal_case, tmp_path, kind, fields):
    store, user, _ = decimal_case
    # Negative corruption, not a legal write/approval/authority assertion.
    row = store.create("release_gate_marker", {"historical_format_only": True}, user)
    with store._transaction() as connection:
        connection.execute("UPDATE documents SET kind=?,data=? WHERE kind=? AND id=?",
                           (kind, json.dumps(fields), "release_gate_marker", row["id"]))
    require_old_refused_new_accepted(store, tmp_path)


def test_plain_ordinary_sources_with_same_words_stay_compatible_with_N7(decimal_case, tmp_path):
    store, user, _ = decimal_case
    store.create("tasks", {"title": "普通旧任务", "goal": 'enterprise_task_protection_v1 and bridge_origin_required',
                          "values": {"enterprise_delegation_id": None}}, user)
    old = release(tmp_path, N7_CAPABILITIES)
    before = snapshot(store)
    assert CAPABILITY not in gate.check_compatibility(old, store.data_dir,
        getattr(store, "database_url", None))["required_capabilities"]
    assert snapshot(store) == before


@pytest.fixture
def actual_bridge(supplier_context):
    from test_enterprise_tool_adapter_support import adapter_case

    return adapter_case.__wrapped__(supplier_context)


def test_actual_fresh_delegation_and_source_chain_requires_new_cap_read_only(actual_bridge, tmp_path):
    c = actual_bridge
    receipt = c.run("enterprise.supplier.source.create", c.registration("scanner-real-source"))
    intent = c.intent(receipt)
    assert intent["status"] == "committed"
    source = c.c.records.get(c.user, intent["outcome"]["source_id"])
    assert source["execution_origin"]["protocol"] == "enterprise_invocation_v1"
    assert source["bridge_origin_required"]["protocol"] == "enterprise_tool_source_v1"
    reference = c.c.store.get("enterprise_tool_result_refs", receipt["reference_id"], c.user)
    operation_id = reference["origin"]["operation_id"]
    task = c.c.store.get("tasks", c.task["id"], c.user)
    archived = c.tools.archive(task, operation_id, receipt)
    assert archived["enterprise_reference"] == receipt
    c.c.store.update("operations", operation_id, c.user, {"receipt": archived})
    require_old_refused_new_accepted(c.c.store, tmp_path)


def test_actual_server_event_survives_removal_of_all_new_docs_and_still_fences_N7(actual_bridge, tmp_path):
    c = actual_bridge
    c.run("enterprise.supplier.source.create", c.registration("scanner-real-event"))
    with c.c.store._transaction() as connection:
        rows = list(connection.execute("SELECT payload FROM events"))
        assert any("_enterprise_task_protection" in json.loads(row["payload"]) for row in rows)
        # Deliberate orphan-history counterexample. Preserve actual server events.
        connection.execute("DELETE FROM documents")
    require_old_refused_new_accepted(c.c.store, tmp_path)
