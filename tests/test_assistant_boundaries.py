"""Authority retirement, automatic delegation and bounded durable context."""

import asyncio
import base64
import hashlib
import json
import random
import struct
import time
import zlib

import pytest
from test_assistant_service import assistant as _assistant_fixture

from hive.assistant.context import dehydrate
from hive.assistant.worker import AssistantRunner
from hive.store import AccessError, ConflictError

assistant = _assistant_fixture


def test_retirement_fences_wrapper_lease_even_after_source_revocation(assistant):
    service, store, _, actor, _, _, profile, session, _, _ = assistant
    memory = service.features.create_memory(
        actor, {"assistant_id": profile["id"], "content": "来源", "source": {"kind": "manual"}}
    )
    submitted = service.submit_turn(actor, session["id"], {"content": "进行任务"}, "retire")
    turn, task = service.claim(actor, submitted["turn"]["id"], "worker")
    service.tag_sources(actor, turn, {"memories": [memory]})
    service.features.delete_memory(actor, memory["id"], memory["version"])
    service.retire(turn, "来源已撤销。")
    with store._read_snapshot() as c:
        retired = store._document(c.execute("SELECT * FROM documents WHERE id=?", (task["id"],)).fetchone())
        reply = store._document(c.execute("SELECT * FROM documents WHERE id=?", (turn["id"],)).fetchone())
    assert retired["status"] == "blocked" and retired["lease_until"] == 0
    assert retired["lease_epoch"] > task["lease_epoch"]
    assert reply["status"] == "interrupted" and reply["lease_until"] == 0
    with pytest.raises((AccessError, ConflictError)):
        service.append_text(actor, turn["id"], "过期工蜂内容", generation=turn["generation"])


def test_artifact_own_source_is_checked_in_native_and_shared_reads(assistant):
    service, store, _, actor, _, _, profile, session, _, _ = assistant
    memory = service.features.create_memory(
        actor, {"assistant_id": profile["id"], "content": "私密来源", "source": {"kind": "manual"}}
    )
    submitted = service.submit_turn(actor, session["id"], {"content": "普通任务"}, "artifact-sources")
    assert service.detail(actor, session["id"])["turns"][0]["task_id"] == submitted["task_id"]
    artifact = store.create(
        "artifacts",
        {
            "status": "produced",
            "output": {"content": "依赖私密来源"},
            "reference_sources": [{"kind": "assistant_memory", "id": memory["id"]}],
        },
        actor,
        task_id=submitted["task_id"],
    )
    assert artifact["id"] in {a["id"] for a in service.detail(actor, session["id"])["artifacts"]}
    service.features.delete_memory(actor, memory["id"], memory["version"])
    assert artifact["id"] not in {a["id"] for a in service.detail(actor, session["id"])["artifacts"]}
    with pytest.raises(AccessError):
        store.get("artifacts", artifact["id"], actor)


@pytest.mark.asyncio
async def test_model_can_choose_hive_delegation_with_inherited_tool_scope(assistant):
    service, store, _, actor, _, _, profile, session, _, _ = assistant
    service.update_assistant(actor, profile["id"], {"version": profile["version"], "tools": ["files.read"]})
    submitted = service.submit_turn(actor, session["id"], {"content": "研究复杂问题"}, "auto-delegate")
    runner = AssistantRunner(service)

    class Model:
        async def stream(self, *args, **kwargs):
            yield {
                "type": "tool_call",
                "id": "delegate",
                "name": "sys_delegate",
                "arguments": {"goal": "核对资料并交付报告"},
            }
            yield {"type": "done", "finish_reason": "tool_calls"}

    runner.gateway = Model()
    turn, task = service.claim(actor, submitted["turn"]["id"], runner.worker_id)
    await runner.execute(actor, turn, task)
    waiting = service.get_turn(actor, turn["id"])
    delegated = store.get("tasks", waiting["delegated_task_id"], actor)
    assert waiting["status"] == "waiting_task"
    assert delegated["assistant_tools_snapshot"] == ["files.read"]
    assert delegated["assistant_session_id"] == session["id"] and not delegated.get("parent_id")
    assert store.get("tasks", task["id"], actor)["status"] == "waiting_external"
    assert len(store.query("tasks", actor, filters={"assistant_origin_turn_id": turn["id"]})) == 1


