"""Read-only release gates preserve all sourcing source and order history."""
import json
from pathlib import Path

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as pg_fixture
from test_release_procurement_operations import CAPABILITY as OPERATIONS
from test_release_procurement_operations import POINTER_CAPABILITY, PREVIOUS
from test_release_project_reconciliation import assert_history_fenced
from test_runtime_release import source_tree
from test_procurement_sourcing import sourcing as sourcing_fixture
from test_procurement_sourcing import operations as operations_fixture
from test_procurement_sourcing import project_cost as cost_fixture

from scripts import check_release_compatibility as gate
from scripts.build_runtime_release import build_release

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
project_cost = cost_fixture
operations = operations_fixture
sourcing = sourcing_fixture
CAPABILITY = "enterprise-procurement-sourcing-v1"
PREVIOUS_CAPABILITIES = [*PREVIOUS, OPERATIONS, POINTER_CAPABILITY]
KINDS = {"enterprise_purchase_order_issues", "enterprise_purchase_order_heads",
         "enterprise_purchase_order_mappings", "enterprise_procurement_sourcing_commands"}
SOURCES = ["supplier_quote", "purchase_order_source"]


def manifests(root):
    source_tree(root)
    contract = root / "hive/runtime_contract.json"
    contract.write_text(json.dumps({"capabilities": PREVIOUS_CAPABILITIES}), encoding="utf-8")
    old, _ = build_release(root, "previous-sourcing-runtime")
    contract.write_text(json.dumps({"capabilities": [*PREVIOUS_CAPABILITIES, CAPABILITY]}), encoding="utf-8")
    new, _ = build_release(root, "sourcing-runtime")
    return old / "release.json", new / "release.json"


def test_sourcing_fact_vocabulary_and_fixed_runtime_contract(tmp_path):
    from hive.enterprise import procurement_sourcing
    actual = {value for name, value in vars(procurement_sourcing).items()
              if name in {"ISSUES", "HEADS", "MAPPINGS", "COMMANDS"}}
    assert actual == KINDS == gate.FACT_CAPABILITIES[CAPABILITY]
    source_tree(tmp_path)
    contract = Path(__file__).resolve().parents[1] / "hive/runtime_contract.json"
    (tmp_path / "hive/runtime_contract.json").write_bytes(contract.read_bytes())
    release, manifest = build_release(tmp_path, "declared-sourcing")
    assert CAPABILITY in manifest["capabilities"]
    assert CAPABILITY in gate.declared_capabilities(release / "release.json")


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_historical_orders_heads_mappings_and_commands_alone_fence_old_runtime(decimal_case, tmp_path, kind):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    assert gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))["compatible"]
    store.create(kind, {"status": "superseded", "active": False, "source_id": "removed-source",
                        "purchase_id": "removed-demand"}, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("kind,container,key", [
    ("enterprise_schemas", None, "key"), ("enterprise_schema_versions", None, "schema_key"),
    ("enterprise_records", None, "object_key"), ("enterprise_record_revisions", None, "object_key"),
    ("enterprise_records", "schema_snapshot", "key"), ("enterprise_processes", None, "object_key"),
    ("enterprise_processes", "definition_snapshot", "object_key"),
    ("enterprise_processes", "context", "object_key"),
])
def test_reserved_quote_and_order_sources_fence_old_code_before_first_order(decimal_case, tmp_path, source, kind, container, key):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    document = {key: source, "status": "archived", "active": False}
    store.create(kind, {container: document} if container else document, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize("source", SOURCES)
def test_quote_or_order_words_in_arbitrary_prose_do_not_invent_new_runtime_requirement(decimal_case, tmp_path, source):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / "release")
    for kind, document in [
        ("unrelated_document", {"object_key": source}),
        ("enterprise_records", {"object_key": "project", "values": {"object_key": source}}),
        ("enterprise_record_revisions", {"values": {"reason": source}}),
        ("enterprise_processes", {"description": source, "context": {"prose": source}}),
    ]:
        store.create(kind, document, user)
    assert gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))["compatible"]


