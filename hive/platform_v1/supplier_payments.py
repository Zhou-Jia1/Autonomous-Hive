"""Record externally made supplier transfers. This module cannot send funds.

The cashier registers a reference. Only an independent, authorized reviewer
matching an actual recorded outgoing statement can settle a payment. No
clock, model action or generic workflow completion acts as a bank callback.
"""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal

from fastapi import Request

from .bank import STATEMENT, _facts
from .contracts import PlatformError, now_iso, require_version
from .finance import cents
from .payables import normalized
from .persistence import stable_id
from .purchase_matching import AP, PAYMENT, applied
from .purchasing import PO, conflict, link, number
from .validation import issue

HELD = frozenset({"draft", "pending_approval", "approved", "executing"})
PAID = frozenset({"executed", "reconciled"})
INSTRUCTIONS = "ap_payment_instructions"
RESULTS = "ap_bank_results"
APPROVALS = "ap_approved_payments"


def _amount(value):
    return number(Decimal(value) / 100)


def _fields(payment):
    return stable_id("supplier-payment-v1", *(payment.get(k) for k in (
        "id", "company_id", "supplier", "payee", "type", "amount", "currency",
        "fx_rate", "method", "planned_date", "lines")))


def _account(supplier):
    # The master stays authoritative. No copy of account details in a
    # payment, voucher, outbox, idempotency report or reviewer response.
    return stable_id(supplier["company_id"], supplier["id"], supplier["name"], supplier.get("bank_account"))


def _deny():
    raise PlatformError(403, "SOD_VIOLATION", "付款制单、执行、结果复核须分离，请切换独立经办人员")


