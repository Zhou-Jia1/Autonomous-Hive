"""Authenticated HTTP configuration and metadata controls after lost authority."""
import uuid

import pytest
from fastapi.testclient import TestClient
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_enterprise_tool_adapter_support import supplier_context  # noqa: F401
from test_supplier_support import decimal_case, decimal_pg_url  # noqa: F401

from hive.api import create_app
from hive.auth import Auth
from hive.enterprise.tool_api import PREFIX

adapter_case = adapter_fixture


@pytest.fixture
def client(adapter_case, monkeypatch):
    c = adapter_case
    from hive.provider import ModelProvider

    async def forbidden(*args, **kwargs):
        raise AssertionError("Owner configuration checks never call a model")

    monkeypatch.setattr(ModelProvider, "request", forbidden)
    app = create_app(c.c.store.data_dir, run_workers=False, database_url=getattr(c.c.store, "database_url", None))
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"email": "decimal@test.example",
            "password": "decimal test password"}).status_code == 200
        yield client
        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/auth/me").status_code == 401


def test_actual_owner_options_and_atomic_configure_new_private_root(adapter_case, client):
    c = adapter_case
    root = c.c.store.create("tasks", {"title": "配置独立私有业务任务", "goal": "HIDDEN-业务目标",
        "mode": "hybrid", "status": "paused", "grant_id": c.grant["id"], "goal_version": 1,
        "policy_version": 1, "lease_epoch": 0}, c.user)
    options = client.get(PREFIX + f"/tasks/{root['id']}/options")
    assert options.status_code == 200 and options.json()["grant_active"]
    assert c.c.supplier["id"] in [row["id"] for row in options.json()["resources"]["suppliers"]]
    body = {"root_task_id": root["id"], "tool_names": ["enterprise.supplier.options"],
        "supplier_operations": ["registration"], "resource_bindings": {"supplier_ids": [c.c.supplier["id"]]},
        "source_scope": "private", "allow_descendants": False, "reason": "本人限定范围授权", "idempotency_key": uuid.uuid4().hex}
    result = client.post(PREFIX + "/delegations", json=body)
    assert result.status_code == 200 and result.json()["can_read"]
    assert result.json()["delegation"]["tool_names"] == body["tool_names"]
    saved = c.c.store.get("tasks", root["id"], c.user)
    assert saved["goal"] == root["goal"] and saved["status"] == "paused"
    assert saved["enterprise_delegation_id"] == result.json()["delegation"]["id"]
    assert saved["lease_epoch"] == root["lease_epoch"]
    assert client.post(PREFIX + "/delegations", json=body).json() == result.json()
    assert client.post(PREFIX + "/delegations", json={**body, "actor_kind": "human"}).status_code == 422


def test_lost_grant_keeps_owner_metadata_controls_without_task_goal_or_bindings(adapter_case, client):
    c = adapter_case
    c.c.store.update("grants", c.grant["id"], c.user, {"revoked": True})
    response = client.get(PREFIX + f"/tasks/{c.task['id']}/control")
    assert response.status_code == 200 and not response.json()["can_read"]
    assert "resource_bindings" not in response.json()["delegation"]
    assert "goal" not in response.json() and "reason" not in response.text
    options = client.get(PREFIX + f"/tasks/{c.task['id']}/options").json()
    assert not options["grant_active"] and options["resources"] == {}
    assert c.c.supplier["id"] not in str(options)
    listed = client.get(PREFIX + "/tasks").json()["tasks"]
    row = next(row for row in listed if row["id"] == c.task["id"])
    assert not row["can_read"] and row["title"] == "受保护业务任务"
    revoked = client.post(PREFIX + f"/delegations/{c.delegation['id']}/revoke", json={
        "version": c.delegation["version"], "reason": "本人撤销失效委托"})
    assert revoked.status_code == 200 and revoked.json()["delegation"]["revoked"]
    assert c.c.store.get("grants", c.grant["id"], c.user)["revoked"] is True


def test_other_member_and_other_tenant_cannot_manage_private_root(adapter_case, client):
    c = adapter_case
    assert client.post("/api/auth/logout").status_code == 200
    auth = Auth(c.c.store)
    other, _ = auth.register("other-controller@test.example", "another actual password", "另一成员",
                             invite_token=auth.invite(c.user))
    assert client.post("/api/auth/login", json={"email": other.email, "password": "another actual password"}).status_code == 200
    assert client.get(PREFIX + f"/tasks/{c.task['id']}/control").status_code == 403
    assert not client.get(PREFIX + "/tasks").json()["tasks"]
    assert client.post(PREFIX + f"/delegations/{c.delegation['id']}/revoke", json={
        "version": c.delegation["version"], "reason": "不能代别人撤销"}).status_code == 403
    assert client.post("/api/auth/logout").status_code == 200
    outside, _ = auth.register("outside-controller@test.example", "outside actual password", "其他企业")
    assert client.post("/api/auth/login", json={"email": outside.email, "password": "outside actual password"}).status_code == 200
    assert client.get(PREFIX + f"/tasks/{c.task['id']}/control").status_code in {403, 404}


