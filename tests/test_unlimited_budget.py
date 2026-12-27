import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.models import GoalCreate, GrantCreate, TaskCreate
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError


def test_unlimited_is_explicit_nullable_default():
    assert TaskCreate(title="Task", goal="Goal").token_budget is None
    assert GrantCreate(name="Grant").daily_tokens is None
    assert GoalCreate(name="Goal", objective="Work", interval_seconds=60).token_budget is None


def test_unlimited_reservations_preserve_accounting_and_step_and_revocation_limits(environment):
    store, user, _vault, grant, _provider = environment
    store.update("grants", grant["id"], user, {"daily_tokens": None})
    root = store.create("tasks", {"token_budget": None, "max_steps": 20}, user)
    amount = 20_000_000

    def allocate(index):
        return store.reserve_budget(
            user, root["id"], grant["id"], f"unlimited-{index}", amount, time.time() + 60
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        reservations = list(pool.map(allocate, range(12)))
    assert store.get("tasks", root["id"], user)["tokens_reserved"] == amount * 12
    assert store.get("grants", grant["id"], user)["daily_reserved"] == amount * 12
    for reservation in reservations:
        store.settle_budget(user, reservation["id"], 1_000_000)
        store.settle_budget(user, reservation["id"], 1_000_000)
    task = store.get("tasks", root["id"], user)
    authorization = store.get("grants", grant["id"], user)
    assert task["tokens_used"] == 12_000_000 and task["tokens_reserved"] == 0
    assert task["total_steps_used"] == 12
    assert authorization["daily_used"] == 12_000_000 and authorization["daily_reserved"] == 0
    store.update("tasks", root["id"], user, {"max_steps": 12})
    with pytest.raises(ConflictError, match="step budget"):
        allocate(20)
    store.update("tasks", root["id"], user, {"max_steps": 30})
    store.update("grants", grant["id"], user, {"revoked": True})
    with pytest.raises(AccessError, match="revoked"):
        allocate(21)


@pytest.mark.parametrize(
    "root_limit,daily_limit,message", [(None, 100, "Grant daily"), (100, None, "Task token")]
)
def test_only_the_explicitly_unlimited_axis_skips_its_limit(environment, root_limit, daily_limit, message):
    store, user, _vault, grant, _provider = environment
    store.update("grants", grant["id"], user, {"daily_tokens": daily_limit})
    root = store.create("tasks", {"token_budget": root_limit}, user)
    with pytest.raises(ConflictError, match=message):
        store.reserve_budget(user, root["id"], grant["id"], uuid.uuid4().hex, 101, time.time() + 60)
    assert store.get("tasks", root["id"], user).get("tokens_reserved", 0) == 0


def test_runtime_propagates_unlimited_context_and_children(environment):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user, TaskCreate(title="Unlimited", goal="Work", grant_id=grant["id"], provider_id=provider["id"])
    )
    assert runtime.context(user, task)["remaining_root_tokens"] is None
    claimed = runtime.claim(user, task["id"])
    runtime.spawn_children(user, claimed, [{"goal": "Independent contribution"}])
    assert runtime.children(user, task)[0]["token_budget"] is None


def test_api_accepts_unlimited_without_erasing_usage_and_rejects_finite_budget_below_usage(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        client.post(
            "/api/auth/register",
            json={"email": "unlimited@example.com", "password": "a long enough password"},
        )
        grant = client.post("/api/grants", json={"name": "Unlimited"}).json()
        task = client.post(
            "/api/tasks", json={"title": "Unlimited", "goal": "Continue work", "grant_id": grant["id"]}
        ).json()
        assert grant["daily_tokens"] is None and task["token_budget"] is None
        user = app.state.store.principal(task["owner_id"])
        app.state.store.update("tasks", task["id"], user, {"tokens_used": 1_000_000, "tokens_reserved": 1000})
        app.state.store.update("grants", grant["id"], user, {"daily_used": 1_000_000, "daily_reserved": 1000})
        limited = client.patch(f"/api/tasks/{task['id']}", json={"token_budget": 100})
        assert limited.status_code == 422
        assert client.patch(f"/api/tasks/{task['id']}", json={"token_budget": None}).status_code == 200
        updated = client.patch(f"/api/grants/{grant['id']}", json={"daily_tokens": None}).json()
        assert (
            updated["daily_tokens"] is None
            and updated["daily_used"] == 1_000_000
            and updated["daily_reserved"] == 1000
        )
