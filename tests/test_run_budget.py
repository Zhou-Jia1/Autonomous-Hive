"""Whole-tree spend limits use real transactional holds, never provider credentials."""

import time
from concurrent.futures import ThreadPoolExecutor

import pytest
import test_postgres as pg_fixtures
from pydantic import ValidationError
from test_model_routing import FixtureModel, setup

from hive.models import TaskCreate
from hive.provider import ProviderError
from hive.run_budget import quote_fields, summary
from hive.runtime import Runtime
from hive.store import ConflictError

pg_store = pg_fixtures.pg_store


def task(store, user, amount="0.009"):
    return store.create(
        "tasks",
        TaskCreate(
            title="Scope",
            goal="Answer",
            cost_budget={
                "amount": amount,
                "currency": "CNY",
            },
        ).model_dump(exclude={"scope"}),
        user,
    )


def reserve(store, user, grant, root, route, key, lifetime=60):
    return store.reserve_budget(
        user,
        root["id"],
        grant["id"],
        key,
        route.input_tokens + route.provider["max_output_tokens"],
        time.time() + lifetime,
        **quote_fields(route),
    )


def test_competing_reservations_are_aggregate_and_idempotent(environment):
    store, user, _, grant, _ = environment
    router, _, _large, small = setup(environment)
    root = task(store, user, "0.009192")
    route = router.choose(user, root, 1000)
    assert route.provider["id"] == small["id"] and route.selected_by == "remaining_budget"

    def allocate(i):
        try:
            return reserve(store, user, grant, root, route, "hold-" + str(i))
        except ConflictError as error:
            assert "cost budget" in str(error)
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        holds = [h for h in pool.map(allocate, range(12)) if h]
    assert len(holds) == 1
    hold = holds[0]
    assert reserve(store, user, grant, root, route, hold["id"])["id"] == hold["id"]
    current = store.get("tasks", root["id"], user)
    assert current["cost_reserved"] == "0.009192" and current["total_steps_used"] == 1
    assert summary(current)["cost"]["remaining"] == "0"
    assert store.get("grants", grant["id"], user)["daily_reserved"] == 5096
    with pytest.raises(ProviderError, match="budget"):
        router.choose(user, {"root_id": root["id"]}, 1)
    with pytest.raises(ConflictError, match="different price quote"):
        store.reserve_budget(user, root["id"], grant["id"], hold["id"], 5096, time.time() + 60)
    for _ in range(2):
        settled = store.settle_budget(user, hold["id"], 100, cost_split=(70, 30))
        assert settled["charged_cost"] == "0.00013"
    current = store.get("tasks", root["id"], user)
    assert current["cost_reserved"] == "0" and current["cost_used"] == "0.00013"
    assert summary(current)["cost"]["remaining"] == "0.009062"
    assert store.get("grants", grant["id"], user)["daily_reserved"] == 0
    assert router.choose(user, {"root_id": root["id"]}, 1000).provider["max_output_tokens"] == 4031


def test_postgres_competing_reservations_and_settlements(pg_store, tmp_path):
    from hive.auth import Auth, SecretVault

    user, _ = Auth(pg_store).register("budget@example.com", "temporary test identity", "Owner")
    grant = pg_store.create(
        "grants",
        {
            "name": "Budget",
            "tools": ["*"],
            "domains": [],
            "daily_tokens": 1000000,
            "revoked": False,
        },
        user,
    )
    vault = SecretVault(tmp_path)
    provider = pg_store.create(
        "providers",
        {
            "name": "Fixture",
            "model": "fixture",
            "api_key": vault.seal(""),
            "base_url": "http://127.0.0.1:1",
            "max_output_tokens": 1024,
        },
        user,
    )
    test_competing_reservations_are_aggregate_and_idempotent((pg_store, user, vault, grant, provider))


