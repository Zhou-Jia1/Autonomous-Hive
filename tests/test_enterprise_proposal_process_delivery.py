"""Real process maintenance must wait for business and consume its real completion."""
import pytest
from test_enterprise_proposal_tasks import (  # noqa: F401
    config_case,
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    prepare_case,
    supplier_context,
)
from test_enterprise_proposal_worker import one
from test_enterprise_proposal_worker import worker_case as worker_fixture

from hive.enterprise.tool_review_waits import EnterpriseReviewWaits

worker_case = worker_fixture


@pytest.mark.asyncio
async def test_actual_parent_maintenance_during_each_native_business_step_never_restarts_model(worker_case):
    c = worker_case
    for _ in range(4):
        row = await one(c)
        c.processes.tick()
        actual = c.processes.get(c.user, c.adopted_process["id"])
        assert actual["status"] == "waiting_ai" and actual["current_node"] == "draft", actual.get("error")
        assert not actual.get("resume_requested")
    assert row["status"] == "waiting_review"
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case", [("hybrid", "apply"), ("colony", "apply")], indirect=True)
async def test_actual_applied_business_delivery_advances_only_its_original_parent_node(worker_case):
    c = worker_case
    for _ in range(4):
        row = await one(c)
    review = c.processes.get(c.user, row["review_process_id"])
    approved = c.client.post(f"/api/enterprise/processes/{review['id']}/actions", json={
        "action": "approve", "version": review["version"], "comment": "Authenticated actual original-material review"})
    assert approved.status_code == 200, approved.text
    EnterpriseReviewWaits(c.store).tick()
    row = await one(c)
    assert row["status"] == "applied" and row["result_id"]
    c.processes.tick()
    process = c.processes.get(c.user, c.adopted_process["id"])
    assert process["current_node"] == "owner" and process["status"] == "waiting_approval"
    assert process["results"]["draft"]["output"] == c.output
    outcome = process["results"]["draft"]["business_outcome"]
    assert outcome["status"] == "applied" and outcome["source_id"] == row["source_id"]
    assert outcome["result_id"] == row["result_id"] and outcome["result_kind"] == row["result_kind"]
    assert c.brain.calls == c.generation_calls
