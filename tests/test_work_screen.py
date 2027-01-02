"""Real ACL and aggregation contracts for the read-only work screen."""

import time

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.models import TaskCreate


@pytest.fixture
def screen(tmp_path, monkeypatch):
    for key in (
        "HIVE_DATABASE_URL",
        "HIVE_SECURITY_WORKER_ENABLED",
        "HIVE_ASSISTANT_WORKER_ENABLED",
        "HIVE_CODING_WORKER_ENABLED",
    ):
        monkeypatch.delenv(key, raising=False)
    app = create_app(tmp_path, run_workers=False)
    actor, token = app.state.auth.register("screen@example.test", "screen-password-123", "运营")
    return app, actor, token


def task(screen, title="Mission", **extra):
    app, actor, _ = screen
    return app.state.runtime.create_task(actor, TaskCreate(title=title, goal=title), **extra)


def test_snapshot_auth_and_empty_truth(screen):
    app, _, token = screen
    with TestClient(app) as client:
        assert client.get("/api/platform/v1/work-screen").status_code == 401
        client.cookies.set("hive_session", token)
        response = client.get("/api/platform/v1/work-screen")
        assert response.status_code == 200
        data = response.json()
        assert data["metrics"]["missions"] == 0
        assert data["missions"] == data["deliveries"] == data["events"] == []
        assert "no-store" in response.headers["cache-control"]


def test_real_tree_exact_counts_tokens_and_hidden_private_records(screen):
    app, actor, _ = screen
    store = app.state.store
    root = task(screen)
    child = task(screen, "Leaf", parent_id=root["id"], root_id=root["id"])
    store.update("tasks", root["id"], actor, {"status": "waiting_children", "tokens_used": 100})
    store.update(
        "tasks", child["id"], actor, {"status": "running", "tokens_used": 80, "lease_until": time.time() + 60}
    )
    store.create(
        "artifacts",
        {"summary": "Actual delivery", "status": "verified", "output": {"content": "actual"}},
        actor,
        task_id=child["id"],
    )
    other, _ = app.state.auth.register(
        "private@example.test", "screen-password-123", "私有", invite_token=app.state.auth.invite(actor)
    )
    store.create(
        "tasks",
        {"title": "PRIVATE MARKER", "goal": "PRIVATE MARKER", "status": "completed", "tokens_used": 9999},
        other,
    )
    data = app.state.work_screen.snapshot(actor)
    assert data["metrics"]["missions"] == 1
    assert data["metrics"]["nodes"] == 2
    assert data["metrics"]["active_nodes"] == 1
    assert data["metrics"]["tokens_used"] == 100
    assert data["missions"][0]["node_count"] == 2
    assert data["deliveries"][0]["summary"] == "Actual delivery"
    assert "PRIVATE MARKER" not in str(data)


def test_more_than_one_sql_batch_and_search_do_not_truncate_counts(screen):
    app, actor, _ = screen
    for index in range(280):
        task(screen, f"Mission {index}")
    data = app.state.work_screen.snapshot(actor)
    assert data["metrics"]["missions"] == 280
    assert len(data["missions"]) == data["preview_limit"]
    match = app.state.work_screen.snapshot(actor, search="Mission 279")
    assert match["metrics"]["missions"] == 1
    assert match["missions"][0]["title"] == "Mission 279"


def test_attachment_storage_is_not_an_executing_mission_and_order_is_stable(screen):
    app, actor, _ = screen
    placeholder = task(screen, "会话附件", execution_engine="assistant_workspace")
    first, second = task(screen, "Earlier"), task(screen, "Later")
    before = app.state.work_screen.snapshot(actor)
    app.state.store.update(
        "tasks", first["id"], actor, {"status": "running", "lease_until": time.time() + 60}
    )
    after = app.state.work_screen.snapshot(actor)
    assert before["metrics"]["missions"] == after["metrics"]["missions"] == 2
    assert [row["id"] for row in before["missions"]] == [row["id"] for row in after["missions"]]
    assert placeholder["id"] not in str(after)
    assert after["missions"][0]["id"] == second["id"]


