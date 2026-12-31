"""Execution admission and receipt recovery across account suspension."""

import asyncio
import json

import pytest

from hive.auth import Auth
from hive.models import Decision, TaskCreate
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError


def setup_tools(environment, monkeypatch):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user, TaskCreate(title="身份边界", goal="验证执行边界", grant_id=grant["id"], provider_id=provider["id"])
    )
    state = {"active": True}
    principal, update, emit = store.principal, store.update, store.emit

    def active_principal(identifier):
        if not state["active"]:
            raise AccessError("This account is disabled. Contact your team administrator.")
        return principal(identifier)

    def active_update(*args, **kwargs):
        if not state["active"]:
            raise AccessError("This account is disabled. Contact your team administrator.")
        return update(*args, **kwargs)

    def active_emit(*args, **kwargs):
        if not state["active"]:
            raise AccessError("This account is disabled. Contact your team administrator.")
        return emit(*args, **kwargs)

    monkeypatch.setattr(store, "principal", active_principal)
    monkeypatch.setattr(store, "update", active_update)
    monkeypatch.setattr(store, "emit", active_emit)
    return runtime, store, user, task, state


@pytest.mark.asyncio
async def test_suspended_between_started_and_dispatch_has_no_effect(environment, monkeypatch):
    runtime, store, user, task, state = setup_tools(environment, monkeypatch)
    create_once, dispatched = store.create_once, []

    def suspend_after_start(kind, *args, **kwargs):
        result = create_once(kind, *args, **kwargs)
        if kind == "operations":
            state["active"] = False
        return result

    async def effect(*args):
        dispatched.append(True)
        return {"effect": "must not execute"}

    monkeypatch.setattr(store, "create_once", suspend_after_start)
    monkeypatch.setattr(runtime.tools, "_dispatch", effect)
    with pytest.raises(AccessError, match="account is disabled"):
        await runtime.tools.execute(user, task, "files.list", {}, "admission-race")
    operation = store.system_query("operations", user.tenant_id)[0]
    assert dispatched == []
    assert operation["status"] == "failed"
    assert operation["execution_outcome"] == "not_dispatched"
    assert not operation.get("receipt")


@pytest.mark.asyncio
async def test_inflight_success_keeps_actual_receipt_but_cannot_advance_task(environment, monkeypatch):
    runtime, store, user, task, state = setup_tools(environment, monkeypatch)
    task = runtime.claim(user, task["id"])
    entered, release = asyncio.Event(), asyncio.Event()
    effects = []

    async def effect(*args):
        effects.append("remote-accepted")
        entered.set()
        await release.wait()
        return {"remote_id": "real-receipt-001", "accepted": True}

    monkeypatch.setattr(runtime.tools, "_dispatch", effect)
    decision = Decision(action="tool", tool="files.list", arguments={}, summary="执行受控调用")
    pending = asyncio.create_task(runtime.apply(user, task, decision))
    await asyncio.wait_for(entered.wait(), 2)
    state["active"] = False
    store.system_mutate("tasks", task["id"], user.tenant_id, lambda current: {
        "status": "paused", "lease_epoch": current["lease_epoch"] + 1, "lease_until": 0
    })
    release.set()
    with pytest.raises(AccessError, match="account is disabled"):
        await pending
    operation = store.system_query("operations", user.tenant_id)[0]
    assert operation["status"] == "completed"
    assert json.loads(runtime.tools.read_receipt(task, operation["receipt"])) == {
        "remote_id": "real-receipt-001", "accepted": True
    }
    current = store.system_get("tasks", task["id"], user.tenant_id)
    assert current["status"] == "paused" and current["step"] == 0
    with pytest.raises(AccessError):
        await runtime.tools.execute(user, task, "files.list", {}, "no-blind-retry")
    assert effects == ["remote-accepted"]


