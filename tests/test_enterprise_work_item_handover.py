"""Task source reads the actual strong handover; the work centre never accepts it."""
import pytest
from test_enterprise_proposal_handover_acceptance import handover_case as handover_fixture
from test_enterprise_proposal_handover_acceptance import path, request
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

from hive.enterprise.work_items import WorkItemService

worker_case = worker_fixture
handover_case = handover_fixture


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case", ["hybrid"], indirect=True)
async def test_actual_strong_handover_is_task_item_until_original_owner_acceptance(handover_case):
    c = handover_case
    work = WorkItemService(c.store)
    for _ in range(6):
        work.tick(limit=1000)
    items = [item for item in work.list(c.user, source="task")["items"] if item["source_id"] == c.task["id"]]
    assert len(items) == 1
    item = items[0]
    assert item["href"] == "/legacy/?task=" + c.task["id"]
    assert item["source_status"] == "waiting_proposal" and item["completion_authority"] == "source_api"
    assert item["actions"] == []
    before = c.store.list("operations", c.user, c.task["id"])
    assert not any(operation["name"] == "enterprise.supplier.source.apply" for operation in before)
    response = c.client.post(path(c) + "/accept", json=request(c))
    assert response.status_code == 200, response.text
    assert response.json()["domain_application_proven"] is False
    c.processes.tick()
    for _ in range(6):
        work.tick(limit=1000)
    assert [item for item in work.list(c.user, source="task")["items"] if item["source_id"] == c.task["id"]] == []
    assert work.get(c.user, item["id"])["state"] == "closed"
    after = c.store.list("operations", c.user, c.task["id"])
    assert before == after
