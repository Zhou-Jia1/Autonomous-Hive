"""Execution and governance facts fence the previous H runtime after all closure states."""
import json
from pathlib import Path

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as decimal_pg_fixture
from test_release_project_reconciliation import assert_history_fenced
from test_runtime_release import source_tree

from hive.enterprise.records import RECORDS
from scripts import check_release_compatibility as gate
from scripts.build_runtime_release import build_release

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture
CAPABILITY = "enterprise-project-execution-v1"
H_CAPABILITIES = [
    "member-states-v1", "enterprise-materials-v1", "enterprise-revenue-v1", "enterprise-decimal-v1",
    "enterprise-fulfillment-v1", "enterprise-project-cost-v1", "enterprise-reconciliation-v1",
]


def manifests(root):
    source_tree(root)
    contract = root / "hive/runtime_contract.json"
    contract.write_text(json.dumps({"capabilities": H_CAPABILITIES}), encoding="utf-8")
    previous, _ = build_release(root, "previous-h-runtime")
    contract.write_text(json.dumps({"capabilities": [*H_CAPABILITIES, CAPABILITY]}), encoding="utf-8")
    current, _ = build_release(root, "project-execution-runtime")
    return previous / "release.json", current / "release.json"


def execution_kinds():
    from hive.enterprise import project_execution as execution
    from hive.enterprise import project_governance as governance

    return {
        *(getattr(execution, name) for name in
          ("PLANS", "WORKS", "HEADS", "CALENDARS", "CAPACITIES", "RESERVATIONS", "COMMANDS",
           "CAPACITY_CHANGES", "WORK_EVENTS")),
        *(getattr(governance, name) for name in ("ISSUES", "CHANGES", "CLOSEOUTS", "HANDOFFS", "COMMANDS")),
    }


def test_all_persisted_execution_and_governance_kinds_have_an_explicit_release_fence():
    assert execution_kinds() <= gate.FACT_CAPABILITIES[CAPABILITY]


@pytest.mark.parametrize("kind", [
    "enterprise_project_execution_plans", "enterprise_project_execution_work_items", "enterprise_project_execution_heads",
    "enterprise_member_capacity_calendars", "enterprise_member_daily_capacities", "enterprise_project_execution_reservations",
    "enterprise_member_capacity_changes", "enterprise_project_execution_work_events",
    "enterprise_project_execution_commands", "enterprise_project_issues", "enterprise_project_change_applications",
    "enterprise_project_closeouts", "enterprise_project_closeout_handoffs", "enterprise_project_governance_commands",
])
def test_every_historical_execution_fact_fences_h_even_without_parent(decimal_case, tmp_path, kind):
    store, user, _ = decimal_case
    old, current = manifests(tmp_path / "runtime")
    assert gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))["compatible"]
    store.create(kind, {"state": "closed", "status": "superseded", "active": False,
                        "historical": True, "project_id": "removed-parent"}, user)
    assert_history_fenced(store, old, current, {CAPABILITY})


@pytest.mark.parametrize("locks", [
    {"project_controls": True},
    {"project_controls": False},
    {"revenue_acceptance": "historical-acceptance", "project_controls": True},
])
def test_h_cost_domain_lock_is_not_misidentified_as_project_execution(decimal_case, tmp_path, locks):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / "runtime")
    store.create(RECORDS, {"object_key": "project", "domain_locks": locks}, user)
    result = gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))
    assert result["compatible"] and CAPABILITY not in result["required_capabilities"]


def test_current_hashed_release_explicitly_declares_execution_capability(tmp_path):
    source_tree(tmp_path)
    current_contract = Path(__file__).resolve().parents[1] / "hive/runtime_contract.json"
    (tmp_path / "hive/runtime_contract.json").write_bytes(current_contract.read_bytes())
    release, manifest = build_release(tmp_path, "execution-capability")
    assert CAPABILITY in manifest["capabilities"]
    assert CAPABILITY in gate.declared_capabilities(release / "release.json")
