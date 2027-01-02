"""Trace a partial physical return through original A/R, credits and bank-confirmed refunds."""
from decimal import Decimal



def test_subcent_return_carries_residual_without_zero_value_voucher(tmp_path):
    with credit_company(tmp_path) as co:
        delivered, issued = sale(co)
        first = intake(co, delivered, "0.0001")
        plan = preview(co, first)
        assert plan["amount"] == plan["offset"] == plan["released"] == "0.00"
        first_closed = settle(co, first, plan)
        assert not any(x["entity"] == "fin.voucher" for x in first_closed["links"])
        assert "voucher_id" not in preview(co, first_closed)
        assert Decimal(doc(co, ORDER, co.sales_order)["lines"][0]["invoiced_qty"]) == Decimal("1.9999")
        rest = intake(co, delivered, "1.9999")
        final = preview(co, rest)
        assert final["amount"] == "18.00" and Decimal(final["tax"]) == Decimal(issued["tax"])
        post(co, generated(co, SR, settle(co, rest, final)))
        assert used(co) == 0
        co.action("writer", VOUCHERS, co.voucher, "cancel", reason="无需手工补记")
        checks = co.action("director", PERIODS, co.month, "start_close")["close_checks"]
        assert checks["sales"]["quantity_only_returns"] == 1 and not checks["blocking"]

from test_platform_finance import PERIODS, TRIAL, VOUCHERS
from test_platform_fulfillment import ORDER, SR, approved, used
from test_platform_receivables import INVOICE, RECEIPT, book, configure, deliver, doc, generated, invoice, post, receipt
from test_platform_refunds import BANK, endpoint, refund, statement


def intake(co, delivered, qty="1"):
    row = co.api("dispatch", SR, {"delivery": delivered["id"], "reason":"退回部分",
        "lines":[{"item": co.direct, "qty":qty, "lot":delivered["lines"][0]["lot"]}]}, status=201)
    reviewed = approved(co, SR, row, "dispatch")
    return co.action("dispatch", SR, reviewed, "complete")


def sale(co):
    configure(co)
    delivered = deliver(co, co.sales_order)
    issued = co.action("credit", INVOICE, invoice(co, co.sales_order), "issue", confirm=True)
    post(co, generated(co, INVOICE, issued))
    return delivered, issued


def collect(co, issued, amount, ref):
    draft = receipt(co, co.customer, amount, ref, (issued, amount))
    collected = co.action("credit", RECEIPT, draft, "confirm", confirm=True)
    post(co, generated(co, RECEIPT, collected))
    deposit = statement(co, ref, amount, inbound=True)
    co.action("credit", BANK, deposit, "match")
    return doc(co, RECEIPT, collected)


def preview(co, row, **kwargs):
    return co.api("director", "/finance/returns/" + row["id"] + "/credit", **kwargs)


def settle(co, row, proposal, **kwargs):
    return co.action("director", SR, row, "close", credit_preview=proposal["preview"],
                     reason="退货入库和金额确认", confirm=True, **kwargs)


def exercise_partial(co):
    delivered, issued = sale(co)
    collected = collect(co, issued, "12", "AR-PAID")
    assert used(co) == 6
    returned = intake(co, delivered)
    plan = preview(co, returned)
    assert plan["amount"] == "9.00" and plan["offset"] == "6.00" and plan["released"] == "3.00"
    assert plan["allocations"] == [{"receipt_id":collected["id"],"code":collected["code"],"amount":"3.00"}]
    settle(co, returned, {"preview": "stale"}, status=409)
    co.action("director", SR, returned, "close", reason="未明确确认", credit_preview=plan["preview"],status=422)
    settled = settle(co, returned, plan, key="apply-credit")
    assert settled == settle(co, returned, plan, key="apply-credit")
    assert settled["state"] == "closed"
    assert used(co) == 0
    current = doc(co, INVOICE, issued)
    assert Decimal(current["total"]) == 18 and Decimal(current["paid_amount"]) == 9
    assert Decimal(current["credited_amount"]) == 9 and Decimal(current["open_amount"]) == 0
    order = doc(co, ORDER, co.sales_order)
    assert Decimal(order["received_amount"]) == Decimal(order["invoiced_amount"]) == 9
    assert Decimal(order["lines"][0]["invoiced_qty"]) == 1
    balance = co.api("credit", endpoint(collected))
    assert balance["available"] == balance["released"] == "3.00"
    assert doc(co, RECEIPT, collected)["amount"] == "12"
    return settled, collected


def test_credit_original_and_paid_portions(tmp_path):
    with book(tmp_path, extra_positions={"reviewer":["finance_director"]}) as co:
        exercise_partial(co)


