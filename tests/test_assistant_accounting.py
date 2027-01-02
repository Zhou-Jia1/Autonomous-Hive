"""Accounting evidence is committed in the same transaction as the debit."""

import time

import pytest
from test_assistant_service import assistant as _assistant_fixture

assistant = _assistant_fixture


def test_settlement_commits_provider_receipt_and_charge_atomically(assistant):
    service, store, _, user, _, _, _, session, grant, provider = assistant
    submitted = service.submit_turn(user, session["id"], {"content": "结算"}, "settle")
    store.reserve_budget(user, submitted["task_id"], grant["id"], "reservation", 1000, time.time() + 60)
    saved = store.settle_budget(
        user,
        "reservation",
        18,
        receipt={
            "provider_id": provider["id"],
            "scenario": "chat",
            "accounting_status": "reported",
            "estimated": False,
            "reported_input_tokens": 11,
            "reported_output_tokens": 7,
            "charged_tokens": 9999,
        },
    )
    assert saved["status"] == "settled" and saved["actual_tokens"] == saved["charged_tokens"] == 18
    assert saved["provider_id"] == provider["id"]
    assert store.get("tasks", submitted["task_id"], user)["tokens_used"] == 18
    again = store.settle_budget(user, "reservation", 999)
    assert again["actual_tokens"] == 18 and again["provider_id"] == provider["id"]


def test_bad_settlement_metadata_cannot_partially_debit_or_change_owner(assistant):
    service, store, _, user, _, _, _, session, grant, _ = assistant
    submitted = service.submit_turn(user, session["id"], {"content": "结算"}, "invalid-settle")
    store.reserve_budget(user, submitted["task_id"], grant["id"], "invalid", 1000, time.time() + 60)
    with pytest.raises(ValueError):
        store.settle_budget(user, "invalid", 18, receipt={"owner_id": "other"})
    assert store.get("reservations", "invalid", user)["status"] == "reserved"
    assert store.get("tasks", submitted["task_id"], user)["tokens_used"] == 0
