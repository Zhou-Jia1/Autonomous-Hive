"""Local, no-provider regressions for queue ownership and scheduling."""

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.models import TaskCreate
from hive.runtime import Runtime
from hive.store import ConflictError
from hive.supervision import Poll, QueueSupervisor


@pytest.fixture(autouse=True)
def isolated_flags(monkeypatch):
    for component in ("CODING", "ASSISTANT", "SECURITY"):
        monkeypatch.delenv(f"HIVE_{component}_WORKER_ENABLED", raising=False)


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.005)


async def test_failure_backoff_does_not_block_healthy_poll_or_log_private_values(caplog):
    supervisor = QueueSupervisor(retry_base=0.05, retry_cap=0.08)
    calls = []
    healthy = AsyncMock(return_value=None)

    async def unstable():
        calls.append(time.monotonic())
        if len(calls) < 3:
            raise RuntimeError("private-input-must-not-escape")

    owner = supervisor.start(Poll("one", unstable), Poll("two", healthy, 0.01))
    try:
        with pytest.raises(RuntimeError):
            supervisor.start(Poll("one", unstable))
        await until(lambda: supervisor.snapshot()["one"]["state"] == "backoff")
        assert supervisor.snapshot()["two"]["state"] == "ready"
        await until(lambda: supervisor.snapshot()["one"]["recoveries"] == 1)
        assert supervisor.snapshot()["one"]["consecutive_failures"] == 0
        assert calls[2] - calls[0] >= 0.12 and healthy.await_count >= 3
        assert "private-input-must-not-escape" not in caplog.text + repr(supervisor.snapshot())
    finally:
        await supervisor.stop()
    assert owner.done() and supervisor.snapshot()["one"]["state"] == "stopped"


async def test_stale_heartbeat_and_cancellation_are_not_success():
    clock = [0.0]
    entered = asyncio.Event()
    supervisor = QueueSupervisor(clock=lambda: clock[0], stale_after=2)

    async def hung():
        entered.set()
        await asyncio.Event().wait()

    owner = supervisor.start(Poll("hung", hung, cancel_safe=True))
    await entered.wait()
    assert supervisor.snapshot()["hung"]["state"] == "starting"
    clock[0] += 3
    assert supervisor.snapshot()["hung"]["state"] == "stale"
    await supervisor.stop(grace=0.01)
    await supervisor.stop()
    assert owner.cancelled()
    assert supervisor.snapshot()["hung"]["state"] == "stopped"


async def test_shutdown_waits_for_the_in_progress_step_without_a_second_poll():
    supervisor = QueueSupervisor()
    entered, release = asyncio.Event(), asyncio.Event()

    async def step():
        entered.set()
        await release.wait()

    tick = AsyncMock(side_effect=step)
    task = supervisor.start(Poll("ordered", tick, 0.01))
    await entered.wait()
    closing = asyncio.create_task(supervisor.stop())
    await asyncio.sleep(0)
    assert not closing.done()
    release.set()
    await closing
    assert task.done() and not task.cancelled() and tick.await_count == 1


async def test_slow_thread_drains_before_store_teardown_even_after_grace():
    supervisor = QueueSupervisor()
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()

    def transaction():
        entered.set()
        release.wait(5)
        finished.set()

    supervisor.start(Poll("transaction", lambda: asyncio.to_thread(transaction)))
    await until(entered.is_set)
    closing = asyncio.create_task(supervisor.stop(grace=0.001))
    try:
        await asyncio.sleep(0.03)
        assert not closing.done() and supervisor.snapshot()["transaction"]["state"] == "draining"
    finally:
        release.set()
        await closing
    assert finished.is_set() and supervisor.snapshot()["transaction"]["state"] == "stopped"