def close_credit_sale(co):
    settled, collected = exercise_partial(co)
    co.action("writer", VOUCHERS, co.voucher, "cancel", reason="无需手工补记")
    credit_note = generated(co, SR, settled)
    assert credit_note["total_debit"] == "9" and credit_note["source"] == "ar"
    post(co, credit_note)
    history = preview(co, settled)
    assert "preview" not in history and history["settled"] and history["voucher_state"] == "posted"
    assert history["voucher_id"] == credit_note["id"] and history["released"] == "3.00"
    current = doc(co, RECEIPT, collected)
    refund(co, current, "3", "OUT-CREDIT-1")
    debit = statement(co, "OUT-CREDIT-1", "3")
    co.action("director", BANK, debit, "match", confirm=True)
    paid = co.api("director", endpoint(collected))
    assert paid["available"] == "0.00" and paid["refunded"] == "3.00"
    ref = co.api("writer", VOUCHERS + "/" + paid["items"][0]["voucher_id"])
    post(co, ref)
    balances = {r["account_id"]:r["closing"] for r in co.api("poster", TRIAL)["rows"]}
    assert balances[co.ar] == balances[co.advance] == "0.00"
    assert balances[co.bank] == "9.00"
    assert Decimal(balances[co.tax]) + Decimal(balances[co.rev["id"]]) == 9
    closing = co.action("director", PERIODS, co.month, "start_close")
    checks = closing["close_checks"]
    assert checks["sales"]["return_credit"] == "9.00"
    assert checks["sales"]["receivable_offset"] == "6.00"
    assert checks["sales"]["released_to_advance"] == "3.00"
    assert checks["sales"]["refunds"] == checks["bank"]["verified_expense"] == "3.00"
    assert not checks["blocking"]
    assert co.action("director", PERIODS, closing, "close", confirm=True)["state"] == "closed"


def credit_company(tmp_path, store=None):
    return book(tmp_path, store, extra_positions={"auditor":["finance_director"]}, approver="auditor")


def test_bank_return_reconciles_to_ledger_and_month(tmp_path):
    with credit_company(tmp_path) as co:
        close_credit_sale(co)


def test_unpaid_credit_preserves_aging_and_only_net_is_collectible(tmp_path):
    from test_platform_receivables import AGING

    with credit_company(tmp_path) as co:
        delivered, issued = sale(co)
        returned = intake(co, delivered)
        before = co.action("director", PERIODS, co.month, "start_close")
        assert before["close_checks"]["sales"]["pending_returns"] == 1
        assert before["close_checks"]["blocking"]
        co.month = co.action("director", PERIODS, before, "reopen", confirm=True, reason="待核实退货")
        proposal = preview(co, returned)
        assert proposal["offset"] == "9.00" and proposal["released"] == "0.00"
        assert not proposal["allocations"]
        settled = settle(co, returned, proposal)
        post(co, generated(co, SR, settled))
        aging = co.api("credit", AGING)
        assert aging["total"] == 1 and aging["open_amount"] == "9.00"
        assert aging["items"][0]["id"] == issued["id"] and used(co) == 9
        co.action("credit", ORDER, doc(co, ORDER, co.sales_order), "invoice", status=409)
        unpaid = doc(co, INVOICE, issued)
        co.action("credit", INVOICE, unpaid, "reverse", confirm=True, reason="重复冲销", status=409)
        over = receipt(co, co.customer, "9.01", "EXCEEDS", (unpaid, "9.01"))
        assert co.action("credit", RECEIPT, over, "confirm", status=409)["error"]["code"] == "OVER_APPLY"
        collect(co, unpaid, "9", "NET")
        assert co.api("credit", AGING)["total"] == 0
        paid = doc(co, INVOICE, issued)
        assert paid["state"] == "paid" and Decimal(paid["credited_amount"]) == 9
        assert Decimal(paid["paid_amount"]) == 9 and Decimal(paid["total"]) == 18
        assert used(co) == 0


def exercise_staged_returns(co):
    delivered, issued = sale(co)
    a = collect(co, issued, "10", "FIRST-PART")
    b = collect(co, issued, "8", "LAST-PART")
    first = intake(co, delivered)
    prior = preview(co, first)
    second = intake(co, delivered)
    assert preview(co, second, status=409)["error"]["code"] == "RETURN_SEQUENCE"
    assert settle(co, first, prior, status=409)["error"]["code"] == "CREDIT_STALE"
    plan = preview(co, first)
    assert [(x["receipt_id"], x["amount"]) for x in plan["allocations"]] == [
        (b["id"], "8.00"), (a["id"], "1.00")]
    posted = settle(co, first, plan)
    post(co, generated(co, SR, posted))
    later = preview(co, second)
    assert later["allocations"] == [{"receipt_id": a["id"], "code": a["code"], "amount": "9.00"}]
    final = settle(co, second, later)
    post(co, generated(co, SR, final))
    assert Decimal(plan["tax"]) + Decimal(later["tax"]) == Decimal(issued["tax"])
    assert Decimal(plan["net"]) + Decimal(later["net"]) == Decimal(issued["amount"])
    assert co.api("credit", endpoint(a))["available"] == "10.00"
    assert co.api("credit", endpoint(b))["available"] == "8.00"
    assert used(co) == 0
    current = doc(co, INVOICE, issued)
    assert Decimal(current["paid_amount"]) == Decimal(current["open_amount"]) == 0
    assert Decimal(current["credited_amount"]) == Decimal(issued["total"]) == 18
    order = doc(co, ORDER, co.sales_order)
    assert Decimal(order["invoiced_amount"]) == Decimal(order["received_amount"]) == 0
    co.action("credit", ORDER, order, "invoice", status=409)
    co.action("writer", VOUCHERS, co.voucher, "cancel", reason="无需手工补记")
    closing = co.action("director", PERIODS, co.month, "start_close")
    checks = closing["close_checks"]
    assert checks["sales"]["return_credit"] == checks["sales"]["released_to_advance"] == "18.00"
    assert checks["sales"]["pending_returns"] == 0 and not checks["blocking"]
    co.action("director", PERIODS, closing, "close", confirm=True)


