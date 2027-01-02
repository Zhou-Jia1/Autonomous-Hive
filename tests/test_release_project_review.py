"""Approved review history fences I, including retired and orphaned facts."""
import json
from pathlib import Path

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as decimal_pg_fixture
from test_project_review import execution as execution_fixture
from test_project_review import governance as governance_fixture
from test_project_review import project_cost as cost_fixture
from test_project_review import review_case as review_fixture
from test_release_project_execution import H_CAPABILITIES
from test_release_project_reconciliation import assert_history_fenced
from test_runtime_release import source_tree

from scripts import check_release_compatibility as gate
from scripts.build_runtime_release import build_release

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture
execution = execution_fixture
governance = governance_fixture
project_cost = cost_fixture
review_case = review_fixture
CAPABILITY = "enterprise-project-review-v1"
I_CAPABILITIES = [*H_CAPABILITIES, "enterprise-project-execution-v1"]
REVIEW_KINDS = [
    "enterprise_project_review_applications", "enterprise_project_review_acknowledgements",
    "enterprise_project_review_links", "enterprise_project_review_commands",
]


def manifests(root):
    source_tree(root)
    contract = root / "hive/runtime_contract.json"
    contract.write_text(json.dumps({"capabilities": I_CAPABILITIES}), encoding="utf-8")
    previous, _ = build_release(root, "previous-i-runtime")
    contract.write_text(json.dumps({"capabilities": [*I_CAPABILITIES, CAPABILITY]}), encoding="utf-8")
    current, _ = build_release(root, "project-review-runtime")
    return previous / "release.json", current / "release.json"


def test_actual_review_fact_vocabulary_is_fenced():
    from hive.enterprise import project_review

    actual = {getattr(project_review, name) for name in ("REVIEWS", "ACKS", "LINKS", "COMMANDS")}
    assert actual == set(REVIEW_KINDS)
    assert actual <= gate.FACT_CAPABILITIES[CAPABILITY]


@pytest.mark.parametrize("kind", REVIEW_KINDS)
@pytest.mark.parametrize("state", ["applied", "cancelled", "superseded"])
def test_review_history_requires_capability_without_current_project(decimal_case, tmp_path, kind, state):
    store, user, _ = decimal_case
    previous, current = manifests(tmp_path / "runtime")
    assert gate.check_compatibility(previous, store.data_dir, getattr(store, "database_url", None))["compatible"]
    store.create(kind, {"state": state, "historical": True, "active": False,
                        "project_id": "removed-project", "source_record_id": "removed-review"}, user)
    assert_history_fenced(store, previous, current, {CAPABILITY})


def test_old_execution_history_alone_does_not_require_review(decimal_case, tmp_path):
    store, user, _ = decimal_case
    previous, _ = manifests(tmp_path / "runtime")
    store.create("enterprise_project_closeouts", {
        "state": "closed", "basis_valid": False, "effective_state": "needs_review",
        "review_id": "arbitrary-field-is-not-a-review-fact",
    }, user)
    result = gate.check_compatibility(previous, store.data_dir, getattr(store, "database_url", None))
    assert result["compatible"] and CAPABILITY not in result["required_capabilities"]


@pytest.mark.parametrize("kind,data", [
    ("enterprise_schemas", {"key": "project_review", "active": False}),
    ("enterprise_schema_versions", {"schema_key": "project_review", "revision": 1}),
    ("enterprise_records", {"object_key": "project_review", "status": "archived"}),
    ("enterprise_record_revisions", {"object_key": "project_review", "status": "rejected"}),
    ("enterprise_records", {"schema_snapshot": {"key": "project_review"}}),
    ("enterprise_processes", {"object_key": "project_review", "status": "cancelled"}),
    ("enterprise_processes", {"definition_snapshot": {"object_key": "project_review"}}),
    ("enterprise_processes", {"context": {"record": {"object_key": "project_review"}}}),
])
def test_review_source_and_approval_history_alone_fence_i(decimal_case, tmp_path, kind, data):
    store, user, _ = decimal_case
    previous, current = manifests(tmp_path / "runtime")
    store.create(kind, data, user)
    assert_history_fenced(store, previous, current, {CAPABILITY})