def test_private_delivery_and_event_do_not_leak_through_shared_task(screen):
    app, actor, _ = screen
    store = app.state.store
    root = app.state.runtime.create_task(actor, TaskCreate(title="Shared", goal="Shared", scope="team"))
    other, _ = app.state.auth.register(
        "team@example.test", "screen-password-123", "同事", invite_token=app.state.auth.invite(actor)
    )
    store.create(
        "artifacts",
        {"summary": "PRIVATE PROOF", "status": "verified"},
        actor,
        task_id=root["id"],
        scope="private",
    )
    with store._transaction() as c:
        store._event(c, actor, root["id"], "worker.fault", {"error": "PRIVATE ERROR"}, scope="private")
    data = app.state.work_screen.snapshot(other)
    assert data["metrics"]["missions"] == 1
    assert data["deliveries"] == []
    assert all(event["type"] != "worker.fault" for event in data["events"])
    assert "PRIVATE" not in str(data)


def test_security_revocation_closes_dashboard_and_detail(screen):
    from hive.platform_v1.identity import IdentityService

    app, actor, _ = screen
    store, service = app.state.store, app.state.runtime.security_workbench
    grant = store.create("grants", {"name": "Lab", "tools": ["security.*"], "domains": []}, actor)
    platform = store._security_platform_repository
    assignment = IdentityService(platform).bootstrap(actor, {"company_name": "屏幕权限测试"})["assignment"]
    project = service.create_project(
        actor,
        {"name": "Lab", "environment": "lab", "grant_id": grant["id"], "assignment_id": assignment["id"]},
        "project",
    )
    run = service.create_run(actor, project["id"], {}, "run")
    # Another principal's private security project must never appear, even to an admin.
    other, _ = app.state.auth.register(
        "outsider@example.test", "screen-password-123", "同事", invite_token=app.state.auth.invite(actor)
    )
    assert app.state.work_screen.snapshot(actor, engine="security")["metrics"]["missions"] == 1
    assert app.state.work_screen.snapshot(other, engine="security")["metrics"]["missions"] == 0
    assert app.state.work_screen.task(actor, run["task_id"])["task"]["id"] == run["task_id"]
    from hive.store import AccessError

    with pytest.raises(AccessError):
        app.state.work_screen.task(other, run["task_id"])
    report = service.create_report(actor, project["id"], {"run_id": run["id"]}, "report")
    assert app.state.work_screen.snapshot(actor)["metrics"]["deliveries"] == 1
    with platform.transaction() as c:
        platform.replace(
            c,
            "org_assignments",
            actor.tenant_id,
            assignment["id"],
            {**assignment, "status": "ended"},
            expected_version=assignment["data_version"],
        )
    data = app.state.work_screen.snapshot(actor)
    assert data["metrics"]["missions"] == data["metrics"]["deliveries"] == 0
    assert not data["events"]
    with pytest.raises(AccessError):
        app.state.work_screen.task(actor, run["task_id"])
    with pytest.raises(AccessError):
        app.state.work_screen.artifact(actor, report["id"], "security_reports")


def test_raw_provider_keys_arguments_and_thoughts_never_enter_screen_projection(screen):
    app, actor, _ = screen
    root = task(screen)
    app.state.store.create(
        "operations",
        {
            "name": "http.request",
            "status": "completed",
            "arguments": {"Authorization": "secret-marker"},
            "receipt": {"path": "secret-path"},
        },
        actor,
        task_id=root["id"],
    )
    app.state.store.create(
        "decisions",
        {
            "status": "recorded",
            "decision": {
                "action": "tool",
                "summary": "Read public source",
                "scratchpad": "private-thought-marker",
            },
            "raw": {"content": "raw-model-marker"},
        },
        actor,
        task_id=root["id"],
    )
    detail = app.state.work_screen.task(actor, root["id"])
    assert detail["decisions"][0]["summary"] == "Read public source"
    assert all(
        marker not in str(detail)
        for marker in ("secret-marker", "secret-path", "private-thought-marker", "raw-model-marker")
    )
