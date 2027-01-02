"""Reconcile issued credits back to physical returns, original invoices and applied cash."""
from collections import defaultdict
from decimal import Decimal

from .ar_adjustments import original_revision, require, verify_entry
from .finance import VOUCHER, cents
from .finance_ledger import _money
from .fulfillment import DELIVERY, RETURN, link
from .persistence import stable_id
from .receivables import ISSUED
from .return_allocations import key, tax_portion
from .return_credits import CREDITS, credit_basis


class CreditControl:
    def __init__(self, service, c, ctx, receipts, vouchers, period, applications):
        self.applications = applications
        self.service, self.c, self.ctx = service, c, ctx
        self.receipts, self.vouchers, self.period = receipts, vouchers, period
        self.remaining = {r["id"]: r for r in service.repo.scan(c, CREDITS, ctx.tenant_id)
                          if r["company_id"] == ctx.company_id}
        self.deposits = defaultdict(int)
        self.cash = defaultdict(int)
        self.reclassified = defaultdict(int)
        self.releases = defaultdict(list)
        self.net_lines, self.movements = {}, {}
        self.period_total = self.period_offset = self.period_advance = 0
        self.quantity_only = 0
        self.revisions = {}

    def _physical(self, delivery_id):
        if delivery_id not in self.movements:
            delivery = self.service._document(self.c, self.ctx, DELIVERY, delivery_id)
            self.movements[delivery_id] = self.service.physical(self.c, self.ctx, delivery)[1]
        return self.movements[delivery_id]

    def _entry(self, invoice, fact, prior):
        if invoice["id"] not in self.revisions:
            self.revisions[invoice["id"]] = original_revision(self.service.records, self.c, self.ctx, invoice)
        require(self.remaining.pop(fact["id"], None) == fact and fact["data_version"] == 1
                and fact["basis"] == credit_basis(fact) and fact["reviewer"] == fact["owner_id"]
                and fact["revision"] == self.revisions[invoice["id"]] and fact["invoice_id"] == invoice["id"]
                and invoice["invoice_date"] <= fact["settled_date"]
                and fact["customer"] == invoice["customer"] and fact["order_id"] == invoice["sales_order"]
                and cents(fact["prior_amount"], "prior_amount") == prior)
        source = self.service._document(self.c, self.ctx, RETURN, fact["id"])
        movements = self._physical(source["delivery"]).get(source["id"])
        require(movements and source["state"] == "closed" and source["customer"] == fact["customer"]
                and fact["reviewer"] not in {source.get("submitted_by"), source["created_by"]}
                and fact["physical_basis"] == stable_id(source["delivery"], source["credit_amount"],
                                                       source["lines"], movements)
                and (source.get("received_on") or fact["settled_date"]) <= fact["settled_date"]
                and link(invoice, "adjusted") in source["links"])
        remaining = list(movements)
        for part in fact["parts"]:
            require(part in remaining)
            remaining.remove(part)
        gross = cents(fact["amount"], "amount")
        net, tax = cents(fact["net"], "net"), cents(fact["tax"], "tax")
        offset, paid = cents(fact["offset"], "offset"), cents(fact["released"], "released")
        require(fact["parts"] and net + tax == gross == offset + paid
                and tax == tax_portion(invoice, prior + gross) - tax_portion(invoice, prior)
                and gross <= cents(source["credit_amount"], "credit_amount"))
        derived = [x["id"] for x in source["links"] if x["entity"] == VOUCHER and x["relation"] == "derived"]
        if gross:
            require(derived == [fact["voucher_id"]])
            verify_entry(self.service.records, self.c, self.ctx, fact, source, self.vouchers,
                         [("revenue", net, True), ("output_tax", tax, True),
                          ("receivable", offset, False), ("advance", paid, False)])
        else:
            require(not derived and fact["voucher_id"] is None and not fact["allocations"])
            self.quantity_only += int(fact["settled_date"][:7] == self.period)
        released_total = 0
        for allocation in fact["allocations"]:
            receipt = self.receipts.get(allocation["receipt_id"])
            require(receipt and receipt["state"] == "confirmed" and receipt["customer"] == invoice["customer"]
                    and link(source, "return_credit") in receipt["links"]
                    and receipt["received_date"] <= fact["settled_date"])
            amount = cents(allocation["amount"], "amount")
            from .advance_book import allocated
            ref = receipt["id"], invoice["id"]
            self.cash[ref] += amount
            capacity = allocated(receipt, invoice, self.applications.get(receipt["id"], ()), include_reserved=True)
            require(amount > 0 and self.cash[ref] <= capacity)
            self.deposits[receipt["id"]] += amount
            self.releases[receipt["id"]].append((fact["settled_date"], amount))
            released_total += amount
        require(released_total == paid)
        self.reclassified[invoice["id"]] += paid
        if fact["settled_date"][:7] == self.period:
            self.period_total += gross
            self.period_offset += offset
            self.period_advance += paid
        return gross

    def invoice(self, invoice, plan):
        require(invoice["state"] in ISSUED)
        credited = 0
        for fact in self.service.credits(self.c, self.ctx, invoice):
            credited += self._entry(invoice, fact, credited)
        require(credited == cents(invoice.get("credited_amount") or "0", "credited_amount"))
        parts = self.service.parts(self.c, self.ctx, invoice, plan)
        for part in parts:
            require(key(part) not in self.net_lines)
            self.net_lines[key(part)] = Decimal(part["qty"])
        return parts, credited, self.reclassified[invoice["id"]]

    def finish(self):
        require(not self.remaining)
        for receipt in self.receipts.values():
            require(cents(receipt.get("released_amount") or "0", "released_amount") == self.deposits[receipt["id"]])
        pending = 0
        for row in self.service.gl.rows(self.c, self.ctx, RETURN):
            if row["state"] != "completed" or not row.get("received_on") or row["received_on"][:7] > self.period:
                continue
            movements = self._physical(row["delivery"]).get(row["id"])
            require(movements)
            if any(self.net_lines.get(key(part), 0) > Decimal(part["after_qty"]) for part in movements):
                pending += 1
        if not pending and not self.period_total and not self.quantity_only:
            return {}
        return {"return_credit": _money(self.period_total), "receivable_offset": _money(self.period_offset),
                "released_to_advance": _money(self.period_advance), "pending_returns": pending,
                "quantity_only_returns": self.quantity_only}


