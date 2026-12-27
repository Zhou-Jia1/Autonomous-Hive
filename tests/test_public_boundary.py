"""The public distribution uses the real runtime and never imports a private product."""
import ast
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hive.access import safe_agent_projection
from hive.api import create_app
from hive.auth import Auth
from hive.colony import Colony
from hive.store import AccessError


def test_no_application_only_imports():
    root = Path(__file__).resolve().parents[1]
    excluded = ("hive.enterprise", "hive.assistant", "hive.platform_v1", "hive.security_workbench")
    for folder in ("hive", "scripts"):
        for p in (root / folder).rglob("*.py"):
            for node in ast.walk(ast.parse(p.read_text(encoding="utf-8-sig"))):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    base = node.module or ""
                    if node.level:
                        base = f"hive.{base}".rstrip(".")
                    names = [base, *(base + "." + alias.name for alias in node.names)]
                else:
                    continue
                for name in names:
                    assert not any(name == prefix or name.startswith(prefix + ".") for prefix in excluded), (p, name)


def test_free_slots_display_availability_without_carrying_private_state(environment):
    store, actor, *_ = environment
    slot = Colony(store).ensure(actor.tenant_id, actor.user_id)[0]
    assert store.get("agents", slot["id"], actor)["state"] == "idle"
    previous = {**slot, "model": "previous-model", "detail": "previous-detail", "name": "previous-name",
                "stats": {"done": 88326473}, "gene": "previous-gene", "thresholds": {"ask": 0.6}}
    with store._read_snapshot() as c:
        for state in ("idle", "paused"):
            view = safe_agent_projection(store, c, actor, {**previous, "state": state})
            assert view["state"] == state and not view["projection_restricted"]
            assert "previous-" not in json.dumps(view) and "88326473" not in json.dumps(view)
            assert not view["thresholds"] and not view.get("model") and not view["mission_id"]
        for flag in ({"turn_id": "inflight"}, {"mission_id": "no-mission"}, {"focus_id": "hidden"},
                     {"scope": "private"}, {"retired": True}, {"state": "thinking"}, {"tenant_id": "elsewhere"}):
            view = safe_agent_projection(store, c, actor, {**previous, **flag})
            assert view["projection_restricted"] and view["state"] == "offline"
            assert "previous-" not in json.dumps(view)


def test_only_the_mission_reader_gets_current_details(environment):
    store, admin, *_ = environment
    auth = Auth(store)
    owner, _ = auth.register("operator@example.test", "local mission fixture", "Owner", invite_token=auth.invite(admin))
    row = store.create("tasks", {"status": "running", "goal": "private goal"}, owner)
    slot = Colony(store).ensure(admin.tenant_id, admin.user_id)[0]
    current = {**slot, "state": "thinking", "mission_id": row["id"], "detail": "private detail",
               "work": "investigate", "name": "previous nickname", "gene": "previous gene"}
    with store._read_snapshot() as c:
        private = safe_agent_projection(store, c, owner, current)
        assert private["detail"] == "private detail" and not private["projection_restricted"]
        assert "previous" not in json.dumps(private)
        other = safe_agent_projection(store, c, admin, current)
        assert other["projection_restricted"] and other["mission_id"] is None
        assert "private detail" not in json.dumps(other)


@pytest.mark.parametrize("marker", [
    {"security_project_id": "a"}, {"enterprise_delegation_id": "b"}, {"assistant_session_id": "c"},
    {"execution_engine": "assistant"}, {"execution_engine": "security"},
])
def test_external_tasks_never_fall_back_to_ordinary_jobs(environment, marker):
    store, actor, *_ = environment
    with pytest.raises(AccessError):
        store.create("tasks", {"status": "queued", **marker}, actor)
    assert not store.list("tasks", actor)


def test_only_public_application_routes_are_available(tmp_path, monkeypatch):
    monkeypatch.delenv("HIVE_DATABASE_URL", raising=False)
    with TestClient(create_app(tmp_path, run_workers=False)) as client:
        paths = set(client.get("/openapi.json").json()["paths"])
        assert {"/api/tasks", "/api/grants", "/api/providers", "/api/colony"} <= paths
        assert not any(path.startswith(("/api/enterprise", "/api/security", "/api/assistant")) for path in paths)
        assert not any(path.startswith("/api/platform/v1/") and
                       not path.startswith("/api/platform/v1/work-screen") for path in paths)
        assert client.get("/api/tasks").status_code == 401
        for path in ("/platform/", "/enterprise/", "/assistant/", "/security/",
                     "/api/platform/v1/org", "/api/enterprise", "/api/security", "/api/assistant"):
            assert client.get(path).status_code == 404

