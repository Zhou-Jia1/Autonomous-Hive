"""Real REST/WebSocket control keeps its caller's current lifecycle authority."""

import asyncio
import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn
import websockets
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.protocol import HiveSession
from hive.store import AccessError

PASSWORD = "correct horse battery"


def identities(app):
    auth, store = app.state.auth, app.state.store
    admin, admin_token = auth.register("lead@example.com", PASSWORD, "管理员")
    operator, operator_token = auth.register(
        "operator@example.com", PASSWORD, "操作员", invite_token=auth.invite(admin)
    )
    # Two actual administrators let the independent lead suspend the operator.
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (operator.user_id,))
    operator = store.principal(operator.user_id)
    return admin, admin_token, operator, operator_token


def disable_then_enable(app, admin, operator):
    """Run concurrent administration outside the delayed request's ContextVar."""
    errors = []

    def change():
        try:
            state = app.state.auth.set_member_status(admin, operator.user_id, {
                "enabled": False, "version": 0, "reason": "核验并发身份边界",
            })
            app.state.auth.set_member_status(admin, operator.user_id, {
                "enabled": True, "version": state["version"], "reason": "已核验，重新启用",
            })
        except Exception as error:  # noqa: BLE001 - propagate administration fixture errors
            errors.append(error)

    thread = threading.Thread(target=change, daemon=True)
    thread.start()
    thread.join(timeout=5)
    assert not thread.is_alive(), "independent account administration deadlocked"
    if errors:
        raise errors[0]


