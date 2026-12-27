import json
import time

import pytest

from hive.models import Decision, TaskCreate
from hive.runtime import Runtime


def setup(environment):
    store, user, vault, grant, _provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user, TaskCreate(title="Research", goal="Find supported facts", grant_id=grant["id"])
    )
    return runtime, store, user, task


def test_empty_current_generation_wait_recovers_without_manual_resume(environment):
    runtime, store, user, task = setup(environment)
    runtime.create_task(
        user,
        TaskCreate(title="Old", goal="Old task"),
        parent_id=task["id"],
        parent_goal_version=1,
        status="completed",
    )
    store.update("tasks", task["id"], user, {"goal_version": 2, "status": "waiting_children"})
    runtime.maintenance()
    assert store.get("tasks", task["id"], user)["status"] == "queued"


def test_workflow_dependencies_and_context_ignore_old_goal_generations(environment):
    runtime, store, user, task = setup(environment)
    store.update("tasks", task["id"], user, {"goal_version": 2})
    old = runtime.create_task(
        user,
        TaskCreate(title="Old upstream", goal="Old facts"),
        parent_id=task["id"],
        parent_goal_version=1,
        workflow_step="a",
        status="cancelled",
    )
    store.create(
        "artifacts",
        {
            "summary": "obsolete private reasoning",
            "output": {"old_generation_marker": True},
            "status": "verified",
        },
        user,
        task_id=old["id"],
    )
    runtime.create_task(
        user,
        TaskCreate(title="New upstream", goal="New facts"),
        parent_id=task["id"],
        parent_goal_version=2,
        workflow_step="a",
        status="completed",
    )
    downstream = runtime.create_task(
        user,
        TaskCreate(title="Downstream", goal="Use current facts"),
        parent_id=task["id"],
        parent_goal_version=2,
        workflow_step="b",
        depends_on=["a"],
        status="waiting_dependencies",
    )
    assert "old_generation_marker" not in json.dumps(runtime.context(user, downstream))
    runtime.maintenance()
    assert store.get("tasks", downstream["id"], user)["status"] == "queued"


@pytest.mark.asyncio
async def test_stale_interrupted_read_recovery_cannot_reject_new_decision(environment, monkeypatch):
    runtime, store, user, task = setup(environment)
    task = runtime.claim(user, task["id"])
    operation = store.create(
        "operations", {"name": "web.read", "status": "started", "replay_safe": True}, user, task_id=task["id"]
    )
    decision = store.create(
        "decisions",
        {"step": 0, "policy_version": 1, "goal_version": 1, "status": "recorded"},
        user,
        task_id=task["id"],
    )
    pending_pages = runtime._pending_operation_pages

    def pause_between_read_and_recovery(*args, **kwargs):
        pages = list(pending_pages(*args, **kwargs))
        runtime.control(user, task["id"], "pause")
        yield from pages

    monkeypatch.setattr(runtime, "_pending_operation_pages", pause_between_read_and_recovery)
    await runtime.execute_turn(user, task)
    assert store.get("decisions", decision["id"], user)["status"] == "recorded"
    assert store.get("operations", operation["id"], user)["status"] == "started"


@pytest.mark.asyncio
async def test_capability_help_mounts_authorized_contract_once_without_blocking(environment):
    runtime, store, user, task = setup(environment)
    request = Decision(
        action="help", summary="Need to read Excel", help_kind="capability", required_tools=["table.read"]
    )
    await runtime.apply(user, runtime.claim(user, task["id"]), request)
    recovered = store.get("tasks", task["id"], user)
    assert recovered["status"] == "queued" and "table.read" in recovered["discovered_tools"]
    assert recovered.get("help_request")["resolution"] == "capability_mounted"
    await runtime.apply(user, runtime.claim(user, task["id"]), request)
    assert store.get("tasks", task["id"], user)["status"] == "blocked"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["permission", "user_input", "external_write"])
async def test_human_help_kinds_are_not_automatically_approved(environment, kind):
    runtime, store, user, task = setup(environment)
    request = Decision(
        action="help", summary="Need a human decision", help_kind=kind, required_tools=["table.read"]
    )
    await runtime.apply(user, runtime.claim(user, task["id"]), request)
    current = store.get("tasks", task["id"], user)
    assert current["status"] == "blocked" and current["blocked_reason"] == kind


@pytest.mark.asyncio
async def test_capability_help_cannot_expand_authorization(environment):
    runtime, store, user, task = setup(environment)
    store.update("grants", task["grant_id"], user, {"tools": ["files.read"]})
    await runtime.apply(
        user,
        runtime.claim(user, task["id"]),
        Decision(action="help", summary="Need Excel", help_kind="capability", required_tools=["table.read"]),
    )
    current = store.get("tasks", task["id"], user)
    assert current["status"] == "blocked" and current["blocked_reason"] == "capability"
    assert current["help_request"]["missing_tools"] == ["table.read"]
    store.update("grants", task["grant_id"], user, {"tools": ["files.read", "table.read"]})
    runtime.maintenance()
    resumed = store.get("tasks", task["id"], user)
    assert resumed["status"] == "queued" and "table.read" in resumed["discovered_tools"]


def test_completed_turn_yields_to_an_equally_prioritized_waiting_worker(environment):
    runtime, store, user, first = setup(environment)
    second = runtime.create_task(user, TaskCreate(title="Second", goal="Another branch"))
    selected = store.ready_tasks(time.time())[0]
    other = second if selected["id"] == first["id"] else first
    claimed = runtime.claim(user, selected["id"])
    runtime.commit(user, claimed, {"status": "queued", "lease_until": 0})
    assert store.ready_tasks(time.time())[0]["id"] == other["id"]
