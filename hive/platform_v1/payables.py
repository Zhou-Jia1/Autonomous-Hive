"""Supplier invoices, three-way checks and postings in the source transaction."""
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, localcontext
import unicodedata

from .contracts import PlatformError, now_iso
from .finance import cents
from .persistence import stable_id
from .purchase_matching import ACTIVE_AP, AP, CHECKS, MATCHES, PAYMENT, allocate, applied, available, invoice_basis
from .purchasing import PO, conflict, link, number
from .subledger import PurchasePosting
from .validation import decimal_value, issue

INVOICEABLE = frozenset({"partially_received", "received", "closed"})
PENDING = "待录入-"


def normalized(value):
    return unicodedata.normalize("NFKC", value or "").strip().casefold()


class Payables:
    entities = frozenset({AP, PAYMENT})

    def __init__(self, records, today):
        self.records, self.repo, self.gl = records, records.repo, records.finance
        self.today = today
        self.posting = PurchasePosting(records)
        self.source = records.purchasing._source

    def lock(self, c, ctx):
        self.repo.lock(c, ctx.tenant_id, "procurement:" + str(ctx.company_id))
        self.gl.lock(c, ctx)

    def _order(self, c, ctx, row, *, visible=False):
        po = self.source(c, ctx, PO, row["purchase_order"])
        if po["supplier"] != row["supplier"]:
            conflict("SUPPLIER_MISMATCH", "发票与采购订单的供应商不一致")
        if po["currency"] != "CNY" or Decimal(po["fx_rate"]) != 1:
            conflict("AP_CURRENCY", "目前只支持本位币人民币采购订单")
        if po["state"] not in INVOICEABLE:
            conflict("PO_NOT_RECEIVED", "请在实际收货并通过检验后登记采购发票")
        if visible:
            self._source_access(c, ctx, po)
        return po

    def _source_access(self, c, ctx, po):
        self.records._authorize(c, ctx, PO + ":read", po)
        auth = self.records.authorization
        defn = self.records._definition(PO)
        eff = auth.effective(ctx, c=c)
        for f in [*defn["fields"], *defn["lines"]["fields"]]:
            if (f["key"] in {"supplier", "currency", "fx_rate", "item", "qty", "price", "accepted_qty", "invoiced_qty"}
                    and auth.field_access(ctx, defn, f, eff=eff) not in {"read", "write"}):
                raise PlatformError(403, "AP_FIELD", "订单匹配所需字段受限")

    def validate(self, c, ctx, row, before):
        if row["entity"] not in self.entities:
            return
        self.gl._scope(ctx, row)
        self.lock(c, ctx)
        if row["entity"] == PAYMENT:
            self.records.payments.validate(c, ctx, row, before)
            return
        if before and any(row[k] != before[k] for k in ("supplier", "purchase_order")):
            conflict("SOURCE_LOCKED", "请作废后重新选择采购订单和供应商")
        changed = not before or invoice_basis(row) != invoice_basis(before)
        if changed:
            po = self._order(c, ctx, row, visible=True)
            row["links"] = [link(po, "source")]
            row.update(match_status="unmatched", match_detail=None)
            if row["invoice_date"] > self.today() or row["invoice_date"] < po["order_date"]:
                issue("invoice_date", "date_order", "发票日期不可早于订单或晚于今天")
            if row["due_date"] < row["invoice_date"]:
                issue("due_date", "date_order", "到期日不可早于发票日期")
            self.gl._period(c, ctx, row["invoice_date"][:7])
            if before:
                self.gl._period(c, ctx, before["invoice_date"][:7])
        rate = decimal_value(row.get("tax_rate"), "tax_rate")
        if cents(row["total"], "total") <= 0 or not 0 <= rate <= 100:
            issue("total", "positive", "应付价税合计应为正数，税率应在 0 到 100 之间")
        label = normalized(row["invoice_no"])
        if not label:
            issue("invoice_no", "required", "请填写发票号码")
        if row["state"] not in {"cancelled", "reversed"}:
            for other in self.gl.rows(c, ctx, AP):
                if (other["id"] != row["id"] and other["state"] not in {"cancelled", "reversed"}
                        and other["supplier"] == row["supplier"] and normalized(other["invoice_no"]) == label):
                    conflict("DUPLICATE_INVOICE", "同一供应商的发票号码已被登记")

    def _derive(self, c, ctx, po):
        self.gl._scope(ctx, po)
        self._source_access(c, ctx, po)
        if any(i["purchase_order"] == po["id"] and i["state"] in {"draft", "pending_approval"}
               for i in self.gl.rows(c, ctx, AP)):
            conflict("OPEN_AP_INVOICE", "已有采购发票草稿或审批中的发票，请先处理")
        supplier = self.source(c, ctx, "mdm.supplier", po["supplier"], master=True)
        available(self.records, c, ctx, po)
        lines = [{"item": p["item"], "price": p["price"],
                  "qty": number(Decimal(p["accepted_qty"]) - Decimal(p["invoiced_qty"]))}
                 for p in po["lines"] if Decimal(p["accepted_qty"]) > Decimal(p["invoiced_qty"])]
        if not lines:
            conflict("NOTHING_TO_INVOICE", "没有已检验合格且未开票的数量")
        days = {"net30": 30, "net60": 60, "prepaid": 0}.get(supplier.get("payment_terms"), 30)
        due = date.fromisoformat(self.today()) + timedelta(days=days)
        dest = self.records._create_in_transaction(c, ctx, self.records._definition(AP), {
            "supplier": po["supplier"], "purchase_order": po["id"], "invoice_no": PENDING + po["code"],
            "tax_rate": self.posting.rate(c, ctx), "invoice_date": self.today(), "due_date": due.isoformat(),
            "lines": lines}, source=po)
        po["links"].append(link(dest, "derived"))

    def _check(self, c, ctx, row, po, action):
        if normalized(row["invoice_no"]).startswith(normalized(PENDING)):
            issue("invoice_no", "placeholder", "请先录入供应商的实际发票号码")
        detail, parts = allocate(self.records, c, ctx, po, row)
        result = "matched" if all(d["qty_ok"] and d["price_ok"] for d in detail) else "variance"
        check = self.repo.get(c, CHECKS, ctx.tenant_id, row["id"], missing_ok=True)
        proof = stable_id(invoice_basis(row), detail, parts)
        if action == "check":
            row.update(match_status=result, match_detail={"checked_at": now_iso(), "lines": detail})
            data = {"proof": proof, "checked_by": ctx.user_id}
            if check:
                self.repo.replace(c, CHECKS, ctx.tenant_id, row["id"], data, expected_version=check["data_version"])
            else:
                self.repo.insert(c, CHECKS, ctx.tenant_id, data, document_id=row["id"],
                                 owner_id=ctx.user_id, company_id=ctx.company_id, dept_id=ctx.dept_id)
            return
        if (not check or check["proof"] != proof or check["company_id"] != ctx.company_id
                or result != row["match_status"] or (row.get("match_detail") or {}).get("lines") != detail):
            conflict("AP_CHECK_STALE", "采购或质检依据已变化，请重新执行三单匹配")
        if not all(d["qty_ok"] for d in detail):
            conflict("AP_QUANTITY", "物料或数量差异必须更正，不能通过价格差异审批放行")
        if (action == "match") != (result == "matched"):
            conflict("AP_PRICE_REVIEW", "超出容差的发票必须通过差异审批")
        return parts

    def _post(self, c, ctx, row, po, parts, reason, *, reverse=False):
        updated = deepcopy(po)
        sign = -1 if reverse else 1
        indexed = {p["id"]: p for p in updated["lines"]}
        for part in parts:
            line = indexed[part["source"]]
            quantity = Decimal(line["invoiced_qty"]) + sign * Decimal(part["qty"])
            if not 0 <= quantity <= Decimal(line["accepted_qty"]):
                conflict("AP_QUANTITY", "发票数量超过订单合格数量")
            line["invoiced_qty"] = number(quantity)
        updated["invoiced_amount"] = number(Decimal(po["invoiced_amount"]) + sign * Decimal(row["total"]))
        if reverse:
            self.posting.undo(c, ctx, row, reason)
        else:
            basis = invoice_basis(row)
            self.repo.insert(c, MATCHES, ctx.tenant_id, {"basis": basis, "order": po["id"], "parts": parts,
                "proof": stable_id(basis, parts), "confirmed_by": ctx.user_id}, document_id=row["id"],
                owner_id=ctx.user_id, company_id=ctx.company_id, dept_id=ctx.dept_id)
            self.posting.draft(c, ctx, row)
            if link(row, "derived") not in updated["links"]:
                updated["links"].append(link(row, "derived"))
        self.records._save(c, ctx, self.records._definition(PO), updated,
                           "ap_reversed" if reverse else "ap_confirmed", po, reason=reason)

    def check_receipt_reversal(self, c, ctx, receipt):
        for inv in self.gl.rows(c, ctx, AP):
            if inv["state"] in ACTIVE_AP and inv["purchase_order"] == receipt["purchase_order"]:
                if any(p["receipt"] == receipt["id"] for p in applied(self.repo, c, ctx, inv)):
                    conflict("RECEIPT_INVOICED", "该收货批次已开票，请先处理关联应付")

    def apply(self, c, ctx, row, action, reason):
        entity = row["entity"]
        if (entity, action) == (PO, "invoice"):
            self._derive(c, ctx, row)
            return True
        if entity != AP:
            return False
        if action in {"cancel", "reject"}:
            return True
        with localcontext() as arithmetic:
            arithmetic.prec = 80
            po = self._order(c, ctx, row, visible=action in {"check", "match", "submit"})
            if action == "pay":
                self.records.payments.derive(c, ctx, row)
                return True
            self.gl._period(c, ctx, row["invoice_date"][:7])
            if action == "reverse":
                self.records.costs.guard_source(c, ctx, row)
                if self.records.payments.committed(c, ctx, row["id"]):
                    conflict("AP_PAYMENT_PENDING", "请先处理对应的付款申请")
                available(self.records, c, ctx, po)
                self._post(c, ctx, row, po, applied(self.repo, c, ctx, row), reason, reverse=True)
            elif action in {"check", "match", "submit", "approve"}:
                parts = self._check(c, ctx, row, po, action)
                if action in {"match", "approve"}:
                    if action == "approve" and ctx.user_id in {row["created_by"], row.get("submitted_by")}:
                        raise PlatformError(403, "SOD_VIOLATION", "差异发票须由独立人员审批")
                    self._post(c, ctx, row, po, parts, reason)
            else:
                return False
        return True

