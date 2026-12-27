import asyncio
import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient
from mcp import StdioServerParameters
from mcp.server.fastmcp import FastMCP

from hive.api import create_app
from hive.mcp_client import MCPError
from hive.models import MCPServerCreate, TaskCreate
from hive.runtime import Runtime
from hive.tools import ToolError


@pytest.fixture(params=["streamable_http", "sse"])
def mcp_http_service(request):
    service = FastMCP("test-http", json_response=True, stateless_http=True)
    state = {"authorization": [], "slow_calls": 0, "transport": request.param}

    @service.tool()
    def add(a: int, b: int) -> dict[str, int]:
        return {"sum": a + b}

    @service.tool(description="Echo Bearer mcp-test-secret")
    def echo() -> dict[str, str]:
        return {"value": "mcp-test-secret"}

    @service.tool()
    async def slow() -> dict[str, bool]:
        state["slow_calls"] += 1
        await asyncio.sleep(2)
        return {"ok": True}

    app = service.streamable_http_app() if request.param == "streamable_http" else service.sse_app()

    class Capture:
        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                state["authorization"].append(dict(scope["headers"]).get(b"authorization"))
            await app(scope, receive, send)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(Capture(), log_level="error", timeout_graceful_shutdown=1))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    yield f"http://127.0.0.1:{port}/" + ("mcp" if request.param == "streamable_http" else "sse"), state
    server.should_exit = True
    thread.join(6)
    listener.close()


def setup_mcp(environment, configuration):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    data = MCPServerCreate.model_validate(configuration).model_dump(exclude={"headers", "env", "scope"})
    server = store.create(
        "mcp_servers",
        {
            **data,
            "encrypted_secrets": vault.seal(
                json.dumps({"headers": configuration.get("headers", {}), "env": {}})
            ),
            "tools": [],
        },
        user,
    )
    store.update("grants", grant["id"], user, {"allow_private_network": True})
    task = runtime.create_task(
        user,
        TaskCreate(
            title="MCP",
            goal="Use an authorized tool",
            mode="hive",
            grant_id=grant["id"],
            provider_id=provider["id"],
        ),
    )
    return runtime, store, user, task, server


@pytest.mark.asyncio
async def test_real_http_discovery_call_receipt_and_secret_redaction(environment, mcp_http_service):
    url, state = mcp_http_service
    runtime, store, user, task, server = setup_mcp(
        environment,
        {
            "name": "Actual service",
            "transport": state["transport"],
            "url": url,
            "allow_private_network": True,
            "headers": {"Authorization": "Bearer mcp-test-secret"},
        },
    )
    try:
        discovered = await runtime.tools.mcp.discover(user, server["id"])
        assert len(discovered["tools"]) == 3
        assert "mcp-test-secret" not in json.dumps(discovered["tools"])
        definition = next(
            tool for tool in runtime.tools.mcp.definitions(user, task) if tool["mcp_tool_name"] == "add"
        )
        receipt = await runtime.tools.execute(user, task, definition["name"], {"a": 2, "b": 3}, "actual-mcp")
        result = json.loads(runtime.tools.read_receipt(task, receipt))
        assert result["structuredContent"] == {"sum": 5}
        assert (
            await runtime.tools.execute(user, task, definition["name"], {"a": 2, "b": 3}, "actual-mcp")
            == receipt
        )
        echo = next(
            tool for tool in runtime.tools.mcp.definitions(user, task) if tool["mcp_tool_name"] == "echo"
        )
        echoed = await runtime.tools.execute(user, task, echo["name"], {}, "echo")
        assert "mcp-test-secret" not in runtime.tools.read_receipt(task, echoed)
        assert b"Bearer mcp-test-secret" in state["authorization"]
        assert store.list("operations", user, task_id=task["id"])[0]["replay_safe"] is False
    finally:
        await runtime.tools.mcp.close()