async def test_partial_startup_and_teardown_errors_close_the_other_resources(tmp_path, monkeypatch):
    app = create_app(tmp_path, run_workers=False)
    runtime = app.state.runtime
    desktop = runtime.assistant.desktops
    monkeypatch.setattr(desktop, "start", Mock(side_effect=RuntimeError("startup failed")))
    monkeypatch.setattr(desktop, "shutdown", Mock())
    monkeypatch.setattr(runtime.tools.mcp, "close", AsyncMock())
    monkeypatch.setattr(runtime.store, "close", Mock(), raising=False)
    with pytest.raises(RuntimeError, match="startup failed"):
        async with app.router.lifespan_context(app):
            pytest.fail("must not accept requests")
    desktop.shutdown.assert_called_once()
    runtime.tools.mcp.close.assert_awaited_once()
    runtime.store.close.assert_called_once()
    assert not runtime.queue_status()["ready"]


async def test_duplicate_start_has_one_owner_and_exceptional_exit_still_closes(tmp_path, monkeypatch):
    app = create_app(tmp_path, run_workers=False)
    runtime = app.state.runtime
    monkeypatch.setenv("HIVE_CODING_WORKER_ENABLED", "true")
    monkeypatch.setattr(runtime.tools.coding, "tick", Mock())
    monkeypatch.setattr(runtime.tools.mcp, "close", AsyncMock())
    with pytest.raises(RuntimeError, match="exit failure"):
        async with app.router.lifespan_context(app):
            first = runtime.coding_loop_task
            await runtime.start(general=False, coding=True)
            assert first is runtime.coding_loop_task
            await until(lambda: runtime.queue_status()["ready"])
            assert set(runtime.queue_status()["queues"]) == {"coding"}
            raise RuntimeError("exit failure")
    await runtime.stop()
    assert first.done() and not runtime.queue_status()["ready"]
    runtime.tools.mcp.close.assert_awaited_once()


def test_readiness_is_distinct_from_liveness_and_redacts_database_failures(tmp_path, monkeypatch):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        assert client.get("/api/ready").json() == {
            "status": "ready", "general_workers": False, "database": True,
            "consumers": 0, "ready_consumers": 0,
        }
        assert client.get("/api/metrics").status_code == 401
        invalid = client.post("/api/auth/register", json={"email": "local", "password": "secret"})
        assert invalid.status_code == 422 and "secret" not in invalid.text
        assert invalid.json()["detail"][0]["loc"] == ["body", "password"]
        with monkeypatch.context() as failures:
            failures.setattr(app.state.store, "_read_snapshot", Mock(side_effect=RuntimeError("private-db")))
            response = client.get("/api/ready")
            assert response.status_code == 503 and "private-db" not in response.text
            assert client.get("/api/health").json()["status"] == "ok"
        assert client.get("/api/ready").status_code == 200


def test_application_shortcuts_preserve_query_and_do_not_fall_through_to_default_ui(tmp_path, monkeypatch):
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    for name in ("index", "platform", "report", "coding"):
        (web / f"{name}.html").write_text(name, encoding="utf8")
    monkeypatch.setenv("HIVE_WEB_DIR", str(web))
    with TestClient(create_app(tmp_path / "database", run_workers=False)) as client:
        assert client.get("/platform/").text == client.get("/platform.html").text == "platform"
        assert client.get("/coding/").text == "coding"
        assert client.get("/enterprise/").status_code == 503
        report = client.get("/report/?task=abc%2F123")
        assert report.text == "report" and report.url.params["task"] == "abc/123"
        assert client.get("/api/does-not-exist").status_code == 404


