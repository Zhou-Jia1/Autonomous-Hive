"""Subsequent applications of a customer deposit, kept apart from the original receipt.

Amounts are integral CNY cents. Pending applications reserve both sides.
An unposted reversal cannot create spendable credit, but must reserve the
portion of the original application which it proposes to undo.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .ar_adjustments import require
from .finance import VOUCHER, cents
from .fulfillment import link
from .persistence import stable_id

COLLECTION = "ar_advance_applications"
APPLICATION = "ar.advance_application"
RELATION = "advance_allocation"


def invoice_basis(invoice):
    return stable_id("advance:invoice", *(invoice.get(name) for name in (
        "company_id", "id", "customer", "currency", "code", "sales_order", "amount",
        "tax", "total", "invoice_date", "lines")))


def application_basis(entry):
    return stable_id(APPLICATION, *(entry[name] for name in (
        "id", "code", "receipt_id", "invoice_id", "customer", "receipt_hash", "invoice_hash",
        "amount", "revision", "invoice_revision", "settled_date", "requested_by", "assignment",
        "reason", "reverse_of", "voucher_id", "links")))


def voucher_link(row):
    return link({"entity": VOUCHER, "id": row["voucher_id"]}, RELATION)


def amount(row):
    return cents(row["amount"], "amount")


def delta(row):
    return -amount(row) if row["reverse_of"] else amount(row)


def validate(rows):
    original, reserved = {}, Counter()
    for row in rows:
        require(row["entity"] == APPLICATION and row["state"] in {"pending", "posted", "withdrawn"}
                and row["data_version"] == (1 if row["state"] == "pending" else 2)
                and row["basis"] == application_basis(row) and row["requested_by"] == row["owner_id"]
                and row["links"] == [link({"entity": VOUCHER, "id": row["voucher_id"]}, "derived")]
                and row["assignment"]["assignment_id"] and amount(row) > 0)
        if not row["reverse_of"] and row["state"] == "posted":
            original[row["id"]] = row
    for row in rows:
        ref = row["reverse_of"]
        if not ref:
            continue
        source = original.get(ref)
        require(source and source["settled_date"] <= row["settled_date"]
                and all(row[k] == source[k] for k in ("customer", "company_id", "receipt_id", "invoice_id",
                                                       "revision", "invoice_revision", "receipt_hash", "invoice_hash")))
        if row["state"] != "withdrawn":
            reserved[ref] += amount(row)
            require(reserved[ref] <= amount(source))
    return reserved


def check_links(source, rows):
    linked = [ref for ref in source["links"] if ref["relation"] == RELATION]
    require(len(linked) == len(rows) and len({ref["id"] for ref in linked}) == len(rows)
            and {ref["id"] for ref in linked if ref["entity"] == VOUCHER} == {r["voucher_id"] for r in rows})


@dataclass(frozen=True)
class Position:
    used: int = 0
    held: int = 0
    reversing: int = 0


def position(rows):
    used = held = reversing = 0
    for row in rows:
        if row["state"] == "posted":
            used += delta(row)
        elif row["state"] == "pending":
            if row["reverse_of"]:
                reversing += amount(row)
            else:
                held += amount(row)
    require(0 <= reversing <= used)
    return Position(used, held, reversing)


def movements(rows):
    return [(row["settled_date"], delta(row)) for row in rows if row["state"] == "posted"]


def allocated(receipt, invoice, rows, *, include_reserved=False):
    direct = [cents(item["amount"], "amount") for item in receipt["lines"] if item["invoice"] == invoice["id"]]
    require(len(direct) <= 1)
    balance = position(row for row in rows if row["receipt_id"] == receipt["id"]
                       and row["invoice_id"] == invoice["id"])
    return sum(direct) + balance.used - (balance.reversing if include_reserved else 0)

