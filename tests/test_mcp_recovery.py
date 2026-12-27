import json

import pytest
from mcp.types import CallToolResult, TextContent

from hive.mcp_client import MCPError, alias
from hive.models import Decision, TaskCreate
from hive.runtime import Runtime
from hive.tools import ToolError


def retrieval_task(environment):
    store, user, vault, grant, _provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    server = store.create(
        "mcp_servers",
        {
            "name": "Local retrieval",
            "url": "http://127.0.0.1:8899/mcp",
            "transport": "streamable_http",
            "enabled": True,
            "modes": ["hybrid"],
            "stages": ["worker"],
            "encrypted_secrets": vault.seal(json.dumps({"headers": {}, "env": {}})),
            "retrieval": {"read_tool": "read_page", "search_tool": "search"},
            "tools": [
                {"name": name, "input_schema": {"type": "object"}}
                for name in ["read_page", "search", "write"]
            ],
        },
        user,
    )
    task = runtime.create_task(
        user,
        TaskCreate(title="Read", goal="Find verified sources", grant_id=grant["id"]),
    )
    return runtime, store, user, task, server


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["declared_error", "unavailable", "timeout", "invalid_schema"])
async def test_mapped_retrieval_failure_is_archived_and_worker_can_change_source(
    environment, monkeypatch, failure
):
    runtime, store, user, task, server = retrieval_task(environment)
    calls = []
    if failure == "invalid_schema":
        tools = server["tools"]
        tools[0]["output_schema"] = {"type": "object", "required": ["content"]}
        store.update("mcp_servers", server["id"], user, {"tools": tools})

    async def respond(*args, **kwargs):
        calls.append(True)
        if failure == "timeout":
            raise MCPError("MCP request timed out")
        return CallToolResult(
            isError=failure == "declared_error",
            content=[TextContent(type="text", text="Denied source; Bearer test-secret")],
            structuredContent={
                "ok": failure == "invalid_schema",
                "attempts": [{"provider": "reader", "error": "HTTP 403"}],
            },
        )

    monkeypatch.setattr(runtime.tools.mcp, "session_request", respond)
    monkeypatch.setattr(
        runtime.tools.mcp, "secrets", lambda server: {"headers": {"Authorization": "Bearer test-secret"}}
    )
    name = alias(server["id"], "read_page")
    receipt = await runtime.tools.execute(user, task, name, {"url": "https://example.com/denied"}, "read-1")
    operation = store.get("operations", receipt["operation_id"], user)
    assert operation["status"] == "failed" and operation["replay_safe"] is True
    result = json.loads(runtime.tools.read_receipt(task, receipt))
    assert result["ok"] is False
    assert "test-secret" not in json.dumps(result)
    assert len(receipt["summary"].encode()) <= 3000
    # Replaying a persisted decision returns its failed receipt rather than blocking or reissuing it.
    assert (
        await runtime.tools.execute(user, task, name, {"url": "https://example.com/denied"}, "read-1")
        == receipt
    )
    assert len(calls) == 1
    saved = await runtime.tools.execute(
        user, task, "files.write", {"path": "next.txt", "content": "Use a different source"}, "next"
    )
    assert store.get("operations", saved["operation_id"], user)["status"] == "completed"
    assert store.get("tasks", task["id"], user)["status"] == "queued"
    if failure != "timeout":
        assert result["remote_result"]["structuredContent"]["attempts"][0]["error"] == "HTTP 403"
        assert "remote_result" not in receipt["summary"]


@pytest.mark.asyncio
async def test_unmapped_mcp_write_remains_unknown_after_declared_error(environment, monkeypatch):
    runtime, store, user, task, server = retrieval_task(environment)

    async def respond(*args, **kwargs):
        return CallToolResult(
            isError=True, content=[TextContent(type="text", text="Write failed after submission")]
        )

    monkeypatch.setattr(runtime.tools.mcp, "session_request", respond)
    with pytest.raises(MCPError):
        await runtime.tools.execute(user, task, alias(server["id"], "write"), {}, "write-1")
    operation = store.list("operations", user, task_id=task["id"])[0]
    assert operation["status"] == "unknown" and operation["replay_safe"] is False
    with pytest.raises(ToolError, match="unconfirmed"):
        await runtime.tools.execute(user, task, alias(server["id"], "write"), {}, "write-1")


