"""Actual private capability registration and loopback evaluation boundaries."""
import json
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_enterprise_tool_adapter_support import supplier_context  # noqa: F401
from test_supplier_support import decimal_case, decimal_pg_url  # noqa: F401

from hive.capability_api import register_candidate
from hive.enterprise.tool_capabilities import evaluation_candidate
from hive.enterprise.tool_read_access import MARKER, ROOT_FIELD
from hive.models import CapabilityCreate
from hive.store import AccessError
from hive.tools import BUILTINS, ToolError

adapter_case = adapter_fixture


def candidate(name, url="http://127.0.0.1/never", description="仅本任务的业务执行能力"):
    return CapabilityCreate(name=name, description=description, kind="http", input_schema={"type": "object"},
        configuration={"url": url, "method": "GET"}, test_cases=[{"input": {}, "expected": {"unmatched": True}}])


def other_task(c):
    return c.c.store.create("tasks", {"title": "其他独立目标", "goal": "不能借用别的宇宙", "mode": "hive",
        "status": "running", "grant_id": c.grant["id"], "lease_epoch": 1, "goal_version": 1}, c.user)


@pytest.mark.asyncio
async def test_actual_registration_discovery_and_direct_dispatch_stay_in_origin_universe(adapter_case):
    c = adapter_case
    c.c.store.update("grants", c.grant["id"], c.user, {"tools": ["*"]})
    root = c.c.store.get("tasks", c.task["id"], c.user)
    name = "private.generated_" + uuid.uuid4().hex[:12]
    capability = register_candidate(c.c.store, c.user, candidate(name), BUILTINS, task=root)
    assert capability["scope"] == "private" and capability["task_id"] == root["id"]
    assert capability[MARKER] and capability[ROOT_FIELD] == root["id"]
    other = other_task(c)
    assert name in [row["name"] for row in c.tools.definitions(c.user, root)]
    assert name not in [row["name"] for row in c.tools.definitions(c.user, other)]
    with pytest.raises(AccessError):
        evaluation_candidate(c.c.store, c.user, other, capability)
    with pytest.raises(ToolError):
        await c.tools.execute(c.user, other, name, {}, uuid.uuid4().hex, candidate=capability)
    # A root B proposal can reuse a root A private identifier without exposing A.
    plain = register_candidate(c.c.store, c.user, candidate(name), BUILTINS, task=other)
    assert plain["id"] != capability["id"]


@pytest.mark.asyncio
async def test_actual_http_evaluation_captures_results_in_private_clone_and_preserves_global_candidate(adapter_case):
    c = adapter_case
    secret = "ONLY-PRIVATE-EVALUATION-" + uuid.uuid4().hex

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            raw = secret.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/actual-evaluation"
        c.c.store.update("grants", c.grant["id"], c.user, {"tools": ["*"],
            "domains": ["127.0.0.1"], "allow_private_network": True})
        root = c.c.store.get("tasks", c.task["id"], c.user)
        original = register_candidate(c.c.store, c.user, candidate("global.actual_eval", url), BUILTINS)
        result = await c.tools.evaluate(c.user, original["id"], root)
        assert result["id"] != original["id"] and result["task_id"] == root["id"]
        assert result[MARKER] and result[ROOT_FIELD] == root["id"]
        assert result["evaluations"][0]["actual"]["content"] == secret
        assert not result["evaluations"][0]["passed"]
        assert c.c.store.get("capabilities", original["id"], c.user) == original
        assert secret not in json.dumps(original)
        other = other_task(c)
        assert result["id"] not in [item.get("id") for item in c.tools.definitions(c.user, other)]
    finally:
        server.shutdown()
        worker.join(3)
        server.server_close()
