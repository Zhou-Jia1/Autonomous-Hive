from dataclasses import FrozenInstanceError

import pytest
from test_enterprise_tool_delegations import admit
from test_enterprise_tool_delegations import bridge_case as bridge_fixture
from test_enterprise_tool_delegations import decimal_case as decimal_fixture
from test_enterprise_tool_delegations import decimal_pg_url as postgres_fixture

from hive.auth import Auth
from hive.enterprise.tool_invocation import (
    EnterpriseInvocationService,
    current_invocation,
    invocation_scope,
    require_minted,
)
from hive.store import AccessError, NotFoundError

bridge_case = bridge_fixture
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def test_actual_durable_decision_mints_immutable_provenance(bridge_case):
    c = bridge_case
    c.running()
    decision, operation = c.intent()
    invocation = c.mint(operation)
    assert invocation.decision_id == decision["id"] and invocation.agent_id is None
    assert invocation.provenance()["actor_kind"] == "agent"
    assert "_seal" not in invocation.provenance() and "password" not in str(invocation.provenance())
    with pytest.raises(FrozenInstanceError):
        invocation.effective_user_id = "other"
    with invocation_scope(invocation):
        assert current_invocation() is invocation
        with invocation_scope(invocation):
            assert current_invocation() is invocation
    assert current_invocation() is None
    with pytest.raises(AccessError):
        require_minted(invocation.provenance())


@pytest.mark.parametrize("field,value", [
    ("decision_id", "missing"), ("input_digest", "wrong"), ("grant_id", "other"),
    ("lease_epoch", 1), ("task_goal_version", 2), ("owner_identity_version", 3),
    ("policy_version", 2), ("step", 10),
])
def test_persistent_operation_cannot_be_rebound(bridge_case, field, value):
    c = bridge_case
    c.running()
    _, operation = c.intent()
    c.store.update("operations", operation["id"], c.user, {field: value})
    with pytest.raises((AccessError, NotFoundError)):
        c.mint(operation)


def test_edited_decision_and_changed_tool_are_rejected(bridge_case):
    c = bridge_case
    c.running()
    decision, operation = c.intent()
    invocation = c.mint(operation)
    c.store.update("decisions", decision["id"], c.user, {"decision": {"action": "complete", "output": {}}})
    with pytest.raises(AccessError):
        admit(c, invocation)
    with pytest.raises(AccessError):
        c.mint(operation)


def test_actual_contribution_uses_real_agent_and_goal_generation(bridge_case):
    c = bridge_case
    task = c.store.update("tasks", c.task["id"], c.user, {"status": "running", "mode": "colony"})
    contribution, operation = c.intent(target=task)
    invocation = c.mint(operation)
    assert invocation.decision_kind == "contribution" and invocation.agent_id == contribution["agent_id"]
    c.store.update("contributions", contribution["id"], c.user, {"goal_version": 2})
    with pytest.raises(AccessError):
        c.mint(operation)


@pytest.mark.parametrize("change", ["generation", "missing_generation", "root_lease", "root_policy"])
def test_private_child_requires_actual_parent_chain_and_generation(bridge_case, change):
    c = bridge_case
    c.running()
    child = c.store.create("tasks", {**{k:v for k,v in c.task.items() if k not in {
        "id", "kind", "tenant_id", "owner_id", "scope", "task_id", "version", "created_at", "updated_at"}},
        "parent_id": c.task["id"], "root_id": c.task["id"], "parent_goal_version": 1, "status": "running"}, c.user)
    _, operation = c.intent(target=child)
    invocation = c.mint(operation, child)
    assert admit(c, invocation)["root"]["id"] == c.task["id"]
    if change in {"generation", "missing_generation"}:
        c.store.update("tasks", child["id"], c.user, {"parent_goal_version": 99 if change == "generation" else None})
    else:
        c.store.update("tasks", c.task["id"], c.user,
                       {"lease_epoch": 99} if change == "root_lease" else {"policy_version": 2})
    with pytest.raises(AccessError):
        admit(c, invocation)


def test_disabled_then_reenabled_identity_cannot_revive_old_delegation(bridge_case):
    c = bridge_case
    auth = Auth(c.store)
    admin, _ = auth.register("second@bridge-identity.test", "identity bridge password", "第二管理员",
                             invite_token=auth.invite(c.user))
    with c.store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (admin.user_id,))
    admin = c.store.principal(admin.user_id)
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    auth.set_member_status(admin, c.user.user_id, {"enabled": False, "version": 0, "reason": "实际停用"})
    with pytest.raises(AccessError):
        admit(c, invocation)
    auth.set_member_status(admin, c.user.user_id, {"enabled": True, "version": 1, "reason": "实际重开"})
    current = c.store.principal(c.user.user_id)
    assert current.identity_version == 2
    with pytest.raises(AccessError):
        EnterpriseInvocationService(c.store).mint(current, c.task["id"], operation["id"], c.delegation["id"])
