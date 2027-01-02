import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from enterprise_delegation_current_support import (
    damage_document,
    formal_derived_fixture,
    inspect_document,
    owner_metadata,
)
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture

from hive.auth import Auth
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.processes import ProcessService
from hive.enterprise.tool_api import (
    BusinessTaskControl,
    DelegationRevoke,
    EnterpriseToolControl,
)
from hive.enterprise.tool_delegations import EnterpriseDelegationService
from hive.enterprise.tool_invocation import (
    EnterpriseInvocationService,
    input_digest,
    invocation_scope,
)
from hive.enterprise.tool_models import TOOL_NAMES, DelegationCreate
from hive.store import AccessError, ConflictError, NotFoundError

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
MODEL_ATTEMPTS = []


@pytest.fixture(autouse=True)
def forbid_paid_models(monkeypatch):
    from hive.provider import ModelProvider

    async def forbidden(*args, **kwargs):
        MODEL_ATTEMPTS.append("blocked")
        raise AssertionError("Delegation contract fixtures never call a model")

    monkeypatch.setattr(ModelProvider, "request", forbidden)


def key():
    return uuid.uuid4().hex


@pytest.fixture
def bridge_case(decimal_case):
    store, user, records = decimal_case
    user = store.principal(user.user_id)
    records.install(user, APP_BY_KEY["procurement"])
    supplier = records.create(user, {"object_key": "supplier", "title": "私有可读供应商", "scope": "private",
        "values": {"supplier_code": key(), "company_name": "人工供应商", "qualification": "内部原始材料"}})
    grant = store.create("grants", {"name": "桥接精确授权", "tools": list(TOOL_NAMES), "revoked": False}, user)
    task = store.create("tasks", {"title": "私有业务任务", "goal": "实际业务",
        "mode": "hybrid", "status": "paused", "grant_id": grant["id"], "goal_version": 1,
        "policy_version": 1, "step": 0, "lease_epoch": 7}, user)
    review = ProcessService(store, None).create_definition(user, {"name":"当前私有来源的固定本人全审",
        "nodes":[{"id":"review","type":"approval","approval":"all","assignee_ids":[user.user_id],
                  "next":"end"},{"id":"end","type":"end"}]})
    service = EnterpriseDelegationService(store)
    request = {"root_task_id": task["id"], "tool_names": list(TOOL_NAMES[:6]),
        "supplier_operations": ["registration", "qualification"],
        "resource_bindings": {"supplier_ids": [supplier["id"]]}, "source_scope": "private",
        "review_definition_id":review["id"],"allow_descendants": True,
        "reason": "本人授权实际业务", "idempotency_key": key()}
    delegation = service.create(user, request)
    task = store.get("tasks", task["id"], user)

    def running():
        return store.update("tasks", task["id"], user, {"status": "running"})

    def intent(*, target=None, tool=TOOL_NAMES[0], arguments=None, mode=None):
        target = target or store.get("tasks", task["id"], user)
        arguments = arguments or {}
        data = {"action": "tool", "tool": tool, "arguments": arguments}
        kind = "contributions" if (mode or target["mode"]) == "colony" else "decisions"
        fields = {"status": "recorded", "goal_version": target.get("goal_version", 1),
                  "policy_version": target.get("policy_version", 1), "step": target.get("step", 0)}
        if kind == "contributions":
            agent = store.system_create("agents", {"name": "实际测试工蜂", "caste": "scout"},
                                        user.tenant_id, user.user_id)
            fields.update(contribution=data, agent_id=agent["id"])
        else:
            fields["decision"] = data
        decision = store.create(kind, fields, user, task_id=target["id"])
        operation = store.create("operations", {"name": tool, "arguments": arguments, "operation_key": key(),
            "input_digest": input_digest(tool, arguments), "decision_id": decision["id"], "status": "started",
            "step": target.get("step", 0), "grant_version": grant["version"], "grant_id": target["grant_id"],
            "lease_epoch": target.get("lease_epoch", 0), "task_goal_version": target.get("goal_version", 1),
            "policy_version": target.get("policy_version", 1), "owner_identity_version": user.identity_version},
            user, task_id=target["id"])
        return decision, operation

    def mint(operation, target=None):
        return EnterpriseInvocationService(store).mint(user, (target or task)["id"], operation["id"], delegation["id"])

    return SimpleNamespace(**locals())


