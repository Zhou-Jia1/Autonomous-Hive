"""Actual versioned periods, future contacts and review authority boundaries."""

from datetime import date, timedelta

import pytest
from test_supplier_support import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    establish_scope,
    key,
    new_purchase,
    register_supplier,
)
from test_supplier_support import (
    supplier_context as supplier_fixture,
)

from hive.auth import Auth
from hive.enterprise.supplier_governance_contract import APPLY_ACTION
from hive.store import AccessError, ConflictError

supplier_context = supplier_fixture


def member(c):
    auth = Auth(c.store)
    return auth.register(
        key() + "@actual-review.test",
        "isolated actual actor password",
        "实际另一评审人",
        invite_token=auth.invite(c.user),
    )[0]


def test_origin_mapping_requires_an_actual_approved_scope_reviewer(supplier_context):
    c = supplier_context
    _, policy = establish_scope(c)
    purchase = new_purchase(c)
    other = member(c)
    created, _ = c.gov_source(
        {"operation": "origin_mapping", "purchase_id": purchase["id"], "policy_id": policy["id"]}
    )
    material = c.gov_file(created["record"])
    source = c.gov_approve(created["record"], reviewers=[other])
    assert c.governance.source(c.user, source["id"])["actions"][APPLY_ACTION] is False
    with pytest.raises(ConflictError, match="本范围批准的评审"):
        c.governance.apply(
            c.user,
            source["id"],
            {"version": source["version"], "material_id": material["id"], "idempotency_key": key()},
        )
    assert c.store.list("enterprise_supplier_origin_scopes", c.user) == []
    assert (
        c.gov_applied(
            {"operation": "origin_mapping", "purchase_id": purchase["id"], "policy_id": policy["id"]}
        ).result["result"]["purchase_id"]
        == purchase["id"]
    )


def test_future_contact_and_current_preemption_keep_each_real_version(supplier_context):
    c = supplier_context
    data = {
        "operation": "contact_change",
        "supplier_id": c.supplier["id"],
        "purpose": "order_delivery",
        "name": "原实际联系人",
        "channel_type": "email",
        "channel": "old@actual.test",
        "visibility": "team",
        "valid_from": c.today,
        "valid_until": c.until,
        "reviewer_user_ids": [c.user.user_id],
    }
    first = c.gov_applied(data).result["result"]
    tomorrow = (date.fromisoformat(c.today) + timedelta(days=1)).isoformat()
    future = c.gov_applied(
        {
            **data,
            "name": "已批准未来联系人",
            "channel": "future@actual.test",
            "valid_from": tomorrow,
            "previous_contact_id": first["id"],
        }
    ).result["result"]
    rows = c.governance.summary(c.user, c.supplier["id"])["contacts"]
    assert next(r for r in rows if r["id"] == first["id"])["effective"]
    assert next(r for r in rows if r["id"] == future["id"])["current"]
    assert not next(r for r in rows if r["id"] == future["id"])["effective"]
    current = c.gov_applied(
        {
            **data,
            "name": "实际当前更正联系人",
            "channel": "current@actual.test",
            "previous_contact_id": future["id"],
        }
    ).result["result"]
    rows = c.governance.summary(c.user, c.supplier["id"])["contacts"]
    assert len(rows) == 3 and [r["id"] for r in rows if r["effective"]] == [current["id"]]


def test_independent_real_capacity_periods_do_not_overwrite_each_other(supplier_context):
    c = supplier_context
    _, policy = establish_scope(c)
    register_supplier(c)
    data = {
        "operation": "capability",
        "supplier_id": c.supplier["id"],
        "policy_ids": [policy["id"]],
        "capacity": "10.50",
        "capacity_unit": "台",
        "period_start": c.today,
        "period_end": c.today,
        "delivery_regions": [policy["region"]],
        "information_date": c.today,
        "declared_by": "内部核对实际能力原件",
        "valid_from": c.today,
        "valid_until": c.until,
        "reviewer_user_ids": [c.user.user_id],
    }
    first = c.gov_applied(data).result["result"]
    tomorrow = (date.fromisoformat(c.today) + timedelta(days=1)).isoformat()
    second = c.gov_applied(
        {**data, "capacity": "100.50", "period_start": tomorrow, "period_end": c.until}
    ).result["result"]
    assert first["profile_key"] != second["profile_key"] and first["series_key"] == second["series_key"]
    rows = c.governance.summary(c.user, c.supplier["id"])["capabilities"]
    assert len(rows) == 2 and all(row["current"] for row in rows)
    assert next(row for row in rows if row["id"] == first["id"])["effective"]
    assert not next(row for row in rows if row["id"] == second["id"])["effective"]
    with pytest.raises(ValueError, match="批准的适用范围"):
        c.gov_source({**data, "delivery_regions": ["未经批准不能虚称的另一地域"]})


def test_a_reviewers_later_suspension_closes_a_new_unapplied_decision(supplier_context):
    c = supplier_context
    other = member(c)
    created, _ = c.gov_source(
        {
            "operation": "contact_change",
            "supplier_id": c.supplier["id"],
            "purpose": "order_delivery",
            "name": "待生效联系人",
            "channel_type": "email",
            "channel": "proposed@actual.test",
            "visibility": "team",
            "valid_from": c.today,
            "valid_until": c.until,
            "reviewer_user_ids": [other.user_id],
        }
    )
    material = c.gov_file(created["record"])
    source = c.gov_approve(created["record"], reviewers=[other])
    Auth(c.store).set_member_status(
        c.user,
        other.user_id,
        {"version": 0, "enabled": False, "reason": "真实审批后停用，尚未生效不得沿用当前权限"},
    )
    with pytest.raises((AccessError, ConflictError)):
        c.governance.apply(
            c.user,
            source["id"],
            {"version": source["version"], "material_id": material["id"], "idempotency_key": key()},
        )
    assert c.store.list("enterprise_supplier_contacts", c.user) == []


def test_actual_review_history_preserves_all_real_approvers_beyond_declared_subset(supplier_context):
    c = supplier_context
    other = member(c)
    applied = c.gov_applied(
        {
            "operation": "contact_change",
            "supplier_id": c.supplier["id"],
            "purpose": "order_delivery",
            "name": "实际双人核对的正式联系人",
            "channel_type": "email",
            "channel": "actual-two-reviewers@internal.test",
            "visibility": "team",
            "valid_from": c.today,
            "valid_until": c.until,
            "reviewer_user_ids": [c.user.user_id],
        },
        reviewers=[c.user, other],
    ).result["result"]
    assert applied["reviewer_user_ids"] == [c.user.user_id]
    assert set(applied["actual_reviewers"]) == {c.user.user_id, other.user_id}
    assert applied["actual_reviewers"] == applied["actual_approval_actor_ids"]
    shown = c.governance.summary(c.user, c.supplier["id"])["contacts"][0]
    assert shown["actual_reviewers"] == applied["actual_reviewers"]
