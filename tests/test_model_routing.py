"""Routing integration tests use the real decision codecs and isolated SQLite, no network."""

import json
import time
import uuid
from decimal import Decimal

import httpx
import pytest
from pydantic import ValidationError

from hive.auth import Auth
from hive.model_routing import ModelRouter, RoutingPolicy, RoutingUpdate
from hive.models import ProviderCreate, TaskCreate
from hive.provider import ModelProvider, ProviderError
from hive.runtime import Runtime
from hive.store import ConflictError, NotFoundError


def config(model, rate, *, currency="CNY", protocol="openai", priority=0):
    return ProviderCreate(
        name=model, model=model, priority=priority, base_url="https://example.invalid/v1",
        routing={"api_format": protocol, "pricing": {
            "currency": currency, "input_per_million": rate, "output_per_million": rate * 2,
        }},
    ).model_dump(mode="json", exclude={"api_key"})


def setup(environment, **policy):
    store, user, vault, _, provider = environment
    first = store.update("providers", provider["id"], user, config("large", 10, priority=3))
    second = store.create("providers", {**config("small", 1, protocol="openai-responses"),
                                        "api_key": vault.seal("")}, user)
    router = ModelRouter(store, {})
    if policy:
        router.update(user, RoutingUpdate(version=0, policy=policy))
    return router, user, first, second


def test_economy_pin_cooldown_disabled_and_account_isolation(environment):
    router, user, large, small = setup(environment)
    baseline = router.choose(user, {}, 2000)
    assert baseline.provider["id"] == large["id"]
    router.update(user, RoutingUpdate(version=0, policy={"strategy": "economy"}))
    selected = router.choose(user, {}, 2000)
    assert selected.provider["id"] == small["id"]
    assert baseline.estimate == 10 * selected.estimate
    pinned = {"provider_id": large["id"]}
    assert router.choose(user, pinned, 2000).selected_by == "pinned"
    router.backoffs[small["id"]] = time.time() + 60
    assert router.choose(user, {}, 2000).provider["id"] == large["id"]
    with pytest.raises(ProviderError) as exc:
        router.choose(user, {"provider_id": small["id"]}, 2000)
    assert exc.value.transient and 0 < exc.value.retry_after <= 60
    router.store.update("providers", large["id"], user, {"enabled": False})
    with pytest.raises(ProviderError, match="disabled"):
        router.choose(user, pinned, 2000)
    with pytest.raises(ProviderError, match="temporarily"):
        router.choose(user, {}, 2000)
    other, _ = Auth(router.store).register("unrelated@example.test", "unrelated password", "Other")
    assert router.settings(other)["version"] == 0
    with pytest.raises(NotFoundError):
        router.choose(other, pinned, 2000)
    with pytest.raises(ProviderError, match="Configure"):
        router.choose(other, {}, 2000)


def test_policy_cas_decimal_budget_missing_rates_and_mixed_currencies(environment):
    router, user, large, small = setup(environment, strategy="economy")
    router.store.update("providers", small["id"], user, config("international", 1, currency="USD"))
    assert router.choose(user, {}, 2000).selected_by == "priority_missing_or_mixed_rates"
    with pytest.raises(ConflictError):
        router.update(user, RoutingUpdate(version=0, policy={}))
    policy = {"strategy": "economy", "currency": "USD", "max_estimated_cost": "0.010192"}
    assert router.update(user, RoutingUpdate(version=1, policy=policy))["version"] == 2
    with pytest.raises(ConflictError):
        router.update(user, RoutingUpdate(version=1, policy={}))
    assert ModelRouter(router.store, {}).choose(user, {}, 2000).estimate == Decimal("0.010192")
    with pytest.raises(ProviderError, match="budget"):
        router.choose(user, {}, 2001)
    with pytest.raises(ProviderError, match="budget"):
        router.choose(user, {"provider_id": large["id"]}, 10)
    router.store.update("providers", small["id"], user, {"routing": None})
    with pytest.raises(ProviderError, match="budget"):
        router.choose(user, {}, 0)


def test_recent_latency_is_stage_and_revision_specific(environment):
    router, user, large, small = setup(environment, strategy="latency")
    assert router.choose(user, {}, 100).selected_by == "priority_no_samples"
    for provider, samples in ((small, [30, 5000, 20]), (large, [100, 100, 100])):
        route = router.choose(user, {"provider_id": provider["id"]}, 100)
        for ms in samples:
            router.observe(user, route, ms)
    assert router.choose(user, {}, 100).latency_ms == 30
    assert router.choose(user, {"is_verifier": True}, 100).latency_ms is None
    router.update(user, RoutingUpdate(version=1, policy={"latency_target_ms": 70}))
    assert router.choose(user, {}, 100).provider["id"] == small["id"]
    router.store.update("providers", small["id"], user, {"name": "new config"})
    router.update(user, RoutingUpdate(version=2, policy={"strategy": "latency"}))
    assert router.choose(user, {}, 100).provider["id"] == large["id"]


