"""Exercise model strategy APIs using real cookie sessions and no remote provider calls."""

from fastapi.testclient import TestClient

from hive.api import create_app


def test_model_routing_uses_real_private_settings_and_preview_without_dispatch(tmp_path, monkeypatch):
    app = create_app(tmp_path, run_workers=False)

    async def forbidden(*args, **kwargs):
        raise AssertionError("Preview must not issue a provider request")

    monkeypatch.setattr("hive.provider.ModelProvider.request", forbidden)
    route = "/api/providers/routing"
    preview = "/api/providers/route-preview"
    with TestClient(app) as owner, TestClient(app) as other:
        assert owner.get(route).status_code == 401
        for client, email in ((owner, "owner@example.test"), (other, "other@example.test")):
            client.post("/api/auth/register", json={"email": email, "password": "routing isolated account"}).raise_for_status()
        initial = owner.get(route).json()
        assert initial["version"] == 0 and initial["policy"]["strategy"] == "priority"
        config = {"name": "Budget", "model": "budget", "api_key": "secret-placeholder",
                  "base_url": "https://example.invalid/v1", "routing": {
                      "api_format": "openai-responses", "reasoning_effort": "low",
                      "pricing": {"currency": "CNY", "input_per_million": "0.25", "output_per_million": "1.75"},
                  }}
        saved = owner.post("/api/providers", json=config)
        saved.raise_for_status()
        assert "secret-placeholder" not in saved.text
        provider_id = saved.json()["id"]
        payload = {"version": 0, "policy": {"strategy": "economy", "currency": "CNY", "max_output_tokens": 512}}
        response = owner.put(route, json=payload)
        assert response.json()["version"] == 1
        assert owner.put(route, json=payload).status_code == 409
        assert owner.get(route, headers={"X-Expected-User-Id": "other"}).status_code == 409
        assert other.get(route).json() == initial
        assert other.post(preview, json={"input_tokens": 100, "provider_id": provider_id}).status_code == 404
        assert other.post(preview, json={"input_tokens": 100}).status_code == 409
        choice = owner.post(preview, json={"mode": "colony", "input_tokens": 4000})
        choice.raise_for_status()
        result = choice.json()
        assert result["selected_by"] == "economy"
        assert result["api_format"] == "openai-responses"
        assert result["estimated_cost"] == "0.001896"
        assert not {"api_key", "base_url", "pricing"}.intersection(result)
        assert owner.get(route + "/usage").json() == []
        assert owner.get(route + "/usage?limit=0").status_code == 422
        url = f"/api/providers/{provider_id}"
        malformed = owner.patch(url, json={"routing": {"pricing": {"input_per_million": -1}}})
        assert malformed.status_code == 422 and "secret-placeholder" not in malformed.text
        revision = saved.json()["version"]
        assert owner.patch(url, json={"enabled": True, "expected_version": revision}).json()["routing"]["pricing"]["currency"] == "CNY"
        assert owner.patch(url, json={"priority": 4, "expected_version": revision}).status_code == 409
        changed = owner.patch(url, json={"model": "different"})
        changed.raise_for_status()
        assert changed.json()["routing"] is None
        assert owner.post(preview, json={"input_tokens": 4000}).json()["estimated_cost"] is None
        assert owner.put(route, json={"version": 1, "policy": {"max_estimated_cost": "0.05"}}).status_code == 422
        owner.put(route, json={"version": 1, "policy": {"max_estimated_cost": "0.05", "currency": "CNY"}}).raise_for_status()
        blocked = owner.post(preview, json={"input_tokens": 4000})
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "model_cost_budget"
