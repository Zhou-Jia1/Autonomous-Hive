from fastapi.testclient import TestClient

from hive.api import create_app


def test_grant_scope_edits_preserve_newer_edits_and_revocation(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as owner, TestClient(app) as other:
        for client, email in ((owner, "owner@example.test"), (other, "other@example.test")):
            client.post("/api/auth/register", json={"email": email, "password": "a long enough password"}).raise_for_status()
        grant = owner.post("/api/grants", json={"name": "Scope", "tools": ["security.check.execute"]}).json()
        url = f"/api/grants/{grant['id']}"
        match = {"If-Match": f'"{grant["version"]}"'}
        assert other.patch(url, headers=match, json={"domains": ["example.test"]}).status_code in (403, 404)
        assert owner.patch(url, headers={"If-Match": "*"}, json={"domains": []}).status_code == 422
        change = owner.patch(url, headers=match, json={"domains": ["example.test"]})
        change.raise_for_status()
        assert change.json()["tools"] == grant["tools"]
        assert owner.patch(url, headers=match, json={"domains": ["other.test"]}).status_code == 409
        # A legacy client patching a different field does not replace the domain list.
        result = owner.patch(url, json={"name": "Scoped checks"}).json()
        assert result["domains"] == ["example.test"]
        owner.post(url + "/revoke").raise_for_status()
        assert owner.patch(url, headers={"If-Match": str(result["version"])}, json={"domains": []}).status_code == 409
        saved = owner.get("/api/grants").json()[0]
        assert saved["revoked"] and saved["domains"] == ["example.test"]


def test_user_flow_and_team_isolation(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as alice, TestClient(app) as bob:
        assert alice.get("/api/tasks").status_code == 401
        response = alice.post(
            "/api/auth/register",
            json={"email": "alice@example.com", "password": "a long enough password", "name": "Alice"},
        )
        assert response.status_code == 200
        grant = alice.post("/api/grants", json={"name": "Files"}).json()
        provider = alice.post(
            "/api/providers",
            json={
                "name": "Local model",
                "model": "local",
                "base_url": "http://127.0.0.1:1/v1",
                "api_key": "sensitive",
            },
        ).json()
        assert "api_key" not in provider
        task = alice.post(
            "/api/tasks",
            json={
                "title": "Private task",
                "goal": "Produce a file",
                "provider_id": provider["id"],
                "grant_id": grant["id"],
            },
        ).json()
        assert task["status"] == "queued"
        assert alice.get(f"/api/tasks/{task['id']}").status_code == 200
        bob.post(
            "/api/auth/register",
            json={"email": "bob@example.com", "password": "another long password", "name": "Bob"},
        )
        assert bob.get("/api/tasks").json() == []
        assert bob.get(f"/api/tasks/{task['id']}").status_code == 404
        assert (
            alice.post(f"/api/tasks/{task['id']}/control", json={"action": "mode", "mode": "hive"}).json()[
                "pending_mode"
            ]
            == "hive"
        )
        assert (
            alice.post(f"/api/tasks/{task['id']}/control", json={"action": "pause"}).json()["status"]
            == "paused"
        )
        assert alice.post("/api/auth/logout").status_code == 200
        assert alice.get("/api/tasks").status_code == 401


def test_workflow_cycles_rejected(tmp_path):
    with TestClient(create_app(tmp_path, run_workers=False)) as client:
        client.post("/api/auth/register", json={"email": "owner@example.com", "password": "a long password"})
        response = client.post(
            "/api/workflows",
            json={
                "name": "Invalid",
                "steps": [
                    {"id": "a", "goal": "A", "depends_on": ["b"]},
                    {"id": "b", "goal": "B", "depends_on": ["a"]},
                ],
            },
        )
        assert response.status_code == 422


def test_task_detail_separates_current_plan_from_historical_branches(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    user, cookie = app.state.auth.register("plans@example.com", "a long password", "Owner")
    runtime, store = app.state.runtime, app.state.store
    parent = runtime.create_task(user, {"title": "Plan", "goal": "Deliver", "mode": "hive"})
    old = runtime.create_task(
        user,
        {"title": "Old", "goal": "Old", "mode": "hive"},
        parent_id=parent["id"],
        root_id=parent["id"],
        parent_goal_version=1,
    )
    store.append_feedback(user, parent["id"], "Use a new method")
    current = runtime.create_task(
        user,
        {"title": "Current", "goal": "Current", "mode": "hive"},
        parent_id=parent["id"],
        root_id=parent["id"],
        parent_goal_version=2,
    )
    with TestClient(app) as client:
        client.cookies.set("hive_session", cookie)
        response = client.get(f"/api/tasks/{parent['id']}")
        assert response.status_code == 200
        data = response.json()
        assert {child["id"] for child in data["children"]} == {old["id"], current["id"]}
        assert [child["id"] for child in data["current_children"]] == [current["id"]]
        assert [child["id"] for child in data["historical_children"]] == [old["id"]]
        assert data["historical_children"][0]["cancellation_kind"] == "replanned"


def test_logout_revokes_the_authenticated_bearer_when_cookie_is_also_present(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    user, cookie = app.state.auth.register("owner@example.com", "a long password", "Owner")
    _, bearer = app.state.auth.login("owner@example.com", "a long password")
    with TestClient(app) as client:
        client.cookies.set("hive_session", cookie)
        response = client.post("/api/auth/logout", headers={"Authorization": f"Bearer {bearer}"})
        assert response.status_code == 200
        assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {bearer}"}).status_code == 401
        assert app.state.auth.authenticate(cookie) == user
