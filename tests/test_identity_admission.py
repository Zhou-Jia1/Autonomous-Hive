import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_enterprise_postgres import enterprise_pg_url as postgres_url_fixture
from test_enterprise_postgres import pg_store as postgres_fixture

from hive.auth import Auth
from hive.enterprise.organisation import AssignmentCreate, OrganisationService, PositionCreate, UnitCreate
from hive.enterprise.processes import ProcessService
from hive.models import Decision, TaskCreate
from hive.postgres import open_store
from hive.provider import ModelResult, ProviderError
from hive.runtime import Runtime
from hive.store import AccessError, Principal, Store

enterprise_pg_url = postgres_url_fixture
pg_store = postgres_fixture


def member(store, owner):
    auth = Auth(store)
    return auth.register("admission-member@test.local", "admission password", "成员", invite_token=auth.invite(owner))[0]


def disable(store, owner, person):
    return Auth(store).set_member_status(owner, person.user_id, {"enabled": False, "version": 0, "reason": "安全核查"})


def test_authenticated_adapter_rejects_cached_identity_on_every_public_boundary(environment):
    store, owner, *_ = environment
    person = member(store, owner)
    record = store.create("examples", {"value": 1}, person)
    task = store.create("tasks", {"title": "旧身份", "status": "queued", "lease_epoch": 0}, person)
    disable(store, owner, person)
    callbacks = [
        lambda: store.create("examples", {}, person),
        lambda: store.create_once("examples", {}, person, "late"),
        lambda: store.get("examples", record["id"], person),
        lambda: store.list("examples", person),
        lambda: store.query("examples", person),
        lambda: store.update("examples", record["id"], person, {"value": 2}),
        lambda: store.mutate("examples", record["id"], person, lambda _: {"value": 2}),
        lambda: store.delete("examples", record["id"], person),
        lambda: store.emit(person, task["id"], "late", {}),
        lambda: store.events(person),
        lambda: store.event_cursor(person),
        lambda: store.principal(person.user_id),
    ]
    for call in callbacks:
        with pytest.raises(AccessError):
            call()
    assert store.system_get("examples", record["id"], owner.tenant_id)["value"] == 1


def test_factories_and_runtime_require_real_identities_bare_adapter_is_trusted(tmp_path):
    fictional = Principal("trusted-caller", "standalone", "测试", "", "admin")
    bare = Store(tmp_path / "bare")
    assert bare.create("example", {}, fictional)["owner_id"] == fictional.user_id
    application = open_store(tmp_path / "application")
    assert application.identity_required
    with pytest.raises(AccessError):
        application.create("example", {}, fictional)


def test_disabled_target_cannot_get_new_assignment_or_approval(environment):
    store, owner, vault, *_ = environment
    person = member(store, owner)
    org = OrganisationService(store)
    unit = org.create_unit(owner, UnitCreate(name="部门"))
    position = org.create_position(owner, PositionCreate(name="岗位", unit_id=unit["id"]))
    disable(store, owner, person)
    with pytest.raises(AccessError):
        org.create_assignment(owner, AssignmentCreate(user_id=person.user_id, position_id=position["id"]))
    process = ProcessService(store, Runtime(store, vault, store.data_dir))
    with pytest.raises(AccessError):
        process.create_definition(owner, {"name": "不能分派", "nodes": [
            {"id": "a", "type": "approval", "assignee_ids": [person.user_id]}]})
    assert next(row for row in org.snapshot(owner)["members"] if row["id"] == person.user_id)["enabled"] is False


def test_store_rebinds_current_role_instead_of_cached_admin(environment):
    store, owner, *_ = environment
    person = member(store, owner)
    record = store.create("examples", {}, person, scope="team")
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='member' WHERE id=?", (owner.user_id,))
    with pytest.raises(AccessError):
        store.update("examples", record["id"], owner, {"value": "stale administrator"})


def test_ready_and_active_owner_queries_exclude_disabled_even_for_legacy_queued_rows(environment):
    store, owner, *_ = environment
    person = member(store, owner)
    disable(store, owner, person)
    task = store.system_create("tasks", {"status": "queued", "next_run_at": 0, "lease_until": 0},
                               person.tenant_id, person.user_id)
    assert all(row["id"] != task["id"] for row in store.ready_tasks(100000000000))
    assert store.query("tasks", active_owners=True) == []


def test_private_system_event_is_not_widened_when_parent_is_team(environment):
    store, owner, *_ = environment
    person = member(store, owner)
    task = store.create("tasks", {"title": "团队任务"}, person, scope="team")
    store.system_emit(person.tenant_id, person.user_id, "private.receipt", {"secret": True}, task_id=task["id"], scope="private")
    assert not any(event["type"] == "private.receipt" for event in store.events(owner))
    assert any(event["type"] == "private.receipt" for event in store.events(person))


