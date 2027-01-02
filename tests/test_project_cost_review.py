"""Independent funding, recovery and visibility review on isolated databases."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from threading import Barrier

import pytest
from test_project_cost import decimal_case as decimal_fixture
from test_project_cost import decimal_pg_url as decimal_pg_fixture
from test_project_cost import project_cost as cost_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement import RESERVATIONS
from hive.enterprise.project_cost import ASSIGNMENTS, BASELINES, COSTS, REVERSALS, SOURCES
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture
project_cost = cost_fixture


def baseline_request(c, project, budget, key, amount="700", previous=None, absorb=()):
    source, _ = c.create("project_baseline", {
        "project_id": project["id"], "budget_id": budget["id"], "amount": amount,
        "currency": "CNY", "scope_statement": "明确批准范围", "deliverables": "核对交付",
        "responsible_user_id": c.user.user_id, "change_reason": "独立审查批准",
    })
    return source, {
        "version": source["version"], "project_version": c.current(project)["version"],
        "budget_version": c.current(budget)["version"], "idempotency_key": key,
        "previous_baseline_id": previous["id"] if previous else None,
        "absorb_purchase_ids": list(absorb),
    }


def purchase(c, budget="500", actor=None):
    return c.create("purchase_request", {
        "items": "项目设备", "quantity": 2, "unit": "台", "budget": budget,
        "currency": "CNY", "reason": "经批准项目投入",
    }, actor=actor or c.user, approve=False)[0]


def test_project_and_procurement_share_atomic_department_limit(project_cost):
    c = project_cost
    plan, project = c.budget(), c.project()
    source, body = baseline_request(c, project, plan, "project-competes")
    request = purchase(c, "700", c.member)
    gate = Barrier(2)

    def attempt(action):
        gate.wait(timeout=5)
        try:
            if action == "project":
                return c.service.activate_baseline(c.user, source["id"], body)
            return c.procurement.reserve(c.member, request["id"], {
                "version": request["version"], "budget_record_id": plan["id"],
                "idempotency_key": "purchase-competes",
            })
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("project", "purchase")))
    assert sum(result is not None for result in results) == 1
    assert c.procurement.summary(c.user, plan["id"])["available_amount"] == "300"
    assert len(c.store.list(RESERVATIONS, c.user)) == 1


def test_two_project_baselines_compete_for_one_department_limit(project_cost):
    c = project_cost
    plan = c.budget()
    sources = [baseline_request(c, c.project(), plan, "project-" + str(i), "600") for i in range(2)]
    gate = Barrier(2)

    def attempt(pair):
        source, body = pair
        gate.wait(timeout=5)
        try:
            return c.service.activate_baseline(c.user, source["id"], body)
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, sources))
    assert sum(result is not None for result in results) == 1
    assert len(c.store.list(BASELINES, c.user)) == 1
    assert c.procurement.summary(c.user, plan["id"])["reserved_amount"] == "600"


@pytest.mark.parametrize("action", ["activate", "expense", "reverse"])
def test_committed_command_recovers_after_response_loss(project_cost, monkeypatch, action):
    c = project_cost
    plan, project = c.budget(), c.project()
    if action == "activate":
        source, body = baseline_request(c, project, plan, "lost-activate", "600")
        invoke = partial(c.service.activate_baseline, c.user, source["id"], body)
        label, kind, target = "baseline", BASELINES, source["id"]
    else:
        active, _, _ = c.baseline(project, plan)
        source, material = c.expense()
        body = {
            "version": c.current(project)["version"], "source_version": source["version"],
            "baseline_id": active["id"], "material_id": material["id"], "evidence": "原批准文件",
            "source_system": "recovery", "source_reference": "lost-source", "idempotency_key": "lost-expense",
        }
        if action == "expense":
            invoke = partial(c.service.post_cost, c.user, project["id"], source["id"], body)
            label, kind, target = "entry", COSTS, source["id"]
        else:
            entry = c.service.post_cost(c.user, project["id"], source["id"], body)["entry"]
            body = {"version": c.current(project)["version"], "reason": "保留原事实冲销", "idempotency_key": "lost-reverse"}
            invoke = partial(c.service.reverse, c.user, entry["id"], body)
            label, kind, target = "reversal", REVERSALS, project["id"]

    original_transaction = c.store._transaction

    @contextmanager
    def lose_after_commit():
        with original_transaction() as connection:
            yield connection
        raise ConnectionError("simulated response loss after durable COMMIT")

    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lose_after_commit)
        with pytest.raises(ConnectionError, match="durable COMMIT"):
            invoke()
    status = c.service.command_status(c.user, target, action, body["idempotency_key"])
    replay = invoke()
    assert status["found"] and replay["replayed"]
    assert status[label]["id"] == replay[label]["id"]
    assert len(c.store.list(kind, c.user)) == 1


def test_command_failure_rolls_back_cost_source_and_versions(project_cost, monkeypatch):
    c = project_cost
    plan, project = c.budget(), c.project()
    active, _, _ = c.baseline(project, plan)
    source, material = c.expense()
    original_project, original_source = c.current(project), c.current(source)

    def fail_command(*args, **kwargs):
        raise RuntimeError("injected failure before command persistence")

    with monkeypatch.context() as patch:
        patch.setattr(c.service, "_save_command", fail_command)
        with pytest.raises(RuntimeError, match="command persistence"):
            c.post(project, source, material, active)
    assert not c.store.list(COSTS, c.user) and not c.store.list(SOURCES, c.user)
    assert c.current(project) == original_project and c.current(source) == original_source
    result, _ = c.post(project, source, material, active)
    assert result["summary"]["totals"]["actual_cost"] == "100"


def test_external_origin_is_unique_across_distinct_approved_sources(project_cost):
    c = project_cost
    plan, project = c.budget(), c.project()
    active, _, _ = c.baseline(project, plan)
    first, first_material = c.expense()
    second, second_material = c.expense()
    c.post(project, first, first_material, active, key="same-origin")
    body = {
        "version": c.current(project)["version"], "source_version": second["version"],
        "baseline_id": active["id"], "material_id": second_material["id"], "evidence": "另一原件",
        "source_system": "manual-test", "source_reference": "same-origin", "idempotency_key": "new-command",
    }
    with pytest.raises(ConflictError, match="已计入"):
        c.service.post_cost(c.user, project["id"], second["id"], body)
    assert len(c.store.list(COSTS, c.user)) == len(c.store.list(SOURCES, c.user)) == 1


def test_replacement_reuses_absorbed_commitment_without_double_counting(project_cost):
    c = project_cost
    plan, project = c.budget(), c.project()
    request = purchase(c)
    c.procurement.reserve(c.user, request["id"], {
        "version": request["version"], "budget_record_id": plan["id"], "idempotency_key": "reserved",
    })
    c.processes.start(c.user, {"record_id": request["id"], "definition_id": c.definition["id"], "idempotency_key": "approve"})
    first, _, _ = c.baseline(project, plan, "600", absorb=[request["id"]])
    second, _, _ = c.baseline(project, plan, "700", previous=first, absorb=[request["id"]])
    assert c.procurement.summary(c.user, plan["id"])["reserved_amount"] == "700"
    assert c.service.summary(c.user, project["id"])["totals"]["committed_unspent"] == "500"
    assert second["previous_baseline_id"] == first["id"]
    assert len(c.store.list(ASSIGNMENTS, c.user)) == 1


def test_removed_historical_field_still_restricts_empty_and_populated_totals(project_cost):
    c = project_cost
    plan, project = c.budget(), c.project()
    active, _, _ = c.baseline(project, plan)
    source, material = c.expense()
    schema = next(s for s in c.records.schemas(c.user) if s["key"] == "expense")
    c.records.revise_schema(c.user, "expense", {
        "version": schema["version"], "fields": [field for field in schema["fields"] if field["key"] != "purpose"],
    })
    AccessPolicy(c.store).save(c.user, "expense", {"version": 0, "fields": {"purpose": {"read": [{"type": "owner"}]}}})
    before = c.service.summary(c.member, project["id"])
    c.post(project, source, material, active)
    after = c.service.summary(c.member, project["id"])
    assert before["totals_visibility"] == after["totals_visibility"] == "restricted"
    assert before["totals"] == after["totals"] and not after["entries"]
    with pytest.raises(AccessError):
        c.service.command_status(c.member, project["id"], "expense", source["id"])


@pytest.mark.parametrize("hidden_fact", ["baseline", "expense", "old_baseline", "reversal"])
def test_unreadable_historical_fact_never_leaves_full_totals(project_cost, hidden_fact):
    c = project_cost
    plan, project = c.budget(), c.project()
    active, source, _ = c.baseline(project, plan)
    if hidden_fact in {"expense", "reversal"}:
        source, material = c.expense()
        posted, _ = c.post(project, source, material, active)
        if hidden_fact == "reversal":
            c.service.reverse(c.user, posted["entry"]["id"], {
                "version": c.current(project)["version"], "reason": "保留冲销历史", "idempotency_key": "reverse-before-revoke",
            })
    elif hidden_fact == "old_baseline":
        c.baseline(project, plan, "700", previous=active)
    # Trusted recovery/sharing fault injection: ordinary approved-record edits
    # remain forbidden. Aggregates must still fail closed when historical source
    # visibility no longer holds, just as individual facts already do.
    c.store.update(RECORDS, source["id"], c.user, {"scope": "private"})
    summary = c.service.summary(c.member, project["id"])
    assert summary["totals_visibility"] == "restricted"
    assert all(value is None for value in summary["totals"].values())


@pytest.mark.parametrize("decimal_case", ["postgres"], indirect=True)
def test_postgres_posting_does_not_lock_unrelated_historical_cost_sources(project_cost):
    c = project_cost
    plan, project = c.budget(), c.project()
    active, _, _ = c.baseline(project, plan)
    first, material = c.expense()
    c.post(project, first, material, active)
    second, material = c.expense()
    # Holding an unrelated historical source row must not block a new write's
    # returned summary. This exercises the real adapter's implicit FOR UPDATE.
    with ThreadPoolExecutor(max_workers=1) as pool, c.store._transaction() as connection:
        c.store._get(connection, RECORDS, first["id"], c.user, write=True)
        result, _ = pool.submit(c.post, project, second, material, active).result(timeout=5)
        assert result["summary"]["totals"]["actual_cost"] == "200"
