"""Run the release gate against real application routes with isolated data."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from test_replay_eval import complete

from hive.api import create_app
from scripts.evaluate_runs import cases, endpoint, run


@pytest.mark.asyncio
async def test_batch_uses_the_session_without_dispatching_or_disclosing_outputs(environment):
    store, owner, *_ = environment
    previous = await complete(environment)
    current = await complete(environment, 80)
    before = store.list("reservations", owner)
    batch = [
        {
            "id": current["id"],
            "check": {
                "expected": {"answer": 42},
                "baseline_id": previous["id"],
                "fail_on_token_increase": True,
            },
        }
    ]
    with TestClient(create_app(store.data_dir, run_workers=False)) as client:
        assert run(client, batch)["runs"][0]["http"] == 401
        login = client.post(
            "/api/auth/login", json={"email": "owner@example.com", "password": "correct horse battery"}
        )
        assert login.status_code == 200
        passed = run(client, batch)
        assert passed["passed"] and passed["runs"][0]["delta"]["tokens"] == -40
        failed = run(
            client,
            batch
            + [
                {"id": current["id"], "check": {"expected": {"answer": "sensitive-test-value"}}},
                {"id": "missing-task"},
            ],
        )
        assert not failed["passed"] and failed["runs"][0]["passed"]
        assert "sensitive-test-value" not in json.dumps(failed)
        assert "goal" not in failed["runs"][1] and "output" not in failed["runs"][1]
    assert store.list("reservations", owner) == before


def test_malformed_unauthorized_and_redirected_batches_never_pass(tmp_path):
    for url in [
        "http://public.example",
        "http://localhost@example.org",
        "https://example.org/api",
        "ftp://localhost",
    ]:
        with pytest.raises(ValueError):
            endpoint(url)
    assert endpoint("http://127.0.0.1:8000/") == "http://127.0.0.1:8000"
    path = tmp_path / "cases.json"
    for bad in [[], [{"id": "../other"}], [{"id": "simple", "check": 2}]]:
        path.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            cases(path)

    def send(request):
        assert request.url.path == "/api/tasks/example/evaluate"
        return httpx.Response(200, json={"passed": True})

    with httpx.Client(transport=httpx.MockTransport(send), base_url="http://localhost") as client:
        assert not run(client, [{"id": "example"}])["passed"]
