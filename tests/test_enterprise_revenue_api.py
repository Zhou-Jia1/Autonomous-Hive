"""Real HTTP and multipart path through business records, approvals and local revenue."""

import hashlib

from fastapi.testclient import TestClient

from hive.api import create_app


def test_real_http_upload_acceptance_partial_collections_and_immutable_reversals(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        def post(url, body):
            response = client.post(url, json=body)
            assert response.status_code == 200, response.text
            return response.json()

        post("/api/auth/register", {"email": "http-revenue@test.local", "password": "revenue HTTP password", "name": "管理员"})
        for key in ("crm", "contracts", "projects", "finance"):
            post(f"/api/enterprise/apps/{key}/install", {})
        definition = post("/api/enterprise/process-definitions", {"name": "人工登记审批流", "nodes": [{"id": "end", "type": "end"}]})

        def current(record):
            response = client.get(f'/api/enterprise/records/{record["id"]}')
            assert response.status_code == 200, response.text
            return response.json()

        def approve(record):
            process = post("/api/enterprise/processes", {"record_id": record["id"], "definition_id": definition["id"], "idempotency_key": "approve-" + record["id"]})
            assert process["status"] == "completed"
            return current(record)

        def create(key, values, approve_now=True):
            record = post("/api/enterprise/records", {"object_key": key, "title": key, "scope": "team", "values": values})
            return approve(record) if approve_now else record

        customer = create("customer", {"customer_code": "HTTP-001", "company_name": "HTTP本地客户"})
        contract = create("contract", {"counterparty": "HTTP本地客户", "amount": "1000", "currency": "CNY", "terms": "成果验收后付款"})
        obligation = create("contract_obligation", {"contract_id": contract["id"], "owner": "项目经理", "requirement": "交付成果文件"})
        project = create("project", {"manager": "项目经理", "scope": "成果文件", "due_date": "2026-11-20"})
        deliverable = create("deliverable", {"project_id": project["id"], "acceptance": "实际文件须可核对"}, False)
        payload = "这是经过实际上传的成果文件。".encode()
        response = client.post(f'/api/enterprise/records/{deliverable["id"]}/materials',
                               data={"version": deliverable["version"], "idempotency_key": "http-file"},
                               files={"file": ("成果.txt", payload, "text/plain")})
        assert response.status_code == 200, response.text
        material = response.json()["material"]
        assert material["sha256"] == hashlib.sha256(payload).hexdigest()
        deliverable = approve(response.json()["record"])
        body = {"version": deliverable["version"], "material_id": material["id"], "accepted_date": "2026-11-10",
                "confirmed_by": "本地人工验收者", "evidence": "核对原始文件", "idempotency_key": "http-accept"}
        for name, record in (("contract", contract), ("obligation", obligation), ("project", project), ("customer", customer)):
            body[name + "_id"], body[name + "_version"] = record["id"], current(record)["version"]
        acceptance = post(f'/api/enterprise/revenue/deliverables/{deliverable["id"]}/accept', body)["acceptance"]
        assert acceptance["material_sha256"] == material["sha256"]
        assert post(f'/api/enterprise/revenue/deliverables/{deliverable["id"]}/accept', body)["replayed"]
        status = client.get("/api/enterprise/revenue/command-status", params={"record_id": deliverable["id"], "action": "accept", "idempotency_key": "http-accept"})
        assert status.status_code == 200 and status.json()["found"]
        receivable = create("receivable", {"counterparty": "HTTP本地客户", "amount": "1000", "currency": "CNY", "due_date": "2026-11-30"})
        recognized = post(f'/api/enterprise/revenue/receivables/{receivable["id"]}/recognize', {
            "version": receivable["version"], "acceptance_id": acceptance["id"], "recognized_date": "2026-11-10",
            "evidence": "验收后本地确认应收", "idempotency_key": "http-recognize"})["recognition"]

        def summary():
            response = client.get("/api/enterprise/revenue/summary", params={"record_id": receivable["id"]})
            assert response.status_code == 200, response.text
            return response.json()

        receipts, matches = [], []
        for amount, balance in (("400", "600"), ("600", "0")):
            receipt = post("/api/enterprise/revenue/collections", {"version": current(receivable)["version"],
                "recognition_id": recognized["id"], "customer_id": customer["id"], "source_system": "manual-http",
                "source_reference": amount, "amount": amount, "currency": "CNY", "received_date": "2026-11-10",
                "evidence": "人工凭据并非银行回执", "idempotency_key": "http-collect-" + amount})["receipt"]
            matched = post(f'/api/enterprise/revenue/collections/{receipt["id"]}/reconcile', {
                "version": current(receivable)["version"], "idempotency_key": "http-match-" + amount})["match"]
            receipts.append(receipt)
            matches.append(matched)
            assert summary()["totals"]["balance_amount"] == balance
        assert summary()["totals_visibility"] == "full"
        assert "银行到账" in summary()["boundary"]
        extra = post("/api/enterprise/revenue/collections", {"version": current(receivable)["version"],
            "recognition_id": recognized["id"], "customer_id": customer["id"], "source_system": "manual-http",
            "source_reference": "over", "amount": "10", "currency": "CNY", "received_date": "2026-11-10",
            "evidence": "差异凭据", "idempotency_key": "http-over"})["receipt"]
        rejected = client.post(f'/api/enterprise/revenue/collections/{extra["id"]}/reconcile', json={
            "version": current(receivable)["version"], "idempotency_key": "reject-over"})
        assert rejected.status_code == 409
        assert summary()["totals"]["difference_amount"] == "10"
        failed_status = client.get("/api/enterprise/revenue/command-status", params={"record_id": receivable["id"], "action": "reconcile", "idempotency_key": "reject-over"})
        assert failed_status.status_code == 200 and not failed_status.json()["found"]
        original_match_id = matches[-1]["id"]
        reversed_ = post(f'/api/enterprise/revenue/entries/match/{original_match_id}/reverse', {
            "version": current(receivable)["version"], "reason": "人工纠错", "idempotency_key": "http-reverse"})
        assert reversed_["reversal"]["entry_id"] == original_match_id
        assert summary()["totals"]["balance_amount"] == "600"
        assert next(item for item in summary()["matches"] if item["id"] == original_match_id)["status"] == "reversed"
        downloaded = client.get(f'/api/enterprise/materials/{material["id"]}/download')
        assert downloaded.status_code == 200 and downloaded.content == payload
