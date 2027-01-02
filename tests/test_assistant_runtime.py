"""Real persistence, tool effects, stream delivery and execution fencing."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from test_assistant_service import assistant as _assistant_fixture

from hive.api import create_app
from hive.assistant.worker import AssistantRunner
from hive.store import ConflictError

assistant = _assistant_fixture


class FixtureGateway:
    def __init__(self, *, tool=False, pause=None):
        self.tool = tool
        self.pause = pause
        self.calls = []

    async def stream(self, principal, task, provider, messages, tools, **kwargs):
        self.calls.append(messages)
        if self.tool and messages[-1]["role"] != "tool":
            alias = next(
                t["function"]["name"] for t in tools if t["function"]["description"].endswith("[files.write]")
            )
            yield {"type": "text_delta", "text": "正在保存文件。\n"}
            yield {
                "type": "tool_call",
                "id": "save-file",
                "name": alias,
                "arguments": {"path": "report.txt", "content": "实际文件内容"},
            }
            yield {"type": "done", "finish_reason": "tool_calls"}
        else:
            yield {"type": "text_delta", "text": "第一段"}
            if self.pause:
                await self.pause.wait()
            yield {"type": "text_delta", "text": "，执行完成。"}
            yield {"type": "done", "finish_reason": "stop"}


@pytest.mark.asyncio
async def test_actual_tool_receipt_and_stream_produce_durable_output(assistant):
    service, store, runtime, user, _, _, _, session, _, _ = assistant
    submitted = service.submit_turn(user, session["id"], {"content": "保存报告"}, "real-tool")
    runner = AssistantRunner(service)
    runner.gateway = FixtureGateway(tool=True)
    turn, task = service.claim(user, submitted["turn"]["id"], runner.worker_id)
    await runner.execute(user, turn, task)
    assert service.get_turn(user, turn["id"])["status"] == "completed"
    assert runtime.tools.scoped_path(task, "report.txt").read_text(encoding="utf-8") == "实际文件内容"
    operations = store.list("operations", user, task_id=task["id"])
    assert len(operations) == 1 and operations[0]["status"] == "completed"
    detail = service.detail(user, session["id"])
    assert detail["messages"][-1]["content"] == "正在保存文件。\n第一段，执行完成。"
    assert detail["artifacts"][0]["status"] == "produced"
    events = service.events(user, session["id"])["items"]
    assert any(e["event_type"] == "assistant.tool_completed" for e in events)
    assert len(runner.gateway.calls) == 2


@pytest.mark.asyncio
async def test_stop_fences_new_deltas_before_the_provider_finishes(assistant):
    service, _, _, user, _, _, _, session, _, _ = assistant
    submitted = service.submit_turn(user, session["id"], {"content": "长回复"}, "stop")
    runner = AssistantRunner(service)
    pause = asyncio.Event()
    runner.gateway = FixtureGateway(pause=pause)
    turn, task = service.claim(user, submitted["turn"]["id"], runner.worker_id)
    execution = asyncio.create_task(runner.execute(user, turn, task))
    for _ in range(40):
        if service.detail(user, session["id"])["messages"][-1]["content"]:
            break
        await asyncio.sleep(0.01)
    service.stop(user, turn["id"], "停止当前回复")
    pause.set()
    await execution
    detail = service.detail(user, session["id"])
    assert detail["messages"][-1]["content"] == "第一段"
    assert detail["turns"][-1]["status"] == "stopped"


def test_claim_is_exclusive_and_resume_immediately_retires_old_generation(assistant):
    service, _, _, user, _, _, _, session, _, _ = assistant
    submitted = service.submit_turn(user, session["id"], {"content": "并发提交"}, "claim")

    def claim(name):
        try:
            return service.claim(user, submitted["turn"]["id"], name)
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ["worker-one", "worker-two"]))
    assert sum(result is not None for result in results) == 1
    old, _ = next(result for result in results if result)
    service.stop(user, old["id"], "停止")
    resumed = service.resume(user, old["id"])
    assert resumed["generation"] > old["generation"]
    with pytest.raises(ConflictError):
        service.append_text(user, old["id"], "旧工蜂内容", generation=old["generation"])


@pytest.mark.asyncio
async def test_task_mode_creates_one_real_background_task(assistant):
    service, store, _, user, _, _, _, session, _, _ = assistant
    submitted = service.submit_turn(
        user, session["id"], {"content": "研究并交付有证据的报告", "mode": "task"}, "background"
    )
    runner = AssistantRunner(service)
    turn, task = service.claim(user, submitted["turn"]["id"], runner.worker_id)
    await runner.execute(user, turn, task)
    saved = service.get_turn(user, turn["id"])
    assert saved["status"] == "waiting_task"
    actual = store.get("tasks", saved["delegated_task_id"], user)
    assert actual["status"] == "queued" and actual["assistant_session_id"] == session["id"]
    service.stop(user, turn["id"], "仅停止回复", stop_task=False)
    assert store.get("tasks", actual["id"], user)["status"] == "queued"


@pytest.mark.asyncio
async def test_revoked_reference_hides_transcript_events_and_generic_task_outputs(assistant):
    from hive.store import AccessError

    service, store, _, user, _, _, profile, session, _, _ = assistant
    memory = service.features.create_memory(
        user,
        {
            "assistant_id": profile["id"],
            "session_id": session["id"],
            "content": "仅在授权内使用的经验",
            "source": {"kind": "manual"},
        },
    )
    submitted = service.submit_turn(user, session["id"], {"content": "使用经验"}, "provenance")
    runner = AssistantRunner(service)
    runner.gateway = FixtureGateway()
    turn, task = service.claim(user, submitted["turn"]["id"], runner.worker_id)
    await runner.execute(user, turn, task)
    assert service.detail(user, session["id"])["messages"][-1]["status"] == "completed"
    service.features.delete_memory(user, memory["id"], memory["version"])
    detail = service.detail(user, session["id"])
    assert detail["messages"][-1]["status"] == "restricted"
    assert not detail["artifacts"]
    with pytest.raises(AccessError):
        store.get("tasks", task["id"], user)
    events = service.events(user, session["id"])["items"]
    assert not any(e["event_type"] == "assistant.text_delta" for e in events)
    assert any(e["event_type"] == "assistant.content_restricted" for e in events)


def test_real_http_cookie_origin_and_private_session_contract(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        assert client.get("/api/platform/v1/ai/workspace").status_code == 401
        registered = client.post(
            "/api/auth/register",
            json={
                "email": "http-assistant@test.example",
                "password": "assistant HTTP password",
                "name": "HTTP 用户",
            },
        )
        assert registered.status_code == 200
        origin = {"Origin": "http://testserver"}
        provider = client.post("/api/providers", json={"name": "测试模型", "model": "fixture"}).json()
        grant = client.post("/api/grants", json={"name": "测试授权"}).json()
        body = {"name": "工作助理", "provider_id": provider["id"], "grant_id": grant["id"]}
        assert (
            client.post(
                "/api/platform/v1/ai/assistants", json=body, headers={"Origin": "https://other.example"}
            ).status_code
            == 403
        )
        profile = client.post("/api/platform/v1/ai/assistants", json=body, headers=origin)
        assert profile.status_code == 201, profile.text
        session = client.post(
            "/api/platform/v1/ai/sessions", json={"assistant_id": profile.json()["id"]}, headers=origin
        ).json()
        turn = client.post(
            f"/api/platform/v1/ai/sessions/{session['id']}/turns",
            json={"content": "你好"},
            headers={**origin, "Idempotency-Key": "http-turn"},
        )
        assert turn.status_code == 202, turn.text
        detail = client.get(f"/api/platform/v1/ai/sessions/{session['id']}")
        assert detail.status_code == 200 and len(detail.json()["messages"]) == 2
        assert detail.json()["event_cursor"] >= turn.json()["event_cursor"]
