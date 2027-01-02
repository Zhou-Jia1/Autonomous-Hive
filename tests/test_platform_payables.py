"""Supplier invoices and proof-backed cash movements over authenticated SQL-backed HTTP."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

from hive.platform_v1.records import today
from test_platform_business_purchasing import Company, PO, GR, QC
from test_platform_finance import grant_systems, add_period, ACCOUNTS, PERIODS, VOUCHERS
from test_platform_receivables import generated

AP = "/fin/ap-invoices"
PAY = "/fin/payments"
BANK = "/fin/bank-statements"
RULE = "/finance/purchase-posting"
AGING = "/finance/payables-aging"


def purchase_profile(co):
    def account(code, label, kind, direction):
        return co.api("writer", ACCOUNTS, {"code": code, "name": label, "type": kind,
                      "direction": direction}, status=201)["id"]
    return {"version": 0, "enabled": True, "order_tax_rate": "13", "accounts": {
        "bank": account("1002", "银行存款", "asset", "debit"),
        "inventory": account("1403", "存货", "asset", "debit"),
        "input_tax": account("222101", "进项税额", "liability", "debit"),
        "payable": account("2202", "应付账款", "liability", "credit")}}


@contextmanager
def company(path, store=None):
    people = {"writer": ["gl_accountant"], "poster": ["gl_accountant"],
              "director": ["finance_director"], "ap": ["ap_accountant"],
              "cashier": ["cashier"], "reviewer": ["finance_director"], "auditor": ["finance_director"]}
    co = Company(path, store=store, extra_positions=people)
    with co.client:
        grant_systems(co, people, ["fin"])
        co.prepare()
        co.publish("fin.ap_invoice", "generic_approval.fin.ap_invoice", approver="director")
        co.publish("fin.voucher", "generic_approval.fin.voucher", approver="auditor")
        co.publish("fin.payment", "payment", approver="director")
        co.month = add_period(co, date.fromisoformat(today()))
        co.rule = purchase_profile(co)
        co.api("writer", RULE, co.rule, method="PUT", status=403)
        co.api("director", RULE, co.rule, method="PUT", key="purchase-rule")
        assert co.api("director", RULE)["accounts"] == co.rule["accounts"]
        yield co


def doc(co, path, row, actor="ap"):
    return co.api(actor, path + "/" + row["id"])


def post(co, voucher):
    co.action("writer", VOUCHERS, voucher, "submit")
    task, = co.api("auditor", "/workflow/tasks")
    co.api("auditor", f"/workflow/tasks/{task['id']}/decision",
           {"decision": "approve", "version": task["data_version"]})
    return co.action("poster", VOUCHERS, doc(co, VOUCHERS, voucher, "poster"), "post", confirm=True)


def downstream(co, path, row, action, entity, dest):
    result = co.action("ap", path, doc(co, path, row), action)
    return doc(co, dest, [r for r in result["links"] if r["entity"] == entity][-1])


def approve(co, path, row):
    co.action("ap", path, row, "submit")
    task, = co.api("director", "/workflow/tasks")
    co.api("director", f"/workflow/tasks/{task['id']}/decision", {"decision": "approve", "version": task["data_version"]})
    return doc(co, path, row)


def invoice(co, po, ref="XP-101", **changes):
    draft = downstream(co, PO, po, "invoice", "fin.ap_invoice", AP)
    revised = co.patch("ap", AP, draft, invoice_no=ref, **changes)
    return co.action("ap", AP, revised, "check")


def receive(co, qty="3", price="10", item=None):
    po = co.order([{"item": item or co.direct, "qty": qty, "price": price}])
    receipt = co.action("warehouse", GR, co.receive(po), "post", confirm=True)
    return doc(co, PO, po), receipt


def payment(co, inv, amount=None):
    draft = downstream(co, AP, inv, "pay", "fin.payment", PAY)
    if amount:
        draft = co.patch("ap", PAY, draft, amount=amount,
                         lines=[{"invoice": inv["id"], "amount": amount}])
    return approve(co, PAY, draft)


def statement(co, ref, amount, payee="供应商"):
    return co.api("reviewer", BANK, {"ref": ref, "direction": "out", "amount": amount, "date": today(),
                                     "counterparty": payee}, status=201)


def exercise_payables(co):
    from test_platform_workspace import view
    po, receipt = receive(co)
    checked = invoice(co, po)
    assert checked["match_status"] == "matched" and Decimal(checked["total"]) == Decimal("33.9")
    ap = co.action("ap", AP, checked, "match")
    assert ap["state"] == "approved"
    assert view(co, "reviewer", AP + "/" + ap["id"])["_state_history"] == ["draft", "approved"]
    assert "_state_history" not in view(co, "ap", AP + "/" + ap["id"])
    assert Decimal(doc(co, PO, po)["invoiced_amount"]) == Decimal("33.9")
    co.action("warehouse", GR, receipt, "reverse", reason="已开票", confirm=True, status=409)
    voucher = generated(co, AP, ap)
    assert voucher["source"] == "ap"
    posted = post(co, voucher)
    co.action("poster", VOUCHERS, posted, "reverse", reason="单独冲销不允许", confirm=True, status=409)
    approved = payment(co, ap, "10.50")
    assert approved["state"] == "approved"
    co.action("ap", AP, doc(co, AP, ap), "reverse", reason="在途", confirm=True, status=409)
    co.action("director", PAY, approved, "execute", confirm=True, reason="银行-123", status=403)
    co.action("cashier", PAY, approved, "execute", confirm=True, status=422)
    pending = co.action("cashier", PAY, approved, "execute", confirm=True, reason="银行-123")
    assert pending["state"] == "executing"
    co.api("cashier", AGING, status=403)
    co.api("ap", AGING + "?bucket=unknown", status=422)
    age = co.api("ap", AGING + "?bucket=current")
    assert (age["open_amount"], age["reserved_amount"], age["available_amount"]) == ("33.90", "10.50", "23.40")
    assert age["items"][0]["id"] == ap["id"] and age["items"][0]["supplier"] == "供应商"
    bank = statement(co, "银行-123", "10.50")
    assert Decimal(doc(co, AP, ap)["paid_amount"]) == 0
    co.action("reviewer", BANK, bank, "match", status=422)
    co.action("cashier", BANK, bank, "match", confirm=True, status=403)
    with ThreadPoolExecutor(2) as pool:
        first, replay = pool.map(lambda _: co.action("reviewer", BANK, bank, "match", confirm=True, key="settle"), range(2))
    assert first == replay and first["state"] == "matched"
    paid = doc(co, PAY, approved)
    assert paid["state"] == "reconciled"
    assert Decimal(doc(co, PO, po)["paid_amount"]) == Decimal("10.5")
    partial = doc(co, AP, ap)
    assert partial["state"] == "partially_paid" and Decimal(partial["open_amount"]) == Decimal("23.4")
    post(co, generated(co, PAY, paid))
    unlinked = co.action("reviewer", BANK, first, "unmatch", reason="重新核对")
    assert doc(co, PAY, paid)["state"] == "executed"
    assert doc(co, AP, ap) == partial
    closing = co.action("director", PERIODS, co.month, "start_close")
    assert closing["close_checks"]["purchases"]["unmatched_payments"] == 1
    assert closing["close_checks"]["blocking"]
    co.action("director", PERIODS, closing, "close", confirm=True, status=409)
    co.month = co.action("director", PERIODS, closing, "reopen", reason="核对付款流水", confirm=True)
    co.action("reviewer", BANK, unlinked, "match", confirm=True)
    assert doc(co, AP, ap) == partial
    assert Decimal(doc(co, PO, po)["paid_amount"]) == Decimal("10.5")
    second = payment(co, partial)
    assert Decimal(second["amount"]) == Decimal("23.4")
    co.action("cashier", PAY, second, "execute", confirm=True, reason="银行-124")
    co.action("reviewer", BANK, statement(co, "银行-124", "23.40"), "match", confirm=True)
    post(co, generated(co, PAY, second))
    assert doc(co, AP, ap)["state"] == "paid"
    assert co.api("ap", AGING)["open_amount"] == "0.00"
    closing = co.action("director", PERIODS, co.month, "start_close")
    check = closing["close_checks"]
    assert check["purchases"] == {"invoice_total": "33.90", "cash_paid": "33.90", "drafts": 0,
                                  "unverified_transfers": 0, "unmatched_payments": 0}
    assert check["bank"]["verified_expense"] == "33.90"
    assert view(co, "reviewer", AP + "/" + ap["id"])["_state_history"] == [
        "draft", "approved", "partially_paid", "paid"]
    assert check["debit"] == check["credit"] == "67.80" and not check["blocking"]
    assert co.action("director", PERIODS, closing, "close", confirm=True)["state"] == "closed"


def test_authenticated_purchase_to_bank(tmp_path):
    with company(tmp_path) as co:
        exercise_payables(co)


def exercise_concurrency(co):
    from hive.platform_v1.api import PREFIX
    po, _ = receive(co)
    inv = co.action("ap", AP, invoice(co, po), "match")
    body = {"supplier": co.supplier, "type": "supplier", "amount": "20",
            "lines": [{"invoice": inv["id"], "amount": "20"}]}

    def request(i):
        return co.client.post(PREFIX + PAY, json=body, headers={
            "Authorization": "Bearer " + co.tokens["ap"], "Idempotency-Key": "overpay-" + str(i)})

    with ThreadPoolExecutor(2) as pool:
        sent = sorted(pool.map(request, range(2)), key=lambda r: r.status_code)
    assert [r.status_code for r in sent] == [201, 409]
    assert sent[1].json()["error"]["code"] == "OVERPAY"
    draft = sent[0].json()
    assert len(co.api("ap", PAY)["items"]) == 1
    rest = downstream(co, AP, inv, "pay", "fin.payment", PAY)
    assert Decimal(rest["amount"]) == Decimal("13.9")
    co.action("ap", AP, doc(co, AP, inv), "pay", status=409)
    co.patch("ap", PAY, rest, amount="14", lines=[{"invoice": inv["id"], "amount": "14"}], status=409)
    co.api("director", PAY + "/" + draft["id"] + "?version=1", method="DELETE", status=409)
    co.action("director", PAY, rest, "cancel", reason="重新分配")
    co.action("director", PAY, draft, "cancel", reason="重新分配")
    reversed_ap = co.action("ap", AP, doc(co, AP, inv), "reverse", reason="供应商撤票", confirm=True)
    assert reversed_ap["state"] == "reversed"
    assert generated(co, AP, reversed_ap)["state"] == "cancelled"
    assert doc(co, PO, po)["invoiced_amount"] == "0"


def test_concurrent_supplier_requests(tmp_path):
    with company(tmp_path) as co:
        exercise_concurrency(co)


def test_qa_partial_variance_and_trace_reversal(tmp_path):
    with company(tmp_path) as co:
        po, gr = receive(co, qty="10", item=co.raw)
        assert co.action("ap", PO, po, "invoice", status=409)["error"]["code"] == "NOTHING_TO_INVOICE"
        qc, = [q for q in co.api("qa", QC)["items"] if q["receipt"] == gr["id"]]
        qc = co.action("qa", QC, qc, "start")
        qc = co.patch("qa", QC, qc, accepted_qty="8", rejected_qty="2", result="partial", defects=["外观"])
        co.action("qa", QC, qc, "record")
        draft = downstream(co, PO, po, "invoice", "fin.ap_invoice", AP)
        assert draft["lines"][0]["qty"] == "8"
        co.action("ap", AP, draft, "check", status=422)

        def edit(row, qty, price):
            return co.patch("ap", AP, row, invoice_no="真实入账-01",
                            lines=[{"item": co.raw, "qty": qty, "price": price}])

        excess = co.action("ap", AP, edit(draft, "9", "10"), "check")
        assert excess["match_status"] == "variance" and not excess["match_detail"]["lines"][0]["qty_ok"]
        assert co.action("ap", AP, excess, "submit", status=409)["error"]["code"] == "AP_QUANTITY"
        exact = co.action("ap", AP, edit(excess, "3", "10.20"), "check")
        assert exact["match_status"] == "matched"
        revised = edit(exact, "3", "10.21")
        assert revised["match_status"] == "unmatched" and not revised["match_detail"]
        co.action("ap", AP, revised, "match", status=422)
        changed = co.action("ap", AP, revised, "check")
        assert changed["match_status"] == "variance"
        co.action("ap", AP, changed, "match", status=422)
        approved = approve(co, AP, changed)
        assert approved["state"] == "approved"
        remaining = downstream(co, PO, po, "invoice", "fin.ap_invoice", AP)
        assert remaining["lines"][0]["qty"] == "5"
        co.patch("ap", AP, remaining, invoice_no="真实入账-０１", status=409)
        co.action("ap", AP, remaining, "cancel", reason="待冲销")
        post(co, generated(co, AP, approved))
        co.action("ap", AP, approved, "reverse", reason="供应商换票", confirm=True, status=403)
        undone = co.action("reviewer", AP, approved, "reverse", reason="供应商换票", confirm=True)
        assert generated(co, AP, undone)["state"] == "reversed"
        assert Decimal(doc(co, PO, po)["invoiced_amount"]) == 0
        assert co.action("director", PERIODS, co.month, "start_close")["close_checks"]["blocking"] is False


def test_failure_retry_and_unused_approval(tmp_path):
    with company(tmp_path) as co:
        po, _ = receive(co)
        ap = co.action("ap", AP, invoice(co, po), "match")
        approved = payment(co, ap)
        base = "/finance/payments/" + approved["id"]
        void = {"version": approved["version"], "confirmed": True, "reason": "更换收款户名前停止付款"}
        co.api("ap", base + "/void-approval", void, status=403)
        co.api("reviewer", base + "/void-approval", {**void, "confirmed": False}, status=422)
        assert co.api("reviewer", base + "/void-approval", void)["state"] == "cancelled"
        approved = payment(co, ap)
        base = "/finance/payments/" + approved["id"]
        pending = co.action("cashier", PAY, approved, "execute", confirm=True, reason="BANK-101")
        co.api("reviewer", base + "/void-approval", {**void, "version": pending["version"]}, status=409)
        failed = {"version": pending["version"], "confirmed": True, "reason": "退回回单 F-77，汇款被拒绝"}
        co.api("cashier", base + "/rejection", failed, status=403)
        response = co.api("reviewer", base + "/rejection", failed, key="reject")
        assert response["state"] == "failed" and co.api("reviewer", base + "/rejection", failed, key="reject") == response
        assert Decimal(doc(co, AP, ap)["paid_amount"]) == 0 and Decimal(doc(co, PO, po)["paid_amount"]) == 0
        co.action("cashier", PAY, response, "execute", confirm=True, reason="bank-１０１", status=409)
        retry = co.action("cashier", PAY, response, "execute", confirm=True, reason="BANK-102")
        assert retry["state"] == "executing"
        check = co.action("director", PERIODS, co.month, "start_close")
        assert check["close_checks"]["purchases"]["unverified_transfers"] == 1
        co.action("director", PERIODS, check, "reopen", reason="处理回单", confirm=True)
        bad = statement(co, "BANK-102", "33.9", "错误户名")
        co.api("reviewer", base + "/rejection", {**failed, "version": retry["version"]}, status=409)
        co.action("reviewer", BANK, bad, "match", confirm=True, status=409)
        co.api("reviewer", BANK + "/" + bad["id"] + "?version=1", method="DELETE")
        ok = statement(co, "BANK-102", "33.9")
        confirmed = co.action("reviewer", BANK, ok, "match", confirm=True)
        assert doc(co, AP, ap)["state"] == "paid"
        unlinked = co.action("reviewer", BANK, confirmed, "unmatch", reason="重新核对")
        co.api("reviewer", BANK + "/" + ok["id"] + "?version=" + str(unlinked["version"]), method="DELETE", status=409)


def test_large_payment_exact_threshold(tmp_path):
    with company(tmp_path) as co:
        po, _ = receive(co, qty="1000", price="1000")
        ap = co.action("ap", AP, invoice(co, po), "match")
        allowed = payment(co, ap, "500000.00")
        pending = co.action("cashier", PAY, allowed, "execute", confirm=True, reason="BOUNDARY")
        assert pending["state"] == "executing"
        large = payment(co, ap, "500000.01")
        denied = co.action("cashier", PAY, large, "execute", confirm=True, reason="OVER", status=403)
        assert denied["error"]["details"]["policy"] == "pol-large-payment"
        co.action("director", PAY, large, "execute", confirm=True, reason="OVER", status=403)
        assert co.action("reviewer", PAY, large, "execute", confirm=True, reason="OVER")["state"] == "executing"



