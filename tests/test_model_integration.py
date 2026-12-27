import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from hive.models import TaskCreate
from hive.provider import ModelProvider, ProviderError
from hive.runtime import Runtime


@pytest.fixture
def model_server():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            context = json.loads(payload["messages"][-1]["content"])
            if context.get("verification_input"):
                candidate = context["verification_input"]["candidate"]
                passed = candidate["output"].get("file") == "report.txt"
                decision = {
                    "action": "complete",
                    "summary": "Checked recorded evidence",
                    "output": {"passed": passed, "issues": [] if passed else ["Wrong file"]},
                }
            elif not context.get("recent_operations"):
                decision = {
                    "action": "tool",
                    "summary": "Write requested artifact",
                    "tool": "files.write",
                    "arguments": {"path": "report.txt", "content": "Verified protocol integration"},
                }
            else:
                decision = {
                    "action": "complete",
                    "summary": "File created with a durable receipt",
                    "output": {"file": "report.txt"},
                    "evidence": [context["recent_operations"][-1]["id"]],
                }
            body = json.dumps(
                {"choices": [{"message": {"content": json.dumps(decision)}}], "usage": {"total_tokens": 100}}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.mark.asyncio
async def test_real_http_model_to_tool_to_verification(environment, model_server):
    store, user, vault, grant, provider = environment
    store.update("providers", provider["id"], user, {"base_url": model_server})
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="HTTP model integration",
            goal="Write report.txt and return its path with evidence",
            acceptance=["The file has been written"],
            grant_id=grant["id"],
            provider_id=provider["id"],
            token_budget=100000,
        ),
    )
    for _ in range(5):
        current = store.get("tasks", task["id"], user)
        if current["status"] == "queued":
            await runtime.execute_turn(user, runtime.claim(user, task["id"]))
        for child in store.query("tasks", user, filters={"parent_id": task["id"]}):
            if child["status"] == "queued":
                await runtime.execute_turn(user, runtime.claim(user, child["id"]))
        runtime.maintenance()
    current = store.get("tasks", task["id"], user)
    assert current["status"] == "completed"
    assert current["tokens_used"] == 300
    assert runtime.tools.scoped_path(task, "report.txt").read_text() == "Verified protocol integration"
    assert store.list("artifacts", user, task_id=task["id"])[0]["status"] == "verified"


@pytest.mark.asyncio
async def test_model_adapter_rejects_invalid_provider_configuration():
    provider = ModelProvider()
    with pytest.raises(ProviderError, match="transport"):
        await provider.decide(
            {"base_url": "http://127.0.0.1:1", "model": "x", "timeout_seconds": 1}, "", "system", {}
        )


@pytest.mark.asyncio
async def test_loopback_provider_uses_its_own_socket_even_with_an_inherited_proxy(model_server, monkeypatch):
    for name in ("HTTP_PROXY", "ALL_PROXY", "http_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    result = await ModelProvider().decide(
        {"base_url": model_server, "model": "local-test", "timeout_seconds": 5}, "", "system", {}
    )
    assert result.decision.tool == "files.write"
    assert result.tokens == 100


@pytest.mark.parametrize(("base", "local"), [
    ("http://localhost:8010/v1", True), ("https://LOCALHOST./v1", True),
    ("http://127.0.0.2/v1", True), ("http://[::1]:8010", True),
    ("http://[::ffff:127.0.0.1]/v1", True),
    ("https://localhost.example.test/127.0.0.1", False),
    ("https://model.example.test/v1", False), ("http://192.0.2.10/v1", False),
])
def test_only_literal_loopback_endpoints_get_direct_transport(base, local):
    from hive.provider import _loopback_model_url

    assert _loopback_model_url(base) is local
