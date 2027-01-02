"""Exercise the reporting month independently of the action audit timestamp."""
from datetime import date, timedelta

from test_platform_finance import PERIODS, TRIAL, VOUCHERS, add_period
from test_platform_payables import AP, post
from test_platform_receivables import deliver, generated
from test_platform_sales_costs import cost_company, order, receipt


def next_period(co):
    day = (date.fromisoformat(co.month["end"]) + timedelta(days=1)).isoformat()
    month = add_period(co, date.fromisoformat(day))
    co.svc.records.finance.today = lambda: day
    return month["code"]


def account(co, month, identifier):
    rows = co.api("poster", TRIAL + "?period=" + month)["rows"]
    return next(row for row in rows if row["account_id"] == identifier)


def exercise_month(co):
    prior = co.month["code"]
    co.api("director", co.cost_path, {"version": 0, "enabled": True,
           "accounts": {"cost": co.expense, "loss": co.loss}}, method="PUT")
    inv = receipt(co, "5", "2.5", "LAST-MONTH-COST")
    post(co, generated(co, AP, inv))
    deliver(co, order(co, ("2", "7")))

    def settle():
        preview = co.api("director", co.cost_path)["preview"]
        made = co.api("director", co.cost_path + "/prepare", {"preview": preview, "confirmed": True})
        return post(co, co.api("writer", VOUCHERS + "/" + made["voucher_id"]))

    posted = settle()
    current = next_period(co)
    preview = co.api("director", co.cost_path)["preview"]
    rev = co.api("director", co.cost_path + "/reverse",
                 {"preview": preview, "confirmed": True, "reason": "本期重新结转"})
    assert rev["state"] == "reversed"
    settle()
    expense = account(co, prior, co.expense)
    next_expense = account(co, current, co.expense)
    assert (expense["debit"], expense["credit"], expense["closing"]) == ("10.00", "5.00", "5.00")
    assert (next_expense["opening"], next_expense["credit"], next_expense["closing"]) == ("5.00", "0.00", "5.00")
    old = co.api("writer", VOUCHERS + "/" + posted["id"])
    opposite = co.api("writer", VOUCHERS + "/" + old["reversal_id"])
    assert opposite["period"] == prior and opposite["date"] == posted["date"]
    action = {"preview": co.api("director", co.cost_path)["preview"], "confirmed": True, "reason": "越期复核"}
    co.api("ap", co.cost_path + "/reverse", action, status=403)
    closing = co.action("director", PERIODS, co.month, "start_close")
    assert not closing["close_checks"]["blocking"]
    co.action("director", PERIODS, closing, "close", confirm=True)
    denied = co.api("director", co.cost_path + "/reverse", action, status=409)
    assert denied["error"]["code"] == "PERIOD_NOT_OPEN"
    assert account(co, prior, co.expense) == expense


def test_cost_replacement_preserves_months(tmp_path):
    with cost_company(tmp_path) as co:
        exercise_month(co)


def test_unpaid_procurement_cancellation_offsets_original_month(tmp_path):
    from test_platform_payables import company, invoice, receive
    with company(tmp_path) as co:
        po, _ = receive(co)
        inv = co.action("ap", AP, invoice(co, po), "match")
        post(co, generated(co, AP, inv))
        current = next_period(co)
        co.action("director", AP, inv, "reverse", reason="重复登记", confirm=True)
        ref = co.rule["accounts"]["payable"]
        prior = account(co, co.month["code"], ref)
        assert (prior["debit"], prior["credit"], prior["closing"]) == ("33.90", "33.90", "0.00")
        assert account(co, current, ref)["debit"] == "0.00"


def test_sales_invoice_cancellation_offsets_original_month(tmp_path):
    from test_platform_receivables import INVOICE, book, configure, invoice
    from test_platform_receivables import post as post_sale
    with book(tmp_path) as co:
        configure(co)
        deliver(co, co.sales_order, "1")
        issued = co.action("credit", INVOICE, invoice(co, co.sales_order), "issue", confirm=True)
        post_sale(co, generated(co, INVOICE, issued))
        current = next_period(co)
        co.action("director", INVOICE, issued, "reverse", reason="销售原单作废", confirm=True)
        ref = co.rule["accounts"]["receivable"]
        prior = account(co, co.month["code"], ref)
        assert (prior["debit"], prior["credit"], prior["closing"]) == ("9.00", "9.00", "0.00")
        assert account(co, current, ref)["credit"] == "0.00"


def test_manual_adjustment_stays_in_actual_month(tmp_path):
    from test_platform_finance import approve, draft, ledger_company
    with ledger_company(tmp_path) as co:
        voucher = approve(co, draft(co))
        posted = co.action("poster", VOUCHERS, voucher, "post", confirm=True)
        current = next_period(co)
        co.action("poster", VOUCHERS, posted, "reverse", reason="本月调账", confirm=True)
        assert account(co, co.month["code"], co.cash["id"])["closing"] == "10.05"
        row = account(co, current, co.cash["id"])
        assert (row["opening"], row["credit"], row["closing"]) == ("10.05", "10.05", "0.00")


def test_tax_rate_null_is_not_an_exemption(tmp_path):
    from test_platform_payables import PO, company, doc, downstream, receive
    with company(tmp_path) as co:
        po, _ = receive(co)
        draft = downstream(co, PO, po, "invoice", "fin.ap_invoice", AP)
        for invalid in (None, "", "100.001"):
            co.patch("ap", AP, draft, tax_rate=invalid, status=422)
            assert doc(co, AP, draft)["version"] == draft["version"]
        free = co.patch("ap", AP, draft, tax_rate="0")
        assert free["tax"] == "0" and free["total"] == free["amount"]

