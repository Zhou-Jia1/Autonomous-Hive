"""Project funding and reconciliation history fence incompatible pinned releases."""

import hashlib
import json
import sqlite3
from pathlib import Path

import psycopg
import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as decimal_pg_fixture
from test_project_cost import project_cost as project_cost_fixture
from test_runtime_release import source_tree

from hive.enterprise import project_cost, reconciliation
from hive.enterprise.procurement import RESERVATIONS
from scripts import check_release_compatibility as gate
from scripts.build_runtime_release import build_release

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture
project_cost_case = project_cost_fixture

PREVIOUS_CAPABILITIES = [
    "member-states-v1", "enterprise-materials-v1", "enterprise-revenue-v1",
    "enterprise-decimal-v1", "enterprise-fulfillment-v1",
]
PROJECT = "enterprise-project-cost-v1"
RECONCILIATION = "enterprise-reconciliation-v1"
FACTS = [
    *[(getattr(project_cost, name), PROJECT) for name in
      ("BASELINES", "HEADS", "COSTS", "REVERSALS", "COMMANDS", "SOURCES", "ASSIGNMENTS")],
    *[(getattr(reconciliation, name), RECONCILIATION) for name in ("CASES", "WATCHES", "COMMANDS")],
]


def manifests(root):
    source_tree(root)
    contract = root / "hive/runtime_contract.json"
    contract.write_text(json.dumps({"capabilities": PREVIOUS_CAPABILITIES}), encoding="utf-8")
    old, _ = build_release(root, "previous-business-runtime")
    contract.write_text(json.dumps({"capabilities": [*PREVIOUS_CAPABILITIES, PROJECT, RECONCILIATION]}),
                        encoding="utf-8")
    current, _ = build_release(root, "current-business-runtime")
    return old / "release.json", current / "release.json"


def snapshot(store):
    with store._read_snapshot() as connection:
        return {
            "documents": [dict(row) for row in connection.execute("SELECT * FROM documents ORDER BY kind,id")],
            "events": [dict(row) for row in connection.execute("SELECT * FROM events ORDER BY id")],
        }


def assert_history_fenced(store, old, current, required):
    before = snapshot(store)
    database_url = getattr(store, "database_url", None)
    with pytest.raises(ValueError, match="拒绝回滚") as error:
        gate.check_compatibility(old, store.data_dir, database_url)
    missing = required - gate.declared_capabilities(old)
    assert all(capability in str(error.value) for capability in missing)
    result = gate.check_compatibility(current, store.data_dir, database_url)
    assert result["compatible"] and result["required_capabilities"] == sorted(required)
    assert snapshot(store) == before


@pytest.mark.parametrize("kind,capability", FACTS)
def test_every_historical_domain_kind_requires_capability(decimal_case, tmp_path, kind, capability):
    store, user, _ = decimal_case
    old, current = manifests(tmp_path / "runtime")
    assert gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))["compatible"]
    # No parent record or current domain lock is needed. Reversed entries and
    # resolved cases still contain immutable source candidates and replay data.
    store.create(kind, {"historical": True, "status": "reversed", "state": "resolved", "active": False,
                        "origin": {"candidate": {"source_reference": "historical-source"}}}, user)
    assert_history_fenced(store, old, current, {capability})


@pytest.mark.parametrize("funding", [
    {"source_kind": "project_allocation"},
    {"source_kind": "project_purchase"},
    {"parent_project_id": "absorbing-project"},
    {"source_kind": "purchase_request", "parent_project_id": "absorbing-project"},
])
def test_released_reservations_preserve_project_funding_semantics(decimal_case, tmp_path, funding):
    store, user, _ = decimal_case
    old, current = manifests(tmp_path / "runtime")
    store.create(RESERVATIONS, {**funding, "status": "released", "release_reason": "历史额度已释放"}, user)
    assert_history_fenced(store, old, current, {PROJECT})


@pytest.mark.parametrize("kind,data", [
    (RESERVATIONS, {"source_kind": "purchase_request", "parent_project_id": None}),
    (RESERVATIONS, {"source_kind": "purchase_request", "metadata": {"parent_project_id": "project"}}),
    ("unrelated_document", {"source_kind": "project_purchase", "parent_project_id": "project"}),
])
def test_unrelated_procurement_and_document_fields_do_not_require_project_runtime(decimal_case, tmp_path, kind, data):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / "runtime")
    store.create(kind, data, user)
    result = gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))
    assert result["compatible"] and result["required_capabilities"] == []


def test_combined_project_and_reconciliation_history_needs_both_capabilities(decimal_case, tmp_path):
    store, user, _ = decimal_case
    old, current = manifests(tmp_path / "runtime")
    for kind, _ in FACTS:
        store.create(kind, {"historical": True}, user)
    assert_history_fenced(store, old, current, {PROJECT, RECONCILIATION})


def test_real_approved_cost_still_fences_previous_runtime_after_reversal(project_cost_case, tmp_path):
    case = project_cost_case
    project, budget = case.project(), case.budget()
    active, _, _ = case.baseline(project, budget)
    expense, material = case.expense("100.01")
    posted, _ = case.post(project, expense, material, active)
    case.service.reverse(case.user, posted["entry"]["id"], {
        "version": case.current(project)["version"], "reason": "保留真实成本冲销历史", "idempotency_key": "release-reversal",
    })
    assert case.service.summary(case.user, project["id"])["totals"]["actual_cost"] == "0"
    old, current = manifests(tmp_path / "runtime")
    assert_history_fenced(case.store, old, current, {PROJECT, "enterprise-decimal-v1", "enterprise-materials-v1"})


