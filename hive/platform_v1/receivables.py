"""Customer subledger linked to signed deliveries, invoices and actual receipt references.

Order values and credit exposure are gross. Each dispatched line is assigned
to at most one live invoice, keyed by its persistent ID (never item/index).
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext

from .contracts import PlatformError
from .finance import cents
from .fulfillment import CUSTOMER, DELIVERY, ORDER, RETURN, TRACE, conflict, link, num, share
from .persistence import stable_id
from .subledger import SalesPosting
from .validation import compute_formulas, decimal_value, issue

INVOICE = "fin.ar_invoice"
RECEIPT = "fin.receipt"
ALLOCATIONS = "ar_fulfillment_allocations"
OPEN = {"issued", "partially_paid"}
ISSUED = OPEN | {"paid"}
CENT = Decimal("0.01")


def _round(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _controlled(row, parts, gross):
    # Bind both sides. A valid invoice hash alone cannot detect a plan with
    # its shipment references exchanged for other equally priced lines.
    return stable_id(row["tenant_id"], row["company_id"], row["id"], row["customer"],
                     row["sales_order"], row["tax_rate"], row["currency"], row["fx_rate"],
                     row["lines"], parts, gross)


def _currency(row):
    if row.get("currency") != "CNY" or decimal_value(row.get("fx_rate"), "fx_rate") != 1:
        issue("currency", "currency", "应收与核销仅支持本币人民币，汇率须为 1")


class Receivables:
    entities = frozenset({INVOICE, RECEIPT})

    def __init__(self, records, today):
        self.records, self.repo, self.today = records, records.repo, today
        self.sales = records.sales.fulfillment
        self.gl = records.finance
        self.posting = SalesPosting(records)
        self._source = records.purchasing._source

    def _save(self, c, ctx, old, row, action, reason):
        return self.records._save(c, ctx, self.records._definition(row["entity"]), row, action, old, reason=reason)

    def _plan(self, c, ctx, row):
        plan = self.repo.get(c, ALLOCATIONS, ctx.tenant_id, row["id"], missing_ok=True)
        if (not plan or plan["company_id"] != ctx.company_id or plan["data_version"] != 1
                or not plan.get("parts") or not plan.get("gross")
                or plan.get("fingerprint") != _controlled(row, plan["parts"], plan["gross"])):
            conflict("INVOICE_TRACE", "订单发票的来源、税率或明细与发运分配不符")
        return plan

    def _verify_fulfillment(self, c, ctx, order):
        """Rebuild unbilled quantities from signed shipments and effective invoices."""
        delivered, billed = {}, set()
        for ref in order["links"]:
            if ref["entity"] != DELIVERY:
                continue
            delivery = self._source(c, ctx, DELIVERY, ref["id"])
            if delivery["state"] != "delivered":
                continue
            trace = self.repo.get(c, TRACE, ctx.tenant_id, delivery["id"], missing_ok=True)
            if (delivery["sales_order"] != order["id"] or delivery["customer"] != order["customer"]
                    or not trace or trace["company_id"] != ctx.company_id or trace["order"] != order["id"]
                    or trace["data_version"] != 1 or set(trace["lines"]) != {x["id"] for x in delivery["lines"]}):
                conflict("INVOICE_TRACE", "签收记录与订单不一致")
            for line in delivery["lines"]:
                part = trace["lines"].get(line["id"])
                if not part or any(part[k] != line[k] for k in ("item", "lot", "qty")):
                    conflict("INVOICE_TRACE", "签收明细与发货批次不一致")
                returned = Decimal(line["returned_qty"])
                qty = Decimal(line["qty"]) - returned
                gross = Decimal(part["amount"]) - share(part["amount"], returned, line["qty"])
                if min(gross, qty, returned) < 0:
                    conflict("INVOICE_TRACE", "退货明细与发货批次不一致")
                if qty:
                    delivered[(delivery["id"], line["id"])] = {
                        "delivery": delivery["id"], "shipment_line": line["id"], "order_line": part["line"],
                        "item": line["item"], "qty": num(qty), "gross": num(gross)}
        booked, amount = defaultdict(Decimal), Decimal(0)
        for ref in order["links"]:
            if ref["entity"] != INVOICE:
                continue
            row = self._source(c, ctx, INVOICE, ref["id"])
            if row["state"] not in ISSUED:
                continue
            plan = self._plan(c, ctx, row)
            if row["sales_order"] != order["id"] or Decimal(plan["gross"]) != Decimal(row["total"]):
                conflict("INVOICE_TRACE", "订单与已开应收单不一致")
            for part in self.records.credits.parts(c, ctx, row, plan):
                key = part["delivery"], part["shipment_line"]
                if part != delivered.get(key) or key in billed:
                    conflict("CREDIT_PENDING", "已开票批次有未核对的退货，请从退货单预览并登记抵减")
                billed.add(key)
                booked[part["order_line"]] += Decimal(part["qty"])
                amount += Decimal(part["gross"])
        if amount != Decimal(order["invoiced_amount"]) or any(
                booked[line["id"]] != Decimal(line["invoiced_qty"]) for line in order["lines"]):
            conflict("INVOICE_TRACE", "发货单、订单与应收单的累计数量或金额不符")
        return [v for k, v in delivered.items() if k not in billed]

    def _derive(self, c, ctx, order):
        self.records._authorize(c, ctx, INVOICE + ":create")
        for ref in order["links"]:
            if ref["entity"] == INVOICE:
                row = self._source(c, ctx, INVOICE, ref["id"])
                if row["state"] == "draft":
                    conflict("DRAFT_EXISTS", "订单已有应收草稿，请先开具或作废")
        parts = self._verify_fulfillment(c, ctx, order)
        if not parts:
            conflict("NOTHING_TO_INVOICE", "没有已签收且未开票的发货数量")
        for identifier in {p["delivery"] for p in parts}:
            self.records.get_in_transaction(c, ctx, DELIVERY, identifier)
        customer = self._source(c, ctx, CUSTOMER, order["customer"], master=True)
        terms = customer.get("payment_terms") or "net30"
        if order.get("contract"):
            contract = self._source(c, ctx, "crm.contract", order["contract"])
            terms = contract.get("payment_terms") or terms
            rate = Decimal("13")  # Gross factor frozen by the accepted contract template.
        else:
            rate = Decimal(self.posting.rate(c, ctx))
        days = {"prepaid": 0, "net30": 30, "net60": 60, "net90": 90}.get(terms)
        if days is None:
            conflict("TERMS_REQUIRED", "请先核对付款条件")
        quantities, values = defaultdict(Decimal), defaultdict(Decimal)
        for part in parts:
            quantities[part["order_line"]] += Decimal(part["qty"])
            values[part["order_line"]] += Decimal(part["gross"])
        lines, accumulated, assigned = [], Decimal(0), Decimal(0)
        for original in order["lines"]:
            qty = quantities[original["id"]]
            if not qty:
                continue
            accumulated += values[original["id"]]
            net = _round(accumulated * 100 / (100 + rate))
            target = net - assigned
            price = (target / qty).quantize(Decimal("0.000000000001"), rounding=ROUND_HALF_UP)
            if _round(price * qty) != target:
                conflict("PRICE_PRECISION", "当前计量单位无法准确表示拆税后的单价")
            lines.append({"item": original["item"], "qty": num(qty), "price": num(price)})
            assigned = net
        if not assigned or accumulated != sum(values.values()):
            conflict("INVOICE_VALUE", "可开票的签收金额须为正，且每行须有匹配的订单来源")
        day = date.fromisoformat(self.today())
        defn = self.records._definition(INVOICE)
        row = self.records._new_record(c, ctx, defn)
        self.records._apply(c, ctx, defn, row, {"customer": order["customer"], "sales_order": order["id"],
            "invoice_date": day.isoformat(), "due_date": (day + timedelta(days=days)).isoformat(),
            "currency": "CNY", "fx_rate": "1", "tax_rate": num(rate), "lines": lines}, create=True)
        row["links"].append(link(order, "source"))
        self.records._authorize(c, ctx, INVOICE + ":create", row)
        compute_formulas(defn, row, today=self.today())
        gross = num(accumulated)
        self.repo.insert(c, ALLOCATIONS, ctx.tenant_id,
                         {"parts": parts, "gross": gross, "fingerprint": _controlled(row, parts, gross)},
                         document_id=row["id"], company_id=ctx.company_id, dept_id=ctx.dept_id,
                         owner_id=ctx.user_id)
        self.records._validate(c, ctx, defn, row, source=order)
        self.records._save(c, ctx, defn, row, "created", reason=order["code"])
        order["links"].append(link(row, "derived"))

    def adjust_tax(self, c, ctx, row):
        if row["entity"] == INVOICE and row.get("sales_order"):
            gross = Decimal(self._plan(c, ctx, row)["gross"])
            tax = gross - Decimal(row["amount"])
            # Inclusive pricing can differ by one cent from rounding a second
            # time on the already rounded net. Preserve the exact order amount.
            if tax < 0 or abs(tax - Decimal(row["tax"])) > CENT:
                conflict("INVOICE_TAX", "价税拆分超过允许的分位舍入差额")
            row.update(tax=num(tax), total=num(gross), open_amount=num(gross - Decimal(row["paid_amount"])))

    def validate(self, c, ctx, row, before, source=None):
        if row["entity"] not in self.entities:
            return
        self.gl._scope(ctx, row)
        _currency(row)
        # Cancellations and reversals must remain available to unwind a close.
        day = row["invoice_date"] if row["entity"] == INVOICE else row["received_date"]
        if before is None or day != (before.get("invoice_date") or before.get("received_date")):
            self.gl._period(c, ctx, day[:7])
        if row["entity"] == INVOICE:
            if row.get("project") or row.get("service_ticket"):
                conflict("SOURCE_UNAVAILABLE", "项目和服务工单结算须先接通对应的验收来源")
            if row.get("golden_tax_no"):
                issue("golden_tax_no", "external", "税控发票号须由税控平台确认，内部应收单不生成税控发票")
            if row["invoice_date"] > row["due_date"]:
                issue("due_date", "range", "到期日期不得早于开票日期")
            if row.get("sales_order") or (before and before.get("sales_order")):
                if (before is None and (not source or source["entity"] != ORDER)
                        or not row.get("sales_order") or link({"entity": ORDER, "id": row["sales_order"]}, "source") not in row["links"]):
                    conflict("SOURCE_LOCKED", "请从已签收的订单生成应收单，不能手填或改绑来源")
                self.adjust_tax(c, ctx, row)
            if not cents(row["amount"], "amount") or not cents(row["total"], "total"):
                issue("amount", "positive", "应收金额须大于零")
        else:
            if row.get("method") not in {"bank", "cash", "draft", "online"}:
                issue("method", "required", "请选择收款方式")
            if not (row.get("bank_ref") or "").strip():
                issue("bank_ref", "required", "请登记可核对的到账流水号")
            row["bank_ref"] = row["bank_ref"].strip()
            if cents(row["amount"], "amount") < cents(row["applied_amount"], "applied_amount"):
                issue("amount", "over_apply", "核销合计不能超过本笔到账金额")
            refs = set()
            for index, item in enumerate(row["lines"]):
                if not item.get("invoice") or item["invoice"] in refs:
                    issue(f"lines.{index}.invoice", "duplicate", "请选择应收单，同一收款单不得重复核销该单据")
                refs.add(item["invoice"])
                cents(item["amount"], f"lines.{index}.amount")
                inv = self._source(c, ctx, INVOICE, item["invoice"])
                if inv["customer"] != row["customer"]:
                    issue(f"lines.{index}.invoice", "customer", "应收单客户必须与收款单一致")

    def _invoice(self, c, ctx, row, action, reason):
        undo = action == "reverse"
        if undo and self.records.advances.active(c, ctx, row):
            conflict("ADVANCE_EXISTS", "应收单存在预收核销记录，请先处理相关核销")
        if undo and row.get("credited_amount"):
            conflict("CREDIT_EXISTS", "应收单已有退货抵减，不能再次整单冲销")
        if not undo:
            if row["invoice_date"] > self.today():
                issue("invoice_date", "future", "未来日期的应收草稿暂不能开具")
            self._source(c, ctx, CUSTOMER, row["customer"], master=True)
            for ref in sorted({x["item"] for x in row["lines"]}):
                self._source(c, ctx, "mdm.item", ref, master=True)
        sign = -1 if undo else 1
        if row.get("sales_order"):
            order = self._source(c, ctx, ORDER, row["sales_order"])
            if order["customer"] != row["customer"] or order["state"] not in {
                    "closed", "shipped", "partially_shipped", "on_hold"}:
                conflict("ORDER_MISMATCH", "应收单的来源订单或客户不匹配")
            plan = self._plan(c, ctx, row)
            if not undo:
                if order["state"] == "on_hold":
                    conflict("ORDER_HELD", "冻结中的订单不能新增应收")
                available = {(x["delivery"], x["shipment_line"]): x for x in self._verify_fulfillment(c, ctx, order)}
                for part in plan["parts"]:
                    if available.get((part["delivery"], part["shipment_line"])) != part:
                        conflict("INVOICE_STALE", "签收批次或退货数量已变化，请作废应收草稿后重新生成")
                for delivery in {p["delivery"] for p in plan["parts"]}:
                    d = self._source(c, ctx, DELIVERY, delivery)
                    if row["invoice_date"] < d["delivered_at"][:10]:
                        issue("invoice_date", "date", "开票日期不能早于签收日期")
            updated = deepcopy(order)
            by_id = {x["id"]: x for x in updated["lines"]}
            for part in plan["parts"]:
                original = by_id.get(part["order_line"])
                if not original or original["item"] != part["item"]:
                    conflict("INVOICE_TRACE", "原始订单行不匹配")
                billed = Decimal(original["invoiced_qty"]) + sign * Decimal(part["qty"])
                if not 0 <= billed <= Decimal(original["shipped_qty"]):
                    conflict("OVER_INVOICE", "开票数量与发货明细不一致")
                original["invoiced_qty"] = num(billed)
            gross = Decimal(order["invoiced_amount"]) + sign * Decimal(row["total"])
            if not Decimal(order["received_amount"]) <= gross <= Decimal(order["shipped_amount"]):
                conflict("OVER_INVOICE", "开票金额与发货或实收金额不一致")
            updated["invoiced_amount"] = num(gross)
            self._save(c, ctx, order, updated, "invoice_reversed" if undo else "invoiced", row["code"])
        else:
            self.sales._credit(c, ctx, row, sign * Decimal(row["total"]))
        if undo:
            self.posting.undo(c, ctx, row, reason)
        else:
            self.posting.draft(c, ctx, row)

    def _collect(self, c, ctx, row, action, reason):
        undo = action == "reverse"
        if undo and self.records.advances.active(c, ctx, row):
            conflict("ADVANCE_EXISTS", "收款单存在预收核销记录，请先处理相关核销")
        if undo and row.get("released_amount"):
            conflict("CREDIT_EXISTS", "原收款已转入可退余额，不能冲销已使用的核销明细")
        if undo and Decimal(row.get("refunded") or "0"):
            conflict("REFUND_EXISTS", "存在退款凭据，不能直接冲销原收款")
        if not undo:
            if row["received_date"] > self.today():
                issue("received_date", "future", "请核实实际到账日期")
            self._source(c, ctx, CUSTOMER, row["customer"], master=True)
        sign = -1 if undo else 1
        totals, sales = defaultdict(Decimal), {}
        for item in row["lines"]:
            old = self._source(c, ctx, INVOICE, item["invoice"])
            if old["state"] not in ({"paid", "partially_paid"} if undo else OPEN):
                conflict("INVOICE_NOT_OPEN", "收款明细包含不可核销的应收单")
            if old["customer"] != row["customer"] or old["currency"] != row["currency"]:
                conflict("CUSTOMER_MISMATCH", "应收单与收款客户或币种不一致")
            if row["received_date"] < old["invoice_date"]:
                issue("received_date", "date", "收款日期早于开票日期，请按预收款登记")
            amount = Decimal(item["amount"])
            if amount <= 0:
                issue("lines", "positive", "核销金额须为正数")
            gross = Decimal(old["total"])
            total = gross - Decimal(old.get("credited_amount") or "0")
            paid = Decimal(old["paid_amount"]) + amount * sign
            if not 0 <= paid <= total:
                conflict("OVER_APPLY", "核销金额超过该应收单的可用余额")
            if old.get("sales_order"):
                key = old["sales_order"]
                if key not in sales:
                    sales[key] = self._source(c, ctx, ORDER, key)
                    if not undo:
                        self._verify_fulfillment(c, ctx, sales[key])
                totals[key] += amount * sign
            updated = deepcopy(old)
            updated.update(paid_amount=num(paid), state="paid" if paid == total else "partially_paid" if paid else "issued")
            if not undo:
                updated["links"].append(link(row, "derived"))
                row["links"].append(link(old, "source"))
            elif link(row, "derived") not in old["links"] or link(old, "source") not in row["links"]:
                conflict("APPLICATION_MISMATCH", "原核销与收款单来源不一致")
            # Settlement changes only the paid/open balances. Never reprice a
            # posted invoice from its rounded net: inclusive splits can differ
            # by one cent and a final payment must close against the frozen total.
            if (Decimal(old["amount"]) + Decimal(old["tax"]) != gross
                    or Decimal(old["paid_amount"]) + Decimal(old["open_amount"]) != total):
                conflict("COLLECTION_MISMATCH", "应收原始金额或历史核销余额不一致")
            updated["open_amount"] = num(total - paid)
            if not undo:
                self.records.advances.ensure_open(c, ctx, old, updated["open_amount"])
            self._save(c, ctx, old, updated, "collection_reversed" if undo else "collected", row["code"])
        for key, order in sales.items():
            value = Decimal(order["received_amount"]) + totals[key]
            if not 0 <= value <= Decimal(order["invoiced_amount"]):
                conflict("COLLECTION_MISMATCH", "订单收款与应收累计不一致")
            self._save(c, ctx, order, {**order, "received_amount": num(value)},
                       "collection_reversed" if undo else "collected", row["code"])
        self.sales._credit(c, ctx, row, -sign * Decimal(row["applied_amount"]))
        if undo:
            self.posting.undo(c, ctx, row, reason)
        else:
            self.posting.draft(c, ctx, row)

    def _settle_return(self, c, ctx, row, reason):
        self.records._authorize(c, ctx, INVOICE + ":reverse")
        if not (reason or "").strip():
            issue("reason", "required", "请记录财务复核凭据，已开票或已收款的退货须先完成反向处理")
        delivery = self._source(c, ctx, DELIVERY, row["delivery"])
        order = self._source(c, ctx, ORDER, delivery["sales_order"])
        self._verify_fulfillment(c, ctx, order)
        if row["customer"] != order["customer"]:
            conflict("RETURN_TRACE", "退货客户与订单不符")
        self.sales._credit(c, ctx, row, -Decimal(row["credit_amount"]))

    def apply(self, c, ctx, row, action, reason):
        entity = row["entity"]
        with localcontext() as precision:
            precision.prec = 90
            if (entity, action) == (ORDER, "invoice"):
                self._derive(c, ctx, row)
            elif (entity, action) == (RETURN, "close"):
                self._settle_return(c, ctx, row, reason)
            elif entity == INVOICE and action in {"issue", "reverse"}:
                self._invoice(c, ctx, row, action, reason)
            elif entity == RECEIPT and action in {"confirm", "reverse"}:
                self._collect(c, ctx, row, action, reason)
            else:
                return False
            return True


