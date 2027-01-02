"""Independent reconstruction of procurement controls before closing the company book."""
from collections import defaultdict
from decimal import Decimal, localcontext

from .bank import STATEMENT
from .contracts import PlatformError
from .finance import VOUCHER, cents
from .finance_ledger import _money
from .payables import normalized
from .persistence import stable_id
from .purchase_matching import AP, PAYMENT, ACTIVE_AP, available
from .purchasing import PO, link
from .subledger import PURCHASE_SOURCES
from .supplier_payments import HELD, PAID, RESULTS


def _require(ok):
    if not ok:
        raise PlatformError(409, "PURCHASE_LEDGER_INCONSISTENT", "采购、应付、实付、流水或来源凭证勾稽不符，已阻止结账")


def _verify_source(gl, c, ctx, row, vouchers):
    posting = gl.records.payables.posting
    refs = [r["id"] for r in row["links"] if r["entity"] == VOUCHER and r["relation"] == "derived"]
    _require(len(refs) == 1 and refs[0] in vouchers)
    voucher = vouchers.pop(refs[0])
    bound = posting.verify(c, ctx, voucher)
    _require(bound["source_id"] == row["id"] and bound["entity"] == row["entity"]
             and voucher["source_ref"] == row["code"] and link(row, "source") in voucher["links"])
    rule = gl.repo.get(c, posting.revision_collection, ctx.tenant_id,
                       stable_id(ctx.company_id, bound["rule_version"]), missing_ok=True)
    _require(rule and rule["data_version"] == 1 and rule["company_id"] == ctx.company_id and rule["enabled"])
    # Reconstruct the journal independently of the posting generator, against
    # the historical mapping, including exact tax and zero-tax payments.
    if row["entity"] == AP:
        _require(voucher["source"] == "ap" and voucher["date"] == row["invoice_date"])
        expected = [("inventory", cents(row["amount"], "amount")), ("input_tax", cents(row["tax"], "tax")),
                    ("payable", -cents(row["total"], "total"))]
    else:
        _require(voucher["source"] == "payment" and voucher["date"] == row["settled_date"])
        amount = cents(row["amount"], "amount")
        expected = [("payable", amount), ("bank", -amount)]
    _require([(rule["accounts"].get(key), amount) for key, amount in expected if amount] ==
             [(l["account"], cents(l["debit"], "debit") - cents(l["credit"], "credit")) for l in voucher["lines"]])
    if row["state"] == "reversed":
        _require(voucher["state"] in {"cancelled", "reversed"})
    else:
        _require(voucher["state"] in {"draft", "pending_approval", "approved", "posted"})


def purchase_control(gl, c, ctx, period):
    with localcontext() as precision:
        precision.prec = 90
        return _control(gl, c, ctx, period)


def _control(gl, c, ctx, period):
    invoices = {x["id"]: x for x in gl.rows(c, ctx, AP)}
    statements = {x["id"]: x for x in gl.rows(c, ctx, STATEMENT)}
    vouchers = {x["id"]: x for x in gl.rows(c, ctx, VOUCHER) if x.get("source") in PURCHASE_SOURCES}
    settled = {x["payment_id"]: x for x in gl.repo.scan(c, RESULTS, ctx.tenant_id)
               if x["company_id"] == ctx.company_id and x["state"] == "paid"}
    payments = gl.rows(c, ctx, PAYMENT)
    paid, holds = defaultdict(int), defaultdict(int)
    paid_orders, by_order = defaultdict(int), defaultdict(list)
    drafts = pending = detached = gross = bank_total = 0
    for row in payments:
        if row["type"] != "supplier" or row["state"] not in HELD | PAID:
            continue
        if row["state"] in PAID:
            proof = settled.pop(row["id"], None)
            _require(proof and proof["statement_id"] in statements
                     and proof["id"] == stable_id(ctx.company_id, normalized(row["bank_txn"])))
            statement = statements[proof["statement_id"]]
            gl.records.payments.proof(c, ctx, row, statement)
            _verify_source(gl, c, ctx, row, vouchers)
            if row["settled_date"][:7] == period:
                bank_total += cents(row["amount"], "amount")
                detached += int(row["state"] == "executed")
        if row["state"] == "executing":
            pending += int((row.get("registered_on") or period)[:7] <= period or any(
                v["date"][:7] == period and v["ref"] == row["bank_txn"] for v in statements.values()))
        allocated = 0
        for part in row["lines"]:
            inv = invoices.get(part["invoice"])
            _require(inv and inv["state"] in ACTIVE_AP and inv["supplier"] == row["supplier"]
                     and link(inv, "source") in row["links"])
            amount = cents(part["amount"], "amount")
            _require(amount > 0)
            allocated += amount
            if row["state"] in PAID:
                _require(link(row, "derived") in inv["links"] and inv["invoice_date"] <= row["settled_date"])
                paid[inv["id"]] += amount
            else:
                holds[inv["id"]] += amount
        _require(cents(row["amount"], "amount") == allocated > 0)
    _require(not settled)
    for inv in invoices.values():
        current = inv["invoice_date"][:7] == period
        if inv["state"] not in ACTIVE_AP | {"reversed"}:
            drafts += int(current and inv["state"] in {"draft", "pending_approval"})
            continue
        _verify_source(gl, c, ctx, inv, vouchers)
        if inv["state"] == "reversed":
            continue
        total, applied = cents(inv["total"], "total"), paid.pop(inv["id"], 0)
        due = cents(inv["open_amount"], "open_amount")
        _require(total == cents(inv["amount"], "amount") + cents(inv["tax"], "tax")
                 and applied == cents(inv["paid_amount"], "paid_amount") and due + applied == total
                 and holds.pop(inv["id"], 0) <= due
                 and inv["state"] == ("paid" if not due else "partially_paid" if applied else "approved"))
        if current:
            gross += total
        paid_orders[inv["purchase_order"]] += applied
        by_order[inv["purchase_order"]].append(inv)
    _require(not vouchers and not paid and not holds)
    for order in gl.rows(c, ctx, PO):
        active = by_order.pop(order["id"], [])
        _require(paid_orders.pop(order["id"], 0) == cents(order["paid_amount"], "paid_amount"))
        if active:
            available(gl.records, c, ctx, order, invoices=active)
        else:
            _require(cents(order["invoiced_amount"], "invoiced_amount") == 0
                     and all(Decimal(line["invoiced_qty"]) == 0 for line in order["lines"]))
    _require(not by_order and not paid_orders)
    return {"invoice_total": _money(gross), "cash_paid": _money(bank_total), "drafts": drafts,
            "unverified_transfers": pending, "unmatched_payments": detached}

