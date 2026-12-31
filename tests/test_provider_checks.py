import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.provider import api_bases


@pytest.fixture
def compatible_service():
    state = {"calls": [], "list_status": 200, "test_status": 200, "valid": True}

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, body, content_type="application/json"):
            content = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            state["calls"].append(("GET", self.path, self.headers.get("Authorization"), None))
            if self.path == "/models":
                return self.respond(200, "<html>Gateway home page</html>", "text/html")
            if self.path != "/v1/models":
                return self.respond(404, {})
            if state["list_status"] != 200:
                return self.respond(
                    state["list_status"], {"error": {"message": "never expose upstream secrets"}}
                )
            self.respond(200, {"data": [{"id": "zeta"}, {"id": "alpha"}, {"id": "alpha"}, {"id": None}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["calls"].append(("POST", self.path, self.headers.get("Authorization"), body))
            if self.path != "/v1/chat/completions":
                return self.respond(404, {})
            if state["test_status"] != 200:
                return self.respond(state["test_status"], {"error": "never expose upstream secrets"})
            content = (
                json.dumps({"action": "complete", "summary": "Works", "output": {"ok": True}})
                if state["valid"]
                else "not JSON"
            )
            self.respond(200, {"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 23}})

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", state
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def signed_client(tmp_path):
    with TestClient(create_app(tmp_path, run_workers=False)) as client:
        client.post(
            "/api/auth/register", json={"email": "checks@example.com", "password": "a long test password"}
        )
        yield client


def test_discover_models_before_saving_normalizes_api_root(signed_client, compatible_service):
    base, state = compatible_service
    response = signed_client.post("/api/providers/models", json={"base_url": base, "api_key": "probe-key"})
    assert response.status_code == 200
    assert response.json() == {"base_url": base + "/v1", "models": [{"id": "alpha"}, {"id": "zeta"}]}
    assert [call[1] for call in state["calls"]] == ["/models", "/v1/models"]
    assert all(call[2] == "Bearer probe-key" for call in state["calls"])
    assert signed_client.get("/api/providers").json() == []


def test_model_probe_calls_selected_model_and_respects_output_parameter(signed_client, compatible_service):
    base, state = compatible_service
    response = signed_client.post(
        "/api/providers/test",
        json={
            "base_url": base,
            "model": "alpha",
            "api_key": "probe-key",
            "output_token_parameter": "max_completion_tokens",
            "max_output_tokens": 4096,
        },
    )
    assert response.status_code == 200
    result = response.json()
    assert result["ok"] is True and result["tokens"] == 23 and result["latency_ms"] >= 0
    assert result["model"] == "alpha" and result["base_url"] == base + "/v1"
    call = state["calls"][-1]
    assert call[1] == "/v1/chat/completions" and call[3]["model"] == "alpha"
    assert call[3]["max_completion_tokens"] == 1024 and "max_tokens" not in call[3]
    assert call[3]["response_format"] == {"type": "json_object"}
    assert "probe-key" not in response.text
    assert signed_client.get("/api/tasks").json() == []


def test_saved_key_can_be_used_without_editing_or_revealing_it(signed_client, compatible_service):
    base, state = compatible_service
    saved = signed_client.post(
        "/api/providers",
        json={"name": "Saved", "base_url": base + "/v1", "model": "alpha", "api_key": "saved-probe-key"},
    ).json()
    assert signed_client.post("/api/providers/models", json={"provider_id": saved["id"]}).status_code == 200
    response = signed_client.post("/api/providers/test", json={"provider_id": saved["id"]})
    assert response.status_code == 200
    assert all(call[2] == "Bearer saved-probe-key" for call in state["calls"])
    assert "saved-probe-key" not in response.text
    assert signed_client.get("/api/providers").json() == [saved]


def test_probe_rejects_cross_tenant_saved_key(signed_client, compatible_service):
    base, state = compatible_service
    saved = signed_client.post(
        "/api/providers",
        json={"name": "Private", "base_url": base + "/v1", "model": "alpha", "api_key": "private-key"},
    ).json()
    signed_client.post(
        "/api/auth/register", json={"email": "outsider@example.com", "password": "another long password"}
    )
    response = signed_client.post("/api/providers/models", json={"provider_id": saved["id"]})
    assert response.status_code == 404 and not state["calls"]


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_probe_returns_actionable_redacted_service_errors(signed_client, compatible_service, status):
    base, state = compatible_service
    state["list_status"] = status
    response = signed_client.post(
        "/api/providers/models", json={"base_url": base + "/v1", "api_key": "probe-key"}
    )
    assert response.status_code == 502 and str(status) in response.json()["detail"]
    assert "upstream secrets" not in response.text and "probe-key" not in response.text


def test_probe_requires_model_and_verifies_structured_output(signed_client, compatible_service):
    base, state = compatible_service
    assert signed_client.post("/api/providers/test", json={"base_url": base}).status_code == 422
    assert not state["calls"]
    state["valid"] = False
    response = signed_client.post("/api/providers/test", json={"base_url": base + "/v1", "model": "alpha"})
    assert response.status_code == 502 and "structured output" in response.json()["detail"]


def test_probe_requires_authentication(tmp_path):
    with TestClient(create_app(tmp_path, run_workers=False)) as client:
        for endpoint in ("models", "test"):
            assert client.post(f"/api/providers/{endpoint}", json={}).status_code == 401


def test_provider_urls_normalize_suffixes_and_reject_embedded_credentials():
    assert api_bases("https://model.example/v1/chat/completions") == ["https://model.example/v1"]
    assert api_bases("https://model.example/custom/models") == [
        "https://model.example/custom",
        "https://model.example/custom/v1",
    ]
    from urllib.parse import urlunsplit
    for url in (
        "file:///tmp/models",
        urlunsplit(("https", f"fixture:{id(api_bases)}@model.example", "/v1", "", "")),
        "https://model.example/v1?key=secret",
        "https://model.example:99999/v1",
        "https://[bad-ipv6]/v1",
        "https://@model.example/v1",
    ):
        with pytest.raises(ValueError):
            api_bases(url)