def test_scoped_user_cannot_reenter_trusted_control_after_suspend_enable_or_role_change(environment):
    store, owner, *_ = environment
    person = member(store, owner)
    cached = person
    disable(store, owner, person)
    Auth(store).set_member_status(owner, person.user_id, {"version": 1, "enabled": True, "reason": "重新启用"})
    with store.actor_scope(cached):
        with pytest.raises(AccessError):
            store.system_create("agents", {"name": "旧请求"}, person.tenant_id, person.user_id)
        # Refreshing an inner identity cannot erase the enclosing request's generation.
        with pytest.raises(AccessError):
            store.create("examples", {}, store.principal(person.user_id))
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='member' WHERE id=?", (owner.user_id,))
    with store.actor_scope(owner, admin=True), store.actor_scope(owner, admin=False), pytest.raises(AccessError):
        store.system_create("agents", {}, owner.tenant_id, owner.user_id)


def test_trusted_scope_does_not_leak_to_worker_receipt_handling(environment):
    store, owner, *_ = environment
    person = member(store, owner)
    disable(store, owner, person)
    with store.actor_scope(person), pytest.raises(AccessError):
        store.system_create("examples", {}, person.tenant_id, person.user_id)
    assert store.system_create("examples", {"receipt": "already received"}, person.tenant_id, person.user_id)


class ControlledModel:
    def __init__(self, error=False):
        self.started, self.release = asyncio.Event(), asyncio.Event()
        self.error, self.calls = error, 0

    async def decide(self, *_):
        self.calls += 1
        self.started.set()
        await self.release.wait()
        if self.error:
            error = ProviderError("controlled upstream failure", transient=False)
            error.raw, error.billable_tokens = {"error": "controlled"}, 5
            raise error
        return ModelResult(Decision(action="complete", summary="late response", output={"ok": True}),
                           37, {"result": "late but real mock response"})


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [False, True])
async def test_model_inflight_response_and_usage_survive_stop_without_decision(environment, error):
    store, owner, vault, grant, provider = environment
    person = member(store, owner)
    store.update("grants", grant["id"], owner, {"scope": "team"})
    store.update("providers", provider["id"], owner, {"scope": "team"})
    model = ControlledModel(error)
    runtime = Runtime(store, vault, store.data_dir, model)
    task = runtime.create_task(person, TaskCreate(title="在途模型", goal="测试", grant_id=grant["id"], provider_id=provider["id"], token_budget=None))
    claimed = runtime.claim(person, task["id"])
    pending = asyncio.create_task(runtime.decide(person, claimed))
    await asyncio.wait_for(model.started.wait(), timeout=5)
    disable(store, owner, person)
    model.release.set()
    with pytest.raises(ProviderError if error else AccessError):
        await pending
    raw = store.system_get("tasks", task["id"], owner.tenant_id)
    assert raw["status"] == "paused" and raw["step"] == 0 and raw["lease_epoch"] > claimed["lease_epoch"]
    assert raw["tokens_reserved"] == 0 and raw["tokens_used"] == (5 if error else 37)
    assert store.system_query("decisions", owner.tenant_id) == []
    evidence = store.system_query("operations", owner.tenant_id, {"task_id": task["id"]})
    assert len(evidence) == 1 and evidence[0]["status"] == ("failed" if error else "completed")
    assert evidence[0]["execution_outcome"] == "retained_after_fence" and evidence[0]["receipt"]["sha256"]


def test_postgres_late_public_create_cannot_enter_after_stop_and_other_tenant_runs(pg_store):
    auth = Auth(pg_store)
    owner, _ = auth.register("admission-pg-owner@test.local", "admission postgres password", "管理员")
    person = member(pg_store, owner)
    other, _ = auth.register("admission-pg-other@test.local", "admission postgres password", "另一租户")
    holding, release = threading.Event(), threading.Event()

    def stop_gate():
        from hive.identity import membership_guard
        with pg_store._transaction() as connection:
            membership_guard(pg_store, connection, owner.tenant_id, exclusive=True)
            holding.set()
            assert release.wait(5)

    with ThreadPoolExecutor(max_workers=3) as pool:
        gate = pool.submit(stop_gate)
        assert holding.wait(5)
        # A different tenant must not wait for this membership gate.
        unrelated = pool.submit(pg_store.create, "examples", {}, other)
        assert unrelated.result(timeout=3)["owner_id"] == other.user_id
        release.set()
        gate.result(timeout=5)
    disable(pg_store, owner, person)
    with pytest.raises(AccessError):
        pg_store.create_once("tasks", {"status": "queued"}, person, "late-task")
    assert pg_store.query("tasks", active_owners=True) == []


def test_postgres_concurrent_trusted_receipt_reconciliation_returns_same_document(pg_store):
    auth = Auth(pg_store)
    owner, _ = auth.register("receipt-pg-owner@test.local", "receipt postgres password", "管理员")
    task = pg_store.create("tasks", {"status": "paused"}, owner)
    gate = threading.Barrier(2)

    def persist():
        gate.wait(timeout=5)
        return pg_store.system_create_once("operations", {"name": "provider.request", "status": "completed"},
            owner.tenant_id, owner.user_id, "one-result", scope="private", task_id=task["id"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: persist(), range(2)))
    assert first[0]["id"] == second[0]["id"] and {first[1], second[1]} == {True, False}
    assert len(pg_store.query("operations", owner)) == 1