@pytest.mark.parametrize("source_type", SOURCES)
@pytest.mark.parametrize("keep", ["revision", "process"])
def test_actual_approval_history_requires_new_runtime_after_current_schema_and_source_are_gone(sourcing, tmp_path, source_type, keep):
    from hive.enterprise.processes import PROCESSES
    from hive.enterprise.records import HISTORY, RECORDS, SCHEMAS, SCHEMA_HISTORY

    c = sourcing
    old_case = c.setup()
    quoted = c.quote(old_case)
    source = quoted.source if source_type == "supplier_quote" else c.ready(old_case, [quoted]).source
    source_ids = {row["id"] for row in c.store.list(RECORDS, c.user) if row["object_key"] in SOURCES}
    selected_kind = HISTORY if keep == "revision" else PROCESSES
    survivors = [row for row in c.store.list(selected_kind, c.user) if row.get("record_id") == source["id"]]
    assert survivors
    remove = [(RECORDS, identifier) for identifier in source_ids]
    for kind, key in ((SCHEMAS, "key"), (SCHEMA_HISTORY, "schema_key")):
        remove.extend((kind, row["id"]) for row in c.store.list(kind, c.user) if row.get(key) in SOURCES)
    for kind in KINDS:
        remove.extend((kind, row["id"]) for row in c.store.list(kind, c.user))
    for kind in (HISTORY, PROCESSES):
        remove.extend((kind, row["id"]) for row in c.store.list(kind, c.user)
            if row.get("record_id") in source_ids and not (kind == selected_kind and row.get("record_id") == source["id"]))
    with c.store._transaction() as connection:
        for kind, identifier in remove:
            connection.execute("DELETE FROM documents WHERE kind=? AND id=? AND tenant_id=?", (kind, identifier, c.user.tenant_id))
    old, new = manifests(tmp_path / "release")
    required = set(gate.check_compatibility(new, c.store.data_dir, getattr(c.store, "database_url", None))["required_capabilities"])
    assert CAPABILITY in required
    assert_history_fenced(c.store, old, new, required)


QUOTE_PROTOCOL = {"purchase_id": "original-purchase", "supplier_id": "original-supplier", "quantity": "10", "unit": "台",
    "currency": "CNY", "net_amount": "400", "tax_amount": "52", "freight_amount": "8", "total_amount": "460",
    "tax_terms": "明确税额", "delivery_date": "2026-11-20", "delivery_terms": "目的地交付", "payment_terms": "验收后支付",
    "valid_from": "2026-11-01", "valid_until": "2026-11-30", "material_id": "original-material"}
ORDER_PROTOCOL = {**{key: value for key, value in QUOTE_PROTOCOL.items() if key not in {"valid_from", "valid_until", "material_id"}},
    "selected_quote_id": "original-quote", "request_digest": "original-request-digest", "selection_reason": "明确比选理由",
    "comparison_snapshot": json.dumps({"format_version": 1, "quotes": [{"id": "original-quote"}],
                                      "effective_purchase": {}, "funding_snapshot": {}})}


@pytest.mark.parametrize("protocol", [QUOTE_PROTOCOL, ORDER_PROTOCOL])
@pytest.mark.parametrize("kind,slot", [("enterprise_record_revisions", "values"), ("enterprise_processes", "snapshot")])
def test_complete_orphan_source_protocol_is_fenced_without_type_metadata(decimal_case, tmp_path, protocol, kind, slot):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    store.create(kind, {"record_id": "removed-source", slot: protocol}, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize("protocol", [QUOTE_PROTOCOL, ORDER_PROTOCOL])
@pytest.mark.parametrize("missing", ["purchase_id", "supplier_id", "total_amount", "delivery_terms"])
def test_partial_or_arbitrary_nested_protocol_is_not_a_sourcing_contract(decimal_case, tmp_path, protocol, missing):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / "release")
    partial = {key: value for key, value in protocol.items() if key != missing}
    store.create("enterprise_record_revisions", {"values": partial, "metadata": {"values": protocol}}, user)
    store.create("enterprise_processes", {"snapshot": partial, "context": {"prose": protocol}}, user)
    assert gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))["compatible"]
