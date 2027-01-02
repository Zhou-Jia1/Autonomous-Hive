"""Independent sales control totals and an access-filtered current aging report."""
from collections import defaultdict
from decimal import Decimal, localcontext

from .contracts import PlatformError
from .credit_control import CreditControl
from .finance import VOUCHER, cents
from .finance_ledger import _money
from .fulfillment import ORDER, link
from .persistence import stable_id
from .receivables import INVOICE, ISSUED, RECEIPT
from .subledger import SALES_SOURCES, REVISIONS


def _require(ok):
    if not ok:
        raise PlatformError(409, "SALES_LEDGER_INCONSISTENT", "应收、收款、销售订单或来源凭证勾稽不符，已阻止结账")


def _verify_source(gl, c, ctx, src, voucher):
    """Tie the economic meaning of each entry back to the original rule revision."""
    binding = gl.records.receivables.posting.verify(c, ctx, voucher)
    _require(binding["source_id"] == src["id"] and binding["entity"] == src["entity"])
    rule = gl.repo.get(c, REVISIONS, ctx.tenant_id, stable_id(ctx.company_id, binding["rule_version"]), missing_ok=True)
    _require(rule and rule["company_id"] == ctx.company_id and rule["data_version"] == 1 and rule["enabled"])
    _require(voucher["source_ref"] == src["code"] and link(src, "source") in voucher["links"]
             and link(voucher, "derived") in src["links"])
    if src["entity"] == INVOICE:
        _require(voucher["source"] == "ar" and voucher["date"] == src["invoice_date"])
        expected = [("receivable", src["total"], True), ("revenue", src["amount"], False),
                    ("output_tax", src["tax"], False)]
    else:
        _require(voucher["source"] == "receipt" and voucher["date"] == src["received_date"])
        expected = [(src["method"], src["amount"], True), ("receivable", src["applied_amount"], False),
                    ("advance", src["unapplied"], False)]
    amounts = [(rule["accounts"].get(key), value if debit else -value)
               for key, amount, debit in expected if (value := cents(amount, key))]
    actual = [(l["account"], cents(l["debit"], "debit") - cents(l["credit"], "credit")) for l in voucher["lines"]]
    _require(amounts == actual)
    if src["state"] == "reversed":
        _require(voucher["state"] in {"cancelled", "reversed"})
    else:
        _require(voucher["state"] in {"draft", "pending_approval", "approved", "posted"})


def sales_control(gl, c, ctx, period):
    """Run under the close transaction. Emit aggregate controls, no third-party data."""
    with localcontext() as precision:
        precision.prec = 90
        return _control(gl, c, ctx, period)


def _control(gl, c, ctx, period):
    invoices = {x["id"]: x for x in gl.rows(c, ctx, INVOICE)}
    receipts = {x["id"]: x for x in gl.rows(c, ctx, RECEIPT)}
    vouchers = {x["id"]: x for x in gl.rows(c, ctx, VOUCHER) if x.get("source") in SALES_SOURCES}
    applied, order_billed, order_received = defaultdict(int), defaultdict(int), defaultdict(int)
    quantities = defaultdict(Decimal)
    ar_total = received = applied_in_period = drafts = 0
    for source in (*invoices.values(), *receipts.values()):
        day = source.get("received_date") if source["entity"] == RECEIPT else source["invoice_date"]
        if source["state"] in {"draft", "cancelled"}:
            drafts += int(source["state"] == "draft" and day[:7] == period)
            continue
        refs = [x["id"] for x in source["links"] if x["entity"] == VOUCHER and x["relation"] == "derived"]
        _require(len(refs) == 1 and refs[0] in vouchers)
        _verify_source(gl, c, ctx, source, vouchers.pop(refs[0]))
    from .advance_control import reconcile
    applications, transfers = reconcile(gl.records.advances, c, ctx, period, receipts, invoices, vouchers, applied)
    credits = CreditControl(gl.records.credits, c, ctx, receipts, vouchers, period, applications)
    for receipt in receipts.values():
        if receipt["state"] != "confirmed":
            continue
        total = 0
        for row in receipt["lines"]:
            invoice = invoices.get(row["invoice"])
            _require(invoice and invoice["state"] in ISSUED and invoice["customer"] == receipt["customer"]
                     and link(receipt, "derived") in invoice["links"] and link(invoice, "source") in receipt["links"])
            value = cents(row["amount"], "amount")
            total += value
            applied[invoice["id"]] += value
        _require(total == cents(receipt["applied_amount"], "applied_amount")
                 and total + cents(receipt["unapplied"], "unapplied") == cents(receipt["amount"], "amount"))
        if receipt["received_date"][:7] == period:
            received += cents(receipt["amount"], "amount")
            applied_in_period += total
    for inv in invoices.values():
        if inv["state"] not in ISSUED:
            continue
        total, paid = cents(inv["total"], "total"), applied[inv["id"]]
        credit = 0
        if inv.get("sales_order"):
            plan = gl.records.receivables._plan(c, ctx, inv)
            parts, credit, released = credits.invoice(inv, plan)
            paid -= released
        net = total - credit
        _require(paid == cents(inv["paid_amount"], "paid_amount")
                 and paid + cents(inv["open_amount"], "open_amount") == net
                 and cents(inv["tax"], "tax") + cents(inv["amount"], "amount") == total
                 and inv["state"] == ("paid" if paid == net else "partially_paid" if paid else "issued"))
        if inv["invoice_date"][:7] == period:
            ar_total += total
        if inv.get("sales_order"):
            order_billed[inv["sales_order"]] += net
            order_received[inv["sales_order"]] += paid
            _require(sum(cents(p["gross"], "gross") for p in plan["parts"]) == total)
            for part in parts:
                quantities[inv["sales_order"], part["order_line"]] += Decimal(part["qty"])
    returns = credits.finish()
    refunds = gl.records.refunds.control(c, ctx, period, receipts, vouchers, credits.releases, applications)
    _require(not vouchers)
    for so in gl.rows(c, ctx, ORDER):
        _require(order_billed.pop(so["id"], 0) == cents(so["invoiced_amount"], "invoiced_amount")
                 and order_received.pop(so["id"], 0) == cents(so["received_amount"], "received_amount"))
        for line in so["lines"]:
            _require(quantities.pop((so["id"], line["id"]), 0) == Decimal(line["invoiced_qty"]))
    _require(not quantities and not order_billed and not order_received)
    return {"invoice_total": _money(ar_total), "cash_received": _money(received),
            "applied": _money(applied_in_period), "unapplied": _money(received - applied_in_period),
            "drafts": drafts, **refunds, **returns, **transfers}