def test_gate_connections_reject_writes_on_both_databases(decimal_case, tmp_path, monkeypatch):
    store, _, _ = decimal_case
    _, current = manifests(tmp_path / "runtime")
    original = gate.database_capabilities
    database_url = getattr(store, "database_url", None)

    def read_only_probe(connection):
        result = original(connection)
        error_type = psycopg.errors.ReadOnlySqlTransaction if database_url else sqlite3.OperationalError
        with pytest.raises(error_type):
            connection.execute("CREATE TABLE release_gate_write_probe(id INTEGER)")
        return result

    monkeypatch.setattr(gate, "database_capabilities", read_only_probe)
    before = snapshot(store)
    assert gate.check_compatibility(current, store.data_dir, database_url)["compatible"]
    assert snapshot(store) == before
    with store._read_snapshot() as connection:
        if database_url:
            assert connection.execute("SELECT to_regclass('release_gate_write_probe') AS name").fetchone()["name"] is None
        else:
            assert connection.execute("SELECT name FROM sqlite_master WHERE name='release_gate_write_probe'").fetchone() is None


def rewrite_contract(manifest_path, contract):
    source = manifest_path.parent / "hive/runtime_contract.json"
    source.write_text(json.dumps(contract), encoding="utf-8")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"]["hive/runtime_contract.json"] = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


@pytest.mark.parametrize("location", ["manifest", "contract"])
@pytest.mark.parametrize("value", [
    PROJECT, {PROJECT: True}, None, True, [None], [1], [[PROJECT]], [""], [" " + PROJECT], [PROJECT, PROJECT],
])
def test_capability_declarations_are_strict_unique_string_arrays(tmp_path, location, value):
    _, current = manifests(tmp_path / "runtime")
    if location == "manifest":
        manifest = json.loads(current.read_text(encoding="utf-8"))
        manifest["capabilities"] = value
        current.write_text(json.dumps(manifest), encoding="utf-8")
    else:
        rewrite_contract(current, {"capabilities": value})
    with pytest.raises(ValueError, match="能力清单"):
        gate.declared_capabilities(current)


@pytest.mark.parametrize("tampering", ["contract", "missing_hash", "wrong_hash", "wrong_files_shape", "missing_contract"])
def test_declared_project_and_reconciliation_capabilities_require_exact_fixed_contract_digest(tmp_path, tampering):
    _, current = manifests(tmp_path / "runtime")
    source = current.parent / "hive/runtime_contract.json"
    manifest = json.loads(current.read_text(encoding="utf-8"))
    if tampering == "contract":
        source.write_text(json.dumps({"capabilities": PREVIOUS_CAPABILITIES}), encoding="utf-8")
    elif tampering == "missing_contract":
        source.unlink()
    elif tampering == "missing_hash":
        manifest["files"].pop("hive/runtime_contract.json")
    elif tampering == "wrong_files_shape":
        manifest["files"] = ["hive/runtime_contract.json"]
    else:
        manifest["files"]["hive/runtime_contract.json"] = "0" * 64
    current.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="摘要"):
        gate.declared_capabilities(current)


def test_manifest_and_hashed_contract_must_agree_including_empty_claim(tmp_path):
    _, current = manifests(tmp_path / "runtime")
    for claims in ([*PREVIOUS_CAPABILITIES, PROJECT], []):
        manifest = json.loads(current.read_text(encoding="utf-8"))
        manifest["capabilities"] = claims
        current.write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(ValueError, match="不一致"):
            gate.declared_capabilities(current)


def test_arbitrary_manifest_or_contract_fields_cannot_grant_capabilities(decimal_case, tmp_path):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / "runtime")
    claims = {"supported_capabilities": [PROJECT, RECONCILIATION], PROJECT: True, RECONCILIATION: True}
    rewrite_contract(old, {"capabilities": PREVIOUS_CAPABILITIES, **claims})
    manifest = json.loads(old.read_text(encoding="utf-8"))
    manifest.update(claims)
    old.write_text(json.dumps(manifest), encoding="utf-8")
    store.create(project_cost.REVERSALS, {"historical": True}, user)
    store.create(reconciliation.CASES, {"state": "resolved"}, user)
    with pytest.raises(ValueError, match="拒绝回滚") as error:
        gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))
    assert PROJECT in str(error.value) and RECONCILIATION in str(error.value)


def test_current_runtime_contract_and_release_manifest_declare_new_capabilities(tmp_path):
    source_tree(tmp_path)
    original = Path(__file__).resolve().parents[1] / "hive/runtime_contract.json"
    (tmp_path / "hive/runtime_contract.json").write_bytes(original.read_bytes())
    release, manifest = build_release(tmp_path, "new-domain-runtime")
    assert {PROJECT, RECONCILIATION} <= gate.declared_capabilities(release / "release.json")
    assert {PROJECT, RECONCILIATION} <= set(manifest["capabilities"])
