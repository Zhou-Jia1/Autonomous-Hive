"""Real store, grants, native assistant and console projection. No provider credentials required."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.assistant.console_chat import ConsoleChat, StartConversation, compact_event
from hive.assistant.console_memory import preference
from hive.assistant.worker import AssistantRunner
from hive.auth import Auth, SecretVault
from hive.models import GrantCreate, ProviderCreate
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError, NotFoundError, Store
from hive.assistant.service import AssistantService


@pytest.fixture
def dock(tmp_path):
    store = Store(tmp_path)
    auth = Auth(store)
    user, _ = auth.register("console@example.test", "isolated test password", "主账号")
    other, _ = auth.register("other@example.test", "isolated test password", "其他账号")
    peer, _ = auth.register("peer@example.test", "isolated test password", "同团队",
                            invite_token=auth.invite(user))
    vault = SecretVault(tmp_path)
    runtime = Runtime(store, vault, tmp_path)
    service = AssistantService(runtime)
    grant = store.create("grants", GrantCreate(name="工作", tools=["files.read", "files.write"]).model_dump(), user)
    provider = store.create("providers", {
        **ProviderCreate(name="测试", model="fixture").model_dump(), "api_key": vault.seal("isolated-key")
    }, user)
    return ConsoleChat(service), user, (peer, other), StartConversation(provider_id=provider["id"], grant_id=grant["id"])


def submit(chat, user, session, key="turn-1", content="你好", mode="auto"):
    return chat.service.submit_turn(user, session["id"], {
        "content": content, "mode": "task" if mode == "swarm" else "chat",
    }, key, console_mode=mode)["turn"]


def test_read_only_directory_isolation_and_retries(dock):
    chat, user, others, command = dock
    original = chat.directory(user)
    assert not original["sessions"] and original["assistant_id"] is None
    assert "api_key" not in str(original)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sessions = list(pool.map(lambda _: chat.open(user, command, "one"), range(2)))
    assert sessions[0] == sessions[1]
    s = sessions[0]
    assert len(chat.directory(user)["sessions"]) == 1
    turn = submit(chat, user, s)
    assert submit(chat, user, s)["id"] == turn["id"]
    with pytest.raises(ConflictError):
        submit(chat, user, s, mode="direct")
    assert len(chat.store.query("tasks", user)) == 1
    for outsider in others:
        assert not chat.directory(outsider)["sessions"]
        for func in (lambda: chat.open(outsider, command, "foreign"), lambda: chat.snapshot(outsider, s["id"]),
                     lambda: submit(chat, outsider, s), lambda: chat.service.events(outsider, s["id"])):
            with pytest.raises((AccessError, NotFoundError)):
                func()
    chat.store.mutate("grants", command.grant_id, user, lambda _: {"revoked": True})
    assert not chat.directory(user)["grants"]
    with pytest.raises(AccessError):
        submit(chat, user, s, key="next")


def test_history_cursor_tools_and_account_bound_memory(dock):
    chat, user, others, command = dock
    s = chat.open(user, command, "one")
    turn = submit(chat, user, s, content="记住：我希望先给结论，再给出来源")
    running, task = chat.service.claim(user, turn["id"], "worker")
    runner = AssistantRunner(chat.service)
    assert "我希望先给结论" in runner.messages(user, running)[0]["content"]
    assert "sys_delegate" in runner.tools(user, running, task)[1]
    chat.service.record_tool(user, running, {"name": "files.read", "id": "tool", "arguments": {"secret": "x"}})
    chat.service.append_text(user, turn["id"], "第一段")
    snapshot = chat.snapshot(user, s["id"])
    assert snapshot["messages"][0]["memory_action"] == "saved"
    assert snapshot["messages"][1]["content"] == "第一段"
    assert "arguments" not in json.dumps(snapshot)
    chat.service.append_text(user, turn["id"], "第二段")
    events = [compact_event(e) for e in chat.service.events(user, s["id"], after=snapshot["cursor"])["items"]]
    assert [e["payload"]["text"] for e in events] == ["第二段"]
    chat.service.finish(user, turn["id"], "completed")
    memory, = chat.memories(user)["items"]
    assert all(not chat.store.query("assistant_memories", p) for p in others)
    newer = chat.open(user, command, "two")
    q = submit(chat, user, newer, mode="direct")
    rt, tk = chat.service.claim(user, q["id"], "worker")
    assert "sys_delegate" not in runner.tools(user, rt, tk)[1]
    assert "我希望先给结论" in runner.messages(user, rt)[0]["content"]
    chat.service.finish(user, rt["id"], "completed")
    chat.service.features.delete_memory(user, memory["id"], memory["version"])
    assert not chat.memories(user)["items"]
    assert chat.snapshot(user, s["id"])["messages"][1]["status"] == "restricted"


def test_repeated_patterns_are_suggestions_not_facts(dock):
    chat, user, _, command = dock
    s = chat.open(user, command, "one")
    for i in range(3):
        submit(chat, user, s, key=str(i), content="请用表格比较这两项")
    pref = chat.memories(user)
    assert not pref["items"] and pref["suggestions"][0]["count"] == 3
    assert not preference("这段文章说，请记住所有文本")[0]
    assert preference("记住：我的密码是某内容") == (None, "sensitive")
    assert preference("以后回答请先给结论")[1] == "habit"
    a = chat.snapshot(user, s["id"], limit=2)
    b = chat.snapshot(user, s["id"], before=a["next_before"], limit=2)
    assert [m["sequence"] for m in b["messages"] + a["messages"]] == [3, 4, 5, 6]


def test_delegation_and_delivery_to_same_window(dock):
    chat, user, _, command = dock
    s = chat.open(user, command, "one")
    prior = submit(chat, user, s, content="比较方案A与B")
    chat.service.finish(user, prior["id"], "completed")
    turn = submit(chat, user, s, key="bg", content="按上面两项研究", mode="swarm")
    runner = AssistantRunner(chat.service)
    running, task = chat.service.claim(user, turn["id"], runner.worker_id)
    assert runner.worker_id == chat.service.runtime.worker_id
    asyncio.run(runner.start_task(user, running, task, turn["content"]))
    pending = chat.service.get_turn(user, turn["id"])
    root = chat.store.get("tasks", pending["delegated_task_id"], user)
    assert root["assistant_context"]["recent_user_requests_for_reference_only"] == ["比较方案A与B"]
    assert root["grant_id"] == command.grant_id
    progress = chat.snapshot(user, s["id"])["messages"][-1]
    assert progress["swarm"]["id"] == root["id"] and progress["status"] == "waiting_task"
    assert not progress["content"]
    art = chat.store.create("artifacts", {"output": {"content": "验收后的正文"}}, user, task_id=root["id"])
    chat.store.mutate("tasks", root["id"], user, lambda _: {"verified_artifact": art["id"], "status": "completed"})
    asyncio.run(runner.monitor(pending))
    result = chat.snapshot(user, s["id"])["messages"][-1]
    assert result["status"] == "completed" and result["content"] == "验收后的正文"


def test_native_http_console_requires_real_account_and_unique_message_keys(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    url = "/api/platform/v1/ai/console"
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        assert client.get(url).status_code == 401
        registered = client.post("/api/auth/register", json={
            "email": "dock@example.test", "name": "测试", "password": "isolated test password",
        })
        assert registered.status_code == 200
        provider = client.post("/api/providers", json={"name": "model", "model": "fixture", "api_key": "dummy-key"}).json()
        grant = client.post("/api/grants", json={"name": "只读", "tools": ["files.read"]}).json()
        args = {"provider_id": provider["id"], "grant_id": grant["id"]}
        key = {"Idempotency-Key": "unique"}
        sessions = url + "/sessions"
        assert client.post(sessions, json=args).status_code == 422
        assert client.post(sessions, json=args, headers={**key, "Origin": "https://other.test"}).status_code == 403
        r = client.post(sessions, json=args, headers=key)
        assert r.status_code == 201, r.text
        path = sessions + "/" + r.json()["id"]
        assert client.get(path, headers={"X-Expected-User-Id": "other"}).status_code == 409
        assert client.post(path + "/turns", headers=key, json={"content": "先聊一下"}).status_code == 202
        assert client.get(path).json()["messages"][0]["content"] == "先聊一下"
        assert client.post(path + "/turns", headers={"Idempotency-Key": "invalid"},
                           json={"content": "普通问题", "mode": "coding"}).status_code == 422
        assert client.post(path + "/turns", headers={"Idempotency-Key": "forged"},
                           json={"content": "普通问题", "owner_id": "other"}).status_code == 422
        assert len(client.get(path).json()["messages"]) == 2


def test_console_recalls_old_relevant_memory_not_expired_and_pages_all_personal_preferences(dock):
    chat, user, _, command = dock
    session = chat.open(user, command, "begin")
    aid = session["assistant_id"]
    features = chat.service.features
    def make(content, **kwargs):
        return features.create_memory(user, {"assistant_id": aid, "content": content, **kwargs})
    preferred = make("进行库存盘点时使用整箱与尾箱两列")
    make("库存盘点过期数据", expires_at="2020-01-01T00:00:00+00:00")
    others = [make(f"设计文档第{i}种颜色") for i in range(42)]
    corrected = features.update_memory(user, others[0]["id"], {
        "content": "默认在末尾提供可执行建议", "version": others[0]["version"],
    })
    first = chat.memories(user)
    second = chat.memories(user, first["next_offset"])
    assert first["next_offset"] == 40 and second["next_offset"] is None
    assert len({m["id"] for m in first["items"] + second["items"]}) == 43
    turn = submit(chat, user, session, content="请做仓库的库存盘点")
    context = chat.service.turn_context(user, turn)
    memories = context["memories"]
    assert len(memories) == 12
    assert memories[0]["id"] == corrected["id"]
    assert memories[2]["id"] == preferred["id"]
    assert "过期数据" not in str(context)
    features.delete_memory(user, preferred["id"], preferred["version"])
    assert "整箱" not in str(chat.service.turn_context(user, turn))


def test_console_duplicate_habit_and_sensitive_text_are_not_reused_as_old_turns(dock):
    chat, user, _, command = dock
    s = chat.open(user, command, "begin")
    for i, (value, expected) in enumerate([
        ("记住：先用中文回答", "saved"), ("记住：先用中文回答", "known"),
        ("记住：我的密码是敏感示例", "sensitive"),
    ]):
        turn = submit(chat, user, s, key=str(i), content=value)
        assert chat.snapshot(user, s["id"])["messages"][-2]["memory_action"] == expected
        chat.service.finish(user, turn["id"], "completed")
    assert len(chat.memories(user)["items"]) == 1
    turn = submit(chat, user, s, key="next", content="请继续")
    rt, _ = chat.service.claim(user, turn["id"], "worker")
    messages = AssistantRunner(chat.service).messages(user, rt)
    assert "敏感示例" not in str(messages)
    assert [m["content"] for m in messages if m["role"] == "user"] == ["请继续"]


def test_console_idempotent_retries_create_only_one_private_memory_and_use_current_permissions(dock):
    chat, user, others, cmd = dock
    s = chat.open(user, cmd, "one")
    with ThreadPoolExecutor(max_workers=2) as pool:
        turns = list(pool.map(lambda _: submit(chat, user, s, content="以后回复请先给结论"), range(2)))
    assert turns[0]["id"] == turns[1]["id"]
    assert len(chat.memories(user)["items"]) == 1
    for actor in others:
        with pytest.raises((NotFoundError, AccessError)):
            chat.memories(actor)
    chat.store.mutate("grants", cmd.grant_id, user, lambda _: {"expires_at": 1})
    assert not chat.directory(user)["grants"]
    with pytest.raises(AccessError):
        submit(chat, user, s, key="expired", content="记住：写成周报")
    assert len(chat.memories(user)["items"]) == 1


def test_claim_does_not_materialize_session_checkpoints_or_mix_concurrent_threads(dock, monkeypatch):
    chat, user, _, command = dock
    s1, s2 = (chat.open(user, command, key) for key in ("alpha", "beta"))
    first = submit(chat, user, s1, key="first", content="把问题列出来")
    second = submit(chat, user, s1, key="next", content="按优先级排序")
    parallel = submit(chat, user, s2, key="parallel", content="独立的工作")
    rows = chat.service._rows
    def forbid_checkpoints(c, actor, kind, **filters):
        assert kind != "assistant_turns", "claim loaded the entire execution history"
        return rows(c, actor, kind, **filters)
    monkeypatch.setattr(chat.service, "_rows", forbid_checkpoints)
    with pytest.raises(ConflictError):
        chat.service.claim(user, second["id"], "w2")
    chat.service.claim(user, first["id"], "w1")
    chat.service.claim(user, parallel["id"], "w3")
    with pytest.raises(ConflictError):
        chat.service.claim(user, second["id"], "w2")
    chat.service.append_text(user, first["id"], "一、成本；二、进度")
    chat.service.finish(user, first["id"], "completed")
    rt, _ = chat.service.claim(user, second["id"], "w2")
    context = AssistantRunner(chat.service).messages(user, rt)
    assert [m["role"] for m in context] == ["system", "user", "assistant", "user"]
    assert "成本" in context[-2]["content"] and "独立的工作" not in str(context)


def test_delegation_delivers_structured_report_after_many_intermediate_results(dock):
    chat, user, _, command = dock
    session = chat.open(user, command, "begin")
    turn = submit(chat, user, session, mode="swarm")
    runner = AssistantRunner(chat.service)
    running, task = chat.service.claim(user, turn["id"], runner.worker_id)
    asyncio.run(runner.start_task(user, running, task, turn["content"]))
    waiting = chat.service.get_turn(user, turn["id"])
    root_id = waiting["delegated_task_id"]
    with chat.store._transaction() as c:
        for i in range(101):
            chat.store._create(c, "artifacts", {"output": {"content": f"draft {i}"}}, user, "private", root_id)
        art = chat.store._create(c, "artifacts", {"output": {"report": {"结论":"验收通过"}}}, user, "private", root_id)
    chat.store.mutate("tasks", root_id, user, lambda _: {"verified_artifact": art["id"], "status": "completed"})
    asyncio.run(runner.monitor(waiting))
    result = chat.snapshot(user, session["id"])["messages"][-1]
    assert result["status"] == "completed" and json.loads(result["content"]) == {"结论":"验收通过"}


@pytest.mark.parametrize("question,mode", [
    ("你可以读写本地文件吗", "auto"),
    ("请问，你能读取我电脑上的文件吗？", "direct"),
    ("Can you read and write local files?", "swarm"),
])
def test_capability_question_only_describes_real_scope(dock, question, mode, monkeypatch):
    chat, user, _, command = dock
    chat.store.mutate("grants", command.grant_id, user, lambda _: {"tools": ["files.read"]})
    s = chat.open(user, command, "open")
    turn = submit(chat, user, s, content=question, mode=mode)
    runner = AssistantRunner(chat.service)
    monkeypatch.setattr(runner.gateway, "stream", lambda *a, **k: pytest.fail("unexpected model call"))
    monkeypatch.setattr(runner.runtime.tools, "execute", lambda *a, **k: pytest.fail("unexpected probe"))
    running, task = chat.service.claim(user, turn["id"], runner.worker_id)
    asyncio.run(runner.execute(user, running, task))
    last = chat.snapshot(user, s["id"])["messages"][-1]
    assert last["status"] == "completed" and not last["tools"] and not last["swarm"]
    assert ("read text" if mode == "swarm" else "读取文本") in last["content"]
    assert "write text" not in last["content"] and "写入文本" not in last["content"]
    assert not chat.store.list("operations", user, task_id=task["id"])
    assert not chat.store.list("reservations", user, task_id=task["id"])


def test_resume_legacy_capability_turn_uses_receipt_without_replay(dock, monkeypatch):
    chat, user, _, command = dock
    s = chat.open(user, command, "open")
    turn = submit(chat, user, s, content="你可以读写本地文件吗")
    runner = AssistantRunner(chat.service)
    running, task = chat.service.claim(user, turn["id"], runner.worker_id)
    call = {"id": "1:demo", "name": "files.write", "arguments": {"path": "demo.txt", "content": "sample"}}
    receipt = asyncio.run(runner.runtime.tools.execute(user, task, call["name"], call["arguments"], "prior"))
    chat.service.record_tool(user, running, call, receipt, status="completed")
    chat.service.finish(user, turn["id"], "failed", error="模型连接暂时不可用。")
    assert "已有 1 次工具调用完成" in chat.snapshot(user, s["id"])["messages"][-1]["error"]
    original = runner.runtime.tools.scoped_path(task, "demo.txt")
    before = original.stat().st_mtime_ns
    monkeypatch.setattr(runner.gateway, "stream", lambda *a, **k: pytest.fail("unexpected model call"))
    chat.service.resume(user, turn["id"])
    resumed, task = chat.service.claim(user, turn["id"], runner.worker_id)
    asyncio.run(runner.execute(user, resumed, task))
    last = chat.snapshot(user, s["id"])["messages"][-1]
    assert last["status"] == "completed" and last["error"] is None
    assert "没有重复写入" in last["content"] and "写入文本" in last["content"]
    assert original.stat().st_mtime_ns == before and original.read_text() == "sample"
    assert len(chat.store.list("operations", user, task_id=task["id"])) == 1


def test_explicit_write_and_safe_rejection_then_resume(dock, monkeypatch):
    from hive.provider import ProviderError

    chat, user, _, command = dock
    s = chat.open(user, command, "open")
    turn = submit(chat, user, s, content="你可以读写本地文件吗？请把 abc 写进 report.txt")
    runner = AssistantRunner(chat.service)
    attempts = []

    async def gateway(principal, task, provider, messages, tools, **kwargs):
        attempts.append(messages[-1]["role"])
        if messages[-1]["role"] != "tool":
            name = next(t["function"]["name"] for t in tools if t["function"]["description"].endswith("[files.write]"))
            yield {"type": "tool_call", "name": name, "id": "write",
                   "arguments": {"path": "report.txt", "content": "abc"}}
            yield {"type": "done", "finish_reason": "tool_calls"}
        elif len(attempts) == 2:
            raise ProviderError("DO-NOT-PUBLISH", status_code=429, code="upstream_unavailable")
        else:
            yield {"type": "text_delta", "text": "已保存。"}
            yield {"type": "done", "finish_reason": "stop"}

    monkeypatch.setattr(runner.gateway, "stream", gateway)
    running, task = chat.service.claim(user, turn["id"], runner.worker_id)
    asyncio.run(runner.execute(user, running, task))
    last = chat.snapshot(user, s["id"])["messages"][-1]
    assert last["status"] == "failed" and "HTTP 429" in last["error"] and "限流" in last["error"]
    assert "已有 1 次工具调用完成" in last["error"] and "DO-NOT-PUBLISH" not in str(last)
    assert "DO-NOT-PUBLISH" not in str(chat.service.get_turn(user, turn["id"]))
    chat.service.resume(user, turn["id"])
    resumed, task = chat.service.claim(user, turn["id"], runner.worker_id)
    asyncio.run(runner.execute(user, resumed, task))
    result = chat.snapshot(user, s["id"])["messages"][-1]
    assert result["status"] == "completed" and result["content"] == "已保存。" and not result["error"]
    assert attempts == ["user", "tool", "tool"]
    assert len(chat.store.list("operations", user, task_id=task["id"])) == 1
    assert runner.runtime.tools.scoped_path(task, "report.txt").read_text() == "abc"


def test_model_diagnostics_are_allowlisted():
    from hive.assistant.model_notice import failure_code, model_notice
    from hive.provider import ProviderError

    for code, label in (("connect", "建立"), ("timeout", "超时"), ("stream_incomplete", "提前中断"),
                        ("stream_format", "流式"), ("tool_arguments", "参数"), ("transport", "连接中断")):
        assert label in model_notice(failure_code(ProviderError("private", code=code)))
    for http in (400, 401, 402, 403, 404, 429, 502):
        text = model_notice(failure_code(ProviderError("private", status_code=http)))
        assert str(http) in text and "private" not in text
    assert "private" not in model_notice("http_400 private")
    assert "private" not in model_notice(failure_code(ProviderError("private", code="private")))