@pytest.mark.parametrize("value", [-1, True, "NaN", "inf", "0.0000000001"])
def test_invalid_rates_are_rejected(value):
    with pytest.raises(ValidationError):
        ProviderCreate(name="m", model="m", routing={"pricing": {
            "currency": "USD", "input_per_million": value, "output_per_million": "10",
        }})


def test_missing_currency_and_invalid_effort_do_not_fall_through():
    with pytest.raises(ValidationError):
        RoutingPolicy(max_estimated_cost=1)
    with pytest.raises(ValidationError):
        ProviderCreate(model="m", name="m", routing={"api_format": "anthropic", "reasoning_effort": "minimal"})
    assert not ModelRouter.applies({"assistant_api_format": "anthropic"})
    assert not ModelRouter.applies({"mode": "colony"})
    assert not ModelRouter.applies({"execution_engine": "assistant_workspace"})


class FixtureModel(ModelProvider):
    def __init__(self, usage=None):
        self.requests = []
        self.usage = {"input_tokens": 70, "output_tokens": 30} if usage is None else usage

    async def request(self, configuration, api_key, resource, payload=None):
        self.requests.append((resource, payload))
        output = {"answer": 42} if len(self.requests) == 1 else {"passed": True, "issues": []}
        content = json.dumps({"action": "complete", "summary": "Result checked", "output": output})
        if resource == "responses":
            body = {"output": [{"type": "message", "content": [{"type": "output_text", "text": content}]}]}
        elif resource == "messages":
            body = {"content": [{"type": "text", "text": content}]}
        else:
            body = {"choices": [{"message": {"content": content}}]}
        return httpx.Response(200, json={**body, "usage": self.usage}), configuration["base_url"]


def ordinary_runtime(environment, **options):
    store, user, vault, grant, _ = environment
    model = FixtureModel(options.pop("usage", None))
    runtime = Runtime(store, vault, store.data_dir, model)
    task = runtime.create_task(user, TaskCreate(
        title="Test", goal="Calculate an answer", grant_id=grant["id"], **options,
    ))
    return runtime, model, task


async def test_real_runtime_selection_reservation_and_independent_review(environment):
    router, user, large, small = setup(
        environment, strategy="economy", review_strategy="priority", max_output_tokens=512,
        review_max_output_tokens=1536,
    )
    runtime, model, task = ordinary_runtime(environment)
    await runtime.execute_turn(user, runtime.claim(user, task["id"]))
    verifier = next(c for c in router.store.list("tasks", user) if c.get("is_verifier"))
    await runtime.execute_turn(user, runtime.claim(user, verifier["id"]))
    runtime.maintenance()
    root = router.store.get("tasks", task["id"], user)
    assert (root["status"], root["tokens_used"], root["tokens_reserved"]) == ("completed", 200, 0)
    assert [(path, payload["model"]) for path, payload in model.requests] == [
        ("responses", "small"), ("chat/completions", "large"),
    ]
    assert model.requests[0][1]["max_output_tokens"] == 512
    assert model.requests[1][1]["max_tokens"] == 1536
    review, work = router.usage(user, 10, 0)
    assert work["provider_id"] == small["id"] and review["provider_id"] == large["id"]
    assert work["routing"]["stage"] == "work" and review["routing"]["stage"] == "review"
    assert work["routing"]["usage_cost_at_configured_rates"] == "0.00013"
    assert review["routing"]["usage_cost_at_configured_rates"] == "0.0013"
    assert work["routing"]["estimated_cost"] != work["routing"]["usage_cost_at_configured_rates"]
    assert runtime.model_router.choose(user, {"provider_id": small["id"]}, 100).latency_ms is not None
    assert "api_key" not in json.dumps([review, work])


@pytest.mark.parametrize("usage", [{}, {"total_tokens": 190},
                                   {"total_tokens": 160, "input_tokens": 50, "output_tokens": 100}])
async def test_missing_or_inconsistent_split_does_not_invent_a_fee(environment, usage):
    router, user, large, _ = setup(environment)
    runtime, model, task = ordinary_runtime(environment, provider_id=large["id"], usage=usage)
    claimed = runtime.claim(user, task["id"])
    await runtime.decide(user, claimed)
    await runtime.decide(user, claimed)
    assert len(model.requests) == 1
    row, = router.usage(user, 10, 0)
    assert row["routing"]["usage_cost_at_configured_rates"] is None
    assert row["tokens"] > 0


async def test_anthropic_cached_input_counts_and_shared_receipts(environment):
    router, user, large, _ = setup(environment)
    router.store.update("providers", large["id"], user, config("claude", 2, protocol="anthropic"))
    usage = {"input_tokens": 5, "cache_creation_input_tokens": 10, "cache_read_input_tokens": 30, "output_tokens": 20}
    runtime, model, task = ordinary_runtime(environment, scope="team", provider_id=large["id"], usage=usage)
    await runtime.decide(user, runtime.claim(user, task["id"]))
    assert model.requests[0][0] == "messages"
    row, = router.usage(user, 10, 0)
    assert row["tokens"] == 65
    assert row["routing"]["input_tokens"] == 45 and row["routing"]["output_tokens"] == 20
    assert "currency" not in row["routing"] and "estimated_cost" not in row["routing"]


