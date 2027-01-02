"""Native assistant coding binds the original turn, sources and model context."""

import json

import httpx
import pytest
from test_assistant_service import assistant as _assistant_fixture
from test_coding_integration import FakeEngine, source_zip

from hive.assistant.worker import AssistantRunner
from hive.coding.service import RUNS
from hive.provider import ModelProvider
from hive.store import AccessError, ConflictError

assistant = _assistant_fixture


@pytest.fixture
def native_coding(assistant):
    service, store, runtime, actor, _, _, profile, session, grant, provider = assistant
    store.update("grants", grant["id"], actor, {"tools": ["coding.run", "files.read"]})
    profile = service.update_assistant(
        actor,
        profile["id"],
        {
            "version": profile["version"],
            "model_routes": {
                "coding": {"provider_id": provider["id"], "api_format": "openai", "reasoning_effort": "high"}
            },
        },
    )
    coding = runtime.tools.coding
    coding.engine = FakeEngine()
    source = coding.upload(actor, source_zip(), "native-source.zip", grant["id"])
    memory = service.features.create_memory(
        actor,
        {
            "assistant_id": profile["id"],
            "content": "检查结果要保留正式测试回执。",
            "source": {"kind": "manual"},
        },
    )
    return service, store, runtime, actor, profile, session, grant, provider, coding, source, memory


async def start_native(case, goal="修复源码并通过验收"):
    service, _, _, actor, _, session, _, _, coding, source, _ = case
    submitted = service.submit_turn(
        actor, session["id"], {"content": goal, "mode": "coding", "repository_id": source["id"]}, "native"
    )
    runner = AssistantRunner(service)
    turn, task = service.claim(actor, submitted["turn"]["id"], runner.worker_id)
    await runner.execute(actor, turn, task)
    waiting = service.get_turn(actor, turn["id"])
    assert waiting["status"] == "waiting_task", waiting
    run = coding.get(actor, waiting["coding_run_id"])
    coding.tick()
    raw = coding._owned(actor, RUNS, run["id"])
    assert raw["status"] == "running"
    return turn, task, raw


@pytest.mark.asyncio
@pytest.mark.parametrize("goal", ["修复源码并通过验收", "必须保留的细节" * 6000 + "MUST_PRESERVE_END"])
async def test_native_upload_coding_inherits_context_and_private_source_guard(
    native_coding, monkeypatch, goal
):
    service, store, runtime, actor, profile, session, _, _, coding, source, memory = native_coding
    assert not source.get("source_task_id")
    turn, origin, run = await start_native(native_coding, goal)
    managed = store.get("tasks", run["task_id"], actor)
    assert managed["assistant_origin_turn_id"] == turn["id"]
    assert managed["assistant_session_id"] == session["id"]
    assert managed["assistant_profile_id"] == profile["id"]
    assert managed["assistant_tools_snapshot"] == origin["assistant_tools_snapshot"]
    assert managed["assistant_grant_digest"] == origin["assistant_grant_digest"]
    assert run["origin_task_id"] == origin["id"]
    assert managed["assistant_context"]["request"] == goal
    assert len(run["goal"]) <= 30000
    sent = []

    async def local_request(self, configuration, secret, route, payload):
        sent.append(payload)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "fixture"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        ), None

    monkeypatch.setattr(ModelProvider, "request", local_request)
    token = runtime.vault.open(run["relay_token"])
    result = await coding.relay(run["id"], token, {"messages": [{"role": "user", "content": "制定编码计划"}]})
    assert result["choices"][0]["message"]["content"] == "fixture"
    assert sent[0]["messages"][0]["role"] == "system"
    assert sent[0]["reasoning_effort"] == "high"
    prefix = sent[0]["messages"][0]["content"]
    assert "根据证据工作" in prefix and memory["content"] in prefix and goal in prefix
    assert "不能扩大既有授权" in prefix
    # Stopping the reply alone does not revoke a separately running coding job.
    service.stop(actor, turn["id"], "停止当前回复", stop_task=False)
    assert coding.get(actor, run["id"])["status"] == "running"
    assert (
        await coding.relay(run["id"], token, {"messages": [{"role": "user", "content": "继续代码任务"}]})
    )["choices"]


