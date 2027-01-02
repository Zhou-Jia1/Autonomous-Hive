"""Reserve a posted bank deposit and apply it only during independent GL posting."""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
from uuid import uuid4

from .advance_book import (
    APPLICATION, COLLECTION, allocated, amount, application_basis, check_links, delta, invoice_basis,
    position, validate, voucher_link,
)
from .ar_adjustments import history_rule, original_revision, readable, require
from .contracts import PlatformContext, PlatformError, now_iso, require_version
from .customer_refunds import RECEIPT_FIELDS, _receipt_amounts, _receipt_basis
from .finance import JOURNALS, VOUCHER, cents
from .finance_ledger import _money, verify_journal
from .fulfillment import conflict, link
from .receivables import INVOICE, ISSUED, OPEN, RECEIPT
from .return_credits import AR_FIELDS
from .validation import issue

INVOICE_FIELDS = AR_FIELDS | {"currency", "due_date"}
_CONTEXT = ("assignment_id", "position_id", "assignment_kind", "device")


def can_read_balances(scope, receipt_def, invoice_def):
    """Use the same field decision on the detail view and the candidate query."""
    if not scope.auth.decision(scope.eff, INVOICE + ":read")["allowed"]:
        return False
    return all(scope.auth.field_access(scope.ctx, defn, field, eff=scope.eff) in {"read", "write"}
               for defn, keys in ((receipt_def, RECEIPT_FIELDS), (invoice_def, INVOICE_FIELDS))
               for field in (*defn["fields"], *(defn.get("lines") or {}).get("fields", []))
               if field["key"] in keys)


def _validate_input(body, *, withdrawal):
    fields = {"version", "invoice_id", "invoice_version", "reason", "confirmed"}
    fields.update({"application_version"} if withdrawal else {"amount"})
    if withdrawal and "approved_voucher_version" in body:
        fields.add("approved_voucher_version")
        require_version(body["approved_voucher_version"])
    if set(body) != fields or body["confirmed"] is not True:
        issue("confirmed", "required", "请核对来源、金额和凭证影响后确认")
    if not isinstance(body["invoice_id"], str) or not 0 < len(body["invoice_id"]) <= 128:
        issue("invoice_id", "required", "请选择一张应收单")
    reason = body["reason"]
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        issue("reason", "required", "请填写核销或更正依据，最多 500 字")
    require_version(body["version"])
    require_version(body["invoice_version"])
    if withdrawal:
        require_version(body["application_version"])
    elif cents(body["amount"], "amount") <= 0:
        issue("amount", "positive", "核销金额须大于零")


