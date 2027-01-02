"""Bounded command persistence and current reconstruction on real SQLite/PG."""
import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_procurement_operations import decimal_case as decimal_fixture
from test_procurement_operations import decimal_pg_url as pg_fixture
from test_procurement_operations import operations as operations_fixture
from test_procurement_operations import project_cost as cost_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement_operations import (
    ADJUSTMENT_REVERSALS,
    ADJUSTMENTS,
    CHANGES,
    COMMANDS,
    RETURNS,
)
from hive.enterprise.records import RECORDS, stable_id
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
project_cost = cost_fixture
operations = operations_fixture


def command_for(c, action, key):
    identifier = stable_id(c.user.tenant_id, "procurement-operation-command", action, key)
    return next(row for row in c.store.list(COMMANDS, c.user) if row["id"] == identifier)


def test_all_operations_persist_only_result_pointers_and_two_minimal_access_masks(operations):
    c = operations
    old = c.setup(project=True)
    credit = c.credit(old, c.create_return(old))
    adjustment = c.apply_credit(old, credit)[0]["adjustment"]
    c.reverse_credit(old, adjustment)
    c.apply_change(old, c.change(old, "8", "400")[0])
    commands = c.store.list(COMMANDS, c.user)
    expected = {"return_create": RECORDS, "return_confirm": RETURNS, "change_create": RECORDS,
        "change_apply": CHANGES, "adjustment_create": RECORDS, "adjustment_apply": ADJUSTMENTS,
        "adjustment_reverse": ADJUSTMENT_REVERSALS}
    assert {row["action"] for row in commands} == set(expected)
    for command in commands:
        assert command["format_version"] == 2
        assert command["result_kind"] == expected[command["action"]]
        assert command["result_id"]
        assert command["source_record_id"] == command["record_id"]
        assert "result" not in command and "summary" not in command
        source = c.current({"id": command["record_id"]})
        direct_fields = [field for field in source["schema_snapshot"] if field.get("reference_key")]
        assert len(command["reference_ids"]) <= len(direct_fields) + 2
        assert set(command["reference_values"]) <= {"posting_id", "expected_change_id", "return_id", "cost_entry_id"}
        masks = command["frozen_access"]
        assert len(masks) == 2 and {mask["id"] for mask in masks} == {command["record_id"], command["purchase_id"]}
        for mask in masks:
            assert set(mask) == {"id", "tenant_id", "owner_id", "scope", "object_key", "schema_snapshot", "values"}
            assert mask["values"] == {}
            assert all(set(field) == {"key"} for field in mask["schema_snapshot"])
        serialized = json.dumps(command, ensure_ascii=False)
        for forbidden in ('"summary"', '"source_records"', '"postings"', '"cost_entries"',
                          '"definition_snapshot"', '"material_sha256"', '"material_ids"', '"history"'):
            assert forbidden not in serialized
        assert "明确原成本对应贷项金额" not in serialized and "本人核对真实退回交接" not in serialized


def test_later_returns_do_not_embed_ever_larger_history_trees_in_each_command(operations):
    c = operations
    old = c.setup(quantity=20, accepted=20)
    sizes = []
    for index in range(8):
        returned = c.create_return(old, "1")
        _, body = c.confirm(old, returned, key=f"bounded-command-{index}")
        command = command_for(c, "return_confirm", body["idempotency_key"])
        assert command["format_version"] == 2 and "result" not in command
        assert len(command["frozen_access"]) == 2
        serialized = json.dumps(command, ensure_ascii=False, sort_keys=True).encode()
        assert b'"gross_accepted_quantity"' not in serialized and b'"material_sha256"' not in serialized
        sizes.append(len(serialized))
    # Genuine reference IDs may grow with applied history. Per-command bodies
    # must not copy the expanding complete source/fact response trees.
    assert max(sizes[4:]) < 2 * min(sizes[:4])
    assert sum(sizes[4:]) < 2 * sum(sizes[:4])