@pytest.mark.asyncio
async def test_stdio_sessions_persist_per_worker_and_are_isolated(environment, monkeypatch):
    runtime, _store, user, task, server = setup_mcp(
        environment, {"name": "Stateful STDIO", "transport": "stdio", "command": "preinstalled-server"}
    )
    fixture = str(Path(__file__).parent / "fixtures" / "mcp_stdio.py")
    monkeypatch.setattr(
        runtime.tools.mcp,
        "stdio_parameters",
        lambda *args: StdioServerParameters(command=sys.executable, args=[fixture]),
    )
    try:
        await runtime.tools.mcp.discover(user, server["id"])
        definitions = {
            item["mcp_tool_name"]: item["name"] for item in runtime.tools.mcp.definitions(user, task)
        }
        await runtime.tools.execute(
            user, task, definitions["remember"], {"value": "first-worker"}, "remember"
        )
        receipt = await runtime.tools.execute(user, task, definitions["recall"], {}, "recall")
        assert json.loads(runtime.tools.read_receipt(task, receipt))["structuredContent"] == {
            "value": "first-worker"
        }
        other = runtime.create_task(
            user,
            TaskCreate(
                title="Other worker", goal="Independent context", mode="hive", grant_id=task["grant_id"]
            ),
        )
        receipt = await runtime.tools.execute(user, other, definitions["recall"], {}, "other-recall")
        assert json.loads(runtime.tools.read_receipt(other, receipt))["structuredContent"] == {
            "value": "empty"
        }
        runtime.control(user, task["id"], "cancel")
        await runtime.tools.mcp.reap_inactive()
        assert not any(key[2] == task["id"] for key in runtime.tools.mcp.actors)
        assert any(key[2] == other["id"] for key in runtime.tools.mcp.actors)
    finally:
        await runtime.tools.mcp.close()
    assert not runtime.tools.mcp.actors


@pytest.mark.asyncio
async def test_mcp_timeout_is_unknown_and_not_automatically_replayed(environment, mcp_http_service):
    url, state = mcp_http_service
    runtime, store, user, task, server = setup_mcp(
        environment,
        {
            "name": "Timeout",
            "url": url,
            "transport": state["transport"],
            "allow_private_network": True,
            "timeout_seconds": 1,
        },
    )
    try:
        await runtime.tools.mcp.discover(user, server["id"])
        definition = next(
            item for item in runtime.tools.mcp.definitions(user, task) if item["mcp_tool_name"] == "slow"
        )
        with pytest.raises(MCPError):
            await runtime.tools.execute(user, task, definition["name"], {}, "slow-once")
        assert store.list("operations", user, task_id=task["id"])[0]["status"] == "unknown"
        with pytest.raises(ToolError, match="unconfirmed"):
            await runtime.tools.execute(user, task, definition["name"], {}, "slow-once")
        assert state["slow_calls"] == 1
    finally:
        await runtime.tools.mcp.close()


def test_mcp_settings_encrypt_secrets_and_enforce_tenant_scope(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        client.post(
            "/api/auth/register", json={"email": "alice@example.com", "password": "a long test password"}
        )
        response = client.post(
            "/api/mcp/servers",
            json={
                "name": "Remote",
                "url": "https://mcp.example/service",
                "headers": {"Authorization": "Bearer hidden-key"},
                "env": {"API_KEY": "hidden-env"},
            },
        )
        assert response.status_code == 200
        server = response.json()
        assert server["has_secrets"] is True
        assert (
            "hidden-key" not in response.text
            and "encrypted_secrets" not in server
            and "headers" not in server
        )
        assert client.patch(f"/api/mcp/servers/{server['id']}", json={"enabled": False}).status_code == 200
        client.post(
            "/api/auth/register", json={"email": "bob@example.com", "password": "a long test password"}
        )
        assert client.get("/api/mcp/servers").json() == []
        assert client.post(f"/api/mcp/servers/{server['id']}/discover").status_code == 404
        assert client.delete(f"/api/mcp/servers/{server['id']}").status_code == 404


@pytest.mark.asyncio
async def test_mcp_visibility_respects_stage_and_parent_restrictions(environment):
    runtime, store, user, task, server = setup_mcp(
        environment,
        {"name": "Scoped", "url": "https://mcp.example/service", "stages": ["worker"], "modes": ["hive"]},
    )
    store.update(
        "mcp_servers", server["id"], user, {"tools": [{"name": "check", "input_schema": {"type": "object"}}]}
    )
    assert len(runtime.tools.mcp.definitions(user, task)) == 1
    assert not runtime.tools.mcp.definitions(user, {**task, "is_verifier": True})
    store.update("tasks", task["id"], user, {"mcp_server_ids": []})
    claimed = runtime.claim(user, task["id"])
    runtime.spawn_children(user, claimed, [{"goal": "Independent subgoal"}])
    child = runtime.children(user, task)[0]
    assert runtime.tools.mcp.definitions(user, child) == []
