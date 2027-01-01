"""A complete local rehearsal through HTTP, the supervised queue and the read-only release gate."""

import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

from hive.api import create_app
from scripts import rehearsal_model as model
from scripts.evaluate_runs import run


@pytest.fixture
def rehearsal(monkeypatch):
    monkeypatch.setattr(model, "CHAT", True)
    monkeypatch.setattr(model, "DELAY", (0, 0))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(model.app, log_level="error", timeout_graceful_shutdown=1))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 8
            while worker.is_alive() and not server.started and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            yield "http://127.0.0.1:" + str(sock.getsockname()[1]) + "/v1"
        finally:
            server.should_exit = True
            worker.join(5)
            assert not worker.is_alive()


def test_scripted_final_result_with_budget_and_shared_history(tmp_path, rehearsal):
    with TestClient(create_app(tmp_path), headers={"Origin": "http://testserver"}) as client:

        def post(url, payload, key=None):
            result = client.post("/api/" + url, json=payload, headers={"Idempotency-Key": key} if key else {})
            assert result.is_success, (url, result.status_code, result.text[:256])
            return result.json()

        post(
            "auth/register",
            {"email": "user@example.org", "password": "isolated rehearsal owner", "name": "Tour"},
        )
        grant = post("grants", {"name": "Tour grant", "tools": []})
        for rate in [1000, 1]:
            post(
                "providers",
                {
                    "name": "Fixture " + str(rate),
                    "model": model.MODEL,
                    "base_url": rehearsal,
                    "priority": 5 if rate == 1000 else 0,
                    "routing": {
                        "pricing": {
                            "currency": "USD",
                            "input_per_million": rate,
                            "output_per_million": rate * 2,
                        }
                    },
                },
            )
        assert client.get("/api/chat").json()["routing_available"]
        session = post("chat/sessions", {"provider_id": None, "grant_id": grant["id"]}, "parcel-chat")
        path = "chat/sessions/" + session["id"]
        body = {"content": model.PARCELS, "mode": "auto", "cost_budget": {"currency": "USD", "amount": "0.3"}}
        turn = post(path + "/turns", body, "parcel")
        assert post(path + "/turns", body, "parcel") == turn
        deadline = time.monotonic() + 55
        while time.monotonic() < deadline:
            snapshot = client.get("/api/" + path).json()
            last = snapshot["messages"][-1]
            if last["status"] in {"completed", "interrupted", "failed", "restricted"}:
                break
            time.sleep(0.15)
        assert last["status"] == "completed", last
        assert len(snapshot["messages"]) == 2 and last["content"] == model.ANSWER
        assert last["budget"]["tokens"]["reserved"] == 0 and last["budget"]["cost"]["used"] != "0"
        report = run(client, [{"id": turn["turn_id"], "check": {"expected": {"answer": model.ANSWER}}}])
        assert report["passed"] and report["runs"][0]["metrics"]["specialist_handoffs"] == 1
        direct = post(path + "/turns", {**body, "mode": "direct"}, "one-more")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            tail = client.get("/api/" + path).json()["messages"][-1]
            if tail["status"] == "completed":
                break
            time.sleep(0.1)
        assert tail["content"] == model.ANSWER and tail["turn_id"] == direct["turn_id"]
        assert "swarm" not in tail and tail["budget"]["tokens"]["used"] == 92
