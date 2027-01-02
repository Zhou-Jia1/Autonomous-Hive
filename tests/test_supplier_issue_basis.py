"""Actual gate authority output; no approved order stamp is inserted by tests."""

from copy import deepcopy

import pytest
from test_supplier_support import decimal_case, decimal_pg_url, mapped_admission, new_purchase  # noqa: F401
from test_supplier_support import supplier_context as supplier_fixture

from hive.enterprise.supplier_governance_contract import ORDER_BASIS_PROTOCOL
from hive.enterprise.supplier_issue_basis import checked_issue_basis
from hive.store import ConflictError

supplier_context = supplier_fixture


def gate(c, purchases):
    return c.governance.eligibility_service.eligibility(
        c.user, c.supplier["id"], [purchase["id"] for purchase in purchases], "order_issue"
    )


def test_actual_approved_gate_freezes_every_original_and_exact_scope_heads(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    ungoverned = new_purchase(c)
    result = gate(c, [setup.purchase, ungoverned])
    assert result["eligible"]
    basis = result["issue_basis"]
    assert basis["protocol"] == ORDER_BASIS_PROTOCOL and basis["format_version"] == 1
    assert basis["supplier_id"] == c.supplier["id"]
    assert basis["origin_mappings"] == result["origin_mappings"]
    governed = next(row for row in basis["origin_mappings"] if row["purchase_id"] == setup.purchase["id"])
    assert governed == {
        "purchase_id": setup.purchase["id"],
        "mapping_id": setup.mapping.result["result"]["id"],
        "scope_key": setup.policy["scope_key"],
        "policy_id": setup.policy["id"],
        "admission_id": setup.admission.result["result"]["id"],
    }
    assert basis["scopes"] == [{key: governed[key] for key in ("scope_key", "policy_id", "admission_id")}]
    assert checked_issue_basis(basis, c.supplier["id"], [setup.purchase["id"], ungoverned["id"]]) == basis
    assert not c.store.list("enterprise_purchase_order_issues", c.user)
    assert not c.store.list("enterprise_procurement_order_issues", c.user)


def test_unconfigured_actual_gate_explicitly_records_all_unassigned_originals(supplier_context):
    c = supplier_context
    purchases = [new_purchase(c), new_purchase(c)]
    result = gate(c, purchases)
    assert result["eligible"] and result["status"] == "governance_not_enabled"
    assert result["issue_basis"]["scopes"] == []
    assert {row["purchase_id"] for row in result["origin_mappings"]} == {row["id"] for row in purchases}
    assert all(
        all(row[key] is None for key in ("mapping_id", "scope_key", "policy_id", "admission_id"))
        for row in result["origin_mappings"]
    )


def test_real_scoped_pause_returns_explanation_without_writable_issue_authority(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    c.gov_applied(
        {
            "operation": "risk",
            "supplier_id": c.supplier["id"],
            "policy_id": setup.policy["id"],
            "decision": "suspend",
            "category": "actual_internal_review",
            "evidence_date": c.today,
            "description": "真实原件及人工评审决定暂停本范围新增承诺",
            "valid_from": c.today,
            "valid_until": c.until,
            "reviewer_user_ids": [c.user.user_id],
        }
    )
    result = gate(c, [setup.purchase])
    assert not result["eligible"] and result["issue_basis"] is None
    assert result["origin_mappings"][0]["mapping_id"] == setup.mapping.result["result"]["id"]
    assert any(row["code"] == "supplier_suspended" for row in result["reasons"])


def test_generated_authority_rejects_partial_or_mismatched_frozen_scope_metadata(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    basis = gate(c, [setup.purchase])["issue_basis"]
    malformed = []
    row = deepcopy(basis)
    row["format_version"] = True
    malformed.append(row)
    row = deepcopy(basis)
    row["origin_mappings"][0]["mapping_id"] = None
    malformed.append(row)
    row = deepcopy(basis)
    row["scopes"][0]["admission_id"] = "not-the-actual-admission"
    malformed.append(row)
    row = deepcopy(basis)
    row["origin_mappings"].append(deepcopy(row["origin_mappings"][0]))
    malformed.append(row)
    row = deepcopy(basis)
    row["origin_mappings"][0]["purchase_id"] = " " + setup.purchase["id"]
    malformed.append(row)
    for value in malformed:
        with pytest.raises(ConflictError):
            checked_issue_basis(value, c.supplier["id"], [setup.purchase["id"]])
    with pytest.raises(ConflictError):
        checked_issue_basis(basis, "another-actual-supplier", [setup.purchase["id"]])