@pytest.mark.parametrize("failure", ["exception", "timeout", "cancel"])
@pytest.mark.asyncio
async def test_inflight_uncertain_write_survives_suspension(environment, monkeypatch, failure):
    runtime, store, user, task, state = setup_tools(environment, monkeypatch)
    entered = asyncio.Event()
    if failure == "timeout":
        store.update("grants", task["grant_id"], user, {"tool_timeout_seconds": 0.02})

    async def effect(*args):
        entered.set()
        if failure == "exception":
            state["active"] = False
            raise OSError("response lost after remote acceptance")
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime.tools, "_dispatch", effect)
    pending = asyncio.create_task(runtime.tools.execute(
        user, task, "http.request", {"url": "https://example.com", "method": "POST", "body": {"x": 1}}, "uncertain"
    ))
    await asyncio.wait_for(entered.wait(), 2)
    state["active"] = False
    if failure == "cancel":
        pending.cancel()
    with pytest.raises({"exception": OSError, "timeout": TimeoutError, "cancel": asyncio.CancelledError}[failure]):
        await pending
    operation = store.system_query("operations", user.tenant_id)[0]
    assert operation["status"] == "unknown"
    assert operation["execution_outcome"] == "unconfirmed"
    assert not operation.get("receipt")


def started_operation(runtime, store, user, task):
    return store.create("operations", {
        "name": "files.list", "operation_key": "fixed", "arguments": {}, "input_digest": "digest",
        "grant_version": 1, "step": 0, "decision_id": None, "status": "started", "replay_safe": True,
    }, user, task_id=task["id"])


def test_trusted_receipt_finalize_is_idempotent_and_cannot_replace_result(environment, monkeypatch):
    runtime, store, user, task, state = setup_tools(environment, monkeypatch)
    operation = started_operation(runtime, store, user, task)
    state["active"] = False
    changes = {"status": "completed", "receipt": {"pointer": "actual", "sha256": "same"}}
    first = runtime.tools._finish_operation(operation, changes)
    again = runtime.tools._finish_operation(operation, changes)
    assert first == again
    with pytest.raises(ConflictError):
        runtime.tools._finish_operation(operation, {**changes, "receipt": {"pointer": "forged"}})
    assert store.system_get("operations", operation["id"], user.tenant_id)["receipt"] == changes["receipt"]


@pytest.mark.parametrize("field,value", [("owner_id", "other"), ("task_id", "other-task"),
    ("input_digest", "changed"), ("arguments", {"forged": True}), ("tenant_id", "other-tenant")])
def test_trusted_receipt_finalize_rejects_changed_identity(environment, monkeypatch, field, value):
    runtime, store, user, task, _ = setup_tools(environment, monkeypatch)
    operation = started_operation(runtime, store, user, task)
    operation[field] = value
    with pytest.raises((ConflictError, ValueError)):
        runtime.tools._finish_operation(operation, {"status": "completed", "receipt": {"pointer": "forged"}})


def test_trusted_receipt_finalize_rejects_mutating_arguments_or_nonterminal_states(environment, monkeypatch):
    runtime, store, user, task, _ = setup_tools(environment, monkeypatch)
    operation = started_operation(runtime, store, user, task)
    with pytest.raises(ValueError):
        runtime.tools._finish_operation(operation, {"status": "completed", "arguments": {"injected": True}})
    with pytest.raises(ValueError):
        runtime.tools._finish_operation(operation, {"status": "started"})


def member_tools(environment):
    store, admin, vault, _, _ = environment
    auth = Auth(store)
    user, _ = auth.register("worker@example.com", "correct horse battery", "工蜂成员", invite_token=auth.invite(admin))
    grant = store.create("grants", {"name": "只读工具", "tools": ["files.list"], "revoked": False}, user)
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(user, TaskCreate(title="真实停用边界", goal="验证调用回执", grant_id=grant["id"]))
    return runtime, store, auth, admin, user, task