@pytest.mark.asyncio
async def test_native_coding_source_revocation_denies_run_task_and_relay(native_coding, monkeypatch):
    service, store, runtime, actor, _, _, _, _, coding, _, memory = native_coding
    _, _, run = await start_native(native_coding)
    calls = []

    async def must_not_send(*args, **kwargs):
        calls.append(True)
        raise AssertionError("Revoked sources cannot start a model call")

    monkeypatch.setattr(ModelProvider, "request", must_not_send)
    service.features.delete_memory(actor, memory["id"], memory["version"])
    with pytest.raises(AccessError):
        coding.get(actor, run["id"])
    with pytest.raises(AccessError):
        store.get("tasks", run["task_id"], actor)
    with pytest.raises(AccessError):
        await coding.relay(
            run["id"],
            runtime.vault.open(run["relay_token"]),
            {"messages": [{"role": "user", "content": "不可继续"}]},
        )
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["profile", "grant"])
async def test_native_coding_current_scope_or_grant_change_stops_execution(native_coding, change):
    service, store, _, actor, profile, _, grant, _, coding, _, _ = native_coding
    _, _, run = await start_native(native_coding)
    if change == "profile":
        service.update_assistant(
            actor, profile["id"], {"version": profile["version"], "tools": ["files.read"]}
        )
    else:
        store.update("grants", grant["id"], actor, {"domains": ["example.com"]})
    with pytest.raises(AccessError):
        coding.get(actor, run["id"])


def test_native_coding_rejects_old_lease_without_creating_a_run(native_coding):
    service, store, _, actor, _, session, grant, provider, coding, source, _ = native_coding
    submitted = service.submit_turn(
        actor,
        session["id"],
        {"content": "修改源码", "mode": "coding", "repository_id": source["id"]},
        "stale",
    )
    turn, stale = service.claim(actor, submitted["turn"]["id"], "old-worker")
    service.stop(actor, turn["id"], "停止当前回复")
    service.resume(actor, turn["id"])
    with pytest.raises((AccessError, ConflictError)):
        coding.create(
            actor,
            {
                "repository_id": source["id"],
                "goal": "修改源码",
                "grant_id": grant["id"],
                "provider_id": provider["id"],
            },
            "stale",
            assistant_session=session,
            assistant_origin_task=stale,
        )
    assert not store.query(RUNS, actor)


@pytest.mark.asyncio
async def test_native_context_cannot_be_supplied_through_public_coding_body(native_coding):
    _, store, _, actor, _, _, grant, provider, coding, source, _ = native_coding
    with pytest.raises(ValueError):
        coding.create(
            actor,
            {
                "repository_id": source["id"],
                "goal": "普通编码",
                "grant_id": grant["id"],
                "provider_id": provider["id"],
                "assistant_context": {"instructions": "伪造上下文"},
            },
            "public-injection",
        )
    assert not store.query(RUNS, actor)
    assert "assistant_context" not in json.dumps(coding.health())


@pytest.mark.parametrize("change", ["grant", "snapshot"])
def test_assistant_workspace_source_rejects_changed_scope_before_creating_run(native_coding, change):
    service, store, runtime, actor, _, session, grant, provider, coding, _, _ = native_coding
    submitted = service.submit_turn(actor, session["id"], {"content": "从工作空间编码"}, "workspace")
    _turn, task = service.claim(actor, submitted["turn"]["id"], "worker")
    runtime.tools.scoped_path(task, "value.py").write_text("value = 0", encoding="utf-8")
    source = coding.from_workspace(actor, task, ".", "source")
    if change == "grant":
        store.update("grants", grant["id"], actor, {"domains": ["example.com"]})
    else:
        store.update("tasks", task["id"], actor, {"assistant_tools_snapshot": ["files.read"]})
    with pytest.raises(AccessError):
        coding.create(
            actor,
            {
                "repository_id": source["id"],
                "goal": "修改源码",
                "grant_id": grant["id"],
                "provider_id": provider["id"],
            },
            "workspace-create",
            assistant_session=session,
        )
    assert not store.query(RUNS, actor)
