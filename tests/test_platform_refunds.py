"""Refund recognition requires an independently checked, pre-existing bank debit."""
from concurrent.futures import ThreadPoolExecutor

from test_platform_bank import BANK
from test_platform_finance import ACCOUNTS, PERIODS, VOUCHERS
from test_platform_receivables import RECEIPT, RULE, book, configure, doc, generated, post, receipt

from hive.platform_v1.records import today


def statement(co, ref, amount, *, inbound=False, name=None):
    name = name or co.api("credit", "/mdm/customers/" + co.customer)["name"]
    return co.api("director", BANK, {"ref": ref, "date": today(), "amount": amount,
                  "counterparty": name, "direction": "in" if inbound else "out"}, status=201)


def refund(co, row, amount, ref, *, actor="credit", **kwargs):
    return co.action(actor, RECEIPT, row, "refund", amount=amount, bank_ref=ref, reason="多收退回",
                     confirm=True, **kwargs)


def endpoint(row):
    return "/finance/receipts/" + row["id"] + "/refunds"


def deposit(co):
    configure(co)
    original = receipt(co, co.customer, "25", "ORIGINAL-01")
    confirmed = co.action("credit", RECEIPT, original, "confirm", confirm=True)
    assert refund(co, confirmed, "1", "RF-001", status=409)["error"]["code"] == "DEPOSIT_UNVERIFIED"
    bank = statement(co, "ORIGINAL-01", "25", inbound=True)
    income = co.action("credit", BANK, bank, "match")
    current = doc(co, RECEIPT, confirmed)
    assert refund(co, current, "1", "RF-001", status=409)["error"]["code"] == "ORIGINAL_NOT_POSTED"
    post(co, generated(co, RECEIPT, confirmed))
    return current, income


def exercise_refund(co):
    current, income = deposit(co)
    path = endpoint(current)
    co.api("buyer", path, status=403)
    assert co.api("credit", path)["available"] == "25.00"
    with ThreadPoolExecutor(2) as pool:
        first, repeated = pool.map(lambda _: refund(co, current, "10", "RF-01", key="replay-01"), range(2))
    assert first == repeated
    summary = co.api("credit", path)
    assert summary["held"] == "10.00" and summary["available"] == "15.00" and summary["refunded"] == "0.00"
    co.action("director", BANK, income, "unmatch", reason="已退", status=409)
    refund(co, first, "15.01", "RF-02", status=422)
    refund(co, first, "0", "RF-02", status=422)
    refund(co, first, "3", " rf-01 ", status=409)
    bank = statement(co, "RF-01", "10")
    co.action("director", BANK, bank, "match", status=422)
    co.action("credit", BANK, bank, "match", confirm=True, status=403)
    changed = co.api("writer", ACCOUNTS, {"code":"2204", "name":"变更后的预收",
                     "type":"liability","direction":"credit"}, status=201)
    co.api("director", RULE, {**co.rule, "version":1,
           "accounts":{**co.rule["accounts"], "advance": changed["id"]}}, method="PUT")
    matched = co.action("reviewer", BANK, bank, "match", confirm=True, key="match-refund-1")
    assert matched == co.action("reviewer", BANK, bank, "match", confirm=True, key="match-refund-1")
    updated = co.api("director", path)
    assert updated["refunded"] == "10.00" and updated["available"] == "15.00" and updated["held"] == "0.00"
    note = co.api("writer", VOUCHERS + "/" + updated["items"][0]["voucher_id"])
    assert note["lines"][0]["account"] == co.advance and note["lines"][1]["account"] == co.bank
    assert note["total_debit"] == "10"
    post(co, note)
    released = co.action("director", BANK, matched, "unmatch", reason="复核支出", confirm=True)
    state = co.api("director", path)
    assert state["refunded"] == "10.00" and state["items"][0]["state"] == "paid"
    saved = co.action("director", PERIODS, co.month, "start_close")
    assert saved["close_checks"]["sales"]["unmatched_refunds"] == 1
    co.month = co.action("director", PERIODS, saved, "reopen", confirm=True, reason="重新匹配")
    co.action("director", BANK, released, "match", confirm=True)
    result = co.api("director", path)
    assert result["items"][0]["voucher_id"] == note["id"] and result["refunded"] == "10.00"
    checks = co.action("director", PERIODS, co.month, "start_close")["close_checks"]
    assert checks["sales"]["refunds"] == checks["bank"]["verified_expense"] == "10.00"
    assert checks["sales"]["unmatched_refunds"] == 0


