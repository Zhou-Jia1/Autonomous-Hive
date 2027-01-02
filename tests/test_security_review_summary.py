"""Read-side project review using private records, a real SQLite database and the authenticated ASGI route."""

import pytest
from test_security_commercial_api import client as _commercial_client

from hive.platform_v1.identity import IdentityService
from hive.security_workbench.repository import FINDINGS, RUNS

client = _commercial_client


def endpoint(project):
    return f"/api/platform/v1/security/projects/{project['id']}/review-summary"


def test_summary_uses_latest_receipts_and_scoped_evidence_without_private_content(client, monkeypatch):
    browser, app, actor, project, proof = client
    svc, key = app.state.security_workbench, project["id"]
    outside = svc.create_project(
        actor,
        {"name": "Other project", "grant_id": project["grant_id"], "targets": project["targets"]},
        "separate",
    )
    foreign_proof = svc.record_evidence(actor, outside["id"], {"content": "other project content"}, "private")
    secret = "never-return-this-private-material"
    first = svc.create_finding(actor, key, {"title": secret, "evidence_ids": [proof["id"]]}, "f1")
    svc.update_finding(
        actor, first["id"], {"version": first["version"], "status": "fixed", "reason": secret}, "close"
    )
    second = svc.create_finding(actor, key, {"title": "Unlinked", "classification": "candidate"}, "f2")
    # Simulate a legacy broken link that could not be written through the current API.
    with svc.repo.transaction() as c:
        svc.store._update(
            c, svc._resource(c, actor, FINDINGS, second["id"]), actor, {"evidence_ids": [foreign_proof["id"]]}
        )
    svc.create_finding(actor, outside["id"], {"title": secret}, "outsider")
    asset = svc.add_asset(actor, key, {"url": "https://example.com/document"}, "a1")
    svc.add_asset(actor, key, {"url": "https://example.com/other"}, "a2")
    run = svc.create_run(actor, key, {"assets": [asset["id"]]}, "r1")
    with svc.repo.transaction() as c:
        persisted = svc._resource(c, actor, RUNS, run["id"])
        svc.store._update(c, persisted, actor, {"status": "running"})
        task = svc.store._get(c, "tasks", run["task_id"], actor)
        svc.store._update(c, task, actor, {"status": "running"})
    for i, status in enumerate(("failed", "observed")):
        svc.record_check_result(
            actor, run["id"], asset["id"], "http.configuration", {"status": status}, f"r{i}"
        )
    with svc.repo.transaction() as c:
        svc.store._update(c, svc._resource(c, actor, RUNS, run["id"]), actor, {"status": "completed"})
        # Future event kinds and their payloads cannot expose secrets through this summary.
        svc.repo.event(c, actor, key, secret, {"note": secret})
    svc.create_report(actor, key, {"title": secret}, "all")
    summary = browser.get(endpoint(project))
    assert summary.status_code == 200, summary.text
    data = summary.json()
    assert (
        data["coverage"]
        == svc.coverage(actor, key)["summary"]
        == {
            "total": 2,
            "tested": 1,
            "observed": 1,
            "unreviewed": 1,
            "passed": 0,
            "skipped": 0,
            "failed": 0,
            "blocked": 0,
        }
    )
    assert data["findings"] == {"total": 2, "pending_review": 1, "without_evidence": 1}
    assert data["evidence"] == {"total": 1}
    assert data["reports"] == {"total": 1, "project_wide": 1, "completed_runs_without_run_report": 1}
    assert data["runs"] == {"total": 1, "by_status": {"completed": 1}}
    assert len(data["recent_activity"]) == 10
    seqs = [event["seq"] for event in data["recent_activity"]]
    assert len(set(seqs)) == len(seqs) and seqs == sorted(seqs, reverse=True)
    assert all(set(event) == {"seq", "type", "created_at"} for event in data["recent_activity"])
    assert all(
        marker not in summary.text
        for marker in (foreign_proof["id"], proof["id"], secret, asset["url"], actor.user_id)
    )
    assert "no-store" in {item.strip() for item in summary.headers["Cache-Control"].split(",")}
    svc.create_report(actor, key, {"title": secret, "run_id": run["id"]}, "run")
    monkeypatch.setattr(
        svc.archive, "read", lambda *_: pytest.fail("Read-side counts opened a private archive")
    )

    def counts():
        with svc.repo.read() as c:
            return tuple(
                c.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
                for table in ("documents", "events")
            )

    before = counts()
    r = browser.get(endpoint(project))
    assert r.json()["reports"] == {"total": 2, "project_wide": 1, "completed_runs_without_run_report": 0}
    assert r.json() == browser.get(endpoint(project)).json() and counts() == before


