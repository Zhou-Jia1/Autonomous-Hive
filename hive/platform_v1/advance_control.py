"""Independently reconstruct posted advance applications during period close."""
from collections import defaultdict

from .advance_book import COLLECTION, amount, check_links, delta, invoice_basis, position, validate
from .ar_adjustments import original_revision, require, verify_entry
from .customer_refunds import _receipt_basis
from .finance import cents
from .finance_ledger import _money
from .receivables import ISSUED


def reconcile(service, c, ctx, period, receipts, invoices, vouchers, payments):
    """Consume exactly the vouchers accounted for by the independent application register."""
    by_receipt, by_invoice = defaultdict(list), defaultdict(list)
    entries = [row for row in service.repo.scan(c, COLLECTION, ctx.tenant_id)
               if row["company_id"] == ctx.company_id]
    validate(entries)
    revisions = {}
    debits = credits = held = count = 0

    def revision(source):
        key = source["entity"], source["id"]
        if key not in revisions:
            revisions[key] = original_revision(service.records, c, ctx, source)
        return revisions[key]

    for entry in entries:
        r, i = entry["receipt_id"], entry["invoice_id"]
        receipt, invoice = receipts.get(r), invoices.get(i)
        require(receipt and invoice and receipt["customer"] == invoice["customer"] == entry["customer"]
                and _receipt_basis(receipt) == entry["receipt_hash"] and invoice_basis(invoice) == entry["invoice_hash"]
                and entry["settled_date"] >= max(receipt["received_date"], invoice["invoice_date"]))
        by_receipt[r].append(entry)
        by_invoice[i].append(entry)
        voucher = vouchers.get(entry["voucher_id"])
        service.verify_voucher(c, ctx, entry, voucher)
        if entry["state"] == "withdrawn":
            vouchers.pop(entry["voucher_id"])
            continue
        require(receipt["state"] == "confirmed" and invoice["state"] in ISSUED
                and entry["revision"] == revision(receipt) and entry["invoice_revision"] == revision(invoice))
        service.records.refunds.deposit_proof(c, ctx, receipt)
        service.ensure_chart(c, ctx, entry["revision"], entry["invoice_revision"])
        n = amount(entry)
        sides = (("receivable", "advance") if entry["reverse_of"] else ("advance", "receivable"))
        verify_entry(service.records, c, ctx, entry, receipt, vouchers, [(sides[0], n, True), (sides[1], n, False)])
        current = period == entry["settled_date"][:7]
        if entry["state"] == "pending":
            if current:
                count += 1
                held += 0 if entry["reverse_of"] else n
            continue
        payments[i] += delta(entry)
        if current:
            if entry["reverse_of"]:
                credits += n
            else:
                debits += n
    for key, row in receipts.items():
        check_links(row, by_receipt.get(key, ()))
    for key, row in invoices.items():
        group = by_invoice.get(key, ())
        check_links(row, group)
        if group:
            require(position(group).held <= cents(row["open_amount"], "open_amount"))
    totals = {}
    if debits or credits or count:
        totals = {"advance_applied": _money(debits), "advance_corrected": _money(credits),
                  "advance_reserved": _money(held), "advance_pending": count}
    return by_receipt, totals