@pytest.mark.parametrize("changed", ["provider", "policy"])
async def test_change_during_reservation_fences_dispatch_and_releases_budget(environment, monkeypatch, changed):
    router, user, large, _ = setup(environment, strategy="economy")
    runtime, model, task = ordinary_runtime(environment, provider_id=large["id"])
    original = router.store.reserve_budget

    def reserve(*args, **kwargs):
        result = original(*args, **kwargs)
        if changed == "provider":
            router.store.update("providers", large["id"], user, {"enabled": False})
        else:
            router.update(user, RoutingUpdate(version=1, policy={"max_output_tokens": 512}))
        return result

    monkeypatch.setattr(router.store, "reserve_budget", reserve)
    with pytest.raises(ConflictError, match="before dispatch"):
        await runtime.decide(user, runtime.claim(user, task["id"]))
    root = router.store.get("tasks", task["id"], user)
    assert root["tokens_used"] == root["tokens_reserved"] == 0
    assert model.requests == [] and not router.usage(user, 1, 0)


async def test_cost_cap_blocks_without_any_billable_request(environment):
    router, user, large, _ = setup(environment, currency="CNY", max_estimated_cost=0)
    runtime, model, task = ordinary_runtime(environment, provider_id=large["id"])
    await runtime.execute_turn(user, runtime.claim(user, task["id"]))
    root = router.store.get("tasks", task["id"], user)
    assert root["status"] == "blocked" and "budget" in root["error"]
    assert root.get("tokens_reserved", 0) == 0 and model.requests == []


async def test_all_unavailable_delays_only_the_task_without_a_global_none_cooldown(environment):
    router, user, large, small = setup(environment)
    runtime, model, task = ordinary_runtime(environment)
    for provider in (large, small):
        runtime.provider_backoffs[provider["id"]] = time.time() + 60
    await runtime.execute_turn(user, runtime.claim(user, task["id"]))
    waiting = router.store.get("tasks", task["id"], user)
    assert waiting["next_run_at"] > time.time()
    assert None not in runtime.provider_backoffs and not model.requests
    other, _ = Auth(router.store).register("other@example.test", "test independent account", "Other")
    available = router.store.create("providers", config("healthy", 1), other)
    assert runtime.model_router.choose(other, {}, 100).provider["id"] == available["id"]


def test_cooldown_change_is_rechecked_before_dispatch(environment):
    router, user, _, _ = setup(environment)
    choice = router.choose(user, {}, 100)
    router.backoffs[choice.provider["id"]] = time.time() + 60
    with pytest.raises(ProviderError, match="temporarily") as exc:
        router.recheck(user, choice)
    assert exc.value.transient


async def test_console_colony_uses_account_policy_for_real_contribution_and_review(environment):
    router, user, large, small = setup(environment, strategy="economy", review_strategy="priority")
    runtime, model, task = ordinary_runtime(environment, mode="colony")
    engine = runtime.colony_engine
    agents = engine.colony.ensure(user.tenant_id, user.user_id)
    mission = engine.seed(user, task, agents)

    async def complete(config, api_key, system, context, contract):
        from hive.provider import ModelResult

        work = context["you"]["work"]
        model.requests.append((work, config["id"]))
        if work == "evaluate":
            body = {"action": "critique", "summary": "Reviewed", "stance": "support"}
        else:
            body = {"action": "propose", "summary": "Proposal", "output": {"answer": 42}}
        return ModelResult(contract.model_validate(body), 100, {"usage": model.usage})

    model.complete = complete

    async def turn(caste, work, focus_id=None):
        agent = next(a for a in agents if a["caste"] == caste)
        turn_id = uuid.uuid4().hex
        occupied = engine.colony.occupy(user.tenant_id, agent["id"], turn_id, mission["id"],
                                        work, focus_id, "routing")
        await engine.turn(user.tenant_id, occupied, {
            "mission": router.store.get("tasks", mission["id"], user), "principal": user,
            "work": work, "focus_id": focus_id, "lens": "evidence",
        }, turn_id)

    await turn("builder", "propose")
    candidate = next(c for c in router.store.list("cells", user, mission["id"]) if c["type"] == "candidate")
    await turn("guard", "evaluate", candidate["id"])
    assert model.requests == [("propose", small["id"]), ("evaluate", large["id"])]
    usage = router.usage(user, 2, 0)
    assert [(row["mode"], row["routing"]["stage"], row["status"]) for row in usage] == [
        ("colony", "review", "applied"), ("colony", "work", "applied"),
    ]
    assert router.usage(user, 1, 1) == usage[1:]
