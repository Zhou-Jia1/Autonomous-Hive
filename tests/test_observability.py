import json

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.auth import Auth
from hive.models import TaskCreate
from hive.observability import Observatory
from hive.runtime import Runtime


def graph_environment(environment):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Investigation",
            goal="Verify source evidence",
            grant_id=grant["id"],
            provider_id=provider["id"],
        ),
    )
    return runtime, store, user, task


@pytest.mark.asyncio
async def test_graph_links_real_workers_decisions_tools_artifacts_and_inheritance(environment):
    runtime, store, user, task = graph_environment(environment)
    claimed = runtime.claim(user, task["id"])
    runtime.spawn_children(
        user,
        claimed,
        [
            {"id": "collect", "goal": "Collect evidence"},
            {"id": "review", "goal": "Review evidence", "depends_on": ["collect"]},
        ],
    )
    child = next(item for item in runtime.children(user, task) if item["workflow_step"] == "collect")
    decision = store.create(
        "decisions",
        {
            "step": 0,
            "decision": {
                "action": "tool",
                "summary": "Save checked evidence",
                "explanation": "The source needs a durable receipt",
                "tool": "files.write",
                "arguments": {"path": "evidence.txt", "content": "Evidence"},
            },
            "raw": {"reasoning_content": "hidden-internal-field"},
        },
        user,
        task_id=child["id"],
    )
    receipt = await runtime.tools.execute(
        user,
        child,
        "files.write",
        {"path": "evidence.txt", "content": "Evidence"},
        "graph-tool",
        decision_id=decision["id"],
    )
    artifact = store.create(
        "artifacts",
        {
            "summary": "Verified evidence",
            "output": {"ok": True},
            "status": "verified",
            "evidence": [receipt["operation_id"]],
        },
        user,
        task_id=child["id"],
    )
    memory = store.create(
        "memories",
        {"problem": "Reusable evidence method", "solution": "Check the primary source", "status": "active"},
        user,
    )
    store.create("genes", {"inherited_experience": [memory["id"]]}, user, task_id=child["id"])
    unrelated = runtime.create_task(user, TaskCreate(title="Unrelated universe", goal="Separate context"))
    store.create(
        "artifacts", {"summary": "Unrelated secret", "output": {"secret": 1}}, user, task_id=unrelated["id"]
    )
    snapshot = Observatory(store).snapshot(user, task["id"])
    assert {"tasks", "decisions", "operations", "artifacts", "memories"} == {
        node["kind"] for node in snapshot["nodes"]
    }
    assert {"spawn", "dependency", "decision", "call", "produce", "evidence", "inherit"} <= {
        edge["relation"] for edge in snapshot["edges"]
    }
    serialized = json.dumps(snapshot)
    assert "Unrelated secret" not in serialized and "hidden-internal-field" not in serialized
    assert f"artifacts:{artifact['id']}" in serialized
    app = create_app(store.data_dir, run_workers=False)
    _, token = app.state.auth.login(user.email, "correct horse battery")
    with TestClient(app) as client:
        response = client.get(
            f"/api/observability/nodes/decisions/{decision['id']}",
            headers={"Authorization": "Bearer " + token},
        )
        assert response.status_code == 200
        assert response.json()["record"]["decision"]["explanation"] == "The source needs a durable receipt"
        assert "hidden-internal-field" not in response.text and '"raw"' not in response.text


def test_graph_and_node_inspection_preserve_tenant_and_private_boundaries(environment):
    _runtime, store, _user, task = graph_environment(environment)
    auth = Auth(store)
    outsider, token = auth.register("outside@example.com", "a long password", "Outside")
    with pytest.raises(ValueError):
        Observatory(store).snapshot(outsider, task["id"])
    app = create_app(store.data_dir, run_workers=False)
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer " + token}
        assert client.get(f"/api/tasks/{task['id']}/graph", headers=headers).status_code == 404
        assert client.get(f"/api/observability/nodes/tasks/{task['id']}", headers=headers).status_code == 404
        assert (
            client.get(f"/api/observability/nodes/providers/{task['id']}", headers=headers).status_code == 422
        )


@pytest.mark.asyncio
async def test_expanded_operation_result_is_authorized_paged_and_hash_verified(environment):
    runtime, store, user, task = graph_environment(environment)
    receipt = await runtime.tools.execute(
        user, task, "files.write", {"path": "report.txt", "content": "Content"}, "receipt"
    )
    app = create_app(store.data_dir, run_workers=False)
    _, token = app.state.auth.login(user.email, "correct horse battery")
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer " + token}
        endpoint = f"/api/operations/{receipt['operation_id']}/content"
        first = client.get(endpoint + "?limit=10", headers=headers).json()
        second = client.get(endpoint + f"?offset={first['next_offset']}&limit=10", headers=headers).json()
        raw = runtime.tools.read_receipt(task, receipt)
        assert first["content"] + second["content"] == raw[:20]
        runtime.tools.scoped_path(task, receipt["pointer"]).write_text("tampered", encoding="utf-8")
        assert client.get(endpoint, headers=headers).status_code == 409
