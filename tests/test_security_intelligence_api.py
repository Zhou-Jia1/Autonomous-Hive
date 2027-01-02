"""Private advisory import and asset correlation via the real authenticated API."""

from test_security_commercial_api import client as _client

client = _client


def test_advisory_import_exact_replay_and_asset_match_are_not_vulnerability_proofs(client):
    browser, app, actor, project, _ = client
    path = f"/api/platform/v1/security/projects/{project['id']}/intelligence"
    body = {
        "project_version": project["version"],
        "source_type": "manual",
        "source_url": "https://example.com/advisories",
        "source_published_at": "2026-11-01T12:00:00Z",
        "records": [
            {
                "advisory_id": "CVE-2026-12345",
                "title": "Synthetic fixture advisory",
                "published_at": "2026-11-01T10:00:00Z",
                "affected": [
                    {"ecosystem": "npm", "name": "fixture-private-component", "versions": ["1.0.0"]}
                ],
            }
        ],
    }
    headers = {"Idempotency-Key": "import"}
    response = browser.post(path + "/imports", json=body, headers=headers)
    assert response.status_code == 201, response.text
    assert response.json()["source_verified"] is False
    assert browser.post(path + "/imports", json=body, headers=headers).json() == response.json()
    asset = app.state.security_workbench.add_asset(
        actor, project["id"], {"url": "https://example.com"}, "asset"
    )
    matched = browser.post(
        path + "/matches",
        json={
            "project_version": project["version"],
            "assets": [
                {
                    "asset_id": asset["id"],
                    "components": [
                        {"ecosystem": "npm", "name": "fixture-private-component", "version": "1.0.0"}
                    ],
                }
            ],
        },
        headers={"Idempotency-Key": "match"},
    )
    assert matched.status_code == 201, matched.text
    assert matched.json()["results"][0]["status"] == "metadata_match"
    assert matched.json()["results"][0]["confirmed_vulnerable"] is False
    inventory = browser.get(path).json()
    assert inventory["inventory"]["import_count"] == 1 and inventory["source_verified"] is False
    assert (
        browser.post(
            path + "/imports", json={**body, "source_verified": True}, headers={"Idempotency-Key": "claim"}
        ).status_code
        == 422
    )
