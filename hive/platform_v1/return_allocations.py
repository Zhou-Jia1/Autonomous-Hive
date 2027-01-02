"""Pure, deterministic allocation of physical returns against signed shipment lines."""
from collections import defaultdict
from decimal import Decimal

from .ar_adjustments import require
from .finance import cents
from .finance_ledger import _money
from .fulfillment import num, share


def _split(shipped, basis, line, item, before):
    require(shipped["item"] == line["item"] == basis["item"]
            and shipped["lot"] == line["lot"] == basis["lot"]
            and basis["line"] == item["order_line"] and shipped["qty"] == basis["qty"])
    taken = Decimal(item["qty"])
    total = Decimal(shipped["qty"])
    after = before + taken
    require(0 < taken and after <= total)
    amount = Decimal(basis["amount"])
    old = amount - share(amount, before, total)
    new = amount - share(amount, after, total)
    require(old >= new >= 0)
    return {"shipment_line": shipped["id"], "order_line": basis["line"], "item": shipped["item"],
            "qty": num(taken), "gross": num(old - new), "before_qty": num(total-before),
            "before_gross": num(old), "after_qty": num(total-after), "after_gross": num(new)}


def reconstruct(delivery, dispatch_trace, ordered_returns):
    """Delivery links are appended under the sales lock at physical intake.

    Deriving each value from the cumulative source quantity also works for
    historical receipts whose traces do not store a price per returned unit.
    """
    trace = dispatch_trace["lines"]
    shipments = {x["id"]: x for x in delivery["lines"]}
    require(set(trace) == set(shipments) and dispatch_trace["order"] == delivery["sales_order"])
    prior = defaultdict(Decimal)
    evidence = {}
    for row, movement in ordered_returns:
        require(row["id"] not in evidence and row["state"] in {"completed", "closed"}
                and row["delivery"] == delivery["id"] == movement["delivery"]
                and row["customer"] == delivery["customer"])
        lines = {x["id"]: x for x in row["lines"]}
        taken = defaultdict(Decimal)
        parts = []
        for item in movement["lines"]:
            ref = item["delivery_line"]
            require(ref in shipments and item["line"] in lines)
            part = _split(shipments[ref], trace[ref], lines[item["line"]], item, prior[ref])
            taken[item["line"]] += Decimal(part["qty"])
            prior[ref] += Decimal(part["qty"])
            parts.append({**part, "delivery": delivery["id"]})
        require(parts and taken == {key: Decimal(x["qty"]) for key, x in lines.items()}
                and sum(cents(x["gross"], "gross") for x in parts) == cents(row["credit_amount"], "credit_amount"))
        evidence[row["id"]] = parts
    require(all(prior[k] == Decimal(v["returned_qty"]) for k, v in shipments.items()))
    return evidence


def key(part):
    return part["delivery"], part["shipment_line"]


def net_parts(invoice, plan, credits):
    """Original plan and accounting amounts stay immutable. Overlay recognized credits."""
    by_line = {key(x): dict(x) for x in plan["parts"]}
    require(len(by_line) == len(plan["parts"]))
    total = tax = 0
    for credit in credits:
        require(credit["invoice_id"] == invoice["id"] and credit["customer"] == invoice["customer"])
        gross = 0
        for part in credit["parts"]:
            current = by_line.get(key(part))
            require(current and current["item"] == part["item"] and current["order_line"] == part["order_line"]
                    and current["qty"] == part["before_qty"] and current["gross"] == part["before_gross"]
                    and Decimal(current["qty"]) >= Decimal(part["qty"]) > 0
                    and Decimal(current["gross"]) >= Decimal(part["gross"]) >= 0)
            current["qty"] = num(Decimal(current["qty"]) - Decimal(part["qty"]))
            current["gross"] = num(Decimal(current["gross"]) - Decimal(part["gross"]))
            require(current["qty"] == part["after_qty"] and current["gross"] == part["after_gross"])
            gross += cents(part["gross"], "gross")
        require(gross == cents(credit["amount"], "amount"))
        total += gross
        tax += cents(credit["tax"], "tax")
    require(total == cents(invoice.get("credited_amount") or "0", "credited_amount")
            and tax == tax_portion(invoice, total)
            and all(Decimal(v["qty"]) or not Decimal(v["gross"]) for v in by_line.values()))
    return [x for x in by_line.values() if Decimal(x["qty"])]


def tax_portion(invoice, cumulative):
    total = cents(invoice["total"], "total")
    tax = cents(invoice["tax"], "tax")
    require(0 <= cumulative <= total and 0 <= tax <= total and total > 0)
    # Exact half-up rounding in cents, including the last cent of a full return.
    return (2 * cumulative * tax + total) // (2 * total)


def credit_amounts(invoice, gross):
    prior = cents(invoice.get("credited_amount") or "0", "credited_amount")
    outstanding = cents(invoice["open_amount"], "open_amount")
    paid = cents(invoice["paid_amount"], "paid_amount")
    require(outstanding + paid + prior == cents(invoice["total"], "total"))
    tax = tax_portion(invoice, prior + gross) - tax_portion(invoice, prior)
    applied = min(gross, outstanding)
    require(0 <= tax <= gross and gross - applied <= paid)
    return {"amount": _money(gross), "tax": _money(tax), "net": _money(gross - tax),
            "offset": _money(applied), "released": _money(gross - applied)}

