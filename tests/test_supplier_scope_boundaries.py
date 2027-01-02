"""Actual distinct-scope authority and scheduled-version correction boundaries."""

from datetime import date, timedelta

from test_supplier_support import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    key,
    mapped_admission,
)
from test_supplier_support import (
    supplier_context as supplier_fixture,
)

from hive.auth import Auth
from hive.enterprise.lifecycle import LifecycleService
from hive.enterprise.permissions import AccessPolicy

supplier_context = supplier_fixture


def policy_request(policy):
    return {
        key: value
        for key, value in policy.items()
        if key
        in {
            "operation",
            "organization_unit_id",
            "category_id",
            "region",
            "buyer_id",
            "policy_version",
            "enabled",
            "enforcement",
            "legacy_strategy",
            "required_qualification_types",
            "allowed_grades",
            "reviewer_user_ids",
            "valid_from",
            "valid_until",
        }
    }


def test_other_approved_scope_private_field_authority_does_not_poison_this_scope(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    auth = Auth(c.store)
    member, _ = auth.register(
        key() + "@scope-authority.test",
        "actual isolated scope password",
        "另一范围实际责任人",
        invite_token=auth.invite(c.user),
    )
    supplier = c.records.get(c.user, c.supplier["id"])
    LifecycleService(c.store).handover(
        c.user,
        {
            "source_user_id": c.user.user_id,
            "target_user_id": member.user_id,
            "records": [{"record_id": supplier["id"], "version": supplier["version"]}],
            "reason": "正常团队供应商责任接续，保留前一范围实际准入",
            "idempotency_key": key(),
        },
    )
    category = c.gov_applied(
        {
            "operation": "category_define",
            "organization_unit_id": c.unit["id"],
            "code": key(),
            "label": "另一真实独立供应品类",
            "rule_version": "other_category_v1",
        }
    ).result["result"]
    policy = c.gov_applied(
        {
            "operation": "scope_policy",
            "organization_unit_id": c.unit["id"],
            "category_id": category["id"],
            "region": "另一批准履约地区",
            "policy_version": "other_policy_v1",
            "enabled": True,
            "enforcement": "selected_origins",
            "allowed_grades": ["A"],
            "valid_from": c.today,
            "valid_until": c.until,
            "reviewer_user_ids": [member.user_id],
        },
        reviewers=[member],
    ).result["result"]
    c.gov_applied(
        {
            "operation": "risk",
            "supplier_id": c.supplier["id"],
            "policy_id": policy["id"],
            "decision": "suspend",
            "category": "other_scope_only",
            "evidence_date": c.today,
            "description": "仅针对本独立范围已批准的实际风险",
            "valid_from": c.today,
            "valid_until": c.until,
            "reviewer_user_ids": [member.user_id],
        },
        actor=member,
        reviewers=[member],
    )
    AccessPolicy(c.store).save(
        c.user,
        "supplier_risk_source",
        {"version": 0, "fields": {"supplier_data": {"read": [{"type": "owner"}]}}},
    )
    result = c.governance.eligibility_service.eligibility(
        c.user, c.supplier["id"], [setup.purchase["id"]], "order_issue"
    )
    assert result["eligible"], result


def test_explicit_current_rule_can_supersede_an_already_approved_future_rule(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    tomorrow = (date.fromisoformat(c.today) + timedelta(days=1)).isoformat()
    future = c.gov_applied(
        {
            **policy_request(setup.policy),
            "policy_version": "scheduled_v2",
            "valid_from": tomorrow,
            "previous_policy_id": setup.policy["id"],
        }
    ).result["result"]
    immediate = c.gov_applied(
        {
            **policy_request(setup.policy),
            "policy_version": "actual_current_correction_v3",
            "previous_policy_id": future["id"],
        }
    ).result["result"]
    with c.store._read_snapshot() as con:
        current = c.governance.state.current_policy(con, c.user, immediate)
    assert current["id"] == immediate["id"]
