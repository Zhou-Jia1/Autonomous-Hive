"""Rebuild invoiceable quantities from order, receipt and inspection facts.

Repeated SKUs never identify an order line. Every applied invoice line owns
specific quantities on immutable (order line, receipt, receipt line) tuples.
"""
from collections import defaultdict
from decimal import Decimal, localcontext

from .persistence import stable_id
from .purchasing import ALLOCATIONS, QC, conflict, number


AP = "fin.ap_invoice"
PAYMENT = "fin.payment"
MATCHES = "ap_invoice_matches"
CHECKS = "ap_invoice_checks"
ACTIVE_AP = frozenset({"approved", "partially_paid", "paid"})


def invoice_basis(row):
    return stable_id("ap-v1", *(row.get(k) for k in (
        "company_id", "id", "code", "supplier", "purchase_order", "invoice_no", "invoice_date",
        "due_date", "lines", "amount", "tax_rate", "tax", "total")))


def _require(ok):
    if not ok:
        conflict("PURCHASE_TRACE_MISMATCH", "采购订单、收货、检验或已确认发票的数量依据不一致")


def applied(repo, c, ctx, row):
    fact = repo.get(c, MATCHES, ctx.tenant_id, row["id"], missing_ok=True)
    _require(fact and fact["data_version"] == 1 and fact["company_id"] == ctx.company_id
             and fact["basis"] == invoice_basis(row) and fact["order"] == row["purchase_order"]
             and fact["proof"] == stable_id(fact["basis"], fact["parts"]))
    return fact["parts"]


def _received(records, c, ctx, po):
    purchase = records.purchasing
    order = {p["id"]: p for p in po["lines"]}
    received, accepted = defaultdict(Decimal), defaultdict(Decimal)
    lots = {}
    receipts = sorted((r for r in purchase._receipts(c, ctx, po) if r["state"] == "posted"),
                      key=lambda r: (r["receipt_date"], r["code"], r["id"]))
    for receipt in receipts:
        trace = records.repo.get(c, ALLOCATIONS, ctx.tenant_id, receipt["id"], missing_ok=True)
        _require(trace and trace["data_version"] == 1 and trace["company_id"] == ctx.company_id
                 and trace["purchase_order"] == po["id"] and receipt["supplier"] == po["supplier"]
                 and trace["currency"] == po["currency"] and trace["fx_rate"] == po["fx_rate"]
                 and set(trace["lines"]) == {r["id"] for r in receipt["lines"]})
        for item in receipt["lines"]:
            slot = trace["lines"][item["id"]]
            good = Decimal(item["qty"]) - Decimal(item.get("damaged_qty") or "0")
            _require(sum(Decimal(p["qty"]) for p in slot["splits"]) == Decimal(item["qty"])
                     and sum(Decimal(p["good"]) for p in slot["splits"]) == good)
            if slot["inspection"]:
                qc = purchase._source(c, ctx, QC, slot["inspection"])
                _require(qc["receipt"] == receipt["id"] and qc["lot"] == item["lot"]
                         and qc["item"] == item["item"] and Decimal(qc["qty"]) == good)
                good = Decimal(qc["accepted_qty"]) if qc["state"] == "completed" else Decimal(0)
            for split in slot["splits"]:
                source = split["source"]
                _require(source in order and order[source]["item"] == item["item"]
                         and order[source]["price"] == split["unit_price"]
                         and 0 <= Decimal(split["good"]) <= Decimal(split["qty"]))
                used = min(good, Decimal(split["good"]))
                good -= used
                received[source] += Decimal(split["qty"])
                accepted[source] += used
                if used:
                    key = source, receipt["id"], item["id"]
                    # A tolerated over-receipt can produce two splits for one key.
                    lots[key] = lots.get(key, Decimal()) + used
            _require(good == 0)
    for key, row in order.items():
        _require(received[key] == Decimal(row["received_qty"]) and accepted[key] == Decimal(row["accepted_qty"]))
    return lots


def available(records, c, ctx, po, *, invoices=None):
    lots = _received(records, c, ctx, po)
    used = defaultdict(Decimal)
    if invoices is None:
        invoices = (v for v in records.finance.rows(c, ctx, AP)
                    if v["purchase_order"] == po["id"] and v["state"] in ACTIVE_AP)
    gross = Decimal()
    for inv in invoices:
        _require(inv["supplier"] == po["supplier"] and inv["purchase_order"] == po["id"])
        gross += Decimal(inv["total"])
        by_line = defaultdict(Decimal)
        for part in applied(records.repo, c, ctx, inv):
            qty = Decimal(part["qty"])
            key = part["source"], part["receipt"], part["receipt_line"]
            _require(0 < qty <= lots.get(key, 0))
            lots[key] -= qty
            used[part["source"]] += qty
            by_line[part["line"]] += qty
        _require(dict(by_line) == {line["id"]: Decimal(line["qty"]) for line in inv["lines"]})
    _require(gross == Decimal(po.get("invoiced_amount") or "0"))
    for row in po["lines"]:
        _require(used[row["id"]] == Decimal(row["invoiced_qty"]))
    return lots


def allocate(records, c, ctx, po, invoice):
    with localcontext() as arithmetic:
        arithmetic.prec = 80
        lots = available(records, c, ctx, po)
        detail, parts = [], []
        for index, line in enumerate(invoice["lines"], 1):
            price, need = Decimal(line["price"]), Decimal(line["qty"])
            matches = [p for p in po["lines"] if p["item"] == line["item"]]
            # Prefer the exact unit price, then the closest priced line,
            # stable in PO order. Consume accepted receipts oldest first.
            matches.sort(key=lambda p: abs(price - Decimal(p["price"])))
            price_ok = True
            for p in matches:
                if not need:
                    break
                ordered = Decimal(p["price"])
                for key, remaining in lots.items():
                    if key[0] != p["id"] or not remaining or not need:
                        continue
                    take = min(remaining, need)
                    need -= take
                    lots[key] -= take
                    price_ok &= abs(price - ordered) * 100 <= ordered * 2
                    parts.append({"line": line["id"], "source": key[0], "receipt": key[1],
                                  "receipt_line": key[2], "qty": number(take)})
            detail.append({"line": index, "qty_ok": not need, "price_ok": bool(matches and price_ok),
                           "issue": "订单无此物料" if not matches else "合格未开票量不足" if need
                           else "单价超出 2% 容差" if not price_ok else "匹配"})
        return detail, parts

