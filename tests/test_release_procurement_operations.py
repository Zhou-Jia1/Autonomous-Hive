"""Procurement correction facts and authentic approval history fence old releases."""
import json
from pathlib import Path

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as decimal_pg_fixture
from test_procurement_operations import operations as operations_fixture
from test_procurement_operations import project_cost as cost_fixture
from test_release_project_reconciliation import assert_history_fenced
from test_release_project_review import CAPABILITY as REVIEW_CAPABILITY
from test_release_project_review import I_CAPABILITIES
from test_runtime_release import source_tree

from scripts import check_release_compatibility as gate
from scripts.build_runtime_release import build_release

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture
project_cost = cost_fixture
operations = operations_fixture
CAPABILITY = "enterprise-procurement-operations-v1"
POINTER_CAPABILITY = "enterprise-procurement-command-pointers-v1"
PREVIOUS = [*I_CAPABILITIES, REVIEW_CAPABILITY]
KINDS = {
    "enterprise_procurement_operation_commands", "enterprise_procurement_heads",
    "enterprise_procurement_changes", "enterprise_procurement_returns",
    "enterprise_procurement_cost_adjustments", "enterprise_procurement_adjustment_reversals",
}
SOURCES = ["purchase_return", "purchase_change", "purchase_cost_adjustment"]


def manifests(root):
    source_tree(root)
    contract = root / "hive/runtime_contract.json"
    contract.write_text(json.dumps({"capabilities": PREVIOUS}), encoding="utf-8")
    old, _ = build_release(root, "previous-procurement-runtime")
    contract.write_text(json.dumps({"capabilities": [*PREVIOUS, CAPABILITY, POINTER_CAPABILITY]}), encoding="utf-8")
    new, _ = build_release(root, "procurement-operations-runtime")
    return old / "release.json", new / "release.json"


def test_actual_procurement_fact_vocabulary_is_fenced():
    from hive.enterprise import procurement_operations

    actual = {value for name, value in vars(procurement_operations).items()
              if name.isupper() and isinstance(value, str) and value.startswith("enterprise_procurement_")}
    assert actual == KINDS == gate.FACT_CAPABILITIES[CAPABILITY]


@pytest.mark.parametrize("kind", sorted(KINDS))
@pytest.mark.parametrize("state", ["confirmed", "reversed", "superseded"])
def test_all_historical_facts_fence_old_runtime_without_current_sources(decimal_case, tmp_path, kind, state):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    assert gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))["compatible"]
    store.create(kind, {"status": state, "active": False, "purchase_id": "deleted-purchase",
                        "source_record_id": "deleted-source"}, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("kind,container,key", [
    ("enterprise_schemas", None, "key"),
    ("enterprise_schema_versions", None, "schema_key"),
    ("enterprise_records", None, "object_key"),
    ("enterprise_record_revisions", None, "object_key"),
    ("enterprise_records", "schema_snapshot", "key"),
    ("enterprise_processes", None, "object_key"),
    ("enterprise_processes", "definition_snapshot", "object_key"),
    ("enterprise_processes", "context", "object_key"),
])
def test_reserved_schema_source_and_approval_slots_require_capability(decimal_case, tmp_path, source, kind, container, key):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    document = {key: source, "status": "archived", "active": False}
    if container:
        document = {container: document}
    store.create(kind, document, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("kind,document", [
    ("unrelated_document", {"object_key": "SOURCE"}),
    ("enterprise_records", {"object_key": "project", "values": {"object_key": "SOURCE"}}),
    ("enterprise_records", {"metadata": {"key": "SOURCE"}}),
    ("enterprise_processes", {"description": "SOURCE", "context": {"prose": "SOURCE"}}),
    ("enterprise_processes", {"object_key": "project", "snapshot": {"object_key": "SOURCE"}}),
    ("enterprise_record_revisions", {"values": {"reason": "SOURCE"}}),
])
def test_arbitrary_user_text_and_nested_metadata_do_not_fence_old_runtime(decimal_case, tmp_path, source, kind, document):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / "release")
    store.create(kind, json.loads(json.dumps(document).replace("SOURCE", source)), user)
    assert gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))["compatible"]


