"""Persisted proposal formats fence older bridges without claiming valid facts."""
import hashlib
import json

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture
from test_release_enterprise_tool_bridge import N7_CAPABILITIES, snapshot

from scripts import check_release_compatibility as gate

RUNTIME = gate.PROPOSAL_RUNTIME_CAPABILITY
HANDOVER = gate.PROPOSAL_HANDOVER_CAPABILITY
MEMORY = gate.PROPOSAL_MEMORY_CAPABILITY
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


@pytest.mark.parametrize("kind,document,expected", [
    ("tasks", {"enterprise_proposal_plan": None}, {RUNTIME}),
    ("tasks", {"enterprise_proposal_adoption_id": None}, {RUNTIME}),
    ("decisions", {"enterprise_proposal_decision_protocol": None}, {RUNTIME}),
    ("decisions", {"proposal_pin_digest": None}, {RUNTIME}),
    ("enterprise_processes", {"prepared_resume_epoch": 0}, {RUNTIME}),
    ("future_task_kind", {"enterprise_proposal_state": False}, {RUNTIME}),
    ("enterprise_proposal_adoptions", {}, {RUNTIME}),
    ("enterprise_tool_proposals", {}, {RUNTIME}),
    ("enterprise_processes", {"prepared_ai_tasks": {}}, {RUNTIME}),
    ("enterprise_processes", {"proposal_adoption_ids": None}, {RUNTIME}),
    ("enterprise_processes", {"results": {"ai": {"business_outcome": None}}}, {RUNTIME}),
    ("tasks", {"enterprise_proposal_handover_acceptance_id": "unknown"}, {RUNTIME, HANDOVER}),
    ("enterprise_proposal_handover_acceptances", {}, {RUNTIME, HANDOVER}),
    ("memories", {"success_protocol": "unknown"}, {RUNTIME, MEMORY}),
    ("memories", {"success_basis": None}, {RUNTIME, MEMORY}),
])
def test_reserved_format_presence_requires_its_contract_even_when_incomplete(kind, document, expected):
    assert gate.proposal_document_capabilities(kind, document) == expected


@pytest.mark.parametrize("kind,document", [
    ("tasks", {"goal": "enterprise_proposal_plan", "values": {"enterprise_proposal_state": "applied"}}),
    ("enterprise_processes", {"snapshot": {"prepared_ai_tasks": {"ai": "task"}}}),
    ("enterprise_processes", {"results": {"ai": {"output": {"business_outcome": "quoted"}}}}),
    ("ordinary_notes", {"success_protocol": "enterprise_proposal_success_memory_v1"}),
    ("memories", {"solution": '{"success_basis":{}}'}),
    ("decisions", {"decision": {"arguments": {"proposal_phase": "quoted"}}}),
    ("enterprise_processes", {"snapshot": {"prepared_resume_epoch": 0}}),
])
def test_user_content_and_ordinary_outputs_do_not_become_server_format_slots(kind, document):
    assert not gate.proposal_document_capabilities(kind, document)


def release(path, name, capabilities):
    root = path / name
    contract = root / "hive/runtime_contract.json"
    contract.parent.mkdir(parents=True)
    data = json.dumps({"schema_version": 1, "capabilities": sorted(capabilities)}).encode()
    contract.write_bytes(data)
    manifest = root / "release.json"
    manifest.write_text(json.dumps({"capabilities": sorted(capabilities),
        "files": {"hive/runtime_contract.json": hashlib.sha256(data).hexdigest()}}), encoding="utf-8")
    return manifest


@pytest.mark.parametrize("kind,data,event,expected", [
    ("enterprise_proposal_adoptions", {}, None, {RUNTIME}),
    ("tasks", {"enterprise_proposal_plan": None}, None, {RUNTIME}),
    ("tasks", {"enterprise_proposal_adoption_id": None}, None, {RUNTIME}),
    ("decisions", {"enterprise_proposal_decision_protocol": None}, None, {RUNTIME}),
    ("enterprise_processes", {"prepared_resume_epoch": 0}, None, {RUNTIME}),
    ("memories", {"success_basis": {}}, None, {RUNTIME, MEMORY}),
    ("enterprise_proposal_handover_acceptances", {}, None, {RUNTIME, HANDOVER}),
    (None, None, "enterprise.proposal.handover.accepted", {RUNTIME, HANDOVER}),
])
def test_actual_read_only_database_gate_refuses_older_bridge_for_new_or_orphaned_format(decimal_case, tmp_path, kind, data, event, expected):
    store, user, _ = decimal_case
    # Deliberate incomplete persisted formats are downgrade negatives, never
    # fabricated business success or application acceptance evidence.
    if kind:
        marker = store.create("release_gate_marker", {"historical_format_only": True}, user)
        with store._transaction() as connection:
            connection.execute("UPDATE documents SET kind=?,data=? WHERE id=?", (kind, json.dumps(data), marker["id"]))
    if event:
        store.system_emit(user.tenant_id, user.user_id, event, {"historical_format_only": True})
    before = snapshot(store)
    older = release(tmp_path, "older-bridge", N7_CAPABILITIES | {gate.ENTERPRISE_TOOL_BRIDGE_CAPABILITY})
    current = release(tmp_path, "current-proposal", N7_CAPABILITIES | {gate.ENTERPRISE_TOOL_BRIDGE_CAPABILITY, RUNTIME, HANDOVER, MEMORY})
    with pytest.raises(ValueError):
        gate.check_compatibility(older, store.data_dir, getattr(store, "database_url", None))
    result = gate.check_compatibility(current, store.data_dir, getattr(store, "database_url", None))
    assert result["compatible"] and expected <= set(result["required_capabilities"])
    assert snapshot(store) == before
