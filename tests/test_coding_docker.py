"""Opt-in real Docker + HTTP model relay + Git/Node acceptance integration."""
import io
import json
import os
import secrets
import socket
import threading
import time
import zipfile

import httpx
import pytest
import uvicorn
from fastapi import Request
from fastapi.responses import JSONResponse

from hive.api import create_app
from hive.models import GrantCreate, ProviderCreate


@pytest.mark.skipif(os.environ.get("HIVE_TEST_CODING_DOCKER") != "1", reason="Explicitly enable the local Docker integration test to run it")
def test_real_docker_model_relay_and_verified_candidate(tmp_path, monkeypatch):
    with socket.socket() as reservation:
        reservation.bind(("0.0.0.0", 0))
        port = reservation.getsockname()[1]
    monkeypatch.setenv("HIVE_CODING_RELAY_BASE_URL", f"http://host.docker.internal:{port}/api/coding/relay")
    app = create_app(tmp_path, run_workers=False)
    service = app.state.runtime.tools.coding
    assert service.health()["ready"], "Build the runner image before testing"
    calls = []
    plan = {"goal": "Change the fixture value to 42", "globalAcceptance": ["node --test test/value.test.js"],
        "tasks": [{"id": "value", "kind": "implement", "title": "Correct the fixture value",
            "description": "Change src/value.js to export 42 and preserve the test file",
            "writeScope": ["src/value.js"], "readContext": ["test/value.test.js"], "dependsOn": [],
            "acceptance": {"commands": ["node --test test/value.test.js"]}, "estimate": {"files": 1, "lines": 1}}]}

    @app.post("/fixture-model/v1/chat/completions")
    async def model(request: Request):
        assert request.headers.get("authorization") == "Bearer fixture-provider-key"
        body = await request.json()
        calls.append(body)
        assert body["model"] == "fixture-model"
        user = next((m["content"] for m in body["messages"] if m["role"] == "user"), "")
        try:
            task = json.loads(user)
        except ValueError:
            task = {}
        if "task" in task:
            message = {"role": "assistant", "content": "",
                "tool_calls": [{"id": "edit-value", "type": "function", "function": {"name": "edit_file", "arguments": json.dumps({"path": "src/value.js", "old": "value = 0", "new": "value = 42"})}},
                               {"id": "finish-value", "type": "function", "function": {"name": "finish", "arguments": "{}"}}]}
        else:
            message = {"role": "assistant", "content": json.dumps(plan)}
        return JSONResponse({"id": "fixture-response", "object": "chat.completion", "created": 1,
            "model": "fixture-model", "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    run = None
    try:
        deadline = time.monotonic() + 15
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.1)
        assert server.started
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=30, trust_env=False) as client:
            registered = client.post("/api/auth/register", json={"email": "fixture@coding.test", "password": secrets.token_urlsafe(24), "name": "隔离测试用户"})
            assert registered.status_code == 200
            user = app.state.store.principal(registered.json()["user_id"])
            grant = app.state.store.create("grants", GrantCreate(name="隔离编码测试", tools=["coding.*"]).model_dump(), user)
            provider = app.state.store.create("providers", {**ProviderCreate(name="本地模型桩", base_url=f"http://127.0.0.1:{port}/fixture-model/v1", model="fixture-model").model_dump(),
                "api_key": app.state.runtime.vault.seal("fixture-provider-key")}, user)
            content = io.BytesIO()
            with zipfile.ZipFile(content, "w") as archive:
                archive.writestr("package.json", '{"type":"module"}')
                archive.writestr("src/value.js", "export const value = 0;\n")
                archive.writestr("test/value.test.js", "import assert from 'node:assert/strict'; import { value } from '../src/value.js'; assert.equal(value, 42);\n")
            origin = {"Origin": f"http://127.0.0.1:{port}"}
            uploaded = client.post("/api/coding/repositories", files={"file": ("source.zip", content.getvalue(), "application/zip")}, data={"grant_id": grant["id"]}, headers=origin)
            assert uploaded.status_code == 201, uploaded.text
            response = client.post("/api/coding/runs", json={"repository_id": uploaded.json()["id"], "goal": plan["goal"],
                "grant_id": grant["id"], "provider_id": provider["id"], "max_concurrency": 1},
                headers={**origin, "Idempotency-Key": "real-docker"})
            assert response.status_code == 202, response.text
            run = response.json()
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                service.tick()
                run = client.get("/api/coding/runs/" + run["id"]).json()
                if run["status"] in {"passed", "failed", "partial", "interrupted", "cancelled"}:
                    break
                time.sleep(0.5)
            assert run["status"] == "passed", json.dumps(run, ensure_ascii=False)
            candidate = client.get("/api/coding/runs/" + run["id"] + "/files/candidate.zip")
            assert candidate.status_code == 200
            with zipfile.ZipFile(io.BytesIO(candidate.content)) as archive:
                assert archive.read("src/value.js") == b"export const value = 42;\n"
            source = service.source_directory(app.state.store.get("coding_sources", uploaded.json()["id"], user))
            assert (source / "src/value.js").read_text() == "export const value = 0;\n"
            assert len(calls) == 2
            assert run["tokens_used"] == 30
            events = client.get("/api/coding/runs/" + run["id"] + "/events").json()["items"]
            acceptance = [row["payload"] for row in events if row["type"] == "acceptance_run"]
            assert any(row.get("scope") == "baseline" and row["exitCode"] != 0 for row in acceptance)
            assert any(row.get("scope") == "global" and row["exitCode"] == 0 for row in acceptance)
            assert app.state.store.get("tasks", run["task_id"], user)["tokens_reserved"] == 0
            (tmp_path / "EVIDENCE.json").write_text(json.dumps({"run": run, "acceptance": acceptance,
                "model_calls": len(calls), "model_kind": "local fixture", "source_preserved": True}, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        if run:
            raw = app.state.store.get("coding_runs", run["id"], user)
            service.engine.stop(raw)
            service.engine.remove(raw)
        server.should_exit = True
        thread.join(timeout=20)