def test_old_gross_receipt_and_cost_history_alone_does_not_claim_corrections(decimal_case, tmp_path):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / "release")
    for kind in ("enterprise_receipt_postings", "enterprise_budget_reservations", "enterprise_project_cost_entries"):
        store.create(kind, {"quantity": "2", "amount": "40", "notes": "purchase_return"}, user)
    result = gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))
    assert result["compatible"] and CAPABILITY not in result["required_capabilities"]


def test_fixed_release_contract_declares_procurement_operations(tmp_path):
    source_tree(tmp_path)
    contract = Path(__file__).resolve().parents[1] / "hive/runtime_contract.json"
    (tmp_path / "hive/runtime_contract.json").write_bytes(contract.read_bytes())
    release, manifest = build_release(tmp_path, "procurement-operations")
    assert CAPABILITY in manifest["capabilities"]
    assert CAPABILITY in gate.declared_capabilities(release / "release.json")
    assert POINTER_CAPABILITY in manifest["capabilities"]


PROTOCOLS = [
    {"purchase_id": "p", "receipt_id": "r", "posting_id": "posting", "quantity": "2", "unit": "台",
     "responsible_user_id": "u", "responsible_identity_version": 0, "reason": "实际退回", "request_digest": "digest"},
    {"purchase_id": "p", "quantity": "2", "budget": "20", "currency": "CNY", "unit": "台",
     "change_type": "terminate", "reason": "批准终止", "request_digest": "digest"},
    {"purchase_id": "p", "return_id": "return", "cost_entry_id": "cost", "amount": "20", "currency": "CNY",
     "source_system": "manual", "source_reference": "credit-original", "reason": "实际贷项", "request_digest": "digest"},
]


@pytest.mark.parametrize("values", PROTOCOLS)
@pytest.mark.parametrize("kind,slot", [("enterprise_record_revisions", "values"), ("enterprise_processes", "snapshot")])
def test_complete_orphaned_generated_protocol_keeps_history_fenced(decimal_case, tmp_path, values, kind, slot):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    store.create(kind, {"record_id": "deleted-source", "status": "archived", slot: values}, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize("missing", ["request_digest", "purchase_id", "reason"])
@pytest.mark.parametrize("values", PROTOCOLS)
def test_partial_protocol_and_arbitrary_nested_protocol_are_not_claimed(decimal_case, tmp_path, missing, values):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / "release")
    partial = {key: value for key, value in values.items() if key != missing}
    store.create("enterprise_record_revisions", {"values": partial, "metadata": {"values": values}}, user)
    store.create("enterprise_processes", {"context": {"prose": values}}, user)
    assert gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))["compatible"]


@pytest.mark.parametrize("source_type", SOURCES)
@pytest.mark.parametrize("keep", ["revision", "process"])
def test_actual_completed_approval_history_survives_loss_of_all_current_operation_types(operations, tmp_path, source_type, keep):
    from hive.enterprise.processes import PROCESSES
    from hive.enterprise.records import HISTORY, RECORDS, SCHEMA_HISTORY, SCHEMAS

    c = operations
    old_case = c.setup(project=source_type == "purchase_cost_adjustment")
    if source_type == "purchase_return":
        source = c.create_return(old_case).source
    elif source_type == "purchase_change":
        source = c.change(old_case)[0]
    else:
        source = c.credit(old_case, c.create_return(old_case)).source
    revisions = [r for r in c.store.list(HISTORY, c.user) if r["record_id"] == source["id"]]
    processes = [p for p in c.store.list(PROCESSES, c.user) if p["record_id"] == source["id"]]
    assert revisions and any(r["status"] == "approved" for r in revisions)
    assert len(processes) == 1 and processes[0]["status"] == "completed"
    operation_ids = {r["id"] for r in c.store.list(RECORDS, c.user) if r["object_key"] in SOURCES}
    remove = [(RECORDS, identifier) for identifier in operation_ids]
    for kind, key in ((SCHEMAS, "key"), (SCHEMA_HISTORY, "schema_key")):
        remove.extend((kind, r["id"]) for r in c.store.list(kind, c.user) if r.get(key) in SOURCES)
    for kind in KINDS:
        remove.extend((kind, r["id"]) for r in c.store.list(kind, c.user))
    for kind, survivor in ((HISTORY, "revision"), (PROCESSES, "process")):
        remove.extend((kind, r["id"]) for r in c.store.list(kind, c.user)
                      if r.get("record_id") in operation_ids
                      and not (keep == survivor and r["record_id"] == source["id"]))
    with c.store._transaction() as connection:
        for kind, identifier in remove:
            connection.execute("DELETE FROM documents WHERE kind=? AND id=? AND tenant_id=?", (kind, identifier, c.user.tenant_id))
    assert all(r["object_key"] not in SOURCES for r in c.store.list(RECORDS, c.user))
    if keep == "revision":
        assert [r for r in c.store.list(HISTORY, c.user) if r["record_id"] == source["id"]] == revisions
    else:
        assert [p for p in c.store.list(PROCESSES, c.user) if p["record_id"] == source["id"]] == processes
    old, new = manifests(tmp_path / "release")
    required = set(gate.check_compatibility(new, c.store.data_dir, getattr(c.store, "database_url", None))["required_capabilities"])
    assert CAPABILITY in required
    assert_history_fenced(c.store, old, new, required)