def admit(c, invocation, **kwargs):
    with c.store._transaction() as connection:
        return c.service.admit(connection, invocation, tool_name=invocation.tool_name, **kwargs)


def test_create_replay_and_changed_request_conflict(bridge_case):
    c = bridge_case
    assert c.service.create(c.user, c.request)["id"] == c.delegation["id"]
    with pytest.raises(ConflictError):
        c.service.create(c.user, {**c.request, "reason": "更换原请求"})
    assert c.service.get(c.user, c.delegation["id"])["authority_epoch"] == 1


def test_actual_current_resources_and_operation_subsets(bridge_case):
    c = bridge_case
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    assert admit(c, invocation, operation="registration", supplier_ids=[c.supplier["id"]])["user"] == c.user
    for args in ({"supplier_ids": ["HIDDEN-other"]}, {"purchase_ids": ["HIDDEN-purchase"]},
                 {"operation": "risk"}, {"unit_ids": ["HIDDEN-unit"]}):
        with pytest.raises(AccessError) as exc:
            admit(c, invocation, **args)
        assert "HIDDEN" not in str(exc.value)


def test_narrow_never_expands_and_invalidates_old_invocation(bridge_case):
    c = bridge_case
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    body = {"version": 1, "tool_names": [TOOL_NAMES[0]], "supplier_operations": ["registration"],
            "resource_bindings": {"supplier_ids": [c.supplier["id"]]}, "allow_descendants": False,
            "expires_at": time.time()+100, "reason": "只保留一项"}
    for update in ({"tool_names": [TOOL_NAMES[-1]]}, {"supplier_operations": ["risk"]},
                   {"resource_bindings": {"supplier_ids": ["other"]}}):
        with pytest.raises(AccessError):
            c.service.narrow(c.user, c.delegation["id"], {**body, **update})
    narrowed = c.service.narrow(c.user, c.delegation["id"], body)
    assert narrowed["authority_epoch"] == 2
    with pytest.raises(AccessError):
        admit(c, invocation)
    with pytest.raises(AccessError):
        c.service.narrow(c.user, c.delegation["id"], {**body, "version": 2, "expires_at": None})


def test_revocation_keeps_original_grant_and_denies_old_calls(bridge_case):
    c = bridge_case
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    revoked = c.service.revoke(c.user, c.delegation["id"], 1, "本人撤销")
    assert revoked["revoked"] and revoked["authority_epoch"] == 2
    with pytest.raises(AccessError):
        admit(c, invocation)
    assert c.store.get("grants", c.grant["id"], c.user) == c.grant
    with pytest.raises(AccessError):
        c.service.get(c.user, revoked["id"])
    metadata = owner_metadata(c)
    assert metadata["can_read"] is False and metadata["delegation"]["revoked"] is True
    assert "resource_bindings" not in metadata["delegation"] and "review_binding" not in metadata["delegation"]
    current = EnterpriseToolControl(c.store).revoke(c.user, revoked["id"],
        DelegationRevoke(version=2, reason="原撤销"))
    assert current["delegation"]["version"] == 2


@pytest.mark.parametrize("change", ["grant_revoked", "grant_tools", "grant_changed", "goal", "lease", "team", "cancelled"])
def test_current_authority_rechecked(bridge_case, change):
    c = bridge_case
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    if change.startswith("grant_") and change != "grant_changed":
        c.store.update("grants", c.grant["id"], c.user,
                       {"revoked": True} if change == "grant_revoked" else {"tools": []})
    else:
        changes = {"grant_changed": {"grant_id": "other"}, "goal": {"goal_version": 2},
                   "lease": {"lease_epoch": 8}, "team": {"scope": "team"}, "cancelled": {"status": "cancelled"}}
        if change == "team":
            before = inspect_document(c, "tasks", c.task["id"])
            for forbidden in ({"scope": "team"}, {"enterprise_protection_protocol": None}):
                with pytest.raises(AccessError):
                    c.store.update("tasks", c.task["id"], c.user, forbidden)
                assert inspect_document(c, "tasks", c.task["id"]) == before
            damage_document(c, "tasks", c.task["id"], changes[change])
            assert inspect_document(c, "tasks", c.task["id"])["scope"] == "team"
        else:
            c.store.update("tasks", c.task["id"], c.user, changes[change])
    with pytest.raises(AccessError):
        admit(c, invocation)


