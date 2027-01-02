"""Ledger, sales and fulfillment are exercised through authenticated HTTP commands."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from uuid import uuid4

from hive.platform_v1.api import PREFIX
from hive.platform_v1.records import today
from hive.platform_v1.delivery import EventDelivery
from test_platform_finance import ACCOUNTS, PERIODS, VOUCHERS, TRIAL, grant_systems
from test_platform_fulfillment import DN, SR, ORDER, approved, dispatch, order, incoming, used
from test_platform_workspace import business_company, view

RULE = "/finance/sales-posting"
AGING = "/finance/receivables-aging"
INVOICE = "/fin/ar-invoices"
RECEIPT = "/fin/receipts"


def profile(co, *, rate="13"):
    def account(code, label, kind, direction):
        return co.api("writer", ACCOUNTS, {"code": code, "name": label, "type": kind,
                                           "direction": direction}, status=201)["id"]
    co.bank = account("1002", "测试银行存款", "asset", "debit")
    co.ar = account("1122", "测试应收账款", "asset", "debit")
    co.tax = account("222101", "测试销项税", "liability", "credit")
    co.advance = account("2203", "测试预收", "liability", "credit")
    return {"version": 0, "enabled": True, "order_tax_rate": rate,
            "accounts": {"receivable": co.ar, "bank": co.bank, "revenue": co.rev["id"],
                         "output_tax": co.tax, "advance": co.advance}}


@contextmanager
def book(path, store=None, *, extra_positions=None, approver="director"):
    with business_company(path, store=store, extra_positions=extra_positions, approver=approver) as co:
        grant_systems(co, ["credit"], ["fin"])
        co.rule = profile(co)
        with co.repo.transaction() as c:
            role = co.repo.get(c, "org_positions", co.tenant, "director")
            co.repo.insert(c, "iam_roles", co.tenant, {"name": "财务退货复核", "scope": "company",
                          "systems": ["erp"], "perms": ["erp.sales_return:close"]}, document_id="returns_review")
            co.repo.replace(c, "org_positions", co.tenant, "director",
                            {**role, "roles": [*role["roles"], "returns_review"]}, expected_version=role["data_version"])
        yield co


def configure(co):
    co.api("writer", RULE, co.rule, method="PUT", status=403)
    co.api("credit", RULE, status=403)
    assert co.api("director", RULE)["version"] == 0
    bad = {**co.rule, "accounts": {**co.rule["accounts"], "receivable": co.rev["id"]}}
    co.api("director", RULE, bad, method="PUT", status=422)
    result = co.api("director", RULE, co.rule, method="PUT", key="rule")
    assert result["version"] == 1
    assert co.api("director", RULE, co.rule, method="PUT", key="rule") == result
    co.api("director", RULE, co.rule, method="PUT", status=409)
    assert co.api("director", RULE)["accounts"] == co.rule["accounts"]


def doc(co, path, row, actor="credit"):
    return co.api(actor, path + "/" + row["id"])


def deliver(co, so, qty=None):
    _, dn = dispatch(co, so)
    edited = co.patch("dispatch", DN, dn, carrier="self", **(
        {"lines": [{**dn["lines"][0], "qty": qty}]} if qty else {}))
    picked = co.action("dispatch", DN, edited, "pick")
    shipped = co.action("dispatch", DN, picked, "ship", confirm=True)
    return co.action("dispatch", DN, shipped, "deliver", reason="签收回单")


def invoice(co, so):
    source = doc(co, ORDER, so)
    saved = co.action("credit", ORDER, source, "invoice")
    return doc(co, INVOICE, [x for x in saved["links"] if x["entity"] == "fin.ar_invoice"][-1])


def receipt(co, customer, amount, name, *lines, status=201):
    return co.api("credit", RECEIPT, {"customer": customer, "received_date": today(),
        "bank_ref": name, "amount": amount, "lines": [{"invoice": inv["id"], "amount": v} for inv, v in lines]},
        status=status)


def generated(co, entity, row):
    full = doc(co, entity, row, "director")
    target, = [r for r in full["links"] if r["entity"] == "fin.voucher" and r["relation"] == "derived"]
    return doc(co, VOUCHERS, target, "poster")


def post(co, voucher):
    co.action("writer", VOUCHERS, voucher, "submit")
    approver = getattr(co, "approver", "director")
    task, = co.api(approver, "/workflow/tasks")
    co.api(approver, f"/workflow/tasks/{task['id']}/decision", {"decision": "approve", "version": task["data_version"]})
    return co.action("poster", VOUCHERS, doc(co, VOUCHERS, voucher, "poster"), "post", confirm=True)


def exercise_cycle(co):
    so = co.sales_order
    deliver(co, so, "1")
    fresh = doc(co, ORDER, so)
    co.action("credit", ORDER, fresh, "invoice", status=409)
    configure(co)
    a = invoice(co, so)
    assert a["total"] == "9" and a["amount"] == "7.96" and a["tax"] == "1.04"
    co.action("credit", ORDER, doc(co, ORDER, so), "invoice", status=409)
    co.patch("credit", INVOICE, a, tax_rate="0", status=409)
    assert set(view(co, "credit", INVOICE + "/" + a["id"])["_editable"]) == {"invoice_date", "due_date"}
    issued = co.action("credit", INVOICE, a, "issue", confirm=True, key="issued")
    assert issued["state"] == "issued" and not any(x["entity"] == "fin.voucher" for x in issued["links"])
    assert co.action("credit", INVOICE, a, "issue", confirm=True, key="issued") == issued
    assert doc(co, ORDER, so)["invoiced_amount"] == "9" and used(co) == 18
    note = generated(co, INVOICE, a)
    assert note["state"] == "draft" and note["source_ref"] == a["code"] and note["source"] == "ar"
    co.patch("writer", VOUCHERS, note, lines=[], status=409)
    co.action("writer", VOUCHERS, note, "cancel", reason="不能单独作废", status=409)
    posted = post(co, note)
    co.action("poster", VOUCHERS, posted, "reverse", confirm=True, reason="不能单独冲销", status=409)
    deliver(co, doc(co, ORDER, so, "dispatch"))
    b = invoice(co, so)
    assert b["total"] == "9"
    issued_b = co.action("credit", INVOICE, b, "issue", confirm=True)
    assert doc(co, ORDER, so)["invoiced_amount"] == "18"
    co.action("credit", ORDER, doc(co, ORDER, so), "invoice", status=409)
    # A late posting error must not leave a collection or credit movement.
    part = receipt(co, co.customer, "5", "BANK-01", (issued, "5"))
    receipt(co, co.customer, "5", " bank-01 ", (issued, "5"), status=409)
    receipt(co, co.customer, "4", "bad", (issued, "3"), (issued, "1"), status=422)
    receipt(co, co.customer, "1", "bad", (issued, "2"), status=422)
    disabled = {**co.rule, "version": 1, "enabled": False}
    co.api("director", RULE, disabled, method="PUT")
    error = co.action("credit", RECEIPT, part, "confirm", status=409)
    assert error["error"]["code"] == "SALES_RULE_REQUIRED"
    assert doc(co, INVOICE, a)["paid_amount"] == "0" and used(co) == 18
    assert doc(co, ORDER, so)["received_amount"] == "0"
    assert doc(co, RECEIPT, part)["state"] == "draft"
    co.api("director", RULE, {**co.rule, "version": 2}, method="PUT")
    another = receipt(co, co.customer, "5", "BANK-02", (issued, "5"))
    def confirm(row):
        return co.client.post(PREFIX + RECEIPT + "/" + row["id"] + "/actions/confirm",
            json={"version": row["version"]}, headers={"Idempotency-Key": uuid4().hex,
            "Authorization": "Bearer " + co.tokens["credit"]})
    with ThreadPoolExecutor(2) as pool:
        answers = sorted(pool.map(confirm, [part, another]), key=lambda r: r.status_code)
    assert [r.status_code for r in answers] == [200, 409], [r.text for r in answers]
    paid_part = answers[0].json()
    assert used(co) == 13 and doc(co, INVOICE, a)["open_amount"] == "4"
    report = co.api("credit", AGING + "?limit=1")
    assert report["total"] == 2 and len(report["items"]) == 1
    assert report["open_amount"] == "13.00" and report["overdue_amount"] == "0.00"
    assert report["buckets"]["current"] == {"amount": "13.00", "count": 2}
    assert not co.api("credit", AGING + "?bucket=days_1_30")["items"]
    co.api("writer", AGING, status=403)
    co.api("credit", AGING + "?bucket=unknown", status=422)
    assert doc(co, INVOICE, a)["state"] == "partially_paid"
    assert doc(co, ORDER, so)["received_amount"] == "5"
    post(co, generated(co, RECEIPT, paid_part))
    co.action("credit", INVOICE, doc(co, INVOICE, a), "reverse", confirm=True, reason="已有核销", status=409)
    combined = receipt(co, co.customer, "15", "BANK-03", (issued, "4"), (issued_b, "9"))
    paid = co.action("credit", RECEIPT, combined, "confirm")
    assert paid["unapplied"] == "2" and doc(co, ORDER, so)["received_amount"] == "18"
    assert used(co) == 0 and all(doc(co, INVOICE, x)["state"] == "paid" for x in (a, b))
    assert co.api("credit", AGING)["open_amount"] == "0.00"
    closing = co.action("director", PERIODS, co.month, "start_close")
    assert closing["close_checks"]["sales"] == {"invoice_total": "18.00", "cash_received": "20.00",
                                                  "applied": "18.00", "unapplied": "2.00", "drafts": 1}
    co.action("director", PERIODS, closing, "close", status=409, confirm=True)
    co.month = co.action("director", PERIODS, closing, "reopen", reason="继续核对", confirm=True)
    combined_note = generated(co, RECEIPT, combined)
    assert combined_note["lines"][-1]["account"] == co.advance
    co.action("director", RECEIPT, paid, "reverse", reason="退回", confirm=True)
    assert doc(co, VOUCHERS, combined_note, "poster")["state"] == "cancelled"
    assert doc(co, ORDER, so)["received_amount"] == "5" and used(co) == 13
    co.action("director", RECEIPT, paid_part, "reverse", reason="反向登记", confirm=True)
    assert doc(co, INVOICE, a)["state"] == "issued" and doc(co, ORDER, so)["received_amount"] == "0"
    co.action("director", INVOICE, doc(co, INVOICE, a), "reverse", reason="原单作废", confirm=True)
    co.action("director", INVOICE, doc(co, INVOICE, b), "reverse", reason="原单作废", confirm=True)
    assert doc(co, ORDER, so)["invoiced_amount"] == "0" and used(co) == 18
    trial = co.api("poster", TRIAL)
    assert trial["statements"]["balanced"] and all(Decimal(r["closing"]) == 0 for r in trial["rows"])
    assert invoice(co, so)["total"] == "18"
    consumer = EventDelivery(co.repo)
    while consumer.pump(200):
        pass
    with co.repo.read() as c:
        failures = c.execute("""SELECT e.topic FROM platform_outbox o JOIN platform_events e
            ON o.tenant_id=e.tenant_id AND o.event_id=e.event_id
            WHERE o.tenant_id=? AND o.state<>'delivered'""", (co.tenant,)).fetchall()
        assert not failures, [f["topic"] for f in failures]


def test_cash_application_and_reversal(tmp_path):
    with book(tmp_path) as co:
        exercise_cycle(co)


def test_return_split_and_net_rounding(tmp_path):
    with book(tmp_path) as co:
        configure(co)
        incoming(co, "WH-B", "3")
        so = order(co, ("1", "10.005"), ("1", "0.04"))
        delivered = deliver(co, so)
        a = invoice(co, so)
        assert a["total"] == "10.05"
        assert [x["qty"] for x in a["lines"]] == ["1", "1"]
        result = co.action("credit", INVOICE, a, "issue", confirm=True)
        row = co.api("dispatch", SR, {"delivery": delivered["id"], "reason": "退货核对",
            "lines": [{"item": co.direct, "qty": "1", "lot": delivered["lines"][0]["lot"]}]}, status=201)
        checked = approved(co, SR, row, "dispatch")
        returned = co.action("dispatch", SR, checked, "complete")
        assert returned["credit_amount"] == "10.01"
        co.action("director", SR, returned, "close", reason="未冲销", status=409)
        co.action("director", INVOICE, result, "reverse", reason="核对退货", confirm=True)
        co.action("director", SR, returned, "close", reason="已完成红冲核对")
        assert used(co) == Decimal("18.04")
        one = invoice(co, so)
        assert (one["amount"], one["tax"], one["total"]) == ("0.04", "0", "0.04")
        issued = co.action("credit", INVOICE, one, "issue", confirm=True)
        assert issued["total"] == "0.04" and issued["open_amount"] == "0.04"
        # A damaged sales total is detected independently of GL balance.
        with co.repo.transaction() as c:
            old = co.repo.get(c, "records.erp.sales_order", co.tenant, so["id"])
            co.repo.replace(c, "records.erp.sales_order", co.tenant, so["id"],
                            {**old, "invoiced_amount": "9.99"}, expected_version=old["data_version"])
        error = co.action("director", PERIODS, co.month, "start_close", status=409)
        assert error["error"]["code"] == "SALES_LEDGER_INCONSISTENT"
        assert doc(co, PERIODS, co.month, "director")["state"] == "open"

