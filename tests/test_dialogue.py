"""Real task leases, storage, membership and proofs. Providers are isolated fixtures."""

import io
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile
from test_model_routing import FixtureModel

from hive.api import create_app
from hive.auth import Auth
from hive.dialogue import preferences, runner, threads, view
from hive.dialogue.transport import Reply
from hive.provider import ProviderError
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError, NotFoundError
from hive.work_screen import WorkScreen


@pytest.fixture
def chat(environment):
    store, user, vault, grant, provider = environment
    rt = Runtime(store, vault, store.data_dir, FixtureModel())
    options = threads.OpenThread(provider_id=provider["id"], grant_id=grant["id"])
    room = threads.open_thread(store, user, options, "a")
    return rt, user, room["id"], options


def submit(rt, user, sid, key, prompt, mode="auto", files=(), **options):
    return threads.send(rt, user, sid, threads.Send(content=prompt, mode=mode, **options), key, files)[
        "turn_id"
    ]


async def run(rt, user, identifier):
    await rt.execute_turn(user, rt.claim(user, identifier))
    return rt.store.get("tasks", identifier, user)


def test_idempotency_member_boundary_and_budget(chat):
    rt, user, sid, options = chat
    store = rt.store
    peer, _ = Auth(store).register(
        "team@example.test", "isolated shared team", "Peer", invite_token=Auth(store).invite(user)
    )
    assert threads.open_thread(store, user, options, "a")["id"] == sid
    with ThreadPoolExecutor(max_workers=4) as pool:
        attempts = list(pool.map(lambda _: submit(rt, user, sid, "same", "Read this"), range(6)))
    assert len(set(attempts)) == 1
    with pytest.raises(ConflictError):
        submit(rt, user, sid, "same", "A different message")
    for f in (
        lambda: view.snapshot(store, peer, sid),
        lambda: view.cursor(store, peer, sid),
        lambda: submit(rt, peer, sid, "one", "Hi"),
        lambda: threads.control(rt, peer, attempts[0], "stop"),
    ):
        with pytest.raises((AccessError, NotFoundError)):
            f()
    assert not threads.directory(store, peer, 0)["sessions"]
    assert len(store.list("tasks", user)) == 1
    assert not WorkScreen(rt).current_tasks(user)
    store.mutate("grants", options.grant_id, user, lambda _: {"revoked": True})
    with pytest.raises(AccessError):
        submit(rt, user, sid, "two", "Hi")


@pytest.mark.asyncio
async def test_live_text_followup_preferences_and_forget(chat, monkeypatch):
    rt, user, sid, options = chat
    store = rt.store
    first = submit(rt, user, sid, "ask", "你可以读写本地文件吗")
    assert (await run(rt, user, first))["status"] == "completed"
    assert "隔离工作区" in view.snapshot(store, user, sid)["messages"][-1]["content"]
    assert not store.list("operations", user) and not store.list("reservations", user)
    preference = submit(rt, user, sid, "pref", "Remember that I prefer three bullet points")
    await run(rt, user, preference)
    hidden = submit(rt, user, sid, "sensitive", "Remember my password is secret123")
    await run(rt, user, hidden)
    assert "secret123" not in str(view.snapshot(store, user, sid))
    (memory,) = preferences.overview(store, user, 0)["items"]
    assert memory["content"] == "I prefer three bullet points"
    second = threads.open_thread(store, user, options, "b")["id"]
    calls = []

    async def stream(adapter, provider, key, messages, auto, publish, recheck):
        calls.append(messages)
        await publish("Partial")
        assert view.snapshot(store, user, second)["messages"][-1]["content"] == "Partial"
        return Reply("Partial reply", raw={"usage": {"prompt_tokens": 20, "completion_tokens": 4}})

    monkeypatch.setattr(runner, "generate", stream)
    answer = submit(rt, user, second, "direct", "What do I prefer?", "direct")
    high = view.cursor(store, user, second)
    result = await run(rt, user, answer)
    assert result["status"] == "completed" and result["tokens_used"] == 24
    assert "three bullet points" in str(calls[0]) and "本地文件" not in str(calls[0])
    assert view.cursor(store, user, second) > high
    assert len(store.list("model_call_receipts", user)) == 1
    assert rt.model_router.usage(user, 10, 0)[0]["tokens"] == 24
    preferences.edit(store, user, memory["id"], memory["version"])
    with pytest.raises(AccessError):
        preferences.edit(store, user, memory["id"], memory["version"], "Restore")
    assert not preferences.overview(store, user, 0)["items"]
    for i in range(2):
        follow = submit(rt, user, second, "more-" + str(i), "Keep it short, explain again")
        await run(rt, user, follow)
    assert "Partial reply" in str(calls[1]) and "three bullet points" not in str(calls[1])
    assert preferences.overview(store, user, 0)["suggestions"][0]["count"] == 2