@pytest.mark.parametrize("kind,data", [
    ("unrelated_document", {"object_key": "project_review"}),
    ("enterprise_records", {"object_key": "project", "values": {"object_key": "project_review"}}),
    ("enterprise_records", {"object_key": "project", "metadata": {"key": "project_review"}}),
])
def test_ordinary_free_text_cannot_be_mistaken_for_a_reserved_review_source(decimal_case, tmp_path, kind, data):
    store, user, _ = decimal_case
    previous, _ = manifests(tmp_path / "runtime")
    store.create(kind, data, user)
    assert gate.check_compatibility(previous, store.data_dir, getattr(store, "database_url", None))["compatible"]


@pytest.mark.parametrize("mode", ["reopen", "replace_closeout"])
@pytest.mark.parametrize("proposal", [{}, '{"work_dispositions":[]}'])
def test_orphaned_review_revision_protocol_fences_i_after_current_and_schema_removed(decimal_case, tmp_path, mode, proposal):
    store, user, _ = decimal_case
    previous, current = manifests(tmp_path / "runtime")
    # Actual RecordService revisions retain values without object_key. The
    # protocol shape is sufficient even when there is no surviving parent.
    store.create("enterprise_record_revisions", {
        "record_id": "removed-current-review", "record_version": 8, "action": "archived", "status": "archived",
        "values": {"project_id": "removed-project", "from_closeout_id": "historical-closeout", "mode": mode,
                   "proposal": proposal, "reviewed_fingerprint": "immutable-source-content", "reason": "保留批准复核依据"},
    }, user)
    assert_history_fenced(store, previous, current, {CAPABILITY})


@pytest.mark.parametrize("missing", ["reviewed_fingerprint", "proposal", "from_closeout_id"])
def test_partial_protocol_in_generic_record_history_does_not_require_review(decimal_case, tmp_path, missing):
    store, user, _ = decimal_case
    previous, _ = manifests(tmp_path / "runtime")
    values = {"project_id": "p", "from_closeout_id": "c", "mode": "reopen", "proposal": {},
              "reviewed_fingerprint": "fingerprint", "reason": "普通动态对象"}
    values.pop(missing)
    store.create("enterprise_record_revisions", {"values": values}, user)
    assert gate.check_compatibility(previous, store.data_dir, getattr(store, "database_url", None))["compatible"]


def test_real_approved_review_revision_alone_keeps_i_fenced_after_source_and_schema_are_absent(review_case, tmp_path):
    from hive.enterprise.processes import PROCESSES
    from hive.enterprise.records import HISTORY, RECORDS, SCHEMA_HISTORY, SCHEMAS

    c = review_case
    c.calendar("2026-11-11")
    old = c.closed()
    source, _ = c.replacement(old)
    actual_revisions = [item for item in c.store.list(HISTORY, c.user) if item["record_id"] == source["id"]]
    assert actual_revisions and all(isinstance(item["values"]["proposal"], str) for item in actual_revisions)
    # An isolated restoration fixture loses current type metadata. Preserve
    # authentic RecordService history, all user accounts, grants and originals.
    removed = [(RECORDS, source["id"])]
    removed.extend((SCHEMAS, row["id"]) for row in c.store.list(SCHEMAS, c.user) if row["key"] == "project_review")
    removed.extend((SCHEMA_HISTORY, row["id"]) for row in c.store.list(SCHEMA_HISTORY, c.user)
                   if row["schema_key"] == "project_review")
    removed.extend((PROCESSES, row["id"]) for row in c.store.list(PROCESSES, c.user)
                   if row["record_id"] == source["id"])
    with c.store._transaction() as connection:
        for kind, identifier in removed:
            connection.execute("DELETE FROM documents WHERE kind=? AND id=? AND tenant_id=?", (kind, identifier, c.user.tenant_id))
    assert [item for item in c.store.list(HISTORY, c.user) if item["record_id"] == source["id"]] == actual_revisions
    previous, current = manifests(tmp_path / "runtime")
    expected = set(gate.check_compatibility(current, c.store.data_dir, getattr(c.store, "database_url", None))["required_capabilities"])
    assert CAPABILITY in expected
    assert_history_fenced(c.store, previous, current, expected)


def test_fixed_runtime_contract_declares_review_capability(tmp_path):
    source_tree(tmp_path)
    contract = Path(__file__).resolve().parents[1] / "hive/runtime_contract.json"
    (tmp_path / "hive/runtime_contract.json").write_bytes(contract.read_bytes())
    release, manifest = build_release(tmp_path, "review-capability")
    assert CAPABILITY in manifest["capabilities"]
    assert CAPABILITY in gate.declared_capabilities(release / "release.json")