def test_dehydration_preserves_exact_archive_and_whole_recent_tool_groups(assistant):
    service, _, runtime, actor, _, _, _, session, _, _ = assistant
    submitted = service.submit_turn(actor, session["id"], {"content": "完成当前工作"}, "dehydrate")
    turn, task = service.claim(actor, submitted["turn"]["id"], "worker")
    messages = [{"role": "system", "content": "规则"}, {"role": "user", "content": "完成当前工作"}]
    for index in range(100):
        messages.extend(
            [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": str(index),
                            "type": "function",
                            "function": {"name": "tool", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": str(index), "content": "x" * 1000},
            ]
        )
    compact = dehydrate(service, actor, task, turn, messages, 101)
    assert len(compact) < len(messages)
    assert compact[1] == messages[1] and compact[-1] == messages[-1]
    ids = {call["id"] for m in compact if m["role"] == "assistant" for call in m.get("tool_calls", [])}
    assert all(m["tool_call_id"] in ids for m in compact if m["role"] == "tool")
    archives = list(runtime.tools.scoped_path(task, "context").glob("*.json"))
    assert len(archives) == 1 and json.loads(archives[0].read_text(encoding="utf-8")) == messages
    assert archives[0].name in compact[0]["content"]
    messages.append({"role": "user", "content": "请继续尚未完成的回复，避免重复已经展示的内容。"})
    resumed = dehydrate(service, actor, task, turn, messages, 102)
    assert resumed[1]["content"] == "完成当前工作"
    assert resumed[-1] == messages[-1] and any(m["role"] == "tool" for m in resumed)


def test_long_delegation_preserves_all_requirements_in_execution_context(assistant):
    service, _, runtime, actor, _, _, _, session, _, _ = assistant
    submitted = service.submit_turn(actor, session["id"], {"content": "完整交付"}, "long-goal")
    turn, _ = service.claim(actor, submitted["turn"]["id"], "worker")
    goal = "细节" * 16000 + "MUST_PRESERVE_END"
    delegated = service.delegate(actor, turn, goal)
    assert delegated["assistant_context"]["request"] == goal
    assert runtime.context(actor, delegated)["assistant_context"]["request"].endswith("MUST_PRESERVE_END")


def test_history_pagination_uses_numeric_sequences_and_excludes_future_input(assistant):
    service, _, _, actor, _, _, _, session, _, _ = assistant
    for index in range(13):
        service.submit_turn(actor, session["id"], {"content": "消息" + str(index)}, "page-" + str(index))
    first = service.history(actor, session["id"], limit=5)
    second = service.history(actor, session["id"], before=first["next_before"], limit=5)
    assert first["has_more"] and second["has_more"]
    assert max(m["sequence"] for m in second["items"]) < min(m["sequence"] for m in first["items"])
    bounded = service.history(actor, session["id"], before=4, limit=20)
    assert all(m["sequence"] < 4 for m in bounded["items"])


def test_actual_routine_and_verification_routes_select_visible_saved_providers(assistant):
    service, store, runtime, actor, _, _, profile, session, _, provider = assistant
    second = store.create(
        "providers",
        {
            **{
                k: v
                for k, v in provider.items()
                if k
                not in {
                    "id",
                    "kind",
                    "tenant_id",
                    "owner_id",
                    "scope",
                    "task_id",
                    "version",
                    "created_at",
                    "updated_at",
                }
            },
            "name": "独立验收连接",
        },
        actor,
    )
    service.update_assistant(
        actor,
        profile["id"],
        {
            "version": profile["version"],
            "model_routes": {
                "routine": {
                    "provider_id": provider["id"],
                    "api_format": "anthropic",
                    "reasoning_effort": "high",
                },
                "review": {
                    "provider_id": second["id"],
                    "api_format": "openai-responses",
                    "reasoning_effort": "low",
                },
            },
        },
    )
    submitted = service.submit_turn(
        actor, session["id"], {"content": "例行核验", "mode": "task"}, "route", scenario="routine"
    )
    turn, _ = service.claim(actor, submitted["turn"]["id"], "worker")
    assert turn["api_format"] == "anthropic" and turn["scenario"] == "routine"
    delegated = service.delegate(actor, turn, "核验")
    ordinary = runtime.select_provider(actor, delegated)
    review = runtime.select_provider(actor, {**delegated, "is_verifier": True})
    assert ordinary["api_format"] == "anthropic" and ordinary["reasoning_effort"] == "high"
    assert (
        review["id"] == second["id"]
        and review["api_format"] == "openai-responses"
        and review["reasoning_effort"] == "low"
    )


def test_desktop_vision_uses_only_hash_verified_task_screenshot(assistant):
    service, _, runtime, actor, _, _, _, session, _, _ = assistant
    submitted = service.submit_turn(actor, session["id"], {"content": "观察屏幕"}, "screen")
    turn, task = service.claim(actor, submitted["turn"]["id"], "worker")
    raw = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aYQAAAABJRU5ErkJggg=="
    )
    path = runtime.tools.scoped_path(task, "screenshots/frame.png")
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    receipt = runtime.tools.archive(
        task,
        "screen-proof",
        {
            "result": {
                "path": "screenshots/frame.png",
                "mime_type": "image/png",
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        },
    )
    runner = AssistantRunner(service)
    image = runner.screen_input(actor, turn, task, receipt)
    assert base64.b64decode(image["content"][1]["data"]) == raw
    path.write_bytes(raw + b"changed")
    with pytest.raises(ValueError, match="截图与正式回执不符"):
        runner.screen_input(actor, turn, task, receipt)


def test_reference_and_screen_share_one_context_budget_including_tool_schemas(assistant):
    service, _, runtime, actor, _, _, _, session, _, _ = assistant
    submitted = service.submit_turn(
        actor, session["id"], {"content": "对照参考图片检查屏幕"}, "screen-budget"
    )
    turn, task = service.claim(actor, submitted["turn"]["id"], "worker")

    def chunk(kind, value):
        return struct.pack(">I", len(value)) + kind + value + struct.pack(">I", zlib.crc32(kind + value))

    pixels = random.Random(10).randbytes(400 * 400 * 3)
    rows = b"".join(b"\0" + pixels[i : i + 1200] for i in range(0, len(pixels), 1200))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 400, 400, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )
    assert len(png) < 512 * 1024
    image = {
        "type": "image",
        "media_type": "image/png",
        "data": base64.b64encode(png).decode(),
        "detail": "auto",
    }
    messages = [
        {"role": "system", "content": "规则"},
        {"role": "user", "content": [{"type": "text", "text": turn["content"]}, image]},
        {"role": "user", "content": [{"type": "text", "text": "当前屏幕"}, image]},
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "tool" + str(i),
                "description": "工具" * 3000,
                "parameters": {"type": "object"},
            },
        }
        for i in range(8)
    ]
    compact = dehydrate(service, actor, task, turn, messages, 1, tools=tools)
    assert len(json.dumps([compact, tools], ensure_ascii=False, separators=(",", ":")).encode()) < 1024 * 1024
    assert compact[1]["content"][0]["text"] == turn["content"]
    assert compact[-1]["content"][1]["type"] == "image"
    files = list(runtime.tools.scoped_path(task, "context/images").glob("*.png"))
    assert len(files) == 1 and files[0].read_bytes() == png