class AdvanceApplications:
    def __init__(self, records):
        self.records = records
        self.repo, self.ar = records.repo, records.receivables
        self.source = records.purchasing._source

    def history(self, c, ctx, source):
        receipt = source["entity"] == RECEIPT
        key = "receipt_id" if receipt else "invoice_id"
        require(source["entity"] in (RECEIPT, INVOICE) and source["company_id"] == ctx.company_id)
        rows = self.repo.advance_applications(c, ctx.tenant_id, ctx.company_id, key, source["id"])
        check_links(source, rows)
        if not rows:
            return rows
        expected = _receipt_basis(source) if receipt else invoice_basis(source)
        validate(rows)
        vouchers = self.repo.get_many(c, self.records.collection(VOUCHER), ctx.tenant_id,
                                      [i["voucher_id"] for i in rows])
        for row in rows:
            require(row["customer"] == source["customer"] and row[key] == source["id"]
                    and row["receipt_hash" if receipt else "invoice_hash"] == expected)
            voucher = vouchers.get(row["voucher_id"])
            self.verify_voucher(c, ctx, row, voucher)
        return rows

    def verify_voucher(self, c, ctx, row, voucher):
        require(voucher and not voucher.get("deleted_at") and voucher["company_id"] == ctx.company_id
                and voucher["created_by"] == row["requested_by"]
                and voucher["source"] == "ar" and voucher["source_ref"] == row["code"]
                and voucher["date"] == row["settled_date"]
                and voucher["links"] == [link({"entity": RECEIPT, "id": row["receipt_id"]}, "source")])
        binding = self.ar.posting.verify(c, ctx, voucher)
        require(binding["entity"] == APPLICATION and binding["source_id"] == row["id"]
                and binding["rule_version"] == row["revision"])
        if row["state"] == "posted":
            require(voucher["state"] == "posted" and row["posted_by"] == voucher["posted_by"]
                    and row["approved_by"] == voucher["approved_by"] != row["requested_by"])
            verify_journal(self.repo.get(c, JOURNALS, ctx.tenant_id, voucher["id"], missing_ok=True), voucher)
        elif row["state"] == "withdrawn":
            require(voucher["state"] == "cancelled")
        else:
            require(voucher["state"] in {"draft", "pending_approval", "approved", "withdrawn", "rejected"})

    def active(self, c, ctx, source):
        return any(row["state"] != "withdrawn" for row in self.history(c, ctx, source))

    def ensure_open(self, c, ctx, invoice, remaining):
        if position(self.history(c, ctx, invoice)).held > cents(remaining, "open_amount"):
            conflict("ADVANCE_HELD", "应收余额已有预收核销占用，请核对待过账凭证")

    def balance(self, c, ctx, receipt, history):
        rows = self.records.refunds._rows(c, ctx, receipt)
        amounts = _receipt_amounts(receipt, rows, history)
        _, unposted = self.records.refunds._releases(c, ctx, receipt)
        posted = cents(amounts["available"], "available") - unposted
        # Refund requests can already reserve unposted credit. Applications
        # may use only the posted portion after existing holds are deducted.
        return {**amounts, "unposted_credit": _money(unposted), "allocatable": _money(max(0, posted))}

    def _read_sources(self, c, ctx, receipt_id, invoice_id):
        receipt = self.records.get_in_transaction(c, ctx, RECEIPT, receipt_id, action="allocate")
        readable(self.records, c, ctx, receipt, RECEIPT_FIELDS)
        invoice = self.records.get_in_transaction(c, ctx, INVOICE, invoice_id)
        readable(self.records, c, ctx, invoice, INVOICE_FIELDS)
        return receipt, invoice

    def _basis(self, c, ctx, receipt, invoice, day):
        if (receipt["state"] != "confirmed" or invoice["state"] not in ISSUED
                or receipt["customer"] != invoice["customer"] or receipt["currency"] != invoice["currency"]
                or max(receipt["received_date"], invoice["invoice_date"]) > day):
            conflict("ADVANCE_SOURCE", "请核对同一客户的已确认收款、已开应收单、币种与日期")
        self.records.refunds.deposit_proof(c, ctx, receipt)
        origin = original_revision(self.records, c, ctx, receipt)
        target = original_revision(self.records, c, ctx, invoice)
        self.ensure_chart(c, ctx, origin, target)
        return origin, target

    def ensure_chart(self, c, ctx, origin, target):
        rule = history_rule(self.records, c, ctx, origin)
        chart = history_rule(self.records, c, ctx, target)
        if not rule.get("advance") or any(rule.get(k) != chart.get(k) for k in ("receivable", "advance")):
            conflict("ADVANCE_ACCOUNTS", "收款与发票的历史应收、预收科目不一致，请核对原记账规则")

    def reversible(self, c, ctx, receipt, invoice, rows, entry_id):
        used = validate(rows)
        source = next((x for x in rows if x["id"] == entry_id), None)
        if (not source or source["reverse_of"] or source["state"] != "posted"
                or source["invoice_id"] != invoice["id"] or source["receipt_id"] != receipt["id"]):
            conflict("APPLICATION_INACTIVE", "未找到可更正的原核销记录")
        current = allocated(receipt, invoice, rows, include_reserved=True)
        credits = self.records.credits.credits(c, ctx, invoice)
        released = sum(cents(x["amount"], "amount") for fact in credits for x in fact["allocations"]
                       if x["receipt_id"] == receipt["id"])
        require(current >= released)
        return min(current - released, amount(source) - used[entry_id])

    def _reserve(self, c, ctx, receipt, invoice, body, reverse):
        day = self.records.finance.today()
        origin, target = self._basis(c, ctx, receipt, invoice, day)
        history = self.history(c, ctx, receipt)
        reserved = position(self.history(c, ctx, invoice))
        n = cents(body["amount"], "amount")
        if reverse:
            ceiling = self.reversible(c, ctx, receipt, invoice, history, reverse)
            if n > ceiling:
                issue("amount", "correction_limit", "更正金额超过原核销扣除退货和在途更正后的余额")
        else:
            available = self.balance(c, ctx, receipt, history)["allocatable"]
            if n > cents(available, "available"):
                issue("amount", "advance_limit", "金额超过已过账且未被退款或核销占用的预收余额")
            if invoice["state"] not in OPEN or n + reserved.held > cents(invoice["open_amount"], "open_amount"):
                issue("amount", "invoice_limit", "核销金额超过应收单扣除在途核销后的可用余额")
        identifier = uuid4().hex
        item = {"entity": APPLICATION, "id": identifier, "code": ("AX-" if reverse else "AA-") + identifier[:16].upper(),
                "customer": receipt["customer"], "receipt_id": receipt["id"], "invoice_id": invoice["id"],
                "receipt_hash": _receipt_basis(receipt), "invoice_hash": invoice_basis(invoice), "amount": _money(n),
                "reverse_of": reverse, "requested_by": ctx.user_id, "settled_date": day,
                "assignment": {k: getattr(ctx, k) for k in _CONTEXT}, "reason": body["reason"].strip(),
                "state": "pending", "links": [], "revision": origin, "invoice_revision": target}
        voucher = self.ar.posting.draft(c, ctx, item, origin=receipt, revision=origin)
        item["voucher_id"] = voucher["id"]
        item["basis"] = application_basis(item)
        self.repo.insert(c, COLLECTION, ctx.tenant_id, item, document_id=identifier,
                         owner_id=ctx.user_id, dept_id=ctx.dept_id, company_id=ctx.company_id)
        return self._touch(c, ctx, receipt, invoice, item, "advance_pending")

    def _touch(self, c, ctx, receipt, invoice, item, action):
        result = None
        for source in (invoice, receipt):
            updated = deepcopy(source)
            if action == "advance_pending":
                updated["links"].append(voucher_link(item))
            result = self.ar._save(c, ctx, source, updated, action, item["code"])
        return result

    def _withdraw(self, c, ctx, receipt, invoice, body, reference):
        items = self.history(c, ctx, receipt)
        self.history(c, ctx, invoice)
        item = next((r for r in items if r["id"] == reference and r["invoice_id"] == invoice["id"]), None)
        if not item:
            raise PlatformError(404, "APPLICATION_NOT_FOUND", "没有可访问的预收核销申请")
        if item["owner_id"] != ctx.user_id:
            self.records._authorize(c, ctx, RECEIPT + ":reverse", receipt)
        if item["state"] != "pending" or item["data_version"] != body["application_version"]:
            conflict("APPLICATION_STATE", "申请已变更或已过账，请刷新后核对")
        if "approved_voucher_version" in body:
            # An approved but unposted application must remain recoverable
            # after a change of assignment. Do not let a stale draft request
            # silently cancel an approval or affect unrelated journal types.
            self._cancel_approved(c, ctx, receipt, item, body)
        else:
            self.ar.posting.undo(c, ctx, item, body["reason"].strip())
        updated = {**item, "state": "withdrawn", "withdrawn_by": ctx.user_id,
                   "withdrawn_at": now_iso(), "withdrawn_reason": body["reason"].strip()}
        self.repo.replace(c, COLLECTION, ctx.tenant_id, item["id"], updated, expected_version=item["data_version"])
        return self._touch(c, ctx, receipt, invoice, item, "advance_withdrawn")

    def _cancel_approved(self, c, ctx, receipt, item, body):
        self.records._authorize(c, ctx, RECEIPT + ":reverse", receipt)
        if ctx.user_id == item["requested_by"]:
            raise PlatformError(403, "SOD_VIOLATION", "已审核核销须由另一名有权限的财务人员撤销")
        voucher = self.records.get_in_transaction(c, ctx, VOUCHER, item["voucher_id"], action="cancel")
        self.records._authorize(c, ctx, VOUCHER + ":read", voucher)
        self.records._check_version(voucher, body["approved_voucher_version"])
        if voucher["state"] != "approved" or not voucher.get("approved_by"):
            conflict("APPLICATION_STATE", "核销凭证已经变更，请刷新后核对")
        self.verify_voucher(c, ctx, item, voucher)
        self.records.finance._period(c, ctx, voucher["period"])
        require(not self.repo.get(c, JOURNALS, ctx.tenant_id, voucher["id"], missing_ok=True))
        updated = {**voucher, "state": "cancelled", "cancelled_by": ctx.user_id, "cancelled_at": now_iso()}
        self.records._save(c, ctx, self.records._definition(VOUCHER), updated,
                           "advance_approval_cancelled", voucher, reason=body["reason"].strip())

    def command(self, ctx, receipt_id, body, idem, *, withdraw=None, reverse=None):
        _validate_input(body, withdrawal=withdraw is not None)
        invoice_id = body["invoice_id"]
        request = {"id": receipt_id, "withdraw": withdraw, "reverse": reverse, "body": body}

        def replay(c, _current):
            self._read_sources(c, ctx, receipt_id, invoice_id)

        def write(c, _defn):
            receipt, invoice = self._read_sources(c, ctx, receipt_id, invoice_id)
            self.records._check_version(receipt, body["version"])
            self.records._check_version(invoice, body["invoice_version"])
            if withdraw is not None:
                return self._withdraw(c, ctx, receipt, invoice, body, withdraw)
            return self._reserve(c, ctx, receipt, invoice, body, reverse)

        return self.records._write(ctx, RECEIPT, "allocate", request, idem, write, before_replay=replay)

    def verify_posting(self, c, ctx, voucher, binding, action):
        """Called inside the voucher transaction. All effects roll back if posting fails."""
        item = self.repo.get(c, COLLECTION, ctx.tenant_id, binding["source_id"], lock=True, missing_ok=True)
        require(item and item["company_id"] == ctx.company_id and item["state"] == "pending"
                and item["voucher_id"] == voucher["id"] and item["revision"] == binding["rule_version"])
        if action in {"approve", "post"} and ctx.user_id == item["requested_by"]:
            raise PlatformError(403, "SOD_VIOLATION", "核销经办人不能审核或过账自己的核销凭证")
        # A persisted context is a reference to an assignment, not an authority.
        # Re-resolve the current user and field permissions on both documents.
        originator = PlatformContext(tenant_id=ctx.tenant_id, user_id=item["requested_by"],
                                     company_id=ctx.company_id, dept_id=item["dept_id"], **item["assignment"])
        receipt, invoice = self._read_sources(c, originator, item["receipt_id"], item["invoice_id"])
        history = self.history(c, ctx, receipt)
        others = self.history(c, ctx, invoice)
        require(item in history and item in others and self._basis(c, ctx, receipt, invoice, item["settled_date"])
                == (item["revision"], item["invoice_revision"]))
        if action != "post":
            return
        require(voucher["approved_by"] and voucher["approved_by"] != item["requested_by"])
        if item["reverse_of"]:
            self.reversible(c, ctx, receipt, invoice, history, item["reverse_of"])
        else:
            # Recompute source encumbrances after any intervening cash refunds.
            balance = self.balance(c, ctx, receipt, history)
            require(cents(balance["available"], "available") + cents(balance["held"], "held")
                    >= cents(balance["unposted_credit"], "unposted_credit"))
            self.ensure_open(c, ctx, invoice, invoice["open_amount"])
        self._post(c, ctx, item, receipt, invoice, voucher)

    def _post(self, c, ctx, item, receipt, invoice, voucher):
        change = delta(item)
        paid = cents(invoice["paid_amount"], "paid_amount") + change
        remaining = cents(invoice["open_amount"], "open_amount") - change
        require(min(paid, remaining) >= 0 and paid + remaining + cents(invoice.get("credited_amount") or 0,
                "credited_amount") == cents(invoice["total"], "total"))
        updated = {**invoice, "paid_amount": _money(paid), "open_amount": _money(remaining),
                   "state": "paid" if not remaining else "partially_paid" if paid else "issued"}
        event = "advance_corrected" if item["reverse_of"] else "advance_applied"
        if invoice.get("sales_order"):
            order = self.source(c, ctx, "erp.sales_order", invoice["sales_order"])
            received = cents(order["received_amount"], "received_amount") + change
            require(order["customer"] == receipt["customer"] and 0 <= received <= cents(order["invoiced_amount"],
                                                                                      "invoiced_amount"))
            self.ar._save(c, ctx, order, {**order, "received_amount": _money(received)}, event, item["code"])
        self.ar.sales._credit(c, ctx, receipt, -Decimal(_money(change)))
        self.ar._save(c, ctx, invoice, updated, event, item["code"])
        self.ar._save(c, ctx, receipt, deepcopy(receipt), event, item["code"])
        final = {**item, "state": "posted", "posted_by": ctx.user_id, "posted_at": now_iso(),
                 "approved_by": voucher["approved_by"]}
        self.repo.replace(c, COLLECTION, ctx.tenant_id, item["id"], final, expected_version=item["data_version"])

