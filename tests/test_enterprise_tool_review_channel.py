"""Actual API approval provenance and rejection of an Agent approval channel."""
import pytest
from fastapi.testclient import TestClient
from test_enterprise_tool_delegations import bridge_case as bridge_fixture
from test_enterprise_tool_delegations import decimal_case as decimal_fixture
from test_enterprise_tool_delegations import decimal_pg_url as postgres_fixture

from hive.api import create_app
from hive.enterprise.processes import ProcessService
from hive.enterprise.tool_invocation import invocation_scope
from hive.enterprise.tool_review_context import user_review_scope
from hive.store import AccessError

bridge_case = bridge_fixture
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


@pytest.fixture(autouse=True)
def no_model_calls(monkeypatch):
    from hive.provider import ModelProvider

    async def forbidden(*args, **kwargs):
        raise AssertionError("Review-channel checks never call a model")

    monkeypatch.setattr(ModelProvider, "request", forbidden)


def manual_process(c):
    service = ProcessService(c.store, None)
    definition = service.create_definition(c.user, {
        "name": "认证审核通道实测", "object_key": "supplier", "nodes": [
            {"id": "review", "type": "approval", "approval": "all",
             "assignee_ids": [c.user.user_id], "next": "end"},
            {"id": "end", "type": "end"},
        ],
    })
    process = service.start(c.user, {"record_id": c.supplier["id"],
        "definition_id": definition["id"], "idempotency_key": "review-channel-real-submit"})
    assert process["status"] == "waiting_approval"
    return service, process


def test_actual_authenticated_api_records_server_review_channel(bridge_case):
    c = bridge_case
    service, process = manual_process(c)
    app = create_app(c.store.data_dir, run_workers=False, database_url=getattr(c.store, "database_url", None))
    with TestClient(app) as client:
        response = client.post("/api/auth/login", json={"email": "decimal@test.example",
                                                     "password": "decimal test password"})
        assert response.status_code == 200
        # Channel/provenance are not accepted from a request body.
        rejected = client.post(f"/api/enterprise/processes/{process['id']}/actions", json={
            "action": "approve", "version": process["version"],
            "execution_origin": {"channel": "authenticated_user_review", "actor_id": "forged"},
        })
        assert rejected.status_code == 422
        assert service.get(c.user, process["id"])["version"] == process["version"]
        approved = client.post(f"/api/enterprise/processes/{process['id']}/actions", json={
            "action": "approve", "version": process["version"], "comment": "当前认证用户逐项复核",
        })
        assert approved.status_code == 200 and approved.json()["status"] == "completed"
        history = [x for x in approved.json()["history"] if x["action"] == "approve"]
        assert len(history) == 1 and history[0]["execution_origin"] == {
            "channel": "authenticated_user_review", "actor_id": c.user.user_id,
            "identity_version": c.user.identity_version,
        }
        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/auth/me").status_code == 401


def test_actual_agent_cannot_approve_or_enter_user_review_channel(bridge_case):
    c = bridge_case
    service, process = manual_process(c)
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    with invocation_scope(invocation):
        with pytest.raises(AccessError, match="Agent"):
            service.act(c.user, process["id"], {"version": process["version"], "action": "approve"})
        with pytest.raises(AccessError, match="Agent"):
            with user_review_scope(c.user):
                pytest.fail("An agent must not enter the authenticated review channel")
    current = service.get(c.user, process["id"])
    assert current["version"] == process["version"] and current["history"] == process["history"]


def test_ordinary_service_approval_is_not_relabelled_as_authenticated_api(bridge_case):
    c = bridge_case
    service, process = manual_process(c)
    result = service.act(c.user, process["id"], {"version": process["version"], "action": "approve"})
    assert result["status"] == "completed"
    history = [x for x in result["history"] if x["action"] == "approve"]
    assert history[0]["execution_origin"]["channel"] == "user_service"