def test_empty_scope_and_foreign_owners(client):
    browser, app, actor, project, _ = client
    svc, auth = app.state.security_workbench, app.state.auth
    empty = svc.create_project(
        actor, {"name": "Empty", "grant_id": project["grant_id"], "targets": project["targets"]}, "empty"
    )
    summary = browser.get(endpoint(empty)).json()
    assert summary["project_id"] == empty["id"] and set(summary["coverage"].values()) == {0}
    assert summary["runs"] == {"total": 0, "by_status": {}}
    assert summary["evidence"]["total"] == summary["reports"]["total"] == summary["findings"]["total"] == 0
    assert [row["type"] for row in summary["recent_activity"]] == ["security.project.created"]
    browser.cookies.clear()
    assert browser.get(endpoint(project)).status_code == 401
    teammate, team_token = auth.register(
        "teammate@example.test", "isolated-password", "Team member", invite_token=auth.invite(actor)
    )
    assert teammate.tenant_id == actor.tenant_id
    _, foreign_token = auth.register("other@example.test", "isolated-password", "Other owner")
    for token in (team_token, foreign_token):
        browser.cookies.clear()
        browser.cookies.set("hive_session", token)
        denied = browser.get(endpoint(project))
        missing = browser.get(endpoint({"id": "missing-private-project"}))
        assert denied.status_code == missing.status_code == 404
        assert denied.json()["error"]["message"] == missing.json()["error"]["message"]
        assert "recent_activity" not in denied.text


@pytest.mark.parametrize("changes", [{"revoked": True}, {"expires_at": 0.1}])
def test_execution_grant_expiry_preserves_history_and_denies_start(client, changes):
    browser, app, actor, project, _ = client
    svc = app.state.security_workbench
    report = svc.create_report(actor, project["id"], {"title": "Historical review"}, "archived-report")
    baseline = browser.get(endpoint(project)).json()
    app.state.store.update("grants", project["grant_id"], actor, changes)
    summary = browser.get(endpoint(project))
    assert summary.status_code == 200 and summary.json() == baseline
    base = f"/api/platform/v1/security/projects/{project['id']}"
    assert browser.get(base + "/workspace").status_code == 200
    assert browser.get(f"/api/platform/v1/security/reports/{report['id']}/content").status_code == 200
    denied = browser.post(base + "/runs", json={}, headers={"Idempotency-Key": "expired-start"})
    assert denied.status_code == 403
    assert browser.get(endpoint(project)).json()["runs"] == {"total": 0, "by_status": {}}


def test_ended_assignment_hides_review_even_with_active_grant(client):
    browser, app, actor, project, _ = client
    svc = app.state.security_workbench
    repo = svc.store._security_platform_repository
    assignment = IdentityService(repo).bootstrap(actor, {"company_name": "Review tenant"})["assignment"]
    scoped = svc.create_project(
        actor,
        {
            "name": "Assignment review",
            "grant_id": project["grant_id"],
            "targets": project["targets"],
            "assignment_id": assignment["id"],
        },
        "assigned",
    )
    assert browser.get(endpoint(scoped)).status_code == 200
    with repo.transaction() as c:
        repo.replace(
            c,
            "org_assignments",
            actor.tenant_id,
            assignment["id"],
            {**assignment, "status": "ended"},
            expected_version=assignment["data_version"],
        )
    assert browser.get(endpoint(scoped)).status_code == 403
    assert browser.get(endpoint(project)).status_code == 200
