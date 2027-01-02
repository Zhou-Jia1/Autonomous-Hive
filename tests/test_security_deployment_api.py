"""HTTP and storage contracts for the project-scoped deployment workbench."""

import json
from uuid import UUID

import pytest
from test_security_commercial_api import client as _commercial_client

from hive.security_workbench.deployment import ASSESSMENTS
from hive.store import AccessError, NotFoundError

client = _commercial_client


def routes(project):
    base = f"/api/platform/v1/security/projects/{project['id']}"
    return base + "/deployment-assessments", base + "/deployment-observation"


def test_actual_process_observation_and_project_history(client):
    browser, app, actor, project, _ = client
    history, observation = routes(project)
    observed = browser.get(observation)
    assert observed.status_code == 200 and "no-store" in observed.headers["Cache-Control"]
    first = observed.json()
    assert first["source"] == "hive_api_process" and first["project_access"] == "granted"
    assert UUID(first["instance_id"]) and first["server_os"] in {"linux", "windows", "other"}
    assert browser.get(observation).json()["instance_id"] == first["instance_id"]
    assert browser.get(history).json()["items"] == []

    other_project = app.state.security_workbench.create_project(
        actor,
        {"name": "隔离校验", "grant_id": project["grant_id"], "targets": project["targets"]},
        "project-two",
    )
    other_history, other_observation = routes(other_project)
    assert browser.get(other_observation).json()["instance_id"] != first["instance_id"]

    body = {"instance_before": first["instance_id"], "authorization_before": "denied"}
    headers = {"Idempotency-Key": "inspection-1"}
    saved = browser.post(history, json=body, headers=headers)
    assert saved.status_code == 201, saved.text
    item = saved.json()
    assert item["observations"] == body and item["assessment"]["status"] == "failed"
    assert item["assessment"]["independently_verified"] is False
    assert browser.post(history, json=body, headers=headers).json() == item
    assert browser.post(history, json={}, headers=headers).status_code == 409
    incomplete = browser.post(history, json={}, headers={"Idempotency-Key": "inspection-2"}).json()
    assert incomplete["assessment"]["status"] == "unknown"
    page = browser.get(history, params={"limit": 1}).json()
    assert page["items"] == [incomplete] and page["next_offset"] == 1
    after = browser.get(history, params={"offset": page["next_offset"], "limit": 1}).json()
    assert after["items"] == [item] and after["next_offset"] is None
    assert page["catalogue"]["fields"] and page["catalogue"]["schema_version"] == 1
    assert browser.get(other_history).json()["items"] == []
    assert browser.get(history, params={"limit": 101}).status_code == 422
    with app.state.store._read_snapshot() as c:
        events = c.execute(
            "SELECT payload FROM events WHERE event_type=?", ("security.deployment.recorded",)
        ).fetchall()
        assert len(events) == 2 and all(first["instance_id"] not in row["payload"] for row in events)
        assert all(set(json.loads(row["payload"])) == {"assessment_id", "project_id"} for row in events)
        assert {json.loads(row["payload"])["assessment_id"] for row in events} == {
            item["id"],
            incomplete["id"],
        }
    with pytest.raises(AccessError):
        app.state.store.update(ASSESSMENTS, item["id"], actor, {"observations": {}})


def test_no_free_text_or_cross_origin_writes(client):
    browser, app, _actor, project, _ = client
    history, _ = routes(project)
    marker = "sensitive-canary-never-echo"
    headers = {"Idempotency-Key": "reusable-after-rejection"}
    for invalid in ({"password": marker}, {"authentication": marker}, {"instance_before": [marker]}):
        result = browser.post(history, json=invalid, headers=headers)
        assert result.status_code == 422 and marker not in result.text
    assert (
        browser.post(history, json={}, headers={**headers, "Origin": "https://other.invalid"}).status_code
        == 403
    )
    assert browser.post(history, json={}).status_code == 422
    assert browser.get(history).json()["items"] == []
    with app.state.store._read_snapshot() as c:
        assert not c.execute("SELECT id FROM documents WHERE data LIKE ?", ("%" + marker + "%",)).fetchone()
    assert browser.post(history, json={}, headers=headers).status_code == 201


def test_authority_rechecked_on_reads_and_replays(client):
    browser, app, actor, project, _ = client
    history, observation = routes(project)
    body, headers = {"page_after": "available"}, {"Idempotency-Key": "protected-request"}
    saved = browser.post(history, json=body, headers=headers).json()
    owner_token = browser.cookies.get("hive_session")
    for email, invitation in (
        ("team@example.test", app.state.auth.invite(actor)),
        ("another@example.test", None),
    ):
        _, token = app.state.auth.register(
            email, "local-test-passphrase", "权限测试", invite_token=invitation
        )
        browser.cookies.set("hive_session", token)
        for endpoint in (history, observation):
            assert browser.get(endpoint).status_code in {403, 404}
        assert browser.post(history, json=body, headers=headers).status_code in {403, 404}
    browser.cookies.set("hive_session", owner_token)
    app.state.store.update("grants", project["grant_id"], actor, {"revoked": True})
    assert browser.get(history).status_code == 403
    assert browser.get(observation).status_code == 403
    assert browser.post(history, json=body, headers=headers).status_code == 403
    with pytest.raises((AccessError, NotFoundError)):
        app.state.store.get(ASSESSMENTS, saved["id"], actor)


def test_failure_to_record_event_rolls_back_assessment_and_retry_key(client, monkeypatch):
    browser, app, _actor, project, _ = client
    history, _ = routes(project)
    headers = {"Idempotency-Key": "atomic-observation"}

    def fail_event(*args, **kwargs):
        raise RuntimeError("local test event failure")

    with monkeypatch.context() as patch:
        patch.setattr(app.state.security_workbench.repo, "event", fail_event)
        with pytest.raises(RuntimeError, match="local test event failure"):
            browser.post(history, json={}, headers=headers)
    assert browser.get(history).json()["items"] == []
    assert browser.post(history, json={}, headers=headers).status_code == 201
