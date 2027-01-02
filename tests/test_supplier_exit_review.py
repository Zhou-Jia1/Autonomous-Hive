"""New exit/closure reviews use the real current approved scope reviewer pool."""

import pytest
from test_supplier_support import decimal_case, decimal_pg_url, establish_scope, key  # noqa: F401
from test_supplier_support import supplier_context as supplier_fixture

from hive.auth import Auth
from hive.enterprise.supplier_governance_models import ScopePolicy
from hive.store import AccessError, ConflictError

supplier_context = supplier_fixture


def new_reviewer(c):
    auth = Auth(c.store)
    return auth.register(
        key() + "@exit-review.test",
        "real isolated reviewer password",
        "接续评审人",
        invite_token=auth.invite(c.user),
    )[0]


def renew(c, policy, reviewer):
    body = {name: policy[name] for name in ScopePolicy.model_fields if name in policy}
    body.update(
        previous_policy_id=policy["id"], reviewer_user_ids=[reviewer.user_id], policy_version="actual_pool_v2"
    )
    return c.gov_applied(body, reviewers=[reviewer]).result["result"]


def exit_body(c, policy):
    return {
        "operation": "exit",
        "supplier_id": c.supplier["id"],
        "policy_ids": [policy["id"]],
        "exit_date": c.today,
        "handling_owner_id": c.user.user_id,
        "handling_due": c.until,
        "reviewer_user_ids": [c.user.user_id],
    }


def test_new_exit_cannot_reuse_a_replaced_policy_as_current_scope_authority(supplier_context):
    c = supplier_context
    _, first = establish_scope(c)
    other = new_reviewer(c)
    current = renew(c, first, other)
    with pytest.raises(ConflictError, match="当前版本"):
        c.gov_source(exit_body(c, first))
    with pytest.raises(AccessError, match="实际评审"):
        c.gov_source(exit_body(c, current))
    approved = c.gov_applied(
        {**exit_body(c, current), "reviewer_user_ids": [other.user_id]}, reviewers=[other]
    ).result["result"]
    assert approved["scope_keys"] == [current["scope_key"]]
    assert approved["actual_reviewers"] == [other.user_id]


def test_old_exit_closure_preserves_old_decision_but_requires_current_actual_reviewers(supplier_context):
    c = supplier_context
    _, first = establish_scope(c)
    original = c.gov_applied(exit_body(c, first)).result["result"]
    other = new_reviewer(c)
    renew(c, first, other)
    data = {
        "operation": "exit_close",
        "exit_id": original["id"],
        "reviewer_user_ids": [c.user.user_id],
        "closure_basis": "按真实当前本地范围逐项复核无未结责任",
    }
    with pytest.raises(AccessError, match="实际评审"):
        c.gov_source(data)
    closed = c.gov_applied({**data, "reviewer_user_ids": [other.user_id]}, reviewers=[other]).result["result"]
    assert closed["closure_snapshot"]["locally_closed"]
    assert closed["closure_snapshot"]["authority_complete"]
    assert closed["actual_reviewers"] == [other.user_id]
    original_shown = c.governance.summary(c.user, c.supplier["id"])["exits"][0]
    assert original_shown["actual_reviewers"] == [c.user.user_id]
    assert original_shown["status"] == "exited_closed_local"