def pointer_manifests(root):
    source_tree(root)
    contract = root / "hive/runtime_contract.json"
    contract.write_text(json.dumps({"capabilities": [*PREVIOUS, CAPABILITY]}), encoding="utf-8")
    old, _ = build_release(root, "original-procurement-commands-runtime")
    contract.write_text(json.dumps({"capabilities": [*PREVIOUS, CAPABILITY, POINTER_CAPABILITY]}), encoding="utf-8")
    new, _ = build_release(root, "pointer-procurement-commands-runtime")
    return old / "release.json", new / "release.json"


@pytest.mark.parametrize("state", ["confirmed", "reversed", "archived"])
def test_only_actual_v2_command_persistence_requires_pointer_decoder(decimal_case, tmp_path, state):
    store, user, _ = decimal_case
    old, new = pointer_manifests(tmp_path / "release")
    store.create("enterprise_procurement_operation_commands", {
        "format_version": 2, "status": state, "source_record_id": "removed-source",
        "purchase_id": "removed-purchase", "result_kind": "enterprise_procurement_returns", "result_id": "historic-fact",
    }, user)
    assert_history_fenced(store, old, new, {CAPABILITY, POINTER_CAPABILITY})


@pytest.mark.parametrize("kind,document", [
    ("enterprise_procurement_operation_commands", {"format_version": "2"}),
    ("enterprise_procurement_operation_commands", {"format_version": 2.0}),
    ("enterprise_procurement_operation_commands", {"format_version": True}),
    ("enterprise_procurement_operation_commands", {"format_version": None}),
    ("enterprise_procurement_operation_commands", {"result": {"format_version": 2, "summary": {"format_version": 2}}}),
    ("enterprise_procurement_operation_commands", {"metadata": {"format_version": 2}, "description": "format_version=2"}),
    ("enterprise_records", {"object_key": "project", "values": {"format_version": 2}}),
    ("enterprise_record_revisions", {"format_version": 2, "values": {"format_version": 2}}),
    ("enterprise_processes", {"snapshot": {"format_version": 2}}),
    ("unrelated_document", {"format_version": 2}),
])
def test_legacy_commands_and_arbitrary_nested_or_prose_version_markers_do_not_require_pointers(decimal_case, tmp_path, kind, document):
    store, user, _ = decimal_case
    old, _ = pointer_manifests(tmp_path / "release")
    store.create(kind, document, user)
    result = gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))
    assert result["compatible"] and POINTER_CAPABILITY not in result["required_capabilities"]


def test_real_v2_create_command_keeps_old_procurement_runtime_fenced_after_current_source_removed(operations, tmp_path):
    from hive.enterprise.records import RECORDS

    c = operations
    old_case = c.setup()
    source = c.create_return(old_case).source
    command = next(row for row in c.store.list("enterprise_procurement_operation_commands", c.user)
                   if row["record_id"] == source["id"])
    assert command["format_version"] == 2
    with c.store._transaction() as connection:
        connection.execute("DELETE FROM documents WHERE kind=? AND id=? AND tenant_id=?", (RECORDS, source["id"], c.user.tenant_id))
    old, new = pointer_manifests(tmp_path / "release")
    required = set(gate.check_compatibility(new, c.store.data_dir, getattr(c.store, "database_url", None))["required_capabilities"])
    assert {CAPABILITY, POINTER_CAPABILITY} <= required
    assert_history_fenced(c.store, old, new, required)
