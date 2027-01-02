"""Recover a lost record creation response using the current, scoped projection."""

from fastapi.testclient import TestClient
from test_enterprise_api import register

from hive.api import create_app


def test_creation_status_keeps_original_identity_and_current_field_projection(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as owner, TestClient(app) as member, TestClient(app) as outsider:
        register(owner)
        invitation = owner.post("/api/invitations").json()["token"]
        register(member, "member@status.test", invitation)
        register(outsider, "outsider@status.test")
        assert member.get("/api/enterprise/record-create-status?idempotency_key=original").json() == {"found": False}
        response = owner.post("/api/enterprise/schemas", json={"key": "lost_creation", "name": "响应恢复", "fields": [
            {"key": "public", "label": "内容"}, {"key": "secret", "label": "受限内容"},
        ]})
        assert response.status_code == 200, response.text
        payload = {"object_key": "lost_creation", "title": "保留原创建请求", "scope": "team",
                   "values": {"public": "记录已提交", "secret": "hidden-recovery-value"}, "idempotency_key": "original"}
        created = member.post("/api/enterprise/records", json=payload)
        assert created.status_code == 200, created.text
        identifier = created.json()["id"]
        policies = owner.put("/api/enterprise/permissions/lost_creation", json={"version": 0,
            "fields": {"secret": {"read": [{"type": "admin"}]}}})
        assert policies.status_code == 200, policies.text
        recovered = member.get("/api/enterprise/record-create-status?idempotency_key=original")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["record"]["id"] == identifier
        assert recovered.json()["record"]["values"] == {"public": "记录已提交"}
        assert "creation_fingerprint" not in recovered.text and "hidden-recovery-value" not in recovered.text
        # Keys belong to the initiating principal, even for a team record.
        assert owner.get("/api/enterprise/record-create-status?idempotency_key=original").json() == {"found": False}
        assert outsider.get("/api/enterprise/record-create-status?idempotency_key=original").json() == {"found": False}
        policy = policies.json()
        denied = owner.put("/api/enterprise/permissions/lost_creation", json={"version": policy["version"],
            "actions": {"read": [{"type": "admin"}]}})
        assert denied.status_code == 200, denied.text
        assert member.get("/api/enterprise/record-create-status?idempotency_key=original").status_code == 403


def test_creation_status_requires_authentication_and_valid_key(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        assert client.get("/api/enterprise/record-create-status?idempotency_key=x").status_code == 401
        register(client)
        assert client.get("/api/enterprise/record-create-status").status_code == 422
        assert client.get("/api/enterprise/record-create-status", params={"idempotency_key": " "}).status_code == 422
        assert client.get("/api/enterprise/record-create-status", params={"idempotency_key": "x" * 161}).status_code == 422