def test_customer_refund_against_posted_advance(tmp_path):
    with book(tmp_path, extra_positions={"reviewer":["finance_director"]}) as co:
        exercise_refund(co)


def test_bank_reviewer_cannot_approve_self_created_voucher(tmp_path):
    with book(tmp_path) as co:
        row, _ = deposit(co)
        refund(co, row, "1", "SELF")
        co.action("director", BANK, statement(co, "SELF", "1"), "match", confirm=True)
        item, = co.api("director", endpoint(row))["items"]
        path = VOUCHERS + "/" + item["voucher_id"]
        co.action("writer", VOUCHERS, co.api("writer", path), "submit")
        task, = co.api("director", "/workflow/tasks")
        result = co.api("director", f"/workflow/tasks/{task['id']}/decision",
                        {"decision": "approve", "version": task["data_version"]}, status=403)
        assert result["error"]["code"] == "SOD_VIOLATION"


def test_disputed_debit_can_be_corrected_without_moving_cash(tmp_path):
    with book(tmp_path, extra_positions={"reviewer":["finance_director"]}) as co:
        start, _ = deposit(co)
        path = endpoint(start)
        pending = refund(co, start, "20", "BANK-DISPUTE-1")
        wrong = statement(co, "BANK-DISPUTE-1", "19")
        mismatch = co.action("reviewer", BANK, wrong, "match", confirm=True, status=409)
        assert mismatch["error"]["code"] == "REFUND_BANK_MISMATCH"
        summary = co.api("credit", path)
        assert summary["held"] == "20.00" and summary["refunded"] == "0.00"
        entry, = summary["items"]
        cancel = path + "/" + entry["id"] + "/withdraw"
        body = {"version": pending["version"], "request_version": entry["version"],
                "reason":"原登记金额有误", "confirmed":True}
        co.api("director", cancel, body, status=404)
        co.api("credit", cancel, {**body, "confirmed":False}, status=422)
        withdrawn = co.api("credit", cancel, body, key="correct-1")
        assert co.api("credit", cancel, body, key="correct-1") == withdrawn
        assert co.api("credit", path)["available"] == "25.00"
        refund(co, withdrawn, "19", "BANK-DISPUTE-1")
        co.action("reviewer", BANK, wrong, "match", confirm=True)
        updated = doc(co, RECEIPT, withdrawn)
        assert co.api("credit", path)["available"] == "6.00"
        refund(co, updated, "6", "BANK-DISPUTE-2")
        other = statement(co, "BANK-DISPUTE-2", "6", name="其他客户")
        co.action("reviewer", BANK, other, "match", confirm=True, status=409)
        status = co.api("credit", path)
        assert status["available"] == "0.00" and status["refunded"] == "19.00" and status["held"] == "6.00"
        closing = co.action("director", PERIODS, co.month, "start_close")
        assert closing["close_checks"]["sales"]["pending_refunds"] == 1
        assert closing["close_checks"]["blocking"]


def test_different_applicants_cannot_overdraw_same_receipt(tmp_path):
    from uuid import uuid4

    from hive.platform_v1.api import PREFIX
    with book(tmp_path, extra_positions={"second":["ar_accountant"]}) as co:
        row, _ = deposit(co)
        def submit(name):
            return co.client.post(PREFIX + RECEIPT + "/" + row["id"] + "/actions/refund",
                headers={"Authorization":"Bearer " + co.tokens[name], "Idempotency-Key":uuid4().hex},
                json={"version":row["version"], "reason":"退回", "confirm":True, "amount":"20", "bank_ref":"RF-" + name})
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(submit, ("credit", "second")))
        assert sorted(resp.status_code for resp in results) == [200, 409]
        status = co.api("credit", endpoint(row))
        assert status["available"] == "5.00" and len(status["items"]) == 1

