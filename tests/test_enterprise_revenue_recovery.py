"""Recovery and replay obey the current ACL of historical correction chains."""

import pytest
from test_enterprise_revenue import revenue as revenue_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.revenue_base import REVERSALS
from hive.store import AccessError

revenue = revenue_fixture


def test_recovery_replayed_match_and_new_reversal_cannot_expose_revoked_source_chain(revenue):
    case = revenue
    chain = case.chain()
    acceptance = case.accept(chain)["acceptance"]
    original = case.receivable(chain, 500, actor=case.member)
    original_recognition = case.recognize(original, acceptance, "recognize-original")["recognition"]
    old_receipt = case.collect(chain, original, original_recognition, "500", "original-source")["receipt"]
    case.reverse("receipt", old_receipt, "void-original")
    corrected = case.receivable(chain, 500)
    corrected_recognition = case.recognize(corrected, acceptance, "recognize-corrected")["recognition"]
    command = {**case.collect_body(chain, corrected, corrected_recognition, "500", "original-source"),
               "idempotency_key": "correct-source", "replaces_receipt_id": old_receipt["id"]}
    receipt = case.service.record_collection(case.owner, command)["receipt"]
    match_command = {"version": case.current(corrected)["version"], "idempotency_key": "match-corrected"}
    match = case.service.reconcile_collection(case.owner, receipt["id"], match_command)["match"]
    AccessPolicy(case.store).save(case.owner, "receivable", {"version": 0, "fields": {"amount": {"read": [{"type": "owner"}]}}})
    summary = case.service.summary(case.owner, corrected["id"])
    assert summary["receipts"] == summary["matches"] == []
    for action, key in (("collection", "correct-source"), ("reconcile", "match-corrected")):
        with pytest.raises(AccessError):
            case.service.command_status(case.owner, corrected["id"], action, key)
    with pytest.raises(AccessError):
        case.service.reconcile_collection(case.owner, receipt["id"], match_command)
    before = case.current(corrected)["version"]
    with pytest.raises(AccessError):
        case.reverse("match", match, "cannot-reverse-hidden-source")
    assert case.current(corrected)["version"] == before
    assert not any(r["entry_id"] == match["id"] for r in case.store.list(REVERSALS, case.owner))