@pytest.mark.asyncio
async def test_unrelated_queued_tasks_do_not_starve_assistant_background_jobs(assistant):
    from hive.models import TaskCreate
    from hive.task_creation import initial_task_record

    service, store, runtime, actor, _, _, _, session, grant, provider = assistant
    _, fields = initial_task_record(
        TaskCreate(
            title="独立任务", goal="属于其他宇宙的普通工作", grant_id=grant["id"], provider_id=provider["id"]
        )
    )
    with store._transaction() as c:
        for _ in range(1001):
            store._create(c, "tasks", fields, actor, "private", None)
    submitted = service.submit_turn(actor, session["id"], {"content": "后台工作"}, "no-starve")
    turn, _ = service.claim(actor, submitted["turn"]["id"], "worker")
    delegated = service.delegate(actor, turn, "仅推进这个蜂巢任务")
    executed = []

    async def execute(principal, claimed):
        executed.append(claimed["id"])

    runtime.execute_turn = execute
    runner = AssistantRunner(service)
    await runner.advance_delegated(1)
    await asyncio.gather(*runner.delegated.values())
    assert executed == [delegated["id"]]
    assert len(store.query("tasks", actor, filters={"status": "queued"}, limit=2000)) == 1001


def test_assistant_only_worker_reconciles_its_own_expired_model_receipt_once(assistant):
    from hive.models import TaskCreate

    service, store, runtime, actor, _, _, _, session, grant, _ = assistant
    submitted = service.submit_turn(actor, session["id"], {"content": "崩溃后核账"}, "recover-accounting")
    native = store.reserve_budget(
        actor, submitted["task_id"], grant["id"], "native-expired", 100, time.time() + 100
    )
    store.update(
        "reservations",
        native["id"],
        actor,
        {
            "lease_until": 0,
            "provider_id": "fixture",
            "scenario": "chat",
            "accounting_status": "unknown",
            "dispatch_state": "DISPATCHING",
            "request_sent": True,
        },
    )
    other = runtime.create_task(
        actor, TaskCreate(title="其它任务", goal="不能被助理队列推进", grant_id=grant["id"])
    )
    old = store.reserve_budget(actor, other["id"], grant["id"], "unrelated-expired", 100, time.time() + 100)
    store.update("reservations", old["id"], actor, {"lease_until": 0})
    runner = AssistantRunner(service)
    runner.recover_accounting()
    runner.recover_accounting()
    receipt = store.get("reservations", native["id"], actor)
    assert receipt["status"] == "settled" and receipt["charged_tokens"] == 100
    assert receipt["accounting_status"] == "unknown" and receipt["provider_id"] == "fixture"
    assert store.get("tasks", submitted["task_id"], actor)["tokens_used"] == 100
    assert store.get("reservations", old["id"], actor)["status"] == "reserved"