def test_budget_only_grant_version_change_does_not_destroy_authority(bridge_case):
    c = bridge_case
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    c.store.update("grants", c.grant["id"], c.user, {"daily_tokens": None})
    assert admit(c, invocation)["grant"]["version"] == 2


def test_user_control_not_available_inside_agent_scope(bridge_case):
    c = bridge_case
    c.running()
    _, operation = c.intent()
    with invocation_scope(c.mint(operation)):
        for action in (lambda: c.service.get(c.user, c.delegation["id"]),
                       lambda: c.service.revoke(c.user, c.delegation["id"], 1, "模型声称人工"),
                       lambda: c.service.create(c.user, c.request)):
            with pytest.raises(AccessError):
                action()


def test_other_member_and_tenant_cannot_read_private_delegation(bridge_case):
    c = bridge_case
    auth = Auth(c.store)
    other, _ = auth.register(key()+"@bridge.test", "test bridge password", "另一成员", invite_token=auth.invite(c.user))
    tenant, _ = auth.register(key()+"@bridge.test", "test bridge password", "其他租户")
    for actor in (other, tenant):
        with pytest.raises((AccessError, NotFoundError)) as caught:
            c.service.get(actor, c.delegation["id"])
        assert "私有可读供应商" not in str(caught.value)


def test_restrict_actual_field_policy_denies_bound_resource(bridge_case):
    c = bridge_case
    from hive.enterprise.permissions import AccessPolicy
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    AccessPolicy(c.store).save(c.user, "supplier", {"version": 0, "actions": {},
        "fields": {"qualification": {"read": []}}})
    with pytest.raises(AccessError):
        admit(c, invocation)


def test_real_review_binding_and_no_fake_end_only_definition(bridge_case):
    c = bridge_case
    service = ProcessService(c.store, None)
    fake = service.create_definition(c.user, {"name": "无审核路径", "nodes": [{"id": "end", "type": "end"}]})
    real = service.create_definition(c.user, {"name": "逐人审核", "nodes": [
        {"id": "review", "type": "approval", "approval": "all", "assignee_ids": [c.user.user_id], "next": "end"},
        {"id": "end", "type": "end"}]})
    new_root = c.store.create("tasks", {"title": "独立审核绑定任务", "goal": "审核", "status": "paused",
        "mode": "hybrid", "grant_id": c.grant["id"], "goal_version": 1, "policy_version": 1,
        "lease_epoch": 0, "step": 0}, c.user)
    request = {**c.request, "root_task_id": new_root["id"],
               "tool_names": ["enterprise.review.submit"], "idempotency_key": key()}
    with pytest.raises(AccessError):
        c.service.create(c.user, {**request, "review_definition_id": fake["id"]})
    bound = c.service.create(c.user, {**request, "review_definition_id": real["id"]})
    assert bound["review_binding"]["reviewer_user_ids"] == [c.user.user_id]


def test_root_binding_is_atomic_stable_and_not_replaceable(bridge_case):
    c = bridge_case
    before = c.task
    assert before["enterprise_delegation_id"] == c.delegation["id"]
    assert before["enterprise_protection_protocol"] == "enterprise_task_protection_v1"
    assert (before["goal_version"], before["policy_version"], before["lease_epoch"]) == (1, 1, 7)
    c.running()
    assert c.service.create(c.user, c.request)["id"] == c.delegation["id"]
    c.service.revoke(c.user, c.delegation["id"], 1, "保留任务保护")
    with pytest.raises(AccessError):
        c.store.get("tasks", c.task["id"], c.user)
    # Server-only inspection proves persistence, not current user's body access.
    current = inspect_document(c, "tasks", c.task["id"])
    assert current["enterprise_delegation_id"] == before["enterprise_delegation_id"]
    assert current["enterprise_protection_protocol"] == before["enterprise_protection_protocol"]
    from hive.auth import SecretVault
    from hive.runtime import Runtime
    control = EnterpriseToolControl(c.store, Runtime(c.store, SecretVault(c.store.data_dir), c.store.data_dir))
    paused = control.control_task(c.user, c.task["id"], BusinessTaskControl(action="pause", version=current["version"]))
    assert paused["status"] == "paused" and paused["can_read"] is False
    with pytest.raises(ConflictError):
        control.create(c.user, DelegationCreate.model_validate({**c.request, "idempotency_key": key()}))


