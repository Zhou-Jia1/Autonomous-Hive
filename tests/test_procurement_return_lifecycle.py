"""Completed return recovery is readable after a new identity generation.

New execution still requires the exact approved recipient generation. The
fixture performs real approval, physical evidence upload, confirmation and
membership transitions on SQLite and PostgreSQL.
"""
from copy import deepcopy

import pytest
from test_procurement_operations import decimal_case as decimal_fixture
from test_procurement_operations import decimal_pg_url as pg_fixture
from test_procurement_operations import operations as operations_fixture
from test_procurement_operations import project_cost as cost_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement_operations import COMMANDS, RETURNS
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
project_cost = cost_fixture
operations = operations_fixture


def test_new_member_generation_recovers_completed_return_without_reexecuting_old_pending_source(operations):
    c = operations
    old = c.setup()
    pending = c.create_return(old, "1", responsible=c.member)
    completed = c.create_return(old, "2", responsible=c.member)
    for object_key in ("purchase_request", "purchase_return"):
        AccessPolicy(c.store).save(c.user, object_key, {"version": 0, "actions": {"domain": [{"type": "owner"}]}})
    old_principal, old_token = c.auth.login("cost-member@test.local", "project cost password")
    result, body = c.confirm(old, completed, actor=old_principal)
    original = deepcopy(c.store.get(RETURNS, result["return"]["id"], c.user))
    original_generation = original["responsible_identity_version"]
    assert original_generation == old_principal.identity_version
    frozen = c.facts(RETURNS, COMMANDS)

    disabled = c.auth.set_member_status(c.user, c.member.user_id, {
        "version": 0, "enabled": False, "reason": "已完成退回后暂停负责人身份"})
    with pytest.raises(AccessError):
        c.service.command_status(old_principal, completed.source["id"], "return_confirm", body["idempotency_key"])
    c.auth.set_member_status(c.user, c.member.user_id, {
        "version": disabled["version"], "enabled": True, "reason": "重新启用后本人核对既有真实回执"})
    current_principal, current_token = c.auth.login("cost-member@test.local", "project cost password")
    assert current_principal.user_id == old_principal.user_id
    assert current_principal.identity_version > original_generation
    assert c.auth.authenticate(current_token).identity_version == current_principal.identity_version

    # Re-enabling an account does not revive the old token or cached principal.
    with pytest.raises(AccessError):
        c.auth.authenticate(old_token)
    with pytest.raises(AccessError):
        c.service.confirm_return(old_principal, completed.source["id"], body)
    with pytest.raises(AccessError):
        c.service.command_status(old_principal, completed.source["id"], "return_confirm", body["idempotency_key"])

    recovered = c.service.command_status(current_principal, completed.source["id"], "return_confirm", body["idempotency_key"])
    assert recovered["found"] and recovered["replayed"]
    assert recovered["return"]["id"] == original["id"]
    assert recovered["return"]["responsible_identity_version"] == original_generation
    replay = c.service.confirm_return(current_principal, completed.source["id"], body)
    assert replay["replayed"] and replay["return"]["id"] == original["id"]
    assert replay["return"]["responsible_identity_version"] == original_generation
    assert c.store.get(RETURNS, original["id"], c.user) == original
    c.assert_frozen(frozen)

    # An unexecuted old-generation proposal still needs a fresh approved source.
    with pytest.raises(ConflictError, match="身份代际"):
        c.confirm(old, pending, actor=current_principal)
    with pytest.raises(AccessError):
        c.service.confirm_return(c.user, completed.source["id"], body)
    c.assert_frozen(frozen)

    # Historical recovery continues to enforce the current source field ACL.
    policy = next(item for item in c.store.list("enterprise_access_policies", c.user)
                  if item["object_key"] == "purchase_return")
    AccessPolicy(c.store).save(c.user, "purchase_return", {
        "version": policy["version"], "actions": {"domain": [{"type": "owner"}]},
        "fields": {"reason": {"read": []}}})
    with pytest.raises(AccessError):
        c.service.confirm_return(current_principal, completed.source["id"], body)
    with pytest.raises(AccessError):
        c.service.command_status(current_principal, completed.source["id"], "return_confirm", body["idempotency_key"])
    c.assert_frozen(frozen)