@pytest.fixture
def identity_server(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with socket.socket() as bound:
        bound.bind(("127.0.0.1", 0))
        port = bound.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning", ws="websockets"
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "isolated diagnostic server failed to start"
    try:
        yield app, f"127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()


async def connect(base, token):
    client = await websockets.connect(f"ws://{base}/api/hive/ws")
    await client.send(json.dumps({"v": 1, "type": "hello", "data": {"token": token}}))
    return client


async def unauthorized_and_closed(client, timeout=3):
    async with asyncio.timeout(timeout):
        while True:
            frame = json.loads(await client.recv())
            if frame["type"] == "error":
                assert frame["data"]["code"] == "unauthorized"
                break
        with pytest.raises(websockets.exceptions.ConnectionClosed) as closed:
            await client.recv()
        assert closed.value.rcvd.code == 4401


@pytest.mark.asyncio
async def test_websocket_suspension_closes_promptly_and_old_token_stays_revoked(identity_server, caplog):
    app, base = identity_server
    admin, admin_token, operator, token = identities(app)
    client = await connect(base, token)
    try:
        assert json.loads(await asyncio.wait_for(client.recv(), 3))["type"] == "cluster.snapshot"
        # Allow the initial periodic authentication before disabling. This proves
        # the read fence acts promptly instead of waiting for its 30-second timer.
        await asyncio.sleep(0.4)
        started = time.monotonic()
        state = app.state.auth.set_member_status(admin, operator.user_id, {
            "enabled": False, "version": 0, "reason": "员工账号暂停",
        })
        await unauthorized_and_closed(client)
        assert time.monotonic() - started < 3
        app.state.auth.set_member_status(admin, operator.user_id, {
            "enabled": True, "version": state["version"], "reason": "员工账号恢复",
        })
        old = await connect(base, token)
        try:
            await unauthorized_and_closed(old)
        finally:
            await old.close()
        async with httpx.AsyncClient(trust_env=False) as http:
            login = await http.post(f"http://{base}/api/auth/login", json={
                "email": operator.email, "password": PASSWORD,
            })
        assert login.status_code == 200
        fresh = await connect(base, login.cookies["hive_session"])
        other = await connect(base, admin_token)
        try:
            assert json.loads(await asyncio.wait_for(fresh.recv(), 3))["type"] == "cluster.snapshot"
            assert json.loads(await asyncio.wait_for(other.recv(), 3))["type"] == "cluster.snapshot"
        finally:
            await fresh.close()
            await other.close()
        assert not any("Exception in ASGI application" in item.message for item in caplog.records)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_websocket_snapshot_late_identity_change_cannot_bootstrap_colony(identity_server, monkeypatch, caplog):
    app, base = identity_server
    admin, _, operator, token = identities(app)
    colony, store = app.state.runtime.colony_engine.colony, app.state.store
    roster = colony.roster

    def delayed_roster(*args, **kwargs):
        disable_then_enable(app, admin, operator)
        return roster(*args, **kwargs)

    # Fence the real read stage: snapshot must not call ensure at all.
    monkeypatch.setattr(colony, "roster", delayed_roster)
    client = await connect(base, token)
    try:
        await unauthorized_and_closed(client)
        assert store.system_query("colonies", operator.tenant_id) == []
        assert store.system_query("agents", operator.tenant_id) == []
        assert not any("Exception in ASGI application" in item.message for item in caplog.records)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_normal_member_can_read_colony_but_cannot_control_agents(identity_server):
    app, base = identity_server
    admin, _, _, _ = identities(app)
    member, token = app.state.auth.register(
        "member@example.com", PASSWORD, "普通成员", invite_token=app.state.auth.invite(admin)
    )
    app.state.runtime.colony_engine.colony.ensure(admin.tenant_id, admin.user_id)
    client = await connect(base, token)
    try:
        snapshot = json.loads(await asyncio.wait_for(client.recv(), 3))
        assert snapshot["type"] == "cluster.snapshot"
        count = len(snapshot["data"]["agents"])
        await client.send(json.dumps({
            "v": 1, "type": "command", "id": "member-spawn",
            "data": {"type": "agent.spawn", "caste": "builder"},
        }))
        async with asyncio.timeout(3):
            while True:
                frame = json.loads(await client.recv())
                if frame["type"] == "command.result":
                    assert frame["data"]["ok"] is False
                    break
        async with httpx.AsyncClient(trust_env=False) as http:
            headers = {"Authorization": f"Bearer {token}"}
            overview = await http.get(f"http://{base}/api/colony", headers=headers)
            spawn = await http.post(f"http://{base}/api/colony/agents", headers=headers, json={"caste": "builder"})
        assert overview.status_code == 200 and len(overview.json()["agents"]) == count
        assert spawn.status_code == 403
        assert len(app.state.runtime.colony_engine.colony.roster(member.tenant_id)) == count
    finally:
        await client.close()


def test_command_reauthenticates_every_message_after_session_logout(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    _, _, operator, token = identities(app)
    runtime, store = app.state.runtime, app.state.store
    colony = runtime.colony_engine.colony
    colony.ensure(operator.tenant_id, operator.user_id)
    count = len(colony.roster(operator.tenant_id))
    session = HiveSession(None, store, runtime, app.state.auth, time.time())
    session.principal, session.token = operator, token
    app.state.auth.logout(token)
    with pytest.raises(AccessError):
        session.command({"type": "agent.spawn", "caste": "builder"})
    assert len(colony.roster(operator.tenant_id)) == count


def test_command_late_disable_enable_cannot_spawn_as_old_actor(tmp_path, monkeypatch):
    app = create_app(tmp_path, run_workers=False)
    admin, _, operator, token = identities(app)
    runtime, store = app.state.runtime, app.state.store
    colony = runtime.colony_engine.colony
    colony.ensure(operator.tenant_id, operator.user_id)
    before = [(item["id"], item["version"]) for item in colony.roster(operator.tenant_id)]
    counters = dict(colony.settings(operator.tenant_id)["counters"])
    spawn = colony.spawn

    def delayed_spawn(*args, **kwargs):
        disable_then_enable(app, admin, operator)
        return spawn(*args, **kwargs)

    monkeypatch.setattr(colony, "spawn", delayed_spawn)
    session = HiveSession(None, store, runtime, app.state.auth, time.time())
    session.principal, session.token = operator, token
    result = session.command({"type": "agent.spawn", "caste": "builder"})
    assert result["ok"] is False
    assert [(item["id"], item["version"]) for item in colony.roster(operator.tenant_id)] == before
    assert colony.settings(operator.tenant_id)["counters"] == counters


def test_rest_overview_late_identity_change_cannot_create_colony(tmp_path, monkeypatch):
    app = create_app(tmp_path, run_workers=False)
    admin, _, operator, token = identities(app)
    colony, store = app.state.runtime.colony_engine.colony, app.state.store
    ensure = colony.ensure

    def delayed_ensure(*args, **kwargs):
        disable_then_enable(app, admin, operator)
        return ensure(*args, **kwargs)

    monkeypatch.setattr(colony, "ensure", delayed_ensure)
    with TestClient(app) as client:
        response = client.get("/api/colony", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403
    assert store.system_query("colonies", operator.tenant_id) == []
    assert store.system_query("agents", operator.tenant_id) == []


def test_rest_spawn_rechecks_current_admin_after_authentication(tmp_path, monkeypatch):
    app = create_app(tmp_path, run_workers=False)
    _, _, operator, token = identities(app)
    colony, store = app.state.runtime.colony_engine.colony, app.state.store
    colony.ensure(operator.tenant_id, operator.user_id)
    before = store.system_query("agents", operator.tenant_id)
    settings = colony.settings(operator.tenant_id)
    spawn = colony.spawn

    def demote_then_spawn(*args, **kwargs):
        with store._transaction() as connection:
            connection.execute("UPDATE users SET role='member' WHERE id=?", (operator.user_id,))
        return spawn(*args, **kwargs)

    monkeypatch.setattr(colony, "spawn", demote_then_spawn)
    with TestClient(app) as client:
        response = client.post("/api/colony/agents", headers={"Authorization": f"Bearer {token}"}, json={"caste": "builder"})
    assert response.status_code == 403
    assert store.system_query("agents", operator.tenant_id) == before
    assert colony.settings(operator.tenant_id) == settings


@pytest.mark.parametrize("action", ["spawn", "pause", "resume", "retire", "settings"])
def test_rest_colony_writes_fence_identity_changed_after_authentication(tmp_path, monkeypatch, action):
    app = create_app(tmp_path, run_workers=False)
    admin, _, operator, token = identities(app)
    colony, store = app.state.runtime.colony_engine.colony, app.state.store
    colony.ensure(operator.tenant_id, operator.user_id)
    agent = next(item for item in colony.roster(operator.tenant_id) if item["caste"] == "scout")
    if action == "resume":
        colony.set_paused(operator.tenant_id, agent["id"], True)
    before_agents = store.system_query("agents", operator.tenant_id)
    before_colony = colony.settings(operator.tenant_id)
    if action == "settings":
        mutate = store.system_mutate

        def delayed_mutate(kind, *args, **kwargs):
            if kind == "colonies":
                disable_then_enable(app, admin, operator)
            return mutate(kind, *args, **kwargs)

        monkeypatch.setattr(store, "system_mutate", delayed_mutate)
    else:
        method = {"spawn": "spawn", "pause": "set_paused", "resume": "set_paused", "retire": "retire"}[action]
        effect = getattr(colony, method)

        def delayed_effect(*args, **kwargs):
            disable_then_enable(app, admin, operator)
            return effect(*args, **kwargs)

        monkeypatch.setattr(colony, method, delayed_effect)
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {token}"}
        if action == "spawn":
            response = client.post("/api/colony/agents", headers=headers, json={"caste": "builder"})
        elif action == "settings":
            response = client.patch("/api/colony/settings", headers=headers, json={"regulation": False})
        else:
            response = client.post(f"/api/colony/agents/{agent['id']}/{action}", headers=headers)
    assert response.status_code == 403
    assert store.system_query("agents", operator.tenant_id) == before_agents
    assert colony.settings(operator.tenant_id) == before_colony