def test_sequential_returns_release_cash_once_across_two_receipts(tmp_path):
    with credit_company(tmp_path) as co:
        exercise_staged_returns(co)


def test_credit_posting_is_required_before_debit_and_original_deposit_is_bound(tmp_path):
    with credit_company(tmp_path) as co:
        settled, collected = exercise_partial(co)
        income, = co.api("director", BANK)["items"]
        err = co.action("director", BANK, income, "unmatch", reason="不应解除", status=409)
        assert err["error"]["code"] == "REFUND_EXISTS"
        current = doc(co, RECEIPT, collected)
        refund(co, current, "3", "UNPOSTED-1")
        debit = statement(co, "UNPOSTED-1", "3")
        err = co.action("director", BANK, debit, "match", confirm=True, status=409)
        assert err["error"]["code"] == "CREDIT_NOT_POSTED"
        before = co.api("credit", endpoint(collected))
        assert before["held"] == before["unposted_credit"] == "3.00" and before["refunded"] == "0.00"
        post(co, generated(co, SR, settled))
        co.action("director", BANK, debit, "match", confirm=True)
        after = co.api("credit", endpoint(collected))
        assert after["refunded"] == "3.00" and after["held"] == after["unposted_credit"] == "0.00"


def test_return_credit_amounts_and_bank_reference_obey_current_field_access(tmp_path):
    from test_platform_receivables import AGING

    with credit_company(tmp_path) as co:
        delivered, issued = sale(co)
        collected = collect(co, issued, "12", "HIDDEN")
        returned = intake(co, delivered)
        plan = preview(co, returned)
        co.api("dispatch", "/finance/returns/" + returned["id"] + "/credit", status=403)
        co.api("outside", "/finance/returns/" + returned["id"] + "/credit", status=403)
        with co.repo.transaction() as c:
            rule = co.repo.insert(c, "iam_field_rules", co.tenant, {"role_id": "finance_director",
                "entity": "fin.ar_invoice", "field": "open_amount", "access": "mask"})
        preview(co, returned, status=403)
        settle(co, returned, plan, status=403)
        with co.repo.transaction() as c:
            co.repo.replace(c, "iam_field_rules", co.tenant, rule["id"], {**rule, "access": "read"},
                            expected_version=rule["data_version"])
        settle(co, returned, plan)
        refund(co, doc(co, RECEIPT, collected), "1", "RF-PRIVATE")
        assert co.api("credit", endpoint(collected))["items"][0]["reference"] == "RF-PRIVATE"
        with co.repo.transaction() as c:
            for entity, field in (("fin.bank_statement", "ref"), ("fin.ar_invoice", "open_amount")):
                co.repo.insert(c, "iam_field_rules", co.tenant, {"role_id": "ar_accountant",
                    "entity": entity, "field": field, "access":"none"})
        assert "reference" not in co.api("credit", endpoint(collected))["items"][0]
        invoice_view = doc(co, INVOICE, issued)
        assert "credited_amount" not in invoice_view and "open_amount" not in invoice_view
        co.api("credit", AGING, status=403)


def test_rewritten_credit_is_rejected_by_both_cash_and_month_close(tmp_path):
    from hive.platform_v1.return_credits import CREDITS

    with credit_company(tmp_path) as co:
        settled, collected = exercise_partial(co)
        with co.repo.transaction() as c:
            credit = co.repo.get(c, CREDITS, co.tenant, settled["id"])
            co.repo.replace(c, CREDITS, co.tenant, credit["id"], {**credit, "released":"5.00"},
                            expected_version=credit["data_version"])
        co.api("credit", endpoint(collected), status=409)
        refund(co, doc(co, RECEIPT, collected), "1", "ALTERED", status=409)
        err = co.action("director", PERIODS, co.month, "start_close", status=409)
        assert err["error"]["code"] == "CUSTOMER_ADJUSTMENT_MISMATCH"