def test_root_pointer_failure_rolls_back_new_delegation_and_events(bridge_case, monkeypatch):
    c = bridge_case
    root = c.store.create("tasks", {"title": "事务回滚任务", "goal": "真实原子绑定", "status": "queued",
        "mode": "hybrid", "grant_id": c.grant["id"], "goal_version": 1, "policy_version": 1,
        "lease_epoch": 0, "step": 0}, c.user)
    count_before = len(c.store.query("enterprise_task_delegations", c.user))
    events_before = c.store.events(c.user, after=0, limit=1000)
    original = c.store._update

    def fail_pointer(connection, document, *args, **kwargs):
        if document["kind"] == "tasks" and document["id"] == root["id"]:
            raise RuntimeError("injected failure before task pointer write")
        return original(connection, document, *args, **kwargs)

    monkeypatch.setattr(c.store, "_update", fail_pointer)
    with pytest.raises(RuntimeError, match="injected"):
        c.service.create(c.user, {**c.request, "root_task_id": root["id"], "idempotency_key": key()})
    assert len(c.store.query("enterprise_task_delegations", c.user)) == count_before
    assert c.store.get("tasks", root["id"], c.user) == root
    assert c.store.events(c.user, after=0, limit=1000) == events_before


def wait_named_advisory(store, name):
    deadline = time.monotonic()+5
    while time.monotonic() < deadline:
        with store._connect() as connection:
            row = connection.execute("SELECT wait_event FROM pg_stat_activity WHERE application_name=?", (name,)).fetchone()
        if row and row["wait_event"] == "advisory":
            return
        time.sleep(.01)
    pytest.fail("指定事务未等待真实企业授权锁。")


def test_postgres_real_exclusive_revocation_then_waiting_admission(bridge_case, monkeypatch):
    c = bridge_case
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    if not hasattr(c.store, "pool"):
        c.service.revoke(c.user, c.delegation["id"], 1, "SQLite实际撤销")
        with pytest.raises(AccessError):
            admit(c, invocation)
        return
    entered, release = Event(), Event()
    original, name = c.service._begin, "bridge-read-"+key()

    def held_begin(connection, user, *, exclusive=False):
        current = original(connection, user, exclusive=exclusive)
        if exclusive:
            entered.set()
            assert release.wait(10)
        return current

    monkeypatch.setattr(c.service, "_begin", held_begin)

    def read():
        with c.store._transaction() as connection:
            connection.execute("SELECT set_config('application_name',?,true)", (name,))
            return c.service.admit(connection, invocation, tool_name=invocation.tool_name)

    with ThreadPoolExecutor(max_workers=2) as pool:
        mutation = pool.submit(c.service.revoke, c.user, c.delegation["id"], 1, "实际服务并发撤销")
        assert entered.wait(10)
        reader = pool.submit(read)
        try:
            wait_named_advisory(c.store, name)
            assert not reader.done()
        finally:
            release.set()
        mutation.result(timeout=10)
        with pytest.raises(AccessError):
            reader.result(timeout=10)


def test_admitted_transaction_commits_before_waiting_revocation_without_erasing_result(bridge_case):
    c = bridge_case
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    entered, release = Event(), Event()
    result_id, name = key(), "bridge-revoke-"+key()

    def effect():
        with c.store._transaction() as connection:
            c.service.admit(connection, invocation, tool_name=invocation.tool_name)
            c.store._create(connection, "bridge_transaction_probes", {"purpose": "transaction boundary only"},
                            c.user, "private", c.task["id"], result_id)
            entered.set()
            assert release.wait(10)

    if not hasattr(c.store, "pool"):
        release.set()
        effect()
        c.service.revoke(c.user, c.delegation["id"], 1, "已提交后撤销")
    else:
        # The real service acquires its exclusive fence; the probe is not a
        # supplier/financial fact and does not claim domain execution coverage.
        from contextlib import contextmanager
        original = c.store._transaction

        @contextmanager
        def named_transaction():
            with original() as connection:
                connection.execute("SELECT set_config('application_name',?,true)", (name,))
                yield connection

        def revoke():
            from unittest.mock import patch
            with patch.object(c.store, "_transaction", named_transaction):
                return c.service.revoke(c.user, c.delegation["id"], 1, "已准入事务后撤销")

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(effect)
            assert entered.wait(10)
            second = pool.submit(revoke)
            try:
                wait_named_advisory(c.store, name)
                assert not second.done()
            finally:
                release.set()
            first.result(timeout=10)
            second.result(timeout=10)
    with pytest.raises(AccessError):
        c.store.get("bridge_transaction_probes", result_id, c.user)
    persisted = inspect_document(c, "bridge_transaction_probes", result_id)
    assert persisted["id"] == result_id and persisted["purpose"] == "transaction boundary only"
    with pytest.raises(AccessError):
        admit(c, invocation)