def test_ordinary_filter_is_before_limit_and_fair_rank(environment):
    store, user, *_ = environment
    base = {"status": "queued", "next_run_at": 0, "lease_until": 0, "priority": 10}
    for fields in ({"execution_engine": "assistant"}, {"mode": "colony"},
                   {"execution_engine": "swarm"}, {"mode": "colony", "enterprise_proposal_plan": {},
                                                   "enterprise_proposal_state": "verified"}):
        store.create("tasks", {**base, **fields}, user)
    expected = store.create("tasks", {**base, "priority": -10}, user)
    chosen = store.ready_tasks(time.time(), limit=1, ordinary_only=True)
    assert [(task["id"], task["fair_rank"]) for task in chosen] == [(expected["id"], 1)]
    business = store.create("tasks", {
        **base, "mode": "colony", "enterprise_proposal_plan": {"draft": True},
        "enterprise_proposal_state": "verified",
    }, user)
    assert store.ready_tasks(time.time(), limit=1, ordinary_only=True)[0]["id"] == business["id"]


def test_cookie_switch_rejects_offline_command_without_selecting_another_actor(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        url = "/api/platform/v1/org/bootstrap"
        request = {"company_name": "回归公司"}
        actor = client.post("/api/auth/register", json={
            "email": "first@example.test", "password": "local-test-password",
        }).json()
        second = client.post("/api/auth/register", json={
            "email": "second@example.test", "password": "local-test-password",
        }).json()
        headers = {"Origin": "http://testserver", "X-Expected-User-Id": actor["user_id"]}
        stale = client.post(url, headers=headers, json=request)
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "SESSION_CHANGED"
        assert not client.get("/api/platform/v1/session/status").json()["initialized"]
        headers["X-Expected-User-Id"] = second["user_id"]
        assert client.post(url, headers=headers, json=request).status_code == 201


async def test_colony_failure_is_observable_and_does_not_stop_ordinary_claims(environment, monkeypatch):
    store, user, vault, *_ = environment
    runtime = Runtime(store, vault, store.data_dir)
    runtime.last_maintenance = time.time()
    runtime.create_task(user, TaskCreate(title="正常任务", goal="local work"))
    runtime._colony_first = True
    turn = AsyncMock()
    monkeypatch.setattr(runtime, "execute_turn", turn)
    monkeypatch.setattr(runtime.colony_engine, "tick", AsyncMock(side_effect=RuntimeError("colony deferred")))
    try:
        await runtime.start()
        await until(lambda: turn.await_count == 1)
        status = runtime.queue_status()
        assert not status["ready"] and status["queues"]["colony"]["state"] == "backoff"
        assert status["queues"]["hive"]["state"] == "ready"
    finally:
        await runtime.stop()


async def test_claim_race_refills_capacity_and_colony_gets_the_next_slot(environment, monkeypatch):
    store, user, vault, *_ = environment
    runtime = Runtime(store, vault, store.data_dir)
    runtime.last_maintenance = time.time()
    for priority in (9, 5, 1):
        runtime.create_task(user, TaskCreate(title=str(priority), goal="local work", priority=priority))
    original = runtime.claim
    attempted = []

    def claim(actor, key):
        attempted.append(key)
        if len(attempted) == 1:
            raise ConflictError("other worker won")
        return original(actor, key)

    seen = []

    async def colony(now, slots):
        seen.append(slots)
        if slots:
            runtime.colony_engine.inflight["one"] = asyncio.create_task(asyncio.sleep(60))
        return slots

    monkeypatch.setattr(runtime, "claim", claim)
    monkeypatch.setattr(runtime, "execute_turn", AsyncMock())
    monkeypatch.setattr(runtime.colony_engine, "tick", colony)
    try:
        await runtime.tick()
        await asyncio.gather(*runtime.running.values())
        assert len(attempted) == 2 and len(runtime.running) == 1
        await runtime.tick()
        assert seen == [0, 1] and not runtime.running
        assert len(runtime.colony_engine.inflight) == 1
    finally:
        await runtime.stop()


async def test_mission_pages_wrap_and_tenants_rotate_under_single_slot_pressure(environment, monkeypatch):
    store, _, vault, *_ = environment
    engine = Runtime(store, vault, store.data_dir).colony_engine
    pages = [{"id": f"{i:04d}", "tenant_id": "ab"[i % 2] if i < 500 else "c"} for i in range(503)]

    def page(kind, *, filters, limit, order_by, active_owners):
        assert active_owners and order_by == [("id", "asc")]
        return [m for m in pages if m["id"] > filters["id"][1]][:limit]

    monkeypatch.setattr(store, "query", page)
    assert [len(engine.active_missions()) for _ in range(3)] == [500, 3, 500]
    engine._mission_cursors = {True: "", False: ""}
    dispatch = []

    async def record(tenant, missions, now, slots):
        if slots:
            dispatch.append(missions[0]["id"])
        return slots

    monkeypatch.setattr(engine, "tick_tenant", record)
    for slots in [0, 1] * 4:
        await engine.tick(time.time(), slots)
    assert sum(int(identifier) >= 500 for identifier in dispatch) == 2
    assert dispatch == ["0000", "0500", "0001", "0500"]
    monkeypatch.setattr(engine, "active_missions", lambda maintenance_only: pages[:2])
    engine._served_at.clear()
    served = []

    async def serve(tenant, missions, now, slots):
        if slots:
            served.append(tenant)
        return slots

    monkeypatch.setattr(engine, "tick_tenant", serve)
    for _ in range(4):
        await engine.tick(time.time(), 1)
    assert served == ["a", "b", "a", "b"]


@pytest.fixture
def loopback_model(monkeypatch):
    """Exercise real HTTP and JSON contracts with deterministic, non-AI replies."""
    calls = []
    outputs = iter([{"answer": 42}, {"passed": True, "issues": []}])
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    class LocalEndpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body.get("model")))
            decision = {"action": "complete", "summary": "本机验收", "output": next(outputs)}
            data = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": json.dumps(decision)},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 20},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), LocalEndpoint) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", calls
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_api_worker_recovers_delivers_and_reopens_verified_artifact(tmp_path, monkeypatch, loopback_model):
    app = create_app(tmp_path)
    runtime = app.state.runtime
    actual_tick = runtime.tick
    recover = False

    async def unstable():
        if not recover:
            raise RuntimeError("private queue failure")
        await actual_tick()

    url, calls = loopback_model
    monkeypatch.setattr(runtime, "tick", unstable)
    runtime.supervisor.retry_base = 0.15
    runtime.supervisor.retry_cap = 0.3
    credentials = {"email": "queue@example.test", "password": "local-test-password"}
    with TestClient(app) as client:
        client.post("/api/auth/register", json=credentials).raise_for_status()
        assert client.get("/api/health").status_code == 200
        response = client.get("/api/ready")
        assert response.status_code == 503 and "private queue failure" not in response.text
        grant = client.post("/api/grants", json={"name": "test", "tools": ["files.read"]}).json()
        provider = client.post("/api/providers", json={
            "name": "fixture", "base_url": url, "model": "fixture",
        }).json()
        created = client.post("/api/tasks", json={
            "title": "本机验证", "goal": "验证交付", "provider_id": provider["id"], "grant_id": grant["id"],
        })
        created.raise_for_status()
        path = "/api/tasks/" + created.json()["id"]
        recover = True
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            task = client.get(path).json()
            if task["status"] in {"completed", "blocked", "failed"}:
                break
            time.sleep(0.1)
        assert task["status"] == "completed", (task["status"], task.get("error"))
        assert calls == [("/v1/chat/completions", "fixture")] * 2
        assert task["tokens_reserved"] == 0 and task["tokens_used"] == 200
        assert task["artifacts"][0]["status"] == "verified"
        assert client.get("/api/ready").status_code == 200
        local = client.get("/api/metrics").json()["local_runtime"]
        assert local["ready"] and local["queues"]["hive"]["recoveries"] == 1
    assert all(q["state"] == "stopped" for q in runtime.queue_status()["queues"].values())
    with TestClient(create_app(tmp_path, run_workers=False)) as client:
        client.post("/api/auth/login", json=credentials).raise_for_status()
        assert client.get(path).json()["verified_artifact"] == task["verified_artifact"]
