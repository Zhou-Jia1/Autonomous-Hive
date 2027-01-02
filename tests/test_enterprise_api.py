from fastapi.testclient import TestClient

from hive.api import create_app
from hive.enterprise.apps import APPS
from hive.enterprise.records import SchemaCreate


def register(client, email="owner@enterprise.test", invite=None):
    payload = {"email": email, "password": "enterprise test password", "name": email.split("@")[0]}
    if invite:
        payload["invite_token"] = invite
    response = client.post("/api/auth/register", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_catalogue_is_installable_definitions_not_seeded_business_data(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        assert client.get("/api/enterprise/catalog").status_code == 401
        register(client)
        catalog = client.get("/api/enterprise/catalog").json()
        assert len(catalog["apps"]) == 29
        assert all(not item["installed"] for item in catalog["apps"])
        assert catalog["schemas"] == []
        for package in APPS:
            for schema in package["schemas"]:
                SchemaCreate.model_validate(schema)
            response = client.post(f'/api/enterprise/apps/{package["key"]}/install')
            assert response.status_code == 200, response.text
            assert client.post(f'/api/enterprise/apps/{package["key"]}/install').json() == response.json()
        assert len(client.get("/api/enterprise/schemas").json()) == 88
        assert client.get("/api/enterprise/records").json() == []
        assert client.get("/api/enterprise/overview").json()["installed_apps"] == 29


def test_record_approval_and_owner_edits_are_real_transactional_routes(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as owner, TestClient(app) as reviewer:
        user = register(owner)
        invitation = owner.post("/api/invitations").json()["token"]
        approver = register(reviewer, "reviewer@enterprise.test", invitation)
        assert reviewer.post("/api/enterprise/apps/contracts/install").status_code == 403
        owner.post("/api/enterprise/apps/contracts/install")
        record = owner.post("/api/enterprise/records", json={
            "object_key": "contract", "title": "设备采购合同", "scope": "team",
            "values": {"counterparty": "测试供应商", "amount": "0", "currency": "CNY", "terms": "交付并验收"},
            "idempotency_key": "contract-1",
        }).json()
        definition_response = owner.post("/api/enterprise/process-definitions", json={
            "name": "合同复核", "object_key": "contract", "nodes": [
                {"id": "review", "type": "approval", "assignee_ids": [approver["user_id"]], "next": "end"},
                {"id": "end", "type": "end"},
            ],
        })
        assert definition_response.status_code == 200, definition_response.text
        process_response = owner.post("/api/enterprise/processes", json={
            "definition_id": definition_response.json()["id"], "record_id": record["id"],
            "idempotency_key": "review-1",
        })
        assert process_response.status_code == 200, process_response.text
        process = process_response.json()
        assert process["status"] == "waiting_approval"
        assert owner.patch(f'/api/enterprise/records/{record["id"]}', json={
            "version": record["version"], "title": "试图换版本",
        }).status_code == 409
        assert owner.post(f'/api/enterprise/processes/{process["id"]}/actions', json={
            "action": "approve", "version": process["version"],
        }).status_code == 403
        inbox = reviewer.get("/api/enterprise/inbox").json()
        assert [item["id"] for item in inbox] == [process["id"]]
        done = reviewer.post(f'/api/enterprise/processes/{process["id"]}/actions', json={
            "action": "approve", "version": process["version"], "comment": "资料已核对",
        })
        assert done.status_code == 200, done.text
        assert done.json()["status"] == "completed"
        final = owner.get(f'/api/enterprise/records/{record["id"]}').json()
        assert final["status"] == "approved" and final["active_process_id"] is None
        assert owner.patch(f'/api/enterprise/records/{record["id"]}', json={
            "version": final["version"], "title": "修改已批准合同",
        }).status_code == 409
        assert owner.get("/api/enterprise/overview").json()["record_statuses"] == {"approved": 1}
        assert user["tenant_id"] == approver["tenant_id"]


def test_business_records_cannot_be_seen_across_tenants_and_query_counts_match(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as owner, TestClient(app) as outsider:
        register(owner)
        register(outsider, "outsider@enterprise.test")
        owner.post("/api/enterprise/apps/contracts/install")
        ids = []
        for index in range(3):
            record = owner.post("/api/enterprise/records", json={
                "object_key": "contract", "title": f"合同{index}", "scope": "team",
                "values": {"counterparty": "测试", "terms": "测试条款"},
            }).json()
            ids.append(record["id"])
        result = owner.get("/api/enterprise/records?limit=1&offset=1")
        assert len(result.json()) == 1 and result.headers["X-Total-Count"] == "3"
        assert outsider.get("/api/enterprise/records").json() == []
        assert outsider.get(f"/api/enterprise/records/{ids[0]}").status_code == 404
        assert outsider.get(f"/api/enterprise/records/{ids[0]}/history").status_code == 404
        result = owner.get("/api/enterprise/records?search=合同2")
        assert len(result.json()) == 1 and result.json()[0]["id"] == ids[2]