def test_dependency_only_block_recovers_when_child_resumes(environment):
    runtime, store, user, task, _server = retrieval_task(environment)
    runtime.create_task(
        user, TaskCreate(title="Child", goal="Read"), parent_id=task["id"], parent_goal_version=1
    )
    store.update(
        "tasks", task["id"], user, {"status": "blocked", "error": "A dependent task requires intervention"}
    )
    runtime.maintenance()
    current = store.get("tasks", task["id"], user)
    assert current["status"] == "waiting_children" and current["error"] is None
    # A real authorization/help block must remain an explicit intervention.
    store.update("tasks", task["id"], user, {"status": "blocked", "error": "Authorization is revoked"})
    runtime.maintenance()
    assert store.get("tasks", task["id"], user)["status"] == "blocked"


def test_context_retains_older_retrieval_failures_without_other_task_history(environment):
    runtime, store, user, task, _server = retrieval_task(environment)
    for index in range(12):
        store.create(
            "operations",
            {
                "name": "web.read",
                "arguments": {"url": "https://example.com/blocked"},
                "status": "failed",
                "error": "HTTP 403",
            },
            user,
            task_id=task["id"],
        )
    for index in range(10):
        store.create("operations", {"name": "files.list", "status": "completed"}, user, task_id=task["id"])
    other = runtime.create_task(user, TaskCreate(title="Other", goal="Separate research"))
    store.create(
        "operations",
        {
            "name": "web.read",
            "arguments": {"url": "https://example.com/private-other-task"},
            "status": "failed",
        },
        user,
        task_id=other["id"],
    )
    context = runtime.context(user, task)
    assert not any(op["name"] == "web.read" for op in context["recent_operations"])
    history = context["retrieval_history"]
    assert len(history) == 1
    assert history[0]["arguments"]["url"] == "https://example.com/blocked"
    assert history[0]["failures"] == 12
    assert "private-other-task" not in json.dumps(context)


@pytest.mark.asyncio
@pytest.mark.parametrize("passed", [True, False])
async def test_recovered_verifier_still_finalizes_its_independent_verdict(environment, passed):
    runtime, store, user, task, _server = retrieval_task(environment)
    await runtime.apply(
        user,
        runtime.claim(user, task["id"]),
        Decision(action="complete", summary="Candidate", output={"answer": 42}),
    )
    verifier = runtime.children(user, task)[0]
    store.update(
        "tasks", task["id"], user, {"status": "blocked", "error": "A dependent task requires intervention"}
    )
    await runtime.apply(
        user,
        runtime.claim(user, verifier["id"]),
        Decision(
            action="complete",
            summary="Review",
            output={"passed": passed, "issues": [] if passed else ["Missing evidence"]},
        ),
    )
    runtime.maintenance()
    runtime.maintenance()
    parent = store.get("tasks", task["id"], user)
    assert parent["status"] == ("completed" if passed else "queued")
    assert parent["pending_artifact"] is None


def test_retrieval_history_stays_dehydrated_and_ignores_unmapped_mcp_arguments():
    operations = [
        {
            "id": str(index),
            "name": "web.search",
            "status": "failed",
            "arguments": {"query": "长查询" * 1000 + str(index)},
        }
        for index in range(40)
    ]
    operations.append(
        {
            "id": "secret",
            "name": "mcp.external.write",
            "mcp_server_id": "external",
            "status": "unknown",
            "arguments": {"query": "do not expose unrelated MCP input"},
        }
    )
    history = Runtime.retrieval_history(operations)
    assert len(json.dumps(history, ensure_ascii=False).encode()) <= 8000
    assert "do not expose" not in json.dumps(history)