def derived_fixture(c):
    return formal_derived_fixture(c)


def test_derived_default_denial_then_trusted_validator_and_current_narrow(bridge_case):
    c = bridge_case
    source, _, _, validator = derived_fixture(c)
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    with pytest.raises(AccessError):
        admit(c, invocation, source_ids=[source["id"]])
    c.service.derived_source_validator = validator
    assert admit(c, invocation, source_ids=[source["id"]])["task"]["id"] == c.task["id"]
    body = {"version": 1, "tool_names": [TOOL_NAMES[0]], "supplier_operations": ["registration"],
            "resource_bindings": {"supplier_ids": [c.supplier["id"]]}, "allow_descendants": False,
            "expires_at": None, "reason": "保留原合法来源的必要读取"}
    c.service.narrow(c.user, c.delegation["id"], body)
    _, operation = c.intent()
    current = c.mint(operation)
    assert admit(c, current, source_ids=[source["id"]])["delegation"]["authority_epoch"] == 2
    c.service.narrow(c.user, c.delegation["id"], {**body, "version": 2, "resource_bindings": {}})
    # Removing the last actual resource now also closes Task/decision reads.
    # Do not mint a fake fresh call by bypassing that current read boundary.
    with pytest.raises(AccessError):
        c.intent()
    with pytest.raises(AccessError):
        c.mint(operation)
    with pytest.raises(AccessError):
        admit(c, current, source_ids=[source["id"]])


@pytest.mark.parametrize("corruption", ["owner_epoch", "operation", "origin", "intent_outcome", "digest",
                                        "broadened_scope", "truthy_validator"])
def test_derived_binding_rejects_wrong_chain_without_hidden_details(bridge_case, corruption):
    c = bridge_case
    source, binding, intent, validator = derived_fixture(c)
    c.service.derived_source_validator = validator
    # Obtain the valid real decision/operation before physical damage. A broken
    # chain must not be used to create a supposedly ordinary positive fixture.
    _, operation = c.intent()
    invocation = c.mint(operation)
    if corruption == "owner_epoch":
        damage_document(c, "enterprise_tool_resource_bindings", binding["id"], {"owner_identity_version": 5})
    elif corruption == "operation":
        damage_document(c, "enterprise_tool_resource_bindings", binding["id"], {"supplier_operation": "risk"})
    elif corruption == "origin":
        before = inspect_document(c, "enterprise_records", source["id"])
        with pytest.raises(ValueError):
            c.records.edit(c.user, source["id"], {"version":source["version"],
                "execution_origin":{"intent_id":"HIDDEN"}})
        assert inspect_document(c, "enterprise_records", source["id"]) == before
        damage_document(c, "enterprise_records", source["id"], {"execution_origin": {"intent_id": "HIDDEN"}})
    elif corruption == "intent_outcome":
        damage_document(c, "enterprise_tool_intents", intent["id"],
                        {"outcome":{**intent["outcome"],"source_id":"HIDDEN"}})
    elif corruption == "digest":
        damage_document(c, "enterprise_tool_resource_bindings", binding["id"], {"request_digest": "b"*64})
    elif corruption == "broadened_scope":
        before = inspect_document(c, "enterprise_records", source["id"])
        with pytest.raises(ValueError):
            c.records.edit(c.user, source["id"], {"version":source["version"],"scope":"team"})
        assert inspect_document(c, "enterprise_records", source["id"]) == before
        damage_document(c, "enterprise_tool_resource_bindings", binding["id"], {"source_scope": "team"})
        damage_document(c, "enterprise_records", source["id"], {"scope": "team"})
    else:
        c.service.derived_source_validator = lambda *args: True
    with pytest.raises(AccessError) as exc:
        admit(c, invocation, source_ids=[source["id"]])
    assert "HIDDEN" not in str(exc.value)