def test_one_hundred_immutable_history_rows_do_not_expand_subsequent_pointer_commands(operations):
    c = operations
    old = c.setup(quantity=120, accepted=120)
    returned = c.create_return(old, "1")
    first, body = c.confirm(old, returned, key="constant-return-command-000")
    genuine = c.store.get(RETURNS, first["return"]["id"], c.user)
    def measurement(prior, request):
        command = command_for(c, "return_confirm", request["idempotency_key"])
        assert command["format_version"] == 2 and "result" not in command
        assert set(command["reference_values"]) == {"posting_id"}
        assert set(command["reference_ids"]) <= {command["record_id"], old.purchase["id"], old.received.source["id"]}
        assert len(command["frozen_access"]) == 2
        return {"prior_return_facts": prior, "command_id": command["id"],
            "serialized_bytes": len(json.dumps(command, ensure_ascii=False, sort_keys=True).encode()),
            "direct_reference_count": len(command["reference_ids"]), "ledger_root_count": len(command["reference_values"])}
    measurements = [measurement(0, body)]
    # Density simulation only: real SQLite/PG business and approval behavior is
    # exercised above and elsewhere. Copy one authentic immutable basis into 99
    # read-context rows with distinct supporting references in one transaction.
    # These synthetic rows never claim a new physical handover or approval.
    metadata = {"kind", "id", "tenant_id", "owner_id", "scope", "task_id", "version", "created_at", "updated_at"}
    with c.store._transaction() as connection:
        for index in range(1, 100):
            reference = c.store._create(connection, RECORDS, {
                "object_key": "procurement_context_probe", "title": "隔离只读历史密度模拟",
                "schema_snapshot": [], "values": {"fixture_index": index}}, c.user, "team", None)
            historical = {key: value for key, value in genuine.items() if key not in metadata}
            historical["read_context_fixture"] = True
            historical["snapshots"] = {**historical["snapshots"], reference["id"]: c.service.effects.content(reference)}
            c.store._create(connection, RETURNS, historical, c.user, "team", None)
    for index in range(100, 102):
        returned = c.create_return(old, "1")
        _, body = c.confirm(old, returned, key=f"constant-return-command-{index:03}")
        measurements.append(measurement(index, body))
    assert len(c.store.list(RETURNS, c.user)) == 102
    # Fixed-width IDs and keys make these rows equal-sized. Allow the few
    # timestamp precision bytes that a database adapter may preserve.
    sizes = [row["serialized_bytes"] for row in measurements]
    assert max(sizes) - min(sizes) <= 64
    backend = "postgres" if getattr(c.store, "database_url", None) else "sqlite"
    directory = Path(__file__).resolve().parents[1] / ".hive/diagnostics/enterprise-procurement-operations-20261110"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"DOMAIN-command-pointer-100-facts-{backend}.json").write_text(json.dumps({
        "backend": backend, "real_process_approved_sources": 3, "actual_confirmed_return_facts": 3,
        "synthetic_read_context_history_rows": 99, "synthetic_supporting_references": 99,
        "measurements": measurements, "max_minus_min_serialized_bytes": max(sizes) - min(sizes),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def test_pointer_replay_keeps_original_fact_id_and_builds_current_quantity_and_change_summary(operations):
    c = operations
    old = c.setup(accepted=10, quantity=10)
    returned = c.create_return(old, "2")
    first, body = c.confirm(old, returned)
    original = deepcopy(c.store.get(RETURNS, first["return"]["id"], c.user))
    c.confirm(old, c.create_return(old, "1"))
    change = c.apply_change(old, c.change(old, "7", "400")[0])[0]["change"]
    replay = c.service.confirm_return(c.user, returned.source["id"], body)
    assert replay["replayed"] and replay["return"]["id"] == original["id"]
    assert first["summary"]["net_accepted_quantity"] == "8"
    assert replay["summary"]["net_accepted_quantity"] == "7"
    assert replay["summary"]["effective"]["change_id"] == change["id"]
    assert replay["purchase"]["version"] == c.current(old.purchase)["version"]
    status = c.service.command_status(c.user, returned.source["id"], "return_confirm", body["idempotency_key"])
    assert status["found"] and status["return"]["id"] == original["id"]
    assert status["summary"]["net_accepted_quantity"] == "7"
    assert c.store.get(RETURNS, original["id"], c.user) == original


@pytest.mark.parametrize("target", ["source", "purchase"])
def test_selected_source_and_purchase_original_field_masks_survive_field_removal(operations, target):
    c = operations
    old = c.setup()
    returned = c.create_return(old)
    record = c.current(returned.source if target == "source" else old.purchase)
    field = "reason" if target == "source" else "budget"
    c.store.update(RECORDS, record["id"], c.user, {
        "values": {key: value for key, value in record["values"].items() if key != field},
        "schema_snapshot": [item for item in record["schema_snapshot"] if item["key"] != field]})
    AccessPolicy(c.store).save(c.user, record["object_key"], {"version": 0, "fields": {field: {"read": []}}})
    for execute in (lambda: c.service.create_return(c.user, returned.body),
                    lambda: c.service.command_status(c.user, returned.source["id"], "return_create", returned.body["idempotency_key"])):
        with pytest.raises(AccessError):
            execute()


@pytest.mark.parametrize("restriction", ["private", "owner_field", "migrated_field"])
def test_unapplied_sibling_draft_cannot_block_selected_recovery_or_echo_old_hidden_fields(operations, restriction):
    c = operations
    old = c.setup(actor=c.member)
    selected = c.create_return(old, actor=c.member)
    if restriction == "migrated_field":
        schema = next(item for item in c.records.schemas(c.user) if item["key"] == "purchase_return")
        c.records.revise_schema(c.user, "purchase_return", {"version": schema["version"],
            "fields": [*schema["fields"], {"key": "retired_sensitive", "label": "旧敏感说明", "type": "string"}]})
    sibling = c.create_return(old, approved=False, material=False)
    if restriction == "migrated_field":
        current = c.current(sibling.source)
        c.records.edit(c.user, sibling.source["id"], {"version": current["version"],
            "values": {**current["values"], "retired_sensitive": "old-draft-secret-must-never-be-replayed"}})
    confirmed, body = c.confirm(old, selected, actor=c.member)
    assert sibling.source["id"] in str(confirmed["summary"])
    if restriction == "private":
        c.store.update(RECORDS, sibling.source["id"], c.user, {"scope": "private"})
    elif restriction == "owner_field":
        AccessPolicy(c.store).save(c.user, "purchase_return", {"version": 0,
            "fields": {"reason": {"read": [{"type": "owner"}]}}})
    else:
        current = c.current(sibling.source)
        c.store.update(RECORDS, sibling.source["id"], c.user, {
            "values": {key: value for key, value in current["values"].items() if key != "retired_sensitive"},
            "schema_snapshot": [field for field in current["schema_snapshot"] if field["key"] != "retired_sensitive"]})
        AccessPolicy(c.store).save(c.user, "purchase_return", {"version": 0,
            "fields": {"retired_sensitive": {"read": [{"type": "owner"}]}}})
    replay = c.service.confirm_return(c.member, selected.source["id"], body)
    assert replay["replayed"] and replay["return"]["id"] == confirmed["return"]["id"]
    assert "old-draft-secret-must-never-be-replayed" not in str(replay)
    if restriction != "migrated_field":
        assert sibling.source["id"] not in str(replay)
    status = c.service.command_status(c.member, selected.source["id"], "return_confirm", body["idempotency_key"])
    assert status["found"] and status["return"]["id"] == confirmed["return"]["id"]


def test_current_original_typed_financial_reference_is_still_required_by_pointer_recovery(operations):
    c = operations
    old = c.setup(actor=c.member)
    selected = c.create_return(old, actor=c.member)
    _, body = c.confirm(old, selected, actor=c.member)
    c.store.update(RECORDS, old.budget["id"], c.user, {"scope": "private"})
    with pytest.raises(AccessError):
        c.service.confirm_return(c.member, selected.source["id"], body)
    with pytest.raises(AccessError):
        c.service.command_status(c.member, selected.source["id"], "return_confirm", body["idempotency_key"])


def test_authentic_legacy_full_result_command_remains_recoverable_and_rechecks_access(operations):
    c = operations
    old = c.setup()
    returned = c.create_return(old)
    result, body = c.confirm(old, returned)
    command = command_for(c, "return_confirm", body["idempotency_key"])
    # Restore the exact pre-pointer persistence shape from a real committed
    # response. This is an isolated compatibility fixture, not a new fact.
    with c.store._transaction() as connection:
        row = connection.execute("SELECT data FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                                 (COMMANDS, command["id"], c.user.tenant_id)).fetchone()
        values = json.loads(row["data"])
        for key in ("format_version", "result_kind", "result_id", "source_record_id", "frozen_access"):
            values.pop(key, None)
        values["result"] = result
        connection.execute("UPDATE documents SET data=? WHERE kind=? AND id=? AND tenant_id=?",
                           (json.dumps(values, ensure_ascii=False), COMMANDS, command["id"], c.user.tenant_id))
    replay = c.service.confirm_return(c.user, returned.source["id"], body)
    assert replay["replayed"] and replay["return"]["id"] == result["return"]["id"]
    assert c.service.command_status(c.user, returned.source["id"], "return_confirm", body["idempotency_key"])["found"]
    AccessPolicy(c.store).save(c.user, "purchase_return", {"version": 0, "fields": {"reason": {"read": []}}})
    with pytest.raises(AccessError):
        c.service.confirm_return(c.user, returned.source["id"], body)


def test_create_pointer_replay_projects_current_edited_draft_values(operations):
    c = operations
    old = c.setup()
    returned = c.create_return(old, approved=False, material=False)
    edited = c.records.edit(c.user, returned.source["id"], {"version": returned.source["version"],
        "values": {**returned.source["values"], "reason": "当前明确更正后的退回意图"}})
    replay = c.service.create_return(c.user, returned.body)
    assert replay["replayed"] and replay["record"]["id"] == returned.source["id"]
    assert replay["record"]["values"]["reason"] == "当前明确更正后的退回意图"
    assert replay["record"]["version"] == edited["version"]


def test_current_draft_reference_added_after_original_create_is_authorized_before_pointer_echo(operations):
    c = operations
    old = c.setup(actor=c.member)
    returned = c.create_return(old, approved=False, material=False, actor=c.member)
    extra, _ = c.create("purchase_receipt", {"request_id": old.purchase["id"], "accepted_quantity": 1,
        "received_date": "2026-11-10", "evidence": "尚未登记的真实补充验收来源"})
    schema = next(item for item in c.records.schemas(c.user) if item["key"] == "purchase_return")
    latest = c.records.revise_schema(c.user, "purchase_return", {"version": schema["version"], "fields": [
        *schema["fields"], {"key": "supplementary_receipt_id", "label": "当前补充验收来源", "type": "string",
                            "reference_key": "purchase_receipt"}]})
    c.records.migrate(c.member, returned.source["id"], {"version": returned.source["version"],
        "target_revision": latest["revision"], "values": {**returned.source["values"], "supplementary_receipt_id": extra["id"]}})
    replay = c.service.create_return(c.member, returned.body)
    assert replay["replayed"] and replay["record"]["values"]["supplementary_receipt_id"] == extra["id"]
    c.store.update(RECORDS, extra["id"], c.user, {"scope": "private"})
    with pytest.raises(AccessError):
        c.service.create_return(c.member, returned.body)
    with pytest.raises(AccessError):
        c.service.command_status(c.member, returned.source["id"], "return_create", returned.body["idempotency_key"])


@pytest.mark.parametrize("hidden", ["original_receipt", "current_purchase"])
def test_changed_draft_purchase_association_rechecks_original_and_current_reference_chains(operations, hidden):
    c = operations
    old = c.setup(actor=c.member, receipt_actor=c.user)
    replacement = c.setup()
    selected = c.create_return(old, approved=False, material=False, actor=c.member)
    current = c.current(selected.source)
    c.records.edit(c.member, selected.source["id"], {"version": current["version"], "values": {**current["values"],
        "purchase_id": replacement.purchase["id"], "receipt_id": replacement.received.source["id"],
        "posting_id": replacement.received.posting["id"]}})
    replay = c.service.create_return(c.member, selected.body)
    assert replay["replayed"] and replay["record"]["values"]["purchase_id"] == replacement.purchase["id"]
    source = old.received.source if hidden == "original_receipt" else replacement.purchase
    c.store.update(RECORDS, source["id"], c.user, {"scope": "private"})
    with pytest.raises(AccessError):
        c.service.create_return(c.member, selected.body)
    with pytest.raises(AccessError):
        c.service.command_status(c.member, selected.source["id"], "return_create", selected.body["idempotency_key"])


@pytest.mark.parametrize("field,value", [
    ("format_version", True), ("format_version", False), ("format_version", 2.0),
    ("format_version", "2"), ("format_version", None), ("format_version", 0), ("format_version", 3),
    ("reference_values", None), ("reference_values", []), ("reference_values", {"posting_id": 7}),
    ("reference_values", {"posting_id": ""}), ("reference_values", {"unexpected": "ledger"}),
    ("reference_ids", None), ("reference_ids", "source"), ("reference_ids", []), ("reference_ids", [7]),
    ("result_kind", "unknown_business_table"), ("result_id", ""), ("source_record_id", "different-source"),
    ("frozen_access", []), ("frozen_access", [{}, {}]),
])
def test_invalid_pointer_versions_and_structures_fail_as_conflicts_without_raw_recovery(operations, field, value):
    c = operations
    old = c.setup()
    returned = c.create_return(old, approved=False, material=False)
    command = command_for(c, "return_create", returned.body["idempotency_key"])
    c.store.update(COMMANDS, command["id"], c.user, {field: value})
    for execute in (lambda: c.service.create_return(c.user, returned.body),
                    lambda: c.service.command_status(c.user, returned.source["id"], "return_create", returned.body["idempotency_key"])):
        with pytest.raises(ConflictError):
            execute()