def test_fail_closed_currency_pin_unknown_and_missing_meter(environment):
    store, user, _, grant, _provider = environment
    router, _, large, small = setup(environment)
    root = task(store, user)
    for overrides in ({"provider_id": large["id"]}, {"cost_budget": {"amount": "1.00", "currency": "USD"}}):
        with pytest.raises(ProviderError, match="budget"):
            router.choose(user, {**root, **overrides}, 1000)
    store.update("providers", large["id"], user, {"routing": None})
    with pytest.raises(ProviderError, match="budget"):
        router.choose(user, {**root, "provider_id": large["id"]}, 1)
    with pytest.raises(ConflictError, match="price"):
        store.reserve_budget(user, root["id"], grant["id"], "bypass", 10, time.time() + 60)
    route = router.choose(user, root, 1000)
    assert route.provider["id"] == small["id"] and route.provider["max_output_tokens"] == 4000
    reservation = reserve(store, user, grant, root, route, "unknown")
    billed = store.settle_budget(user, reservation["id"], 23)
    assert billed["cost_basis"] == "conservative_hold" and billed["charged_cost"] == "0.009"
    assert summary(store.get("tasks", root["id"], user))["cost"]["remaining"] == "0"


def test_expiration_and_overrun_are_visible(environment):
    store, user, _, grant, _ = environment
    router, *_ = setup(environment)
    for i, lifetime in enumerate((-2, 60)):
        root = task(store, user)
        route = router.choose(user, root, 1000)
        hold = reserve(store, user, grant, root, route, "token-" + str(i), lifetime)
        count = 0 if lifetime < 0 else 6000
        result = store.settle_budget(user, hold["id"], count, cost_split=(0, count))
        cost = summary(store.get("tasks", root["id"], user))["cost"]
        if lifetime < 0:
            assert result["cost_basis"] == "expired_hold" and cost["used"] == "0.009"
        else:
            assert cost["overrun"] == "0.003" and cost["remaining"] == "0"


@pytest.mark.parametrize("amount", [True, 0.5, "-1", "1e3", "NaN", "1.0000000000000001", "1\n"])
def test_invalid_cost_limit(amount):
    with pytest.raises(ValidationError):
        TaskCreate(title="test", goal="test", cost_budget={"amount": amount, "currency": "CNY"})


@pytest.mark.asyncio
async def test_real_task_and_verifier_share_meter(environment):
    store, user, vault, grant, _ = environment
    setup(environment)
    model = FixtureModel()
    runtime = Runtime(store, vault, store.data_dir, provider=model)
    root = runtime.create_task(
        user,
        TaskCreate(
            title="Report",
            goal="Calculate",
            grant_id=grant["id"],
            cost_budget={"currency": "CNY", "amount": "10"},
        ),
    )
    await runtime.execute_turn(user, runtime.claim(user, root["id"]))
    review = next(t for t in store.list("tasks", user) if t.get("is_verifier"))
    await runtime.execute_turn(user, runtime.claim(user, review["id"]))
    runtime.maintenance()
    settled = store.get("tasks", root["id"], user)
    assert settled["status"] == "completed"
    assert settled["cost_reserved"] == "0" and settled["cost_used"] == "0.0026"
    assert len(store.list("reservations", user, task_id=root["id"])) == 2
    stopped = runtime.create_task(
        user,
        TaskCreate(
            title="Report",
            goal="Calculate",
            grant_id=grant["id"],
            cost_budget={"currency": "CNY", "amount": "0"},
        ),
    )
    await runtime.execute_turn(user, runtime.claim(user, stopped["id"]))
    assert store.get("tasks", stopped["id"], user)["blocked_reason"] == "execution_budget"
    assert len(model.requests) == 2


def test_token_only_limits_work_without_a_price_and_preserve_the_pin(environment):
    store, user, _, _, provider = environment
    router, _policy, large, _small = setup(environment)
    root = {"token_budget": 2048, "tokens_used": 500, "tokens_reserved": 100, "provider_id": large["id"]}
    route = router.choose(user, root, 1000)
    assert route.selected_by == "budget_output_cap"
    assert route.provider["id"] == large["id"] and route.provider["max_output_tokens"] == 448
    assert quote_fields(route) == {}
    with pytest.raises(ProviderError) as exc:
        router.choose(user, root, 1193)
    assert exc.value.code == "model_token_budget"
    store.update("providers", provider["id"], user, {"routing": None})
    assert router.choose(user, root, 1192).provider["max_output_tokens"] == 256
