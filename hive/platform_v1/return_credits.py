"""A financial return follows physical intake and never changes a signed shipment.

Old orders can be read without adding columns. An immutable credit belongs to
one return. The source invoice keeps its original face, tax and applied lines.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from decimal import Decimal, localcontext

from fastapi import Request

from .ar_adjustments import CREDIT, history_rule, original_revision, readable, require
from .contracts import PlatformError
from .customer_refunds import RECEIPT_FIELDS
from .finance import VOUCHER, cents
from .finance_ledger import _money
from .fulfillment import DELIVERY, ORDER, RETURN, TRACE, conflict, link, num
from .persistence import stable_id
from .receivables import INVOICE, ISSUED, RECEIPT
from .return_allocations import credit_amounts, key, net_parts, reconstruct
from .validation import issue

CREDITS = "ar_return_credits"
AR_FIELDS = {"code", "invoice_date", "amount", "total", "paid_amount", "open_amount", "tax", "customer"}
ALLOCATION = "inventory.return_trace"


def credit_basis(credit):
    return stable_id("return-credit-v1", *(credit[k] for k in (
        "id", "code", "invoice_id", "customer", "order_id", "settled_date", "revision", "parts",
        "amount", "net", "tax", "offset", "released", "allocations", "voucher_id", "reviewer",
        "physical_basis", "prior_amount")))


class ReturnCredits:
    def __init__(self, records):
        self.records, self.repo, self.gl = records, records.repo, records.finance
        self.ar = records.receivables

    def _document(self, c, ctx, entity, identifier):
        row = self.repo.get(c, self.records.collection(entity), ctx.tenant_id, identifier, missing_ok=True)
        require(row and row["company_id"] == ctx.company_id and not row.get("deleted_at"))
        return row

    def _trace(self, c, ctx, collection, identifier):
        doc = self.repo.get(c, collection, ctx.tenant_id, identifier, missing_ok=True)
        require(doc and doc["company_id"] == ctx.company_id and doc["data_version"] == 1)
        return doc

    def credits(self, c, ctx, row):
        rows = []
        for ref in row["links"]:
            if ref["entity"] != RETURN or ref["relation"] != "return_credit":
                continue
            fact = self._trace(c, ctx, CREDITS, ref["id"])
            require(credit_basis(fact) == fact["basis"])
            rows.append(fact)
        return rows

    def parts(self, c, ctx, invoice, plan):
        return net_parts(invoice, plan, self.credits(c, ctx, invoice))

    def physical(self, c, ctx, delivery):
        trace = self._trace(c, ctx, TRACE, delivery["id"])
        rows = []
        for ref in delivery["links"]:
            if ref["entity"] == RETURN and ref["relation"] == "derived":
                row = self._document(c, ctx, RETURN, ref["id"])
                rows.append((row, self._trace(c, ctx, ALLOCATION, row["id"])))
        return rows, reconstruct(delivery, trace, rows)

    def _invoice(self, c, ctx, order, row, movement):
        candidates = {}
        keys = {key(part) for part in movement}
        for ref in order["links"]:
            if ref["entity"] != INVOICE:
                continue
            invoice = self._document(c, ctx, INVOICE, ref["id"])
            if invoice["state"] not in ISSUED:
                continue
            require(invoice["sales_order"] == order["id"] and invoice["customer"] == row["customer"])
            for part in self.parts(c, ctx, invoice, self.ar._plan(c, ctx, invoice)):
                if key(part) in keys:
                    require(key(part) not in candidates)
                    candidates[key(part)] = invoice, part

        affected, billed = None, []
        for part in movement:
            if key(part) not in candidates:
                continue
            invoice, base = candidates[key(part)]
            if Decimal(base["qty"]) <= Decimal(part["after_qty"]):
                # The original invoice was issued after physical intake.
                continue
            require(Decimal(base["qty"]) == Decimal(part["before_qty"])
                    and Decimal(base["gross"]) == Decimal(part["before_gross"])
                    and (not affected or affected["id"] == invoice["id"]))
            affected = invoice
            billed.append(part)
            base.update(qty=part["after_qty"], gross=part["after_gross"])
        return affected, billed

    def _allocate(self, c, ctx, invoice, amount, rule, day):
        if not amount:
            return [], []
        if not rule.get("advance"):
            conflict("ADVANCE_REQUIRED", "原应收规则未配置预收款科目，无法承接已收部分")
        consumed = defaultdict(int)
        for credit in self.credits(c, ctx, invoice):
            for item in credit["allocations"]:
                consumed[item["receipt_id"]] += cents(item["amount"], "amount")
        from .advance_book import allocated
        applications = self.records.advances.history(c, ctx, invoice)
        candidates = {}
        for ref in invoice["links"]:
            if ref["entity"] == RECEIPT and ref["relation"] == "derived":
                receipt = self._document(c, ctx, RECEIPT, ref["id"])
                if receipt["state"] == "confirmed":
                    candidates[receipt["id"]] = receipt
        for application in applications:
            ref = application["receipt_id"]
            if ref not in candidates and application["state"] == "posted":
                candidates[ref] = self._document(c, ctx, RECEIPT, ref)
        newest = sorted(candidates.values(), key=lambda row: (row["received_date"], row["code"], row["id"]), reverse=True)
        allocations, affected = [], []
        for source in newest:
            require(source["customer"] == invoice["customer"] and source["state"] == "confirmed")
            applied = [x for x in source["lines"] if x["invoice"] == invoice["id"]]
            if applied:
                require(link(invoice, "source") in source["links"] and link(source, "derived") in invoice["links"])
            available = allocated(source, invoice, applications, include_reserved=True) - consumed[source["id"]]
            require(available >= 0)
            n = min(amount, available)
            if not n:
                continue
            readable(self.records, c, ctx, source, RECEIPT_FIELDS)
            linked = self.records.advances.history(c, ctx, source)
            require({r["id"] for r in linked if r["invoice_id"] == invoice["id"]}
                    == {r["id"] for r in applications if r["receipt_id"] == source["id"]})
            self.records.refunds.deposit_proof(c, ctx, source)
            original = original_revision(self.records, c, ctx, source)
            chart = history_rule(self.records, c, ctx, original)
            if chart.get("advance") != rule["advance"] or chart["receivable"] != rule["receivable"]:
                conflict("CREDIT_ACCOUNTS", "原收款和应收使用不同的预收或应收科目，请先核对记账资料")
            if source["received_date"] > day:
                conflict("CREDIT_DATE", "相关收款晚于结算日期，请先核对收款日期")
            allocations.append({"receipt_id": source["id"], "amount": _money(n), "version": source["data_version"]})
            affected.append(source)
            amount -= n
            if not amount:
                break
        if amount and any(r["state"] == "pending" and r["reverse_of"] for r in applications):
            conflict("ADVANCE_HELD", "相关预收核销正在更正，请先核对更正凭证")
        require(not amount)
        return allocations, affected

    def _calculate(self, c, ctx, row):
        if row["state"] != "completed":
            conflict("RETURN_INTAKE_REQUIRED", "仅已完成入库且尚未财务关闭的退货单可以结算")
        self.records._authorize(c, ctx, RETURN + ":close", row)
        self.records._authorize(c, ctx, INVOICE + ":reverse")
        readable(self.records, c, ctx, row, {"code", "credit_amount", "customer", "delivery"})
        delivery = self._document(c, ctx, DELIVERY, row["delivery"])
        order = self._document(c, ctx, ORDER, delivery["sales_order"])
        require(delivery["state"] == "delivered" and order["customer"] == row["customer"] == delivery["customer"])
        rows, movements = self.physical(c, ctx, delivery)
        for old, _ in rows:
            if old["id"] == row["id"]:
                break
            if old["state"] != "closed":
                conflict("RETURN_SEQUENCE", "请按同一发货单的实际退货入库顺序完成财务核对")
        require(row["id"] in movements)
        invoice, parts = self._invoice(c, ctx, order, row, movements[row["id"]])
        if not invoice:
            return None, order, None, []
        readable(self.records, c, ctx, invoice, AR_FIELDS)
        self.records._authorize(c, ctx, INVOICE + ":reverse", invoice)
        revision = original_revision(self.records, c, ctx, invoice)
        rule = history_rule(self.records, c, ctx, revision)
        day = self.gl.today()
        require(invoice["invoice_date"] <= day and (row.get("received_on") or day) <= day)
        self.gl._period(c, ctx, day[:7])
        gross = sum(cents(p["gross"], "gross") for p in parts)
        # A fraction of a lot can round to zero cents. Record the quantity
        # against the original line and carry its value to the next split.
        amounts = credit_amounts(invoice, gross)
        remaining = cents(invoice["open_amount"], "open_amount") - cents(amounts["offset"], "offset")
        self.records.advances.ensure_open(c, ctx, invoice, _money(remaining))
        allocated, sources = self._allocate(c, ctx, invoice, cents(amounts["released"], "released"), rule, day)
        basis = stable_id(row["delivery"], row["credit_amount"], row["lines"], movements[row["id"]])
        data = {"entity": CREDIT, "id": row["id"], "invoice_id": invoice["id"], "order_id": order["id"],
                "prior_amount": invoice.get("credited_amount") or "0", "settled_date": day,
                "code": "CR-" + row["code"], "customer": row["customer"], "revision": revision,
                "physical_basis": basis, "parts": parts, "allocations": allocated, **amounts}
        token = stable_id(ctx.tenant_id, ctx.company_id, ctx.user_id, ctx.assignment_id, row["data_version"],
                          order["data_version"], delivery["data_version"], invoice["data_version"], data)
        return {**data, "preview": token}, order, invoice, sources

    def _settled(self, c, ctx, row):
        """Render the saved split, never a calculation against today's balances."""
        readable(self.records, c, ctx, row, {"code", "credit_amount", "customer", "delivery"})
        fact = self._trace(c, ctx, CREDITS, row["id"])
        invoice = self._document(c, ctx, INVOICE, fact["invoice_id"])
        readable(self.records, c, ctx, invoice, AR_FIELDS)
        require(fact in self.credits(c, ctx, invoice) and link(invoice, "adjusted") in row["links"]
                and fact["customer"] == invoice["customer"] == row["customer"])
        sources = []
        for allocation in fact["allocations"]:
            receipt = self._document(c, ctx, RECEIPT, allocation["receipt_id"])
            readable(self.records, c, ctx, receipt, RECEIPT_FIELDS)
            require(link(row, "return_credit") in receipt["links"] and receipt["customer"] == fact["customer"])
            sources.append(receipt)
        result = self._response(row, fact, invoice, sources)
        if fact["voucher_id"]:
            voucher = self._document(c, ctx, VOUCHER, fact["voucher_id"])
            if self.records._visible(c, ctx, voucher):
                result.update(voucher_id=voucher["id"], voucher_state=voucher["state"])
        return result

    @staticmethod
    def _response(row, fact, invoice, sources):
        data = {"version": row["data_version"], "credit_amount": row["credit_amount"],
                "requires_credit": bool(fact), "settled": row["state"] == "closed"}
        if not fact:
            return data
        if "preview" in fact:
            data["preview"] = fact["preview"]
        return {**data, **{k: fact[k] for k in ("settled_date", "amount", "tax", "net", "offset", "released")},
                "invoice": {"id": invoice["id"], "code": invoice["code"]},
                "allocations": [{"receipt_id": source["id"], "code": source["code"], "amount": part["amount"]}
                                for source, part in zip(sources, fact["allocations"], strict=True)]}

    def preview(self, ctx, identifier):
        with self.repo.read() as c, localcontext() as precision:
            precision.prec = 90
            row = self.records.get_in_transaction(c, ctx, RETURN, identifier)
            if row["state"] == "closed" and any(
                    x["relation"] == "adjusted" and x["entity"] == INVOICE for x in row["links"]):
                return self._settled(c, ctx, row)
            fact, _, invoice, sources = self._calculate(c, ctx, row)
            return self._response(row, fact, invoice, sources)

    def apply(self, c, ctx, row, payload):
        if payload.get("confirm") is not True or not (payload.get("reason") or "").strip():
            issue("reason", "required", "请确认本次抵减金额并填写财务复核依据")
        if ctx.user_id == row["created_by"] or ctx.user_id == row.get("submitted_by"):
            raise PlatformError(403, "SOD_VIOLATION", "退货经办与财务抵减复核须由不同人员执行")
        with localcontext() as precision:
            precision.prec = 90
            fact, order, invoice, sources = self._calculate(c, ctx, row)
            if not fact or payload["credit_preview"] != fact.pop("preview"):
                conflict("CREDIT_STALE", "签收、开票或收款信息已变更，请重新核对退货抵减预览")
            fact.update(reviewer=ctx.user_id, links=[])
            voucher = (self.ar.posting.draft(c, ctx, fact, origin=row, revision=fact["revision"])
                       if cents(fact["amount"], "amount") else None)
            fact["voucher_id"] = voucher["id"] if voucher else None
            fact["basis"] = credit_basis(fact)
            self.repo.insert(c, CREDITS, ctx.tenant_id, fact, document_id=row["id"], company_id=ctx.company_id,
                             owner_id=ctx.user_id, dept_id=row["dept_id"])
            self._apply_invoice(c, ctx, row, invoice, order, fact)
            for source, part in zip(sources, fact["allocations"], strict=True):
                updated = deepcopy(source)
                updated["released_amount"] = _money(cents(source.get("released_amount") or "0", "released_amount")
                                                   + cents(part["amount"], "amount"))
                updated["links"].append(link(row, "return_credit"))
                self.ar._save(c, ctx, source, updated, "advance_released", row["code"])
            row["links"].append(link(invoice, "adjusted"))
            if voucher:
                row["links"].append(link(voucher, "derived"))
            # The paid portion was removed from credit exposure when it was
            # collected. Releasing it a second time would free unrelated orders.
            release = Decimal(row["credit_amount"]) - Decimal(fact["released"])
            require(release >= 0)
            self.ar.sales._credit(c, ctx, row, -release)

    def _apply_invoice(self, c, ctx, row, invoice, order, fact):
        updated = deepcopy(invoice)
        due = cents(invoice["open_amount"], "open_amount") - cents(fact["offset"], "offset")
        paid = cents(invoice["paid_amount"], "paid_amount") - cents(fact["released"], "released")
        credited = cents(fact["prior_amount"], "prior_amount") + cents(fact["amount"], "amount")
        require(min(due, paid) >= 0 and credited + due + paid == cents(invoice["total"], "total"))
        updated.update(credited_amount=_money(credited), open_amount=_money(due), paid_amount=_money(paid),
                       state="paid" if not due else "partially_paid" if paid else "issued")
        updated["links"].append(link(row, "return_credit"))
        self.ar._save(c, ctx, invoice, updated, "return_credited", row["code"])
        so = deepcopy(order)
        by_line = {part["id"]: part for part in so["lines"]}
        for part in fact["parts"]:
            line = by_line.get(part["order_line"])
            require(line and line["item"] == part["item"])
            qty = Decimal(line["invoiced_qty"]) - Decimal(part["qty"])
            require(qty >= 0)
            line["invoiced_qty"] = num(qty)
        cash = Decimal(order["received_amount"]) - Decimal(fact["released"])
        billed = Decimal(order["invoiced_amount"]) - Decimal(fact["amount"])
        require(0 <= cash <= billed)
        so.update(received_amount=num(cash), invoiced_amount=num(billed))
        self.ar._save(c, ctx, order, so, "return_credited", row["code"])


def install_credits(router, services, context):
    @router.get("/finance/returns/{return_id}/credit")
    def credit_preview(request: Request, return_id: str):
        return services.records.credits.preview(context(request), return_id)



