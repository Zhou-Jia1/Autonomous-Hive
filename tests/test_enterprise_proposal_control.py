"""Explicit owner stop is observable even before a prepared AI node starts."""
import pytest
from test_enterprise_proposal_adoption import adoption_case as adoption_fixture
from test_enterprise_proposal_adoption import started
from test_enterprise_proposal_config import config_case as config_fixture
from test_enterprise_proposal_config import forbidden_model as model_guard_fixture
from test_enterprise_proposal_config import supplier_context as supplier_fixture
from test_enterprise_proposal_tasks import prepare_case as prepare_fixture
from test_enterprise_proposal_tasks import prepared
from test_supplier_support import decimal_case as decimal_fixture
from test_supplier_support import decimal_pg_url as pg_fixture

from hive.enterprise.tool_read_access import PROPOSAL_TASK_IMMUTABLE
from hive.models import TaskCreate

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
supplier_context = supplier_fixture
config_case = config_fixture
prepare_case = prepare_fixture
forbidden_model = model_guard_fixture
adoption_case = adoption_fixture
EPOCH = "enterprise_proposal_control_epoch"


def test_http_pause_of_already_paused_preparation_records_stop_and_fences_original_version(prepare_case):
    c = prepare_case
    result = prepared(c)
    before = result["task"]
    path = f"/api/enterprise/tool-bridge/tasks/{before['id']}/actions"
    body = {"action": "pause", "version": before["version"]}
    response = c.client.post(path, json=body)
    assert response.status_code == 200, response.text
    after = c.store.get("tasks", before["id"], c.user)
    assert after["status"] == "paused" and after["pre_pause_status"] == "queued"
    assert after.get(EPOCH, 0) == before.get(EPOCH, 0) + 1
    assert after["lease_epoch"] == before["lease_epoch"] + 1
    assert after["version"] == before["version"] + 1
    assert all(after[key] == before[key] for key in PROPOSAL_TASK_IMMUTABLE)
    cursor = c.store.event_cursor(c.user)
    replay = c.client.post(path, json=body)
    assert replay.status_code == 409
    assert c.store.get("tasks", before["id"], c.user) == after
    assert c.store.event_cursor(c.user) == cursor
    current = c.client.get(f"/api/enterprise/tool-bridge/tasks/{before['id']}/control").json()
    assert current[EPOCH] == after[EPOCH] and current["status"] == "paused"


def test_ordinary_already_paused_task_preserves_existing_lease_and_version_behavior(prepare_case):
    c = prepare_case
    runtime = c.app.state.runtime
    task = runtime.create_task(c.user, TaskCreate(title="普通暂停任务", goal="不得改变普通任务原有控制语义", start_paused=True))
    after = runtime.control(c.user, task["id"], "pause", expected_version=task["version"])
    # Existing ordinary mutate({}) increments the document version, without a lease change.
    assert after["version"] == task["version"] + 1 and after["lease_epoch"] == task["lease_epoch"]
    assert EPOCH not in after


def test_nonprepared_protected_task_keeps_its_existing_already_paused_noop(prepare_case):
    from hive.enterprise.tool_delegations import EnterpriseDelegationService

    c = prepare_case
    runtime = c.app.state.runtime
    task = runtime.create_task(c.user, TaskCreate(title="原受保护任务", goal="已有委托任务不扩大为新准备协议",
        start_paused=True, grant_id=c.prep_grant["id"], provider_id=c.prep_provider["id"]))
    EnterpriseDelegationService(c.store).create(c.user, {"root_task_id": task["id"],
        "tool_names": ["enterprise.supplier.options"], "resource_bindings": {},
        "reason": "原有私有委托的控制回归", "idempotency_key": "legacy-pause-control"})
    before = c.store.get("tasks", task["id"], c.user)
    runtime.control(c.user, task["id"], "pause", expected_version=before["version"])
    assert c.store.get("tasks", task["id"], c.user) == before
    assert EPOCH not in before


def test_only_explicit_prepared_control_can_advance_the_epoch(prepare_case):
    from hive.enterprise.tool_read_access import delegation_control_scope
    from hive.store import AccessError

    c = prepare_case
    task = prepared(c)["task"]
    with delegation_control_scope(c.store, c.user, root_task_id=task["id"]), pytest.raises(AccessError):
        c.store.update("tasks", task["id"], c.user, {EPOCH: task.get(EPOCH, 0) + 5, "status": "paused"})
    assert c.store.get("tasks", task["id"], c.user).get(EPOCH, 0) == task.get(EPOCH, 0)


def test_prepared_task_cannot_be_resumed_before_actual_process_adoption(prepare_case):
    c = prepare_case
    task = prepared(c)["task"]
    response = c.client.post(f"/api/enterprise/tool-bridge/tasks/{task['id']}/actions",
        json={"action": "resume", "version": task["version"]})
    assert response.status_code == 403, response.text
    assert c.store.get("tasks", task["id"], c.user) == task
    assert not c.store.list("decisions", c.user) and not c.store.list("reservations", c.user)


def test_control_resume_capability_uses_actual_current_adoption_and_authority(adoption_case):
    c = adoption_case
    task_id = c.prepared["task"]["id"]
    path = f"/api/enterprise/tool-bridge/tasks/{task_id}/control"
    control = c.client.get(path).json()
    assert control["can_read"] and control["can_resume"] is False
    started(c)
    c.processes.tick()
    task = c.store.get("tasks", task_id, c.user)
    assert c.client.post(f"/api/enterprise/tool-bridge/tasks/{task_id}/actions",
        json={"action": "pause", "version": task["version"]}).status_code == 200
    control = c.client.get(path).json()
    assert control["can_read"] and control["can_resume"] is True
    c.store.update("providers", c.prep_provider["id"], c.user, {"enabled": False})
    control = c.client.get(path).json()
    assert control["can_read"] and control["can_resume"] is False
