"""Real HTTP model streaming, durable task bridge and restart acceptance."""

import asyncio
import json
import socket
import threading
import time

import httpx
import uvicorn
from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse

from hive.api import create_app


def fixture_app(data_dir):
    app = create_app(data_dir, run_workers=False)
    app.state.fixture_calls = []
    app.state.fixture_finished = False

    @app.post("/fixture/v1/chat/completions")
    async def model(request: Request):
        body = await request.json()
        assert request.headers.get("authorization") == "Bearer fixture-key"
        app.state.fixture_calls.append(body)
        if not body.get("stream"):
            context = json.loads(body["messages"][-1]["content"])
            output = (
                {"passed": True, "issues": []}
                if context.get("verification_input")
                else {"content": "# 后台研究报告\n\n本地联合测试已实际执行并保存。"}
            )
            return JSONResponse(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {"action": "complete", "summary": "本地验收结果", "output": output}
                                )
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                }
            )
        user_text = " ".join(str(m.get("content") or "") for m in body["messages"] if m["role"] == "user")
        needs_tool = "保存文件" in user_text and body["messages"][-1]["role"] != "tool"

        async def output():
            app.state.fixture_finished = False
            yield (
                "data: "
                + json.dumps({"choices": [{"delta": {"content": "实际增量第一段"}}]}, ensure_ascii=False)
                + "\n\n"
            )
            await asyncio.sleep(0.3)
            if needs_tool:
                alias = next(
                    t["function"]["name"]
                    for t in body["tools"]
                    if t["function"]["description"].endswith("[files.write]")
                )
                yield (
                    "data: "
                    + json.dumps(
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "save-fixture",
                                                "type": "function",
                                                "function": {
                                                    "name": alias,
                                                    "arguments": json.dumps(
                                                        {"path": "acceptance.txt", "content": "真实工具写入"},
                                                        ensure_ascii=False,
                                                    ),
                                                },
                                            }
                                        ]
                                    },
                                    "finish_reason": "tool_calls",
                                }
                            ]
                        },
                        ensure_ascii=False,
                    )
                    + "\n\n"
                )
            else:
                yield (
                    "data: "
                    + json.dumps(
                        {"choices": [{"delta": {"content": "，实际增量第二段。"}, "finish_reason": "stop"}]},
                        ensure_ascii=False,
                    )
                    + "\n\n"
                )
            yield 'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}\n\n'
            yield "data: [DONE]\n\n"
            app.state.fixture_finished = True

        return StreamingResponse(output(), media_type="text/event-stream")

    return app


def wait_turn(client, session_id, turn_id, *, timeout=40):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/platform/v1/ai/sessions/{session_id}").json()
        turn = next(t for t in detail["turns"] if t["id"] == turn_id)
        if turn["status"] in {"completed", "failed", "interrupted", "stopped"}:
            return detail, turn
        time.sleep(0.1)
    raise AssertionError("Assistant turn did not reach a terminal state")


def test_real_http_stream_tools_background_and_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE_ASSISTANT_WORKER_ENABLED", "true")
    monkeypatch.delenv("HIVE_CODING_WORKER_ENABLED", raising=False)
    with socket.socket() as slot:
        slot.bind(("127.0.0.1", 0))
        port = slot.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    app = fixture_app(tmp_path)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started
        with httpx.Client(base_url=origin, headers={"Origin": origin}, timeout=50, trust_env=False) as client:
            registered = client.post(
                "/api/auth/register",
                json={
                    "email": "browser-fixture@assistant.test",
                    "password": "isolated browser fixture password",
                    "name": "联合测试用户",
                },
            )
            assert registered.status_code == 200, registered.text
            provider = client.post(
                "/api/providers",
                json={
                    "name": "本地流模型",
                    "base_url": origin + "/fixture/v1",
                    "model": "fixture",
                    "api_key": "fixture-key",
                },
            ).json()
            grant = client.post(
                "/api/grants",
                json={
                    "name": "本地工具与会话",
                    "tools": ["files.read", "files.write", "files.list", "artifacts.read", "json.query"],
                },
            ).json()
            profile = client.post(
                "/api/platform/v1/ai/assistants",
                json={
                    "name": "真实流助理",
                    "instructions": "只根据实际结果回答",
                    "provider_id": provider["id"],
                    "grant_id": grant["id"],
                },
            ).json()
            session = client.post("/api/platform/v1/ai/sessions", json={"assistant_id": profile["id"]}).json()
            first = client.post(
                f"/api/platform/v1/ai/sessions/{session['id']}/turns",
                json={"content": "你好"},
                headers={"Idempotency-Key": "stream"},
            )
            assert first.status_code == 202, first.text
            turn_id = first.json()["turn"]["id"]
            cursor = first.json()["event_cursor"]
            seen_delta = False
            with client.stream(
                "GET", f"/api/platform/v1/ai/sessions/{session['id']}/events/stream?after={cursor}"
            ) as stream:
                assert stream.status_code == 200
                for line in stream.iter_lines():
                    if line.startswith("data:"):
                        event = json.loads(line[5:])
                        if event["event_type"] == "assistant.text_delta":
                            assert event["payload"]["text"] == "实际增量第一段"
                            seen_delta = True
                            break
            assert seen_delta
            detail, turn = wait_turn(client, session["id"], turn_id)
            assert turn["status"] == "completed", turn
            assert detail["messages"][-1]["content"] == "实际增量第一段，实际增量第二段。"
            assert (
                app.state.store.get(
                    "tasks", turn["task_id"], app.state.store.principal(registered.json()["user_id"])
                )["tokens_used"]
                == 15
            )
            tool_turn = client.post(
                f"/api/platform/v1/ai/sessions/{session['id']}/turns",
                json={"content": "保存文件"},
                headers={"Idempotency-Key": "tool"},
            ).json()
            _tool_detail, tool = wait_turn(client, session["id"], tool_turn["turn"]["id"])
            assert tool["status"] == "completed", tool
            file_response = client.get(f"/api/tasks/{tool['task_id']}/files/acceptance.txt")
            assert file_response.status_code == 200 and file_response.text == "真实工具写入"
            background = client.post(
                f"/api/platform/v1/ai/sessions/{session['id']}/turns",
                json={"content": "研究并交付报告", "mode": "task"},
                headers={"Idempotency-Key": "background"},
            ).json()
            report_detail, report = wait_turn(client, session["id"], background["turn"]["id"], timeout=55)
            assert report["status"] == "completed", report
            assert "后台研究报告" in report_detail["messages"][-1]["content"]
            assert any(a["status"] == "verified" for a in report_detail["artifacts"])
            # Reopen the same durable store through a fresh API runtime.
            restarted = create_app(tmp_path, run_workers=False)
            principal = restarted.state.store.principal(registered.json()["user_id"])
            recovered = restarted.state.assistant.detail(principal, session["id"])
            assert recovered["messages"][-1]["content"] == report_detail["messages"][-1]["content"]
            (tmp_path / "HTTP-EVIDENCE.json").write_text(
                json.dumps(
                    {
                        "session_id": session["id"],
                        "turn_ids": [turn_id, tool["id"], report["id"]],
                        "first_delta": seen_delta,
                        "actual_tool_file": file_response.text,
                        "report": report_detail["messages"][-1]["content"],
                        "model_calls": len(app.state.fixture_calls),
                        "restart_recovered": True,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        assert not thread.is_alive()