@pytest.mark.asyncio
async def test_real_account_suspension_after_intent_prevents_dispatch(environment, monkeypatch):
    runtime, store, auth, admin, user, task = member_tools(environment)
    create_once, effects = store.create_once, []

    def suspend(kind, *args, **kwargs):
        result = create_once(kind, *args, **kwargs)
        if kind == "operations":
            auth.set_member_status(admin, user.user_id, {"enabled": False, "version": 0, "reason": "安全停用"})
        return result

    async def effect(*args):
        effects.append(True)
        return {"effect": True}

    monkeypatch.setattr(store, "create_once", suspend)
    monkeypatch.setattr(runtime.tools, "_dispatch", effect)
    with pytest.raises(AccessError):
        await runtime.tools.execute(user, task, "files.list", {}, "actual-suspension")
    assert effects == []
    operation = store.system_query("operations", user.tenant_id)[0]
    assert operation["status"] == "failed" and operation["execution_outcome"] == "not_dispatched"
    assert store.system_get("tasks", task["id"], user.tenant_id)["status"] == "paused"


@pytest.mark.asyncio
async def test_real_inflight_suspension_preserves_receipt_and_fences_task(environment, monkeypatch):
    runtime, store, auth, admin, user, task = member_tools(environment)
    task = runtime.claim(user, task["id"])
    entered, release = asyncio.Event(), asyncio.Event()
    effects = []

    async def effect(*args):
        effects.append(True)
        entered.set()
        await release.wait()
        return {"confirmed_remote_id": "actual-reply"}

    monkeypatch.setattr(runtime.tools, "_dispatch", effect)
    pending = asyncio.create_task(runtime.apply(user, task, Decision(
        action="tool", tool="files.list", arguments={}, summary="执行受控调用"
    )))
    await asyncio.wait_for(entered.wait(), 2)
    status = auth.set_member_status(admin, user.user_id, {"enabled": False, "version": 0, "reason": "安全停用"})
    release.set()
    with pytest.raises(AccessError):
        await pending
    operation = store.system_query("operations", user.tenant_id)[0]
    assert operation["status"] == "completed"
    assert json.loads(runtime.tools.read_receipt(task, operation["receipt"])) == {"confirmed_remote_id": "actual-reply"}
    current = store.system_get("tasks", task["id"], user.tenant_id)
    assert current["status"] == "paused" and current["step"] == 0
    assert current["lease_epoch"] > task["lease_epoch"]
    auth.set_member_status(admin, user.user_id, {"enabled": True, "version": status["version"], "reason": "核对后启用"})
    assert store.system_get("tasks", task["id"], user.tenant_id)["status"] == "paused"
    assert effects == [True]


@pytest.mark.asyncio
async def test_notification_failure_does_not_replace_confirmed_receipt(environment, monkeypatch):
    runtime, store, user, task, _ = setup_tools(environment, monkeypatch)

    def broken_notification(*args, **kwargs):
        raise OSError("notification transport unavailable")

    monkeypatch.setattr(store, "system_emit", broken_notification)
    receipt = await runtime.tools.execute(user, task, "files.list", {}, "notify-loss")
    operation = store.system_query("operations", user.tenant_id)[0]
    assert operation["status"] == "completed" and operation["receipt"] == receipt


@pytest.mark.parametrize("data,path,expected", [
    ({"numbers": [7, 11, 24]}, "", {"numbers": [7, 11, 24]}),
    ([7, 11, 24], "", [7, 11, 24]),
    (42, "", 42), ("root", "", "root"), (None, "", None), (False, "", False),
    ({"nested": {"items": [7, 11, 24]}}, "nested.items.1", 11),
    ([{"amount": 42}], "0.amount", 42),
])
@pytest.mark.asyncio
async def test_json_query_empty_path_returns_root_and_dot_paths_still_work(environment, monkeypatch, data, path, expected):
    runtime, store, user, task, _ = setup_tools(environment, monkeypatch)
    receipt = await runtime.tools.execute(user, task, "json.query", {"data": data, "path": path}, "root-json")
    assert json.loads(runtime.tools.read_receipt(task, receipt)) == {"value": expected}
    assert store.system_query("operations", user.tenant_id)[0]["status"] == "completed"