@pytest.mark.asyncio
async def test_auto_handoff_on_same_budget_produces_verified_reply(chat, monkeypatch):
    rt, user, sid, _options = chat
    store = rt.store

    async def delegate(*args):
        return Reply(delegate=True, raw={"usage": {"prompt_tokens": 4, "completion_tokens": 2}})

    monkeypatch.setattr(runner, "generate", delegate)
    job = submit(rt, user, sid, "work", "Calculate the answer", token_budget=200000)
    task = await run(rt, user, job)
    assert task["status"] == "queued" and task["chat_phase"] == "work" and task["tokens_used"] == 6
    assert list(WorkScreen(rt).current_tasks(user)) == [job]
    assert view.snapshot(store, user, sid)["messages"][-1]["status"] == "waiting_task"
    await run(rt, user, job)
    verifier = next(t for t in store.list("tasks", user) if t.get("is_verifier"))
    assert not view.snapshot(store, user, sid)["messages"][-1]["content"]
    await run(rt, user, verifier["id"])
    rt.maintenance()
    reply = view.snapshot(store, user, sid)["messages"][-1]
    assert reply["status"] == "completed" and "42" in reply["content"]
    assert reply["swarm"]["done"] == 1 and reply["swarm"]["workers"][0]["review"]
    assert store.get("tasks", job, user)["tokens_used"] == 206
    assert len(store.list("tasks", user)) == 2
    assert len(store.list("reservations", user, task_id=job)) == 3


@pytest.mark.asyncio
async def test_rejection_resume_and_stop_fence(chat, monkeypatch):
    rt, user, sid, _ = chat

    async def rejected(*args):
        raise ProviderError("private-gateway-error", status_code=429)

    monkeypatch.setattr(runner, "generate", rejected)
    job = submit(rt, user, sid, "reject", "Test rate")
    result = await run(rt, user, job)
    assert result["status"] == "blocked" and result["tokens_used"] == 0
    reply = view.snapshot(rt.store, user, sid)["messages"][-1]
    assert "429" in reply["error"] and "private-gateway-error" not in str(reply)
    threads.control(rt, user, job, "resume")

    async def stop(adapter, provider, key, messages, auto, publish, recheck):
        threads.control(rt, user, job, "stop")
        await publish("must not appear")
        return Reply("must not appear")

    monkeypatch.setattr(runner, "generate", stop)
    result = await run(rt, user, job)
    assert result["status"] == "paused"
    assert "must not appear" not in str(view.snapshot(rt.store, user, sid))
    assert result["tokens_reserved"] == 0


def test_files_are_atomic_and_private(chat):
    rt, user, sid, _ = chat

    def receive(raw, name="quote.txt"):
        return submit(
            rt, user, sid, "upload", "Analyze the file", files=[UploadFile(io.BytesIO(raw), filename=name)]
        )

    job = receive(b"sample")
    assert receive(b"sample") == job
    with pytest.raises(ConflictError):
        receive(b"replaced")
    with pytest.raises(ValueError):
        receive(b"test", "../invalid")
    materials = rt.store.list("materials", user, task_id=job)
    assert (
        len(materials) == 1 and rt.tools.materials.path(user, materials[0]["id"])[1].read_bytes() == b"sample"
    )
    assert len(list((rt.store.data_dir / "materials").rglob("quote.txt"))) == 1
    assert rt.store.get("tasks", job, user)["chat_phase"] == "work"
    assert view.snapshot(rt.store, user, sid)["messages"][0]["attachment_count"] == 1


def test_authenticated_http_and_expected_actor(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        assert client.get("/api/chat").status_code == 401
        client.post(
            "/api/auth/register", json={"email": "tester@example.test", "password": "isolated account"}
        ).raise_for_status()
        viewer = client.get("/api/auth/me").json()["user_id"]
        assert client.get("/api/chat", headers={"X-Expected-User-Id": "other"}).status_code == 409
        user = app.state.store.principal(viewer)
        provider = app.state.store.create(
            "providers", {"name": "sample", "model": "demo", "api_key": "hidden"}, user
        )
        grant = app.state.store.create("grants", {"name": "Read", "tools": ["files.read"]}, user)
        command = {"provider_id": provider["id"], "grant_id": grant["id"]}
        assert "hidden" not in client.get("/api/chat").text
        headers = {"Idempotency-Key": "first", "Origin": "http://testserver"}
        assert (
            client.post(
                "/api/chat/sessions", headers={**headers, "Origin": "https://other.invalid"}, json=command
            ).status_code
            == 403
        )
        sid = client.post("/api/chat/sessions", headers=headers, json=command).raise_for_status().json()["id"]
        base = "/api/chat/sessions/" + sid
        body = {
            "content": "help",
            "token_budget": 12000,
            "cost_budget": {"currency": "USD", "amount": "0.07"},
        }
        job = client.post(base + "/turns", headers=headers, json=body).raise_for_status().json()["turn_id"]
        assert client.get("/api/tasks/" + job + "/budget").json()["cost"]["remaining"] == "0.07"
        assert client.get(base).json()["messages"][0]["content"] == "help"
