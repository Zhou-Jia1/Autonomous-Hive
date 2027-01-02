"""Later application of a bank advance through the actual identity, approval and GL API."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from test_platform_return_credits import credit_company, intake, preview, settle, SR, TRIAL, VOUCHERS, PERIODS
from test_platform_workspace import view
from test_platform_refunds import deposit, refund, endpoint, statement, BANK
from test_platform_receivables import INVOICE, RECEIPT, ORDER, doc, generated, post, invoice, deliver, receipt
from test_platform_fulfillment import used


def prepare(co, *, posted=True):
    cash, income = deposit(co)
    shipment = deliver(co, co.sales_order)
    ar = co.action("credit", INVOICE, invoice(co, co.sales_order), "issue", confirm=True)
    if posted:
        post(co, generated(co, INVOICE, ar))
    return cash, ar, shipment, income


def route(cash):
    return "/finance/receipts/" + cash["id"] + "/allocations"


def request(co, cash, ar, amount="12.00", **extra):
    return {"version": doc(co, RECEIPT, cash)["version"], "invoice_id": ar["id"],
            "invoice_version": doc(co, INVOICE, ar)["version"], "amount": amount,
            "reason": "按客户结算单核对", "confirmed": True, **extra}


def linked(co, cash, index=0):
    row = co.api("director", route(cash))["items"][index]
    return co.api("writer", VOUCHERS + "/" + row["voucher_id"])


def withdrawal(co, cash, ar, item):
    body = request(co, cash, ar, application_version=item["version"])
    del body["amount"]
    path = route(cash) + "/" + item["id"] + "/withdraw"
    return path, body


def approve_application(co, cash):
    voucher = linked(co, cash)
    co.action("writer", VOUCHERS, voucher, "submit")
    task, = co.api("auditor", "/workflow/tasks")
    co.api("auditor", f"/workflow/tasks/{task['id']}/decision",
           {"decision": "approve", "version": task["data_version"]})
    return doc(co, VOUCHERS, voucher, "poster")


def exercise_split_invoices(co):
    cash, _ = deposit(co)
    first = deliver(co, co.sales_order, "1")
    left = co.action("credit", INVOICE, invoice(co, co.sales_order), "issue", confirm=True)
    post(co, generated(co, INVOICE, left))
    deliver(co, doc(co, ORDER, co.sales_order, "dispatch"))
    right = co.action("credit", INVOICE, invoice(co, co.sales_order), "issue", confirm=True)
    post(co, generated(co, INVOICE, right))
    path = route(cash)
    page_a = co.api("credit", path + "?offset=0&limit=1")
    page_b = co.api("credit", path + "?offset=1&limit=1")
    assert page_a["total"] == page_b["total"] == 2
    assert {page_a["invoices"][0]["id"], page_b["invoices"][0]["id"]} == {left["id"], right["id"]}
    co.api("credit", path, request(co, cash, left, "9"))
    left_voucher = linked(co, cash)
    co.api("credit", path, request(co, cash, right, "7.01"))
    right_voucher = linked(co, cash)
    assert co.api("credit", path)["allocatable"] == "8.99"
    post(co, right_voucher)
    post(co, left_voucher)
    balance = co.api("credit", path)
    assert balance["allocated_later"] == "16.01" and balance["allocation_held"] == "0.00"
    assert len(balance["invoices"]) == 1 and balance["invoices"][0]["available"] == "1.99"
    assert used(co) == Decimal("1.99")
    original = next(row for row in balance["items"] if row["invoice_id"] == left["id"])
    reverse = path + "/" + original["id"] + "/reverse"
    co.api("credit", reverse, request(co, cash, right, "1.25"), status=409)
    co.api("credit", reverse, request(co, cash, left, "2.50"))
    pending = linked(co, cash)
    returned = intake(co, first)
    preview(co, returned, status=409)
    post(co, pending)
    plan = preview(co, returned)
    assert plan["released"] == "6.50" and plan["offset"] == "2.50"
    settled = settle(co, returned, plan)
    post(co, generated(co, SR, settled))
    data = co.api("credit", path)
    assert data["allocatable"] == "17.99"
    assert next(x for x in data["items"] if x["id"] == original["id"])["reversible"] == "0.00"
    assert used(co) == Decimal("1.99")
    co.api("credit", path, request(co, cash, right, "1.99"))
    post(co, linked(co, cash))
    assert used(co) == 0 and co.api("credit", path)["allocatable"] == "16.00"
    co.action("writer", VOUCHERS, co.voucher, "cancel", reason="无需补记")
    closing = co.action("director", PERIODS, co.month, "start_close")
    assert not closing["close_checks"]["blocking"]
    assert closing["close_checks"]["sales"]["advance_applied"] == "18.00"
    assert closing["close_checks"]["sales"]["advance_corrected"] == "2.50"


def test_one_deposit_two_invoices_out_of_order_posting_and_return(tmp_path):
    with credit_company(tmp_path) as co:
        exercise_split_invoices(co)


def test_split_direct_payment_and_later_allocation_keep_the_original_lines(tmp_path):
    from test_platform_return_credits import sale
    with credit_company(tmp_path) as co:
        shipment, ar = sale(co)
        draft = receipt(co, co.customer, "25", "MIXED", (ar, "7.01"))
        cash = co.action("credit", RECEIPT, draft, "confirm", confirm=True)
        path = route(cash)
        assert co.api("credit", path, status=409)["error"]["code"] == "DEPOSIT_UNVERIFIED"
        co.action("credit", BANK, statement(co, "MIXED", "25", inbound=True), "match")
        assert co.api("credit", path, status=409)["error"]["code"] == "ORIGINAL_NOT_POSTED"
        post(co, generated(co, RECEIPT, cash))
        assert co.api("credit", path)["allocatable"] == "17.99"
        co.api("credit", path, request(co, cash, ar, "10.99"))
        post(co, linked(co, cash))
        assert used(co) == 0
        returned = intake(co, shipment)
        plan = preview(co, returned)
        assert plan["released"] == "9.00" and plan["offset"] == "0.00"
        settled = settle(co, returned, plan)
        post(co, generated(co, SR, settled))
        info = co.api("credit", path)
        assert info["allocatable"] == "16.00" and info["items"][0]["reversible"] == "9.00"
        co.api("credit", path + "/" + info["items"][0]["id"] + "/reverse", request(co, cash, ar, "9"))
        post(co, linked(co, cash))
        assert used(co) == 9
        assert doc(co, RECEIPT, cash)["lines"] == cash["lines"]
        assert co.api("credit", path)["allocatable"] == "25.00"
        co.action("writer", VOUCHERS, co.voucher, "cancel", reason="无需补记")
        closing = co.action("director", PERIODS, co.month, "start_close")
        assert not closing["close_checks"]["blocking"]
        assert closing["close_checks"]["sales"]["applied"] == "7.01"


def test_correction_in_following_period_does_not_rewrite_closed_month(tmp_path, monkeypatch):
    from datetime import timedelta
    from test_platform_finance import add_period
    with credit_company(tmp_path) as co:
        cash, ar, _, _ = prepare(co)
        path = route(cash)
        co.api("credit", path, request(co, cash, ar, "12"))
        post(co, linked(co, cash))
        co.action("writer", VOUCHERS, co.voucher, "cancel", reason="无需补记")
        old = co.action("director", PERIODS, co.month, "start_close")
        old = co.action("director", PERIODS, old, "close", confirm=True)
        before = doc(co, PERIODS, old, "director")
        next_day = (co.day.replace(day=28) + timedelta(days=5)).replace(day=1)
        month = add_period(co, next_day)
        monkeypatch.setattr(co.svc.records.finance, "today", next_day.isoformat)
        row = co.api("credit", path)["items"][0]
        co.api("credit", path + "/" + row["id"] + "/reverse", request(co, cash, ar, "3.01"))
        voucher = linked(co, cash)
        assert voucher["period"] == next_day.isoformat()[:7]
        post(co, voucher)
        assert doc(co, PERIODS, old, "director") == before
        assert used(co) == Decimal("9.01")
        checks = co.action("director", PERIODS, month, "start_close")["close_checks"]
        assert not checks["blocking"] and checks["sales"]["advance_corrected"] == "3.01"
        assert checks["sales"]["advance_applied"] == checks["sales"]["cash_received"] == "0.00"


def exercise_concurrency(co):
    from hive.platform_v1.api import PREFIX
    from uuid import uuid4
    cash, ar, _, _ = prepare(co)
    path = route(cash)
    initial = request(co, cash, ar, "17")
    def send(url, body):
        return co.client.post(PREFIX + url, json=body, headers={"Idempotency-Key": uuid4().hex,
                              "Authorization": "Bearer " + co.tokens["credit"]})
    with ThreadPoolExecutor(2) as pool:
        apply = pool.submit(send, path, initial)
        repay = pool.submit(send, RECEIPT + "/" + cash["id"] + "/actions/refund", {
            "version":initial["version"], "confirm":True, "reason":"退款申请", "bank_ref":"RACE",
            "amount":"20"})
        responses = [apply.result(), repay.result()]
    assert sorted(x.status_code for x in responses) == [200, 409], [x.text for x in responses]
    after = co.api("director", path)
    assert (after["allocatable"], after["allocation_held"], after["held"]) in (
        ("8.00", "17.00", "0.00"), ("5.00", "0.00", "20.00"))
    # Concurrent exact replay must create a single voucher and one reservation.
    available = request(co, cash, ar, "1")
    with ThreadPoolExecutor(2) as pool:
        left, right = pool.map(lambda _: co.api("credit", path, available, key="same-transaction"), range(2))
    assert left == right
    history = co.api("director", path)
    assert len(history["items"]) == len(after["items"]) + 1
    assert Decimal(after["allocatable"]) - Decimal(history["allocatable"]) == 1
    assert Decimal(history["invoices"][0]["available"]) == Decimal(after["invoices"][0]["available"]) - 1


def test_refund_and_application_race_for_the_same_deposit(tmp_path):
    with credit_company(tmp_path) as co:
        exercise_concurrency(co)


def test_filtering_exact_money_posting_and_stale_invoice(tmp_path):
    with credit_company(tmp_path) as co:
        cash, ar, delivered, _ = prepare(co, posted=False)
        path = route(cash)
        body = request(co, cash, ar, "12.01")
        co.api("outside", path, status=403)
        assert co.api("credit", path + "?q=unknown")["total"] == 0
        assert co.api("credit", path + "?offset=50")["invoices"] == []
        assert co.api("credit", path + "?q=" + ar["code"].lower())["invoices"][0]["blocked"]
        assert co.api("credit", path, body, status=409)["error"]["code"] == "ORIGINAL_NOT_POSTED"
        post(co, generated(co, INVOICE, ar))
        assert "blocked" not in co.api("credit", path)["invoices"][0]
        for value in ("0.001", "0", "-1", "0.00000001", False, 9.1, "NaN", "1e2", None, {}, []):
            co.api("credit", path, {**body, "amount": value}, status=422)
        for change in ({"confirmed": 1}, {"confirmed": False}, {"reason": " "}, {"actor_id":"leak"},
                       {"reason":"x" * 501}, {"invoice_id":[]}, {"allocation_version": 1}):
            co.api("credit", path, {**body, **change}, status=422)
        co.api("credit", path, {**body, "invoice_version":body["invoice_version"] + 1}, status=409)
        assert co.api("credit", path)["items"] == []
        co.api("credit", path, body)
        returned = intake(co, delivered)
        result = preview(co, returned, status=409)
        assert result["error"]["code"] == "ADVANCE_HELD"
        item, = co.api("director", path)["items"]
        co.api("credit", *withdrawal(co, cash, ar, item))
        assert preview(co, returned)["offset"] == "9.00"


def test_register_discrepancy_fails_read_and_period_checks(tmp_path):
    from hive.platform_v1.advance_book import COLLECTION
    with credit_company(tmp_path) as co:
        cash, ar, _, _ = prepare(co)
        path = route(cash)
        co.api("credit", path, request(co, cash, ar))
        post(co, linked(co, cash))
        with co.repo.transaction() as c:
            entry, = co.repo.scan(c, COLLECTION, co.tenant)
            co.repo.replace(c, COLLECTION, co.tenant, entry["id"], {**entry, "amount": "9.01"},
                            expected_version=entry["data_version"])
        assert co.api("credit", path, status=409)["error"]["code"] == "CUSTOMER_ADJUSTMENT_MISMATCH"
        co.api("credit", endpoint(cash), status=409)
        co.action("director", PERIODS, co.month, "start_close", status=409)


def exercise_advance(co):
    cash, ar, shipment, _ = prepare(co)
    path = route(cash)
    co.api("buyer", path, status=403)
    assert view(co, "credit", RECEIPT + "/" + cash["id"])["_can"]["advance_history"]
    options = co.api("credit", path)
    assert options["allocatable"] == "25.00" and options["items"] == []
    choice, = options["invoices"]
    assert choice["id"] == ar["id"] and choice["available"] == "18.00" and "blocked" not in choice
    initial = request(co, cash, ar)
    pending = co.api("credit", path, initial, key="cash-apply")
    assert pending == co.api("credit", path, initial, key="cash-apply")
    co.api("credit", path, {**initial, "amount": "10"}, key="cash-apply", status=409)
    co.api("credit", path, initial, key="stale", status=409)
    info = co.api("credit", path)
    assert info["allocatable"] == "13.00" and info["allocation_held"] == "12.00"
    assert info["invoices"][0]["available"] == "6.00" and info["invoices"][0]["reserved"] == "12.00"
    assert info["items"][0]["state"] == "pending"
    assert doc(co, INVOICE, ar)["open_amount"] == "18"
    assert Decimal(doc(co, ORDER, co.sales_order)["received_amount"]) == 0
    assert used(co) == 18
    refund(co, pending, "13.01", "TOO-LARGE", status=422)
    co.api("credit", path, request(co, cash, ar, "6.01"), status=422)
    draft = receipt(co, co.customer, "7", "DOUBLE-COLLECT", (ar, "7"))
    deny = co.action("credit", RECEIPT, draft, "confirm", confirm=True, status=409)
    assert deny["error"]["code"] == "ADVANCE_HELD"
    co.api("credit", RECEIPT + "/" + draft["id"] + "?version=1", method="DELETE")
    voucher = linked(co, cash)
    assert [line["account"] for line in voucher["lines"]] == [co.advance, co.ar]
    assert Decimal(voucher["total_debit"]) == Decimal(voucher["total_credit"]) == 12
    post(co, voucher)
    settled = co.api("credit", path)
    assert settled["allocated_later"] == "12.00" and settled["allocation_held"] == "0.00"
    assert settled["allocatable"] == "13.00" and settled["items"][0]["state"] == "posted"
    assert pending == co.api("credit", path, initial, key="cash-apply")
    assert Decimal(doc(co, INVOICE, ar)["open_amount"]) == 6
    assert Decimal(doc(co, ORDER, co.sales_order)["received_amount"]) == 12
    assert used(co) == 6
    assert doc(co, RECEIPT, cash)["lines"] == [] and Decimal(doc(co, RECEIPT, cash)["unapplied"]) == 25
    balances = {r["account_id"]: Decimal(r["closing"]) for r in co.api("poster", TRIAL)["rows"]}
    assert balances[co.advance] == 13 and balances[co.ar] == 6 and balances[co.bank] == 25
    return cash, ar, shipment


def test_application_reserved_until_posted(tmp_path):
    with credit_company(tmp_path) as co:
        exercise_advance(co)


def exercise_advance_return(co):
    cash, ar, delivered, _ = prepare(co)
    path = route(cash)
    co.api("credit", path, request(co, cash, ar))
    post(co, linked(co, cash))
    returned = intake(co, delivered)
    proposal = preview(co, returned)
    assert proposal["released"] == "3.00" and proposal["offset"] == "6.00"
    assert proposal["allocations"] == [{"receipt_id": cash["id"], "code": cash["code"], "amount": "3.00"}]
    settled = settle(co, returned, proposal)
    balance = co.api("credit", path)
    assert balance["available"] == "16.00" and balance["allocatable"] == "13.00"
    assert balance["unposted_credit"] == "3.00" and balance["items"][0]["reversible"] == "9.00"
    co.api("credit", path + "/" + balance["items"][0]["id"] + "/reverse",
           request(co, cash, ar, "9.01"), status=422)
    assert not balance["invoices"] and used(co) == 0
    post(co, generated(co, SR, settled))
    assert co.api("credit", path)["allocatable"] == "16.00"
    refund(co, doc(co, RECEIPT, cash), "16", "PREPAID-RETURN")
    co.action("director", BANK, statement(co, "PREPAID-RETURN", "16"), "match", confirm=True)
    paid = co.api("director", endpoint(cash))
    assert paid["refunded"] == "16.00" and paid["available"] == "0.00"
    post(co, co.api("writer", VOUCHERS + "/" + paid["items"][0]["voucher_id"]))
    balances = {r["account_id"]: r["closing"] for r in co.api("poster", TRIAL)["rows"]}
    assert balances[co.advance] == balances[co.ar] == "0.00" and balances[co.bank] == "9.00"
    co.action("writer", VOUCHERS, co.voucher, "cancel", reason="不需要手工补记")
    closing = co.action("director", PERIODS, co.month, "start_close")
    checks = closing["close_checks"]
    assert not checks["blocking"], checks
    assert checks["sales"]["advance_applied"] == "12.00"
    assert checks["sales"]["advance_corrected"] == "0.00"
    assert checks["sales"]["released_to_advance"] == "3.00"
    assert checks["sales"]["refunds"] == checks["bank"]["verified_expense"] == "16.00"
    assert co.action("director", PERIODS, closing, "close", confirm=True)["state"] == "closed"


def test_advance_released_by_sales_return_and_paid_back_once(tmp_path):
    with credit_company(tmp_path) as co:
        exercise_advance_return(co)


def exercise_correction(co):
    cash, ar, _, income = prepare(co)
    path = route(cash)
    co.api("credit", path, request(co, cash, ar))
    post(co, linked(co, cash))
    first, = co.api("credit", path)["items"]
    reverse = path + "/" + first["id"] + "/reverse"
    correction = request(co, cash, ar, "4.50")
    pending = co.api("credit", reverse, correction, key="fix-one")
    assert co.api("credit", reverse, correction, key="fix-one") == pending
    before = co.api("credit", path)
    assert before["correction_held"] == "4.50" and before["allocatable"] == "13.00"
    assert before["items"][1]["reversible"] == "7.50"
    co.api("credit", reverse, request(co, cash, ar, "7.51"), status=422)
    refund(co, pending, "13.01", "OVER", status=422)
    assert used(co) == 6
    co.action("director", BANK, income, "unmatch", reason="核销不能单独取消匹配", status=409)
    correcting = linked(co, cash)
    assert [x["account"] for x in correcting["lines"]] == [co.ar, co.advance]
    post(co, correcting)
    after = co.api("credit", path)
    assert after["allocation_held"] == after["correction_held"] == "0.00"
    assert after["allocated_later"] == "7.50" and after["allocatable"] == "17.50"
    assert after["items"][0]["reverse_of"] == first["id"] and after["items"][1]["reversible"] == "7.50"
    assert Decimal(doc(co, INVOICE, ar)["open_amount"]) == used(co) == Decimal("10.50")
    assert Decimal(doc(co, ORDER, co.sales_order)["received_amount"]) == Decimal("7.50")
    balances = {r["account_id"]: r["closing"] for r in co.api("poster", TRIAL)["rows"]}
    assert balances[co.advance] == "17.50" and balances[co.ar] == "10.50" and balances[co.bank] == "25.00"
    co.api("credit", reverse, request(co, cash, ar, "7.51"), status=422)
    co.api("credit", path + "/" + after["items"][0]["id"] + "/reverse", request(co, cash, ar, "1"), status=409)
    co.action("writer", VOUCHERS, co.voucher, "cancel", reason="无需手工补记")
    closing = co.action("director", PERIODS, co.month, "start_close")
    checks = closing["close_checks"]
    assert not checks["blocking"] and checks["sales"]["advance_applied"] == "12.00"
    assert checks["sales"]["advance_corrected"] == "4.50"
    co.action("director", PERIODS, closing, "close", confirm=True)
    co.api("credit", reverse, request(co, cash, ar, "1.00"), status=409)
    assert co.api("credit", path) == after


def test_partial_correction_cannot_be_paid_or_reversed_twice(tmp_path):
    with credit_company(tmp_path) as co:
        exercise_correction(co)


def test_withdraw_and_open_period_holds(tmp_path):
    with credit_company(tmp_path) as co:
        cash, ar, _, _ = prepare(co)
        path = route(cash)
        co.api("credit", path, request(co, cash, ar))
        first, = co.api("credit", path)["items"]
        assert first["can_withdraw"] is True
        co.action("writer", VOUCHERS, co.voucher, "cancel", reason="无需补记")
        closing = co.action("director", PERIODS, co.month, "start_close")
        checks = closing["close_checks"]
        assert checks["blocking"] and checks["sales"]["advance_pending"] == 1
        assert checks["sales"]["advance_reserved"] == "12.00"
        co.action("director", PERIODS, closing, "close", confirm=True, status=409)
        target, body = withdrawal(co, cash, ar, first)
        co.api("credit", target, body, status=409)
        co.month = co.action("director", PERIODS, closing, "reopen", confirm=True, reason="处理挂起凭证")
        co.api("credit", target, {**body, "application_version": 2}, status=409)
        co.api("credit", target, body, key="withdraw")
        co.api("credit", target, body, key="withdraw")
        updated = co.api("credit", path)
        assert updated["allocatable"] == "25.00" and updated["items"][0]["state"] == "withdrawn"
        assert updated["invoices"][0]["available"] == "18.00"
        assert linked(co, cash)["state"] == "cancelled"
        assert used(co) == 18
        co.api("credit", target, withdrawal(co, cash, ar, updated["items"][0])[1], status=409)
        closing = co.action("director", PERIODS, co.month, "start_close")
        assert not closing["close_checks"]["blocking"]


def test_revoked_source_access_prevents_replay_and_independent_recovery_is_auditable(tmp_path):
    with credit_company(tmp_path) as co:
        cash, ar, _, _ = prepare(co)
        path = route(cash)
        body = request(co, cash, ar)
        co.api("credit", path, body, key="before-revocation")
        pending, = co.api("credit", path)["items"]
        assert "voucher_id" not in pending and pending["can_withdraw"]
        target, withdrawn = withdrawal(co, cash, ar, pending)
        voucher = approve_application(co, cash)
        co.api("director", target, withdrawn, status=409)
        assert not co.api("credit", path)["items"][0]["can_withdraw"]
        latest, = co.api("director", path)["items"]
        assert latest["approved_voucher_version"] == voucher["version"] and latest["can_withdraw"]
        approved = {**withdrawn, "approved_voucher_version": voucher["version"]}
        co.api("credit", target, approved, status=403)
        co.api("director", target, {**approved, "approved_voucher_version": 1}, status=409)
        with co.repo.transaction() as c:
            mask = co.repo.insert(c, "iam_field_rules", co.tenant, {"role_id": "ar_accountant",
                "entity": "fin.ar_invoice", "field": "open_amount", "access": "mask"})
        co.api("credit", path, status=403)
        assert not view(co, "credit", RECEIPT + "/" + cash["id"])["_can"]["advance_history"]
        refund_info = co.api("credit", endpoint(cash))
        assert not {"allocated_later", "allocation_held", "correction_held"}.intersection(refund_info)
        assert refund_info["available"] == "13.00"
        co.api("credit", path, body, key="before-revocation", status=403)
        # The director also inherits the masked role. No privilege escalation.
        co.api("director", path, status=403)
        co.api("director", target, approved, status=403)
        co.action("poster", VOUCHERS, voucher, "post", confirm=True, status=403)
        assert doc(co, VOUCHERS, voucher, "poster")["state"] == "approved"
        with co.repo.transaction() as c:
            co.repo.replace(c, "iam_field_rules", co.tenant, mask["id"], {**mask, "access":"read"},
                            expected_version=mask["data_version"])
            origin, = [r for r in co.repo.scan(c, "org_assignments", co.tenant) if r["user_id"] == co.ids["credit"]]
            co.repo.replace(c, "org_assignments", co.tenant, origin["id"], {**origin, "status":"ended"},
                            expected_version=origin["data_version"])
        co.action("poster", VOUCHERS, voucher, "post", confirm=True, status=403)
        assert co.api("director", path)["allocation_held"] == "12.00"
        co.api("director", target, {**approved, "reason": "原任职变更，作废未登账凭证"})
        recovered = co.api("director", path)
        assert recovered["allocatable"] == "25.00" and recovered["allocation_held"] == "0.00"
        row, = recovered["items"]
        assert row["withdrawn_reason"] == "原任职变更，作废未登账凭证" and row["state"] == "withdrawn"
        assert row["voucher_state"] == "cancelled"
        co.action("poster", VOUCHERS, voucher, "post", confirm=True, status=409)
        assert Decimal(doc(co, INVOICE, ar, "director")["open_amount"]) == 18


def test_late_journal_failure_rolls_back_balances_events_and_retry(tmp_path, monkeypatch):
    from hive.platform_v1.finance import Finance, JOURNALS
    from hive.platform_v1.contracts import PlatformError
    with credit_company(tmp_path) as co:
        cash, ar, _, _ = prepare(co)
        path = route(cash)
        co.api("credit", path, request(co, cash, ar))
        voucher = approve_application(co, cash)
        before = co.api("director", path)
        records = [(kind, row, doc(co, kind, row)) for kind, row in (
                   (RECEIPT, cash), (INVOICE, ar), (ORDER, co.sales_order))]
        with co.repo.read() as c:
            prior = c.execute("SELECT count(*) AS n FROM platform_events WHERE tenant_id=?", (co.tenant,)).fetchone()["n"]
        post_original = Finance._post
        def fault(service, c, ctx, row):
            post_original(service, c, ctx, row)
            raise PlatformError(409, "TEST_FAILURE", "模拟凭证落账后的提交失败")
        with monkeypatch.context() as temp:
            temp.setattr(Finance, "_post", fault)
            result = co.action("poster", VOUCHERS, voucher, "post", confirm=True, key="safe-retry", status=409)
            assert result["error"]["code"] == "TEST_FAILURE"
        assert co.api("director", path) == before and used(co) == 18
        assert all(doc(co, kind, row) == saved for kind, row, saved in records)
        with co.repo.read() as c:
            assert not co.repo.get(c, JOURNALS, co.tenant, voucher["id"], missing_ok=True)
            count = c.execute("SELECT count(*) AS n FROM platform_events WHERE tenant_id=?", (co.tenant,)).fetchone()["n"]
            assert count == prior
        co.action("poster", VOUCHERS, voucher, "post", confirm=True, key="safe-retry")
        assert used(co) == 6 and co.api("credit", path)["allocatable"] == "13.00"
