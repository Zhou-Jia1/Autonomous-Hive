"""Real scoped admission, certificate changes, risk, exit and internal work."""

from datetime import date, timedelta

import pytest
from test_supplier_support import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    establish_scope,
    key,
    mapped_admission,
    new_purchase,
    register_supplier,
)
from test_supplier_support import (
    supplier_context as supplier_fixture,
)

from hive.auth import Auth
from hive.enterprise.supplier_governance_contract import (
    ADMISSIONS,
    APPLY_ACTION,
    CONTACTS,
    QUALIFICATIONS,
    RISKS,
)
from hive.enterprise.supplier_governance_maintenance import SupplierGovernanceMaintenance
from hive.store import AccessError, ConflictError

supplier_context = supplier_fixture


def eligible(c, purchase):
    return c.governance.eligibility_service.eligibility(
        c.user, c.supplier["id"], [purchase["id"]], "order_issue"
    )


def test_selected_scope_is_real_per_origin_and_global_enable_requires_explicit_mapping(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    assert eligible(c, setup.purchase)["eligible"]
    other = new_purchase(c)
    assert eligible(c, other)["status"] == "governance_not_enabled"
    body = {
        key: value
        for key, value in setup.policy.items()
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
    body.update(
        previous_policy_id=setup.policy["id"],
        policy_version="strict_all_new_v2",
        enforcement="all_new_commitments",
    )
    c.gov_applied(body)
    result = eligible(c, other)
    assert not result["eligible"] and result["reasons"][0]["code"] == "unmapped_scope"
    assert not eligible(c, setup.purchase)["eligible"]  # A changed rule needs actual re-review.


def test_actual_certificate_renewal_and_withdrawal_do_not_rewrite_original_admission(supplier_context):
    c = supplier_context
    setup = mapped_admission(c, required=["declared_safety_document"])
    original = setup.qualifications[0].result["result"]
    assert eligible(c, setup.purchase)["eligible"]
    renewed = {
        key: value
        for key, value in original.items()
        if key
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
    renewed.update(previous_qualification_id=original["id"], rule_version="renewed_document_v2")
    current = c.gov_applied(renewed).result["result"]
    assert not eligible(c, setup.purchase)["eligible"]
    assert c.store.get(QUALIFICATIONS, original["id"], c.user)["rule_version"] == "manual_certificate_v1"
    admission = {
        key: value
        for key, value in setup.admission.result["result"].items()
        if key
        in {
            "operation",
            "supplier_id",
            "policy_id",
            "decision",
            "grade",
            "rule_version",
            "valid_from",
            "valid_until",
            "review_due",
            "reviewer_user_ids",
            "review_basis",
            "qualification_ids",
            "limits",
        }
    }
    admission.update(
        previous_admission_id=setup.admission.result["result"]["id"], qualification_ids=[current["id"]]
    )
    c.gov_applied(admission)
    assert eligible(c, setup.purchase)["eligible"]
    c.gov_applied(
        {
            "operation": "qualification_withdrawal",
            "qualification_id": current["id"],
            "withdrawal_date": c.today,
            "reviewer_user_ids": [c.user.user_id],
        }
    )
    result = eligible(c, setup.purchase)
    assert not result["eligible"] and any(
        r["code"] == "qualification_not_effective" for r in result["reasons"]
    )


def test_private_risk_proposal_has_no_public_effect_and_real_suspend_restore_is_additive(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    data = {
        "operation": "risk",
        "supplier_id": c.supplier["id"],
        "policy_id": setup.policy["id"],
        "decision": "suspend",
        "category": "actual_quality_review",
        "evidence_date": c.today,
        "description": "实际人工原件所示的本地质量风险",
        "reviewer_user_ids": [c.user.user_id],
        "valid_from": c.today,
        "valid_until": c.until,
    }
    created, _ = c.gov_source(data, scope="private")
    material = c.gov_file(created["record"])
    source = c.gov_approve(created["record"])
    assert c.governance.source(c.user, source["id"])["actions"][APPLY_ACTION] is False
    assert eligible(c, setup.purchase)["eligible"]
    with pytest.raises(ConflictError, match="私有风险"):
        c.governance.apply(
            c.user,
            source["id"],
            {"version": source["version"], "material_id": material["id"], "idempotency_key": key()},
        )
    assert c.store.list(RISKS, c.user) == []
    paused = c.gov_applied(data).result["result"]
    assert not eligible(c, setup.purchase)["eligible"]
    assert c.records.get(c.user, setup.purchase["id"])["status"] == "approved"
    assert c.records.get(c.user, c.supplier["id"])["status"] == "approved"
    restored = c.gov_applied(
        {
            **data,
            "decision": "restore",
            "previous_risk_id": paused["id"],
            "restoration_basis": "本人实际核对新整改原件并批准本范围恢复",
        }
    ).result["result"]
    assert restored["previous_risk_id"] == paused["id"] and eligible(c, setup.purchase)["eligible"]
    assert len(c.store.list(RISKS, c.user)) == 2


def test_real_reviewers_must_act_in_standard_process_and_contact_does_not_write_accounts(supplier_context):
    c = supplier_context
    auth = Auth(c.store)
    member, _ = auth.register(
        "supplier-reviewer@test.local",
        "actual review password",
        "真实审核成员",
        invite_token=auth.invite(c.user),
    )
    data = {
        "operation": "contact_change",
        "supplier_id": c.supplier["id"],
        "purpose": "order_delivery",
        "name": "明确联系人员",
        "channel_type": "email",
        "channel": "contact@supplier.test",
        "visibility": "team",
        "valid_from": c.today,
        "valid_until": c.until,
        "reviewer_user_ids": [c.user.user_id],
    }
    created, _ = c.gov_source(data)
    material = c.gov_file(created["record"])
    source = c.gov_approve(created["record"], reviewers=[member])
    with pytest.raises(ConflictError, match="实际在本次标准流程"):
        c.governance.apply(
            c.user,
            source["id"],
            {"version": source["version"], "material_id": material["id"], "idempotency_key": key()},
        )
    contact = c.gov_applied(data).result["result"]
    assert contact["actual_reviewers"] == [c.user.user_id]
    assert len(c.store.list(CONTACTS, c.user)) == 1
    assert c.store.list("enterprise_supplier_account_activations", c.user) == []
    assert c.store.list("enterprise_supplier_account_secrets", c.user) == []


def test_dated_capability_maintenance_is_owner_bound_deduplicated_and_cannot_claim_admission(
    supplier_context,
):
    c = supplier_context
    _, policy = establish_scope(c)
    register_supplier(c)
    yesterday = (date.fromisoformat(c.today) - timedelta(days=1)).isoformat()
    capability = c.gov_applied(
        {
            "operation": "capability",
            "supplier_id": c.supplier["id"],
            "policy_ids": [policy["id"]],
            "capacity": "100.5",
            "capacity_unit": "台",
            "period_start": yesterday,
            "period_end": c.today,
            "delivery_regions": [policy["region"]],
            "information_date": yesterday,
            "declared_by": "内部核对供应商原资料",
            "valid_from": yesterday,
            "valid_until": yesterday,
            "reviewer_user_ids": [c.user.user_id],
        }
    )
    maintenance = SupplierGovernanceMaintenance(c.store, c.materials)
    first = maintenance.maintain(c.user, [capability.source["id"]])
    assert first["new_case_count"] == 1 and first["business_admissions_changed"] is False
    assert maintenance.maintain(c.user, [capability.source["id"]])["new_case_count"] == 0
    case = first["created"][0]
    with pytest.raises(AccessError):
        maintenance.case_action(
            c.user,
            case["id"],
            {
                "version": 1,
                "action": "resolve",
                "reason": "只有备注无法消除过期事实",
                "idempotency_key": key(),
            },
        )
    acknowledged = maintenance.case_action(
        c.user,
        case["id"],
        {
            "version": 1,
            "action": "acknowledge",
            "reason": "本人收到实际过期资料待办",
            "idempotency_key": key(),
        },
    )
    assert acknowledged["result"]["action"] == "acknowledge"
    assert c.store.list(ADMISSIONS, c.user) == []


def test_real_exit_and_fresh_local_closure_keep_all_prior_governance_facts(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    exited = c.gov_applied(
        {
            "operation": "exit",
            "supplier_id": c.supplier["id"],
            "policy_ids": [setup.policy["id"]],
            "exit_date": c.today,
            "handling_owner_id": c.user.user_id,
            "handling_due": c.until,
            "reviewer_user_ids": [c.user.user_id],
        }
    ).result["result"]
    assert exited["status"] == "exited_pending_obligations" and not eligible(c, setup.purchase)["eligible"]
    closure = c.gov_applied(
        {
            "operation": "exit_close",
            "exit_id": exited["id"],
            "reviewer_user_ids": [c.user.user_id],
            "closure_basis": "本人逐项核对本地原事实，当前没有真实未结事项；未宣称银行结清",
        }
    ).result["result"]
    assert closure["status"] == "exited_closed_local"
    summary = c.governance.summary(c.user, c.supplier["id"])
    assert summary["exits"][0]["status"] == "exited_closed_local" and summary["obligations"]["locally_closed"]
    assert len(summary["registrations"]) == len(summary["admissions"]) == 1
    assert summary["obligations"]["bank_status"] == "not_connected"
