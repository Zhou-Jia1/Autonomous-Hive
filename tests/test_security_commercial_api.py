"""Real ASGI authenticated flows across commercial services, without network/model use."""

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("HIVE_DATABASE_URL", raising=False)
    for name in ("SECURITY", "ASSISTANT", "CODING"):
        monkeypatch.setenv(f"HIVE_{name}_WORKER_ENABLED", "false")
    app = create_app(tmp_path, run_workers=False)
    actor, token = app.state.auth.register("commercial@example.test", "real-test-password-123", "安全管理员")
    store = app.state.store
    grant = store.create(
        "grants", {"name": "测试范围", "tools": ["security.*"], "domains": ["example.com"]}, actor
    )
    service = app.state.security_workbench
    project = service.create_project(
        actor,
        {"name": "Commercial contract", "grant_id": grant["id"], "targets": [{"url": "https://example.com"}]},
        "project",
    )
    proof = service.record_evidence(actor, project["id"], {"content": "reviewed local sample"}, "evidence")
    with TestClient(app) as browser:
        assert (
            browser.get(f"/api/platform/v1/security/projects/{project['id']}/assurance/graph").status_code
            == 401
        )
        browser.cookies.set("hive_session", token)
        browser.headers["Origin"] = "http://testserver"
        yield browser, app, actor, project, proof


def test_project_domain_refusal_identifies_the_field_without_broadening_access(client):
    browser, _app, _actor, project, _proof = client
    response = browser.post("/api/platform/v1/security/projects", headers={"Idempotency-Key": "domain-denied"},
                            json={"name": "Site review", "grant_id": project["grant_id"],
                                  "targets": [{"url": "https://unlisted.example.test/app"}]})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "SECURITY_TARGET_DOMAIN_NOT_GRANTED"
    assert browser.get("/api/grants").json()[0]["domains"] == ["example.com"]


def test_commercial_knowledge_governance_and_report_flow(client):
    browser, _app, _actor, project, proof = client
    prefix = "/api/platform/v1/security"
    path = f"{prefix}/projects/{project['id']}"

    def post(url, body, key):
        result = browser.post(url, json=body, headers={"Idempotency-Key": key})
        assert result.status_code in (200, 201), result.text
        return result.json()

    assert browser.get(path + "/assurance/graph").status_code == 200
    goal = post(
        path + "/assurance/goals",
        {
            "title": "提供实际证据",
            "proof_ids": [proof["id"]],
            "criteria": [{"id": "proof", "kind": "evidence_present", "minimum_level": "L1"}],
        },
        "goal",
    )
    evaluated = post(
        f"{prefix}/assurance/goals/{goal['id']}/evaluate", {"version": goal["version"]}, "evaluate"
    )
    assert evaluated["status"] == "proved"
    baseline = post(path + "/assurance/regressions", {}, "baseline")
    assert len(browser.get(path + "/assurance/regressions").json()["items"]) == 1
    comparison = post(f"{prefix}/assurance/regressions/{baseline['id']}/compare", {}, "compare")
    assert comparison["offline"] is True
    result = post(path + "/verification/results", {"check_id": "jwt.configuration", "sample": {}}, "verify")
    assert result["status"] == "unknown"
    proposal = post(
        path + "/knowledge/proposals",
        {
            "name": "复核经验",
            "domain": "web",
            "summary": "测试方法与限制",
            "entries": [{"title": "只读复核", "summary": "有证据再验收", "evidence_ids": [proof["id"]]}],
        },
        "proposal",
    )
    for decision in ["approve", "publish"]:
        proposal = post(
            f"{prefix}/knowledge/proposals/{proposal['id']}/review",
            {
                "version": proposal["version"],
                "decision": decision,
                "reason": "人工核对证据",
                "human_confirmed": True,
            },
            decision,
        )
    assert browser.get(path + "/knowledge/search?q=只读").status_code == 200
    policy = browser.put(
        path + "/governance",
        json={"version": 0, "max_requests": 2, "per_host_requests": 2},
        headers={"Idempotency-Key": "policy"},
    )
    assert policy.status_code == 200, policy.text
    report = post(path + "/reports", {}, "report")
    response = browser.get(f"{prefix}/reports/{report['id']}/export")
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert "word/document.xml" in archive.namelist()
    assert browser.post(path + "/knowledge/proposals", json={}).status_code == 422
    assert browser.get(path + "/capability-health").json()["execution"]["arbitrary_commands"] is False


def test_private_data_and_cross_origin_mutations_are_denied(client):
    browser, app, _actor, project, _ = client
    path = f"/api/platform/v1/security/projects/{project['id']}"
    denied = browser.post(
        path + "/assurance/goals",
        json={},
        headers={"Origin": "https://unrelated.invalid", "Idempotency-Key": "csrf"},
    )
    assert denied.status_code == 403
    _other, token = app.state.auth.register("other@example.test", "real-test-password-123", "另一账户")
    browser.cookies.set("hive_session", token)
    for endpoint in [
        "/assurance/graph",
        "/assurance/goals",
        "/knowledge",
        "/governance",
        "/verification/results",
    ]:
        assert browser.get(path + endpoint).status_code in (403, 404)


def test_cleanup_api_reauth_and_exact_replay_preserve_accounts_and_grants(client):
    browser, app, actor, project, proof = client
    path = f"/api/platform/v1/security/projects/{project['id']}/maintenance"
    grants = app.state.store.query("grants", actor)
    preview = browser.post(path + "/preview", json={}, headers={"Idempotency-Key": "preview"})
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["status"] == "ready" and plan["secure_erasure"] is False
    body = {key: plan[key] for key in ["confirmation", "project_version", "preview_nonce", "snapshot_digest"]}
    wrong = browser.post(
        path + "/reset",
        json={**body, "password": "incorrect-test-password"},
        headers={"Idempotency-Key": "wrong"},
    )
    assert wrong.status_code == 403
    body["password"] = "real-test-password-123"
    cleared = browser.post(path + "/reset", json=body, headers={"Idempotency-Key": "reset"})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["secure_erasure"] is False
    replay = browser.post(path + "/reset", json=body, headers={"Idempotency-Key": "reset"})
    assert replay.status_code == 200 and replay.json() == cleared.json()
    assert app.state.store.query("grants", actor) == grants
    assert browser.get("/api/auth/me").status_code == 200
    assert app.state.security_workbench.archive.read(actor, proof["sha256"]) == b"reviewed local sample"