class SupplierPayments:
    def __init__(self, records):
        self.records, self.repo, self.gl = records, records.repo, records.finance
        self.source = records.purchasing._source

    def _fact(self, c, ctx, collection, row_id, values):
        return self.repo.insert(c, collection, ctx.tenant_id, values, document_id=row_id,
                                owner_id=ctx.user_id, company_id=ctx.company_id, dept_id=ctx.dept_id)

    def _get_fact(self, c, ctx, collection, row_id):
        row = self.repo.get(c, collection, ctx.tenant_id, row_id, missing_ok=True)
        if not row or row["company_id"] != ctx.company_id or row["data_version"] != 1:
            conflict("PAYMENT_TRACE", "付款处理凭据缺失或已变化")
        return row

    def _read_fields(self, c, ctx, row, keys):
        self.records._authorize(c, ctx, row["entity"] + ":read", row)
        defn = self.records._definition(row["entity"])
        auth = self.records.authorization
        eff = auth.effective(ctx, c=c)
        protected = [f for f in defn["fields"] if f["key"] in keys]
        if any(auth.field_access(ctx, defn, f, eff=eff) not in {"read", "write"} for f in protected):
            raise PlatformError(403, "PAYMENT_FIELDS", "本次付款所需的来源字段受限")

    def _holds(self, c, ctx, excluding=None):
        reserved = defaultdict(int)
        for other in self.gl.rows(c, ctx, PAYMENT):
            if other["state"] in HELD and other["id"] != excluding:
                for line in other.get("lines", []):
                    if line.get("invoice"):
                        reserved[line["invoice"]] += cents(line["amount"], "amount")
        return reserved

    def committed(self, c, ctx, invoice_id):
        return self._holds(c, ctx)[invoice_id]

    def _invoices(self, c, ctx, row, *, visible=False):
        if (row.get("type") != "supplier" or not row.get("supplier") or row.get("currency") != "CNY"
                or Decimal(row.get("fx_rate") or "0") != 1 or row.get("method") != "bank"):
            conflict("PAYMENT_CHANNEL", "当前结算流程只支持人民币供应商银行转账登记")
        lines = row.get("lines", [])
        if not lines or any(not x.get("invoice") or x.get("expense") for x in lines):
            issue("lines", "invoice", "每条付款明细均须指定应付发票")
        if len({x["invoice"] for x in lines}) != len(lines):
            issue("lines", "duplicate", "同一张发票请合并填写")
        amount = cents(row["amount"], "amount")
        if not amount or sum(cents(x["amount"], "amount") for x in lines) != amount:
            issue("lines", "amount", "明细必须准确分配付款总额")
        held, invoices = self._holds(c, ctx, row["id"]), []
        for line in lines:
            inv = self.source(c, ctx, AP, line["invoice"])
            if visible:
                self._read_fields(c, ctx, inv, {"total", "open_amount", "paid_amount", "supplier"})
            if inv["supplier"] != row["supplier"] or inv["state"] not in {"approved", "partially_paid"}:
                conflict("PAYMENT_INVOICE", "应付发票未确认、已付清或与供应商不一致")
            applied(self.repo, c, ctx, inv)
            due = cents(inv["total"], "total") - cents(inv["paid_amount"], "paid_amount")
            val = cents(line["amount"], "amount")
            if val <= 0 or held[inv["id"]] + val > due:
                conflict("OVERPAY", "申请金额超过扣除其他在途付款后的可用余额")
            invoices.append((inv, val))
        return invoices

    def derive(self, c, ctx, invoice):
        self._read_fields(c, ctx, invoice, {"supplier", "open_amount", "due_date", "total", "paid_amount"})
        free = cents(invoice["open_amount"], "open_amount") - self.committed(c, ctx, invoice["id"])
        if free <= 0:
            conflict("ALREADY_REQUESTED", "应付余额已全部申请付款")
        amount = _amount(free)
        payment = self.records._create_in_transaction(c, ctx, self.records._definition(PAYMENT), {
            "type": "supplier", "supplier": invoice["supplier"], "amount": amount, "planned_date": invoice["due_date"],
            "lines": [{"invoice": invoice["id"], "amount": amount}]}, source=invoice)
        invoice["links"].append(link(payment, "derived"))

    def validate(self, c, ctx, row, before):
        if row.get("payee_account"):
            issue("payee_account", "managed", "请在供应商档案维护账号。付款记录不接受明文账号")
        if before and any(row.get(k) != before.get(k) for k in ("type", "supplier")):
            conflict("SOURCE_LOCKED", "付款类型和供应商不可变更，请先作废原申请")
        if row["type"] != "supplier":
            return  # Non-supplier flows remain drafts until their own controllers exist.
        if not row.get("supplier"):
            issue("supplier", "required", "请选择供应商")
        if not before or _fields(row) != _fields(before):
            supplier = self.source(c, ctx, "mdm.supplier", row["supplier"], master=True)
            self._read_fields(c, ctx, supplier, {"name"})
            if row.get("payee") and row["payee"] != supplier["name"]:
                issue("payee", "mismatch", "收款方名称必须与供应商档案一致")
            row["payee"] = supplier["name"]
            invoices = self._invoices(c, ctx, row, visible=True)
            if before and row["state"] == "draft":
                prior = [x["invoice"] for x in before.get("lines", [])]
                if prior != [inv["id"] for inv, _ in invoices]:
                    conflict("SOURCE_LOCKED", "请作废原付款草稿再变更发票清单")
            row["links"] = [link(inv, "source") for inv, _ in invoices]

    def apply(self, c, ctx, row, action, reason):
        if row["entity"] != PAYMENT:
            return False
        if action in {"withdraw", "reject", "cancel"}:
            return True
        if action not in {"submit", "approve", "execute"}:
            conflict("PAYMENT_PROOF", "请通过独立的支出流水核对或银行退回登记处理")
        self._invoices(c, ctx, row, visible=action == "submit")
        supplier = self.source(c, ctx, "mdm.supplier", row["supplier"], master=True)
        if supplier["name"] != row["payee"]:
            conflict("PAYEE_CHANGED", "供应商户名已变化，须重新核对申请")
        if action == "submit":
            row["submitted_at"] = now_iso()
        elif action == "approve":
            if ctx.user_id in {row["created_by"], row.get("submitted_by")}:
                _deny()
            self._fact(c, ctx, APPROVALS, row["id"], {"payment": _fields(row),
                       "account": _account(supplier), "workflow": row.get("workflow_instance_id")})
        else:
            approved = self._get_fact(c, ctx, APPROVALS, row["id"])
            if ctx.user_id in {approved["owner_id"], row["created_by"], row.get("submitted_by")}:
                _deny()
            if (approved["payment"] != _fields(row) or approved["account"] != _account(supplier)
                    or not approved["workflow"] or approved["workflow"] != row.get("workflow_instance_id")):
                conflict("PAYEE_CHANGED", "供应商资料或付款依据已经变化，请先重新审核")
            ref = (reason or "").strip()
            if not ref or len(ref) > 128 or not ref.isprintable():
                issue("reason", "reference", "请填写真实的银行交易参考号，最长 128 字")
            key = stable_id(ctx.company_id, normalized(ref))
            if (self.repo.get(c, INSTRUCTIONS, ctx.tenant_id, key, missing_ok=True)
                    or self.records.refunds.find(c, ctx, ref)):
                conflict("PAYMENT_REFERENCE", "该交易号已有登记，请先核查原结果")
            self._fact(c, ctx, INSTRUCTIONS, key, {"payment_id": row["id"], "reference": ref,
                       "account": approved["account"], "payment": _fields(row), "registered_at": now_iso()})
            row.update(bank_txn=ref, registered_on=self.gl.today())
        return True

    def _pending(self, c, ctx, payment, permission):
        self.gl._scope(ctx, payment)
        self.records._authorize(c, ctx, PAYMENT + ":" + permission, payment)
        if payment["state"] != "executing" or not payment.get("bank_txn"):
            conflict("PAYMENT_STATUS", "该笔付款未处于待核验状态")
        key = stable_id(ctx.company_id, normalized(payment["bank_txn"]))
        request = self._get_fact(c, ctx, INSTRUCTIONS, key)
        if (request["payment_id"] != payment["id"] or request["reference"] != payment["bank_txn"]
                or request["payment"] != _fields(payment)
                or self.repo.get(c, RESULTS, ctx.tenant_id, key, missing_ok=True)):
            conflict("PAYMENT_TRACE", "交易号不属于当前付款或已有结果")
        if ctx.user_id in {request["owner_id"], payment["created_by"], payment.get("submitted_by")}:
            _deny()
        return key

    def reject(self, ctx, payment_id, body, idempotency_key):
        if not isinstance(body, dict) or set(body) != {"version", "reason", "confirmed"} or body["confirmed"] is not True:
            issue("confirmed", "required", "请确认退回并登记银行退回凭证编号和原因")
        reason = body["reason"]
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            issue("reason", "required", "请登记银行退回凭证编号和原因，最多 500 字")
        version = require_version(body["version"])

        def record(c, defn):
            old = self.records.get_in_transaction(c, ctx, PAYMENT, payment_id, action="mark_failed")
            self.records._check_version(old, version)
            key = self._pending(c, ctx, old, "mark_failed")
            if any(normalized(s["ref"]) == normalized(old["bank_txn"]) for s in self.gl.rows(c, ctx, STATEMENT)):
                conflict("PAYMENT_EVIDENCE", "已登记同号流水，须核查实际扣款结果")
            self._fact(c, ctx, RESULTS, key, {"state": "failed", "payment_id": old["id"],
                                             "reason": reason.strip(), "confirmed_at": now_iso()})
            return self.records._save(c, ctx, defn, {**old, "state": "failed"}, "mark_failed", old, reason=reason)
        return self.records._write(ctx, PAYMENT, "mark_failed", {"id": payment_id, **body}, idempotency_key, record)

    def void_approved(self, ctx, payment_id, body, idempotency_key):
        """Release an unused approval, e.g. after a beneficiary master change."""
        if (not isinstance(body, dict) or set(body) != {"version", "reason", "confirmed"}
                or body["confirmed"] is not True or not isinstance(body["reason"], str)
                or not 1 <= len(body["reason"].strip()) <= 500):
            issue("reason", "required", "须确认尚未执行并说明作废原因，最多 500 字")
        version = require_version(body["version"])

        def record(c, defn):
            old = self.records.get_in_transaction(c, ctx, PAYMENT, payment_id, action="cancel")
            self.gl._scope(ctx, old)
            self.records._check_version(old, version)
            if old["state"] != "approved" or old.get("bank_txn"):
                conflict("PAYMENT_STATUS", "仅可作废尚未执行的已批准付款")
            approved = self._get_fact(c, ctx, APPROVALS, old["id"])
            if approved["payment"] != _fields(old):
                conflict("PAYMENT_TRACE", "原审批信息与单据不一致")
            if ctx.user_id in {old["created_by"], old.get("submitted_by")}:
                _deny()
            return self.records._save(c, ctx, defn, {**old, "state": "cancelled"},
                                      "void_approved", old, reason=body["reason"].strip())

        return self.records._write(ctx, PAYMENT, "cancel", {"id": payment_id, "unused_approval": body},
                                   idempotency_key, record)

    def settle(self, c, ctx, payment, statement):
        """Internal only. Invoked by matching a recorded outgoing statement, under both ledger locks."""
        key = self._pending(c, ctx, payment, "confirm_paid")
        if (statement["company_id"] != ctx.company_id or statement["direction"] != "out"
                or statement["state"] != "unmatched" or statement["ref"] != payment["bank_txn"]
                or cents(statement["amount"], "amount") != cents(payment["amount"], "amount")
                or normalized(statement.get("counterparty")) != normalized(payment["payee"])):
            conflict("PAYMENT_EVIDENCE", "支出流水与付款单的公司、户名、金额或交易号不一致")
        old = self._get_fact(c, ctx, APPROVALS, payment["id"])
        # The execution already verified the approved beneficiary against
        # master data. Later master edits cannot rewrite a historic transfer.
        if old["payment"] != _fields(payment):
            conflict("PAYEE_CHANGED", "付款依据发生变化，请先核实原审批")
        invoices = self._invoices(c, ctx, payment)
        orders = defaultdict(int)
        updated = deepcopy(payment)
        updated.update(state="executed", settled_date=statement["date"])
        self.gl._period(c, ctx, statement["date"][:7])
        for inv, amount in invoices:
            if statement["date"] < inv["invoice_date"]:
                conflict("PAYMENT_DATE", "支出流水日期早于应付发票日期")
            paid = cents(inv["paid_amount"], "paid_amount") + amount
            remaining = cents(inv["total"], "total") - paid
            after = deepcopy(inv)
            after.update(paid_amount=_amount(paid), open_amount=_amount(remaining),
                         state="partially_paid" if remaining else "paid")
            if link(payment, "derived") not in after["links"]:
                after["links"].append(link(payment, "derived"))
            self.records._save(c, ctx, self.records._definition(AP), after, "supplier_payment", inv, reason=payment["code"])
            orders[inv["purchase_order"]] += amount
        for order_id, amount in sorted(orders.items()):
            po = self.source(c, ctx, PO, order_id)
            paid = cents(po["paid_amount"], "paid_amount") + amount
            if paid > cents(po["invoiced_amount"], "invoiced_amount"):
                conflict("OVERPAY", "订单累计已付款超出已开票金额")
            self.records._save(c, ctx, self.records._definition(PO), {**po, "paid_amount": _amount(paid)},
                               "supplier_payment", po, reason=payment["code"])
        self._fact(c, ctx, RESULTS, key, {"state": "paid", "payment_id": payment["id"],
                   "statement_id": statement["id"], "statement_facts": stable_id(_facts(statement)),
                   "payment": _fields(updated), "confirmed_at": now_iso()})
        self.records.payables.posting.draft(c, ctx, updated)
        return self.records._save(c, ctx, self.records._definition(PAYMENT), updated, "confirm_paid",
                                  payment, reason="已核对支出流水")

    def proof(self, c, ctx, payment, statement):
        key = stable_id(ctx.company_id, normalized(payment["bank_txn"]))
        fact = self._get_fact(c, ctx, RESULTS, key)
        if (fact["state"] != "paid" or fact["payment_id"] != payment["id"]
                or fact["statement_id"] != statement["id"] or fact["statement_facts"] != stable_id(_facts(statement))
                or fact["payment"] != _fields(payment) or payment["settled_date"] != statement["date"]
                or statement["ref"] != payment["bank_txn"] or statement["direction"] != "out"
                or cents(statement["amount"], "amount") != cents(payment["amount"], "amount")
                or normalized(statement.get("counterparty")) != normalized(payment["payee"])):
            conflict("PAYMENT_TRACE", "付款与已核对的支出流水依据不一致")

    def protects_statement(self, c, ctx, row):
        key = stable_id(ctx.company_id, normalized(row["ref"]))
        prior = self.repo.get(c, RESULTS, ctx.tenant_id, key, missing_ok=True)
        return bool(prior and prior.get("statement_id") == row["id"])


def install_supplier_payments(router, services, context):
    @router.post("/finance/payments/{payment_id}/rejection")
    def bank_rejection(request: Request, payment_id: str, body: dict):
        return services.records.payments.reject(context(request), payment_id, body, request.headers.get("idempotency-key"))

    @router.post("/finance/payments/{payment_id}/void-approval")
    def void_approval(request: Request, payment_id: str, body: dict):
        return services.records.payments.void_approved(context(request), payment_id, body,
                                                       request.headers.get("idempotency-key"))


