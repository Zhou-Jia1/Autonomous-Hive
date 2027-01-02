"""Actual original-schema authority, inclusive dates and conditional review."""

from datetime import date, timedelta

import pytest
from test_supplier_support import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    key,
    mapped_admission,
    register_supplier,
)
from test_supplier_support import (
    supplier_context as supplier_fixture,
)

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.supplier_governance_contract import CREATE_ACTION
from hive.enterprise.supplier_governance_models import AdmissionLimit
from hive.store import AccessError

supplier_context = supplier_fixture


def test_original_real_schema_reference_cannot_be_erased_by_normal_draft_migration(supplier_context):
    c = supplier_context
    c.records.install(c.user, APP_BY_KEY["finance"])
    budget = c.records.create(
        c.user,
        {
            "object_key": "budget_plan",
            "title": "只有原始schema仍引用的真实预算原资料",
            "scope": "team",
            "values": {
                "department": "真实原资料部门",
                "period": "2026",
                "planned_amount": "100",
                "currency": "CNY",
                "purpose": "真实预算原资料，仅作为首次schema关联依据",
            },
            "idempotency_key": key(),
        },
    )
    c.gov_file(budget)
    budget = c.gov_approve(budget)
    key_name = "supplier_registration_source"
    schema = next(s for s in c.records.schemas(c.user) if s["key"] == key_name)
    with_ref = c.records.revise_schema(
        c.user,
        key_name,
        {
            "version": schema["version"],
            "fields": [
                *schema["fields"],
                {
                    "key": "original_budget",
                    "label": "实际原资料引用",
                    "type": "string",
                    "reference_key": "budget_plan",
                },
            ],
        },
    )
    body = {
        "scope": "team",
        "reason": "原件资料与实际原预算引用",
        "idempotency_key": key(),
        "extra_values": {"original_budget": budget["id"]},
        "data": {
            "operation": "registration",
            "supplier_id": c.supplier["id"],
            "jurisdiction": "declared-local",
            "identity_value": "FIRST-SCHEMA-AUTHORITY",
            "legal_name": "真实主体",
            "submitted_date": c.today,
            "responsible_user_id": c.user.user_id,
        },
    }
    source = c.governance.create(c.user, body)["record"]
    latest = c.records.revise_schema(
        c.user, key_name, {"version": with_ref["version"], "fields": schema["fields"]}
    )
    migrated = c.records.migrate(
        c.user,
        source["id"],
        {
            "version": source["version"],
            "target_revision": latest["revision"],
            "values": {k: v for k, v in source["values"].items() if k != "original_budget"},
        },
    )
    assert "original_budget" not in migrated["values"]
    assert c.governance.source(c.user, source["id"])["record"]["id"] == source["id"]
    AccessPolicy(c.store).save(c.user, "budget_plan", {"version": 0, "fields": {"department": {"read": []}}})
    for operation in (
        lambda: c.records.get(c.user, source["id"]),
        lambda: c.records.history(c.user, source["id"]),
        lambda: c.governance.source(c.user, source["id"]),
        lambda: c.governance.command_status(c.user, None, CREATE_ACTION, body["idempotency_key"]),
    ):
        with pytest.raises(AccessError):
            operation()


def test_certificate_expiry_day_is_inclusive_then_next_shanghai_business_day_blocks(supplier_context):
    c = supplier_context
    setup = mapped_admission(c, required=["dated_certificate"])
    original = setup.qualifications[0].result["result"]
    renewed = {
        k: v
        for k, v in original.items()
        if k
        in {
            "operation",
            "supplier_id",
            "policy_ids",
            "qualification_type",
            "rule_version",
            "certificate_reference",
            "declared_issuer",
            "information_date",
            "valid_from",
            "valid_until",
            "reviewer_user_ids",
        }
    }
    renewed.update(previous_qualification_id=original["id"], valid_until=c.today)
    certificate = c.gov_applied(renewed).result["result"]
    previous = setup.admission.result["result"]
    admission = {
        k: v
        for k, v in previous.items()
        if k
        in {
            "operation",
            "supplier_id",
            "policy_id",
            "decision",
            "grade",
            "rule_version",
            "qualification_ids",
            "reviewer_user_ids",
            "review_basis",
            "review_due",
            "valid_from",
            "valid_until",
            "limits",
        }
    }
    admission.update(previous_admission_id=previous["id"], qualification_ids=[certificate["id"]])
    c.gov_applied(admission)
    service = c.governance.eligibility_service
    assert service.eligibility(c.user, c.supplier["id"], [setup.purchase["id"]], "order_issue", at=c.today)[
        "eligible"
    ]
    tomorrow = (date.fromisoformat(c.today) + timedelta(days=1)).isoformat()
    result = service.eligibility(c.user, c.supplier["id"], [setup.purchase["id"]], "order_issue", at=tomorrow)
    assert not result["eligible"] and any(
        r["code"] == "qualification_not_effective" for r in result["reasons"]
    )


def test_reviewed_conditional_limits_require_real_operation_currency_and_amount(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    previous = setup.admission.result["result"]
    body = {
        k: v
        for k, v in previous.items()
        if k
        in {
            "operation",
            "supplier_id",
            "policy_id",
            "decision",
            "grade",
            "rule_version",
            "qualification_ids",
            "reviewer_user_ids",
            "review_basis",
            "review_due",
            "valid_from",
            "valid_until",
        }
    }
    body.update(
        previous_admission_id=previous["id"],
        decision="conditional",
        limits=[{"operation": "order_issue", "currency": "CNY", "maximum_amount": "10.50"}],
    )
    c.gov_applied(body)
    service = c.governance.eligibility_service
    assert not service.eligibility(c.user, c.supplier["id"], [setup.purchase["id"]], "order_issue")[
        "eligible"
    ]
    good = [{"purchase_id": setup.purchase["id"], "amount": "10.50", "currency": "CNY"}]
    assert service.eligibility(c.user, c.supplier["id"], [setup.purchase["id"]], "order_issue", good)[
        "eligible"
    ]
    assert not service.eligibility(
        c.user, c.supplier["id"], [setup.purchase["id"]], "order_issue", [{**good[0], "amount": "10.51"}]
    )["eligible"]
    assert not service.eligibility(
        c.user, c.supplier["id"], [setup.purchase["id"]], "order_issue", [{**good[0], "currency": "USD"}]
    )["eligible"]
    assert (
        AdmissionLimit.model_validate(
            {"operation": "order_issue", "currency": "GBP", "maximum_amount": "10.50"}
        ).currency
        == "GBP"
    )