def test_actual_new_business_task_is_private_paused_and_keyed_recovery_never_resets_it(adapter_case, client):
    c = adapter_case
    provider = c.c.store.create("providers", {"name": "仅本地配置测试", "enabled": True,
        "model": "never-called", "api_base": "https://unused.example.invalid/v1"}, c.user)
    body = {"title": "独立业务目标", "goal": "验证实际私有任务，不调用模型", "grant_id": c.grant["id"],
        "provider_id": provider["id"], "idempotency_key": uuid.uuid4().hex, "mode": "hybrid"}
    first = client.post(PREFIX + "/tasks", json=body)
    assert first.status_code == 200 and first.json()["status"] == "paused"
    identifier = first.json()["task_id"]
    saved = c.c.store.get("tasks", identifier, c.user)
    assert saved["scope"] == "private" and saved["goal"] == body["goal"]
    c.c.store.update("tasks", identifier, c.user, {"status": "running", "lease_epoch": 11})
    again = client.post(PREFIX + "/tasks", json=body)
    assert again.status_code == 200 and again.json()["task_id"] == identifier
    assert again.json()["status"] == "running"
    assert c.c.store.get("tasks", identifier, c.user)["lease_epoch"] == 11
    assert client.post(PREFIX + "/tasks", json={**body, "goal": "冲突目标"}).status_code == 409
    assert client.post(PREFIX + "/tasks", json={**body, "actor_kind": "human"}).status_code == 422
    c.c.store.update("grants", c.grant["id"], c.user, {"revoked": True})
    assert client.post(PREFIX + "/tasks", json={**body, "idempotency_key": uuid.uuid4().hex}).status_code == 403
    assert c.c.store.get("grants", c.grant["id"], c.user)["revoked"] is True


def test_actual_versioned_controls_reject_duplicate_and_keep_stop_available_after_grant_revocation(adapter_case, client):
    c = adapter_case
    before = c.c.store.get("tasks", c.task["id"], c.user)
    body = {"version": before["version"], "action": "pause"}
    first = client.post(PREFIX + f"/tasks/{before['id']}/actions", json=body)
    assert first.status_code == 200 and first.json()["status"] == "paused"
    after = c.c.store.get("tasks", before["id"], c.user)
    assert client.post(PREFIX + f"/tasks/{before['id']}/actions", json=body).status_code == 409
    assert c.c.store.get("tasks", before["id"], c.user) == after
    c.c.store.update("grants", c.grant["id"], c.user, {"revoked": True})
    stopped = client.post(PREFIX + f"/tasks/{before['id']}/actions", json={"version": after["version"], "action": "cancel"})
    assert stopped.status_code == 200 and stopped.json()["status"] == "cancelled"
    assert not stopped.json()["can_read"] and "goal" not in stopped.json()
    assert c.c.store.get("grants", c.grant["id"], c.user)["revoked"]


def test_status_late_actual_grant_revocation_never_returns_old_resource_bindings(adapter_case, client, monkeypatch):
    c = adapter_case
    service = client.app.state.enterprise_tool_bridge
    original = service.delegations.get
    changed = False

    def read_then_revoke(*args, **kwargs):
        nonlocal changed
        value = original(*args, **kwargs)
        if not changed:
            changed = True
            c.c.store.update("grants", c.grant["id"], c.user, {"revoked": True})
        return value

    monkeypatch.setattr(service.delegations, "get", read_then_revoke)
    response = client.get(PREFIX + f"/tasks/{c.task['id']}/control")
    assert changed and response.status_code == 200
    assert not response.json()["can_read"]
    assert "resource_bindings" not in response.json()["delegation"]
    assert "review_binding" not in response.json()["delegation"]
    assert c.c.supplier["id"] not in response.text


def test_options_late_actual_revocation_discards_already_built_candidates(adapter_case, client, monkeypatch):
    c = adapter_case
    service = client.app.state.enterprise_tool_bridge
    original = service.supplier.options

    def read_then_revoke(*args, **kwargs):
        value = original(*args, **kwargs)
        assert c.c.supplier["id"] in [row["id"] for row in value["suppliers"]]
        c.c.store.update("grants", c.grant["id"], c.user, {"revoked": True})
        return value

    monkeypatch.setattr(service.supplier, "options", read_then_revoke)
    response = client.get(PREFIX + f"/tasks/{c.task['id']}/options")
    assert response.status_code == 200
    assert not response.json()["grant_active"] and not response.json()["task"]["can_read"]
    assert response.json()["resources"] == {} and response.json()["tools"] == []
    assert c.c.supplier["id"] not in response.text
