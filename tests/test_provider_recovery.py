import json
import time

import httpx
import pytest

from hive.models import TaskCreate
from hive.provider import ModelProvider, ProviderError
from hive.runtime import Runtime


@pytest.mark.asyncio
async def test_rejected_request_preserves_safe_diagnostics_and_redacts_credential(monkeypatch):
    def handler(request):
        return httpx.Response(
            400,
            headers={"x-request-id": "request-123"},
            json={
                "error": {
                    "code": "unsupported_parameter",
                    "param": "max_tokens",
                    "message": "Use max_completion_tokens. Bearer test-private-key",
                    "api_key": "another-private-key",
                },
            },
        )

    original = httpx.AsyncClient
    monkeypatch.setattr(
        "hive.provider.httpx.AsyncClient",
        lambda **options: original(transport=httpx.MockTransport(handler), **options),
    )
    with pytest.raises(ProviderError) as caught:
        await ModelProvider().decide(
            {"base_url": "https://model.example/v1", "model": "selected"}, "test-private-key", "system", {}
        )
    error = caught.value
    assert error.details == {
        "status_code": 400,
        "request_id": "request-123",
        "error_code": "unsupported_parameter",
        "param": "max_tokens",
    }
    assert "max_completion_tokens" in json.dumps(error.raw)
    assert "test-private-key" not in json.dumps(error.raw)
    assert "another-private-key" not in json.dumps(error.raw)
    assert error.billable_tokens == 0 and not error.transient


@pytest.mark.asyncio
async def test_explicit_unavailable_channel_is_retryable_even_with_http_400(monkeypatch):
    original = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            400,
            json={
                "error": {"code": "no_available_channel", "message": "No model backend is available"},
            },
        )
    )
    monkeypatch.setattr(
        "hive.provider.httpx.AsyncClient", lambda **options: original(transport=transport, **options)
    )
    with pytest.raises(ProviderError) as caught:
        await ModelProvider().request({"base_url": "https://model.example/v1"}, "", "chat/completions", {})
    assert caught.value.transient
    assert caught.value.status_code == 400


def test_configuration_rejection_blocks_without_spawning_a_diagnostic_using_the_same_model(environment):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Configuration fault",
            goal="Use authorized tools",
            grant_id=grant["id"],
            provider_id=provider["id"],
        ),
    )
    task = runtime.claim(user, task["id"])
    runtime.handle_fault(user, task, ProviderError("Unsupported output parameter", status_code=400))
    current = store.get("tasks", task["id"], user)
    assert current["status"] == "blocked"
    assert current["faults"] == 1
    assert runtime.children(user, task) == []


def test_late_fault_from_expired_worker_cannot_reject_recovered_decision_or_cool_down_provider(environment):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Lease fencing",
            goal="Preserve recovered work",
            grant_id=grant["id"],
            provider_id=provider["id"],
        ),
    )
    old = runtime.claim(user, task["id"])
    decision = store.create(
        "decisions",
        {"step": old["step"], "status": "recorded", "decision": {"action": "wait", "summary": "Recovered"}},
        user,
        task_id=task["id"],
    )
    runtime.control(user, task["id"], "pause")
    runtime.handle_fault(user, old, ProviderError("A stale timeout", transient=True))
    assert store.get("decisions", decision["id"], user)["status"] == "recorded"
    assert store.get("tasks", task["id"], user)["status"] == "paused"
    assert provider["id"] not in runtime.provider_backoffs


@pytest.mark.parametrize("faults,expected_delay", [(0, 30), (4, 240), (142, 900)])
def test_persistent_upstream_failure_increases_cooldown_instead_of_retrying_every_minute(
    environment, faults, expected_delay
):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Transient fault",
            goal="Wait for a recovered service",
            grant_id=grant["id"],
            provider_id=provider["id"],
        ),
    )
    task = runtime.claim(user, task["id"])
    task["faults"] = faults
    error = ProviderError("Service unavailable", retry_after=30, transient=True, status_code=503)
    before = time.time()
    runtime.handle_fault(user, task, error)
    current = store.get("tasks", task["id"], user)
    assert current["status"] == "sleeping"
    assert before + expected_delay <= current["next_run_at"] <= time.time() + expected_delay
    assert runtime.provider_backoffs[provider["id"]] >= before + expected_delay
    assert runtime.children(user, task) == []


@pytest.mark.asyncio
async def test_runtime_archives_http_error_details_without_exposing_them_to_model_context(environment):
    store, user, vault, grant, provider = environment

    class Rejected:
        async def decide(self, *args):
            error = ProviderError("Rejected with HTTP 400", status_code=400)
            error.details = {"status_code": 400, "error_code": "invalid_request", "request_id": "trace-123"}
            error.raw = {"status_code": 400, "response_excerpt": "Full upstream explanation"}
            error.billable_tokens = 0
            raise error

    runtime = Runtime(store, vault, store.data_dir, Rejected())
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Evidence",
            goal="Retain failed request evidence",
            grant_id=grant["id"],
            provider_id=provider["id"],
        ),
    )
    await runtime.execute_turn(user, runtime.claim(user, task["id"]))
    current = store.get("tasks", task["id"], user)
    assert current["last_provider_error"]["request_id"] == "trace-123"
    assert "Full upstream explanation" not in json.dumps(runtime.context(user, current))
    files = list((store.data_dir / "receipts" / user.tenant_id / task["id"]).glob("model-error-*.json"))
    assert files
    assert "Full upstream explanation" in files[0].read_text(encoding="utf-8")
    operations = store.list("operations", user, task_id=task["id"])
    assert operations[-1]["name"] == "provider.request" and operations[-1]["status"] == "failed"
    assert "Full upstream explanation" not in operations[-1]["receipt"]["summary"]
    assert json.loads(runtime.tools.read_receipt(task, operations[-1]["receipt"]))["status_code"] == 400
    assert store.get("tasks", task["id"], user)["tokens_used"] == 0
