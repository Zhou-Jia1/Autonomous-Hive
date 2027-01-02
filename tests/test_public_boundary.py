"""Integrated deployment: retain redaction, authentication and isolation across applications."""
import json

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.auth import Auth
from hive.colony import Colony
from hive.enterprise.tool_read_access import safe_agent_projection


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


@pytest.mark.parametrize("path", [
    "/api/tasks", "/api/chat", "/api/enterprise/catalog", "/api/platform/v1/org",
    "/api/platform/v1/security/projects", "/api/platform/v1/ai/workspace",
])
def test_private_apis_are_not_public_data(path, tmp_path, monkeypatch):
    monkeypatch.delenv("HIVE_DATABASE_URL", raising=False)
    with TestClient(create_app(tmp_path, run_workers=False)) as client:
        assert client.get(path).status_code == 401


def test_user_cannot_smuggle_cross_app_authority_into_an_ordinary_task():
    from hive.models import TaskCreate
    from pydantic import ValidationError

    for marker in ("enterprise_delegation_id", "assistant_session_id", "security_project_id",
                   "execution_engine", "chat_phase", "assistant_grant_digest"):
        with pytest.raises(ValidationError) as refused:
            TaskCreate.model_validate({"title": "test", "goal": "test", "grant_id": "local",
                                       marker: "foreign"})
        assert any(error["loc"] == (marker,) for error in refused.value.errors())
