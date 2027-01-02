"""Separate follow-up stage: only formally applied work enters memory maintenance."""
import pytest
from test_enterprise_proposal_worker import (  # noqa: F401
    config_case,
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    one,
    preparation,
    prepare_case,
    prepared,
    supplier_context,
)
from test_enterprise_proposal_worker import worker_case as worker_fixture

worker_case = worker_fixture


async def applied(c):
    from hive.enterprise.tool_review_waits import EnterpriseReviewWaits

    for _ in range(4):
        row = await one(c)
    assert row["status"] == "waiting_review"
    assert c.store.get("tasks", c.task["id"], c.user)["memory_pending"] is False
    process = c.processes.get(c.user, row["review_process_id"])
    approved = c.client.post(f"/api/enterprise/processes/{process['id']}/actions", json={
        "action": "approve", "version": process["version"], "comment": "Actual original approved before memory eligibility"})
    assert approved.status_code == 200, approved.text
    EnterpriseReviewWaits(c.store).tick()
    row = await one(c)
    assert row["status"] == "applied"
    return c.store.get("tasks", c.task["id"], c.user)


def root_cards(c):
    return [card for card in c.store.list("memories", c.user, c.task["id"])
        if card.get("source_task_id") == c.task["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case", [("hybrid", "apply"), ("colony", "apply")], indirect=True)
async def test_actual_applied_memory_basis_is_historical_and_contains_real_domain_proof(worker_case):
    from hive.enterprise.proposal_worker import applied_memory_basis
    from hive.enterprise.tool_read_access import authority_mutation_guard

    c = worker_case
    task = await applied(c)
    c.processes.tick()
    parent = c.processes.get(c.user, c.adopted_process["id"])
    assert parent["current_node"] == "owner" and parent["status"] == "waiting_approval"
    artifact = c.store.get("artifacts", task["verified_artifact"], c.user)
    with c.store._transaction() as connection:
        authority_mutation_guard(c.store, connection, c.user)
        basis = applied_memory_basis(c.store, connection, c.user, task, artifact)
    assert basis["task"]["id"] == task["id"] and basis["artifact"]["id"] == artifact["id"]
    assert basis["proof"].publication_id == basis["proposal"]["publication_id"]
    assert basis["apply_intent"]["committed"] is True
    assert basis["apply_intent"]["outcome"]["result_id"] == basis["result"]["id"]
    assert basis["result"]["source_id"] == basis["source"]["id"] == basis["proposal"]["source_id"]
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case", [("hybrid", "apply"), ("colony", "apply")], indirect=True)
@pytest.mark.parametrize("parent_advanced", [False, True])
async def test_actual_applied_root_enters_verified_memory_once_even_after_parent_advance(worker_case, parent_advanced):
    c = worker_case
    task = await applied(c)
    assert task["memory_pending"] is True
    if parent_advanced:
        c.processes.tick()
        parent = c.processes.get(c.user, c.adopted_process["id"])
        assert parent["current_node"] == "owner" and parent["status"] == "waiting_approval"
    c.runtime.maintenance()
    assert c.store.get("tasks", task["id"], c.user)["memory_pending"] is False
    cards = root_cards(c)
    assert len(cards) == 1 and cards[0]["evidence"] == [task["verified_artifact"]]
    c.runtime.maintenance()
    assert root_cards(c) == cards and c.brain.calls == c.generation_calls


@pytest.mark.asyncio
async def test_actual_approved_handover_does_not_enter_success_memory(worker_case):
    from hive.enterprise.tool_review_waits import EnterpriseReviewWaits

    c = worker_case
    for _ in range(4):
        row = await one(c)
    process = c.processes.get(c.user, row["review_process_id"])
    approved = c.client.post(f"/api/enterprise/processes/{process['id']}/actions", json={
        "action": "approve", "version": process["version"], "comment": "Actual approval without apply authority"})
    assert approved.status_code == 200, approved.text
    EnterpriseReviewWaits(c.store).tick()
    row = await one(c)
    assert row["status"] == "approved_handover"
    c.runtime.maintenance()
    assert c.store.get("tasks", c.task["id"], c.user)["memory_pending"] is False
    assert not root_cards(c) and c.brain.calls == c.generation_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case", [("hybrid", "apply"), ("colony", "apply")], indirect=True)
async def test_actual_tampered_publication_is_not_distilled_or_cleared(worker_case):
    c = worker_case
    task = await applied(c)
    assert task["memory_pending"] is True
    artifact = c.store.get("artifacts", task["verified_artifact"], c.user)
    c.store.update("artifacts", artifact["id"], c.user, {"output": {**artifact["output"], "legal": "Changed after actual publication"}})
    c.runtime.maintenance()
    assert c.store.get("tasks", task["id"], c.user) == task
    assert not root_cards(c) and c.brain.calls == c.generation_calls
