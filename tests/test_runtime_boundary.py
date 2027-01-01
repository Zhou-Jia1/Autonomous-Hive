"""Verify the public runtime without a domain, then mount an optional real MCP endpoint."""

import json
import socket
import sys
import threading
import time

import pytest
import uvicorn
from test_mcp import setup_mcp

from hive.api import create_app


def test_default_app_starts_without_any_domain_service(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    routes = app.openapi()["paths"]
    assert "/api/tasks" in routes and "/api/chat/sessions" in routes
    assert "/api/tasks/{task_id}/evaluate" in routes
    assert "/api/tasks/{task_id}/budget" in routes
    assert not any(p.startswith(("/api/enterprise", "/api/security/", "/api/assistant")) for p in routes)
    # The three pre-existing read-only console endpoints retain their v1 URLs.
    readers = {p for p in routes if p.startswith("/api/platform/")}
    assert readers == {
        "/api/platform/v1/work-screen" + suffix
        for suffix in ("", "/tasks/{identifier}", "/artifacts/{identifier}")
    }
    assert all(set(routes[p]) == {"get"} for p in readers)
    assert not any(
        module.startswith(
            ("hive.enterprise", "hive.platform_v1", "hive.security_workbench", "hive.assistant")
        )
        for module in sys.modules
    )


@pytest.fixture
def shipment_endpoint():
    from integrations.fulfillment.server import build

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        service = build(port).streamable_http_app()
        server = uvicorn.Server(uvicorn.Config(service, log_level="error", timeout_graceful_shutdown=1))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 6
            while thread.is_alive() and not server.started and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            yield f"http://127.0.0.1:{port}/mcp"
        finally:
            server.should_exit = True
            thread.join(8)
            assert not thread.is_alive()


async def test_separate_readonly_business_service_receipts_and_revocation(environment, shipment_endpoint):
    rt, store, owner, task, server = setup_mcp(
        environment,
        {
            "name": "Shipment example",
            "transport": "streamable_http",
            "url": shipment_endpoint,
            "allow_private_network": True,
            "allowed_tools": ["shipment_status"],
        },
    )
    gateway = rt.tools.mcp
    try:
        assert not gateway.definitions(owner, task)
        discovery = await gateway.discover(owner, server["id"])
        assert len(discovery["tools"]) == 1
        (definition,) = gateway.definitions(owner, task)
        assert definition["mcp_tool_name"] == "shipment_status"
        receipt = await rt.tools.execute(
            owner, task, definition["name"], {"order_id": "DEMO-42"}, "read-fixture"
        )
        data = json.loads(rt.tools.read_receipt(task, receipt))["structuredContent"]
        assert data == {
            "order_id": "DEMO-42",
            "revision": 4,
            "state": "delivered",
            "units": 12,
            "delivered_units": 12,
            "source": "demo-fulfillment",
        }
        store.update("mcp_servers", server["id"], owner, {"enabled": False})
        assert not gateway.definitions(owner, task)
        assert len(store.list("operations", owner, task_id=task["id"])) == 1
    finally:
        await gateway.close()
