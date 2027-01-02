"""Quote acceptance, signed contracts and sales order reservation of contract value.

Sending and signing are historical confirmations, never external writes.
"""
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext

from .contracts import PlatformError
from .fulfillment import DELIVERY, RETURN, Fulfillment
from .validation import decimal_text, issue


OPPORTUNITY = "crm.opportunity"
QUOTE = "crm.quote"
CONTRACT = "crm.contract"
ORDER = "erp.sales_order"


def fail(code, message):
    raise PlatformError(409, code, message)


def _order_lines(contract):
    """The order schema has no tax/discount column. Allocate gross cents by
    cumulative rounding, then require representable unit prices and totals."""
    with localcontext() as precision:
        precision.prec = 80
        lines, net, assigned = [], Decimal(0), Decimal(0)
        for line in contract["lines"]:
            net += Decimal(line["amount"])
            gross = (net * Decimal("1.13")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            amount = gross - assigned
            qty = Decimal(line["qty"])
            unit = (amount / qty).quantize(Decimal("0.000000000001"), rounding=ROUND_HALF_UP)
            if (unit * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) != amount:
                fail("PRICE_PRECISION", "订单单价精度无法表达本行含税总额，请调整计量单位")
            lines.append({"item": line["item"], "qty": line["qty"], "price": decimal_text(unit)})
            assigned = gross
        return lines


class Sales:
    entities = frozenset({OPPORTUNITY, QUOTE, CONTRACT, ORDER, DELIVERY, RETURN})

    def __init__(self, records, today):
        self.records = records
        self.repo = records.repo
        self.today = today
        self.fulfillment = Fulfillment(self)

    @staticmethod
    def check_delete(row):
        if (row["entity"] == DELIVERY or (row["entity"] == CONTRACT and row.get("quote"))
                or (row["entity"] == ORDER and row.get("contract"))):
            fail("SOURCE_LOCKED", "由上游派生的业务单据请通过作废流程处理")

    def validate(self, ctx, row, before, *, c=None, source=None):
        entity = row["entity"]
        if entity not in self.entities:
            return
        if row["company_id"] != ctx.company_id:
            raise PlatformError(403, "COMPANY_MISMATCH", "请切换至单据所属公司操作")
        if entity in {ORDER, DELIVERY, RETURN}:
            self.repo.lock(c, ctx.tenant_id, "sales:" + str(ctx.company_id))
            self.fulfillment.validate(c, ctx, row, before, source)
        if entity == ORDER and row["delivery_date"] < row["order_date"]:
            issue("delivery_date", "date_order", "交货时间不得早于下单日期")
        if entity not in {CONTRACT, ORDER}:
            return
        source, key = (QUOTE, "quote") if entity == CONTRACT else (CONTRACT, "contract")
        if not row.get(key) and not (before and before.get(key)):
            return
        if {"entity": source, "id": row.get(key), "relation": "source"} not in row["links"]:
            fail("SOURCE_LOCKED", "请从来源单据发起转换，不能手填或修改来源")
        fixed = ("customer", "currency", "lines") if entity == CONTRACT else (
            "customer", "currency", "lines", "warehouse", "fx_rate")
        if before and any(row.get(k) != before.get(k) for k in fixed):
            fail("SOURCE_LOCKED", "来源单据已锁定客户及交易明细，禁止变更金额或来源")

    def _active(self, c, ctx, row):
        customer = self.records.get_in_transaction(c, ctx, "mdm.customer", row["customer"])
        if customer["company_id"] != ctx.company_id or customer["state"] != "active":
            fail("CUSTOMER_INACTIVE", "客户已停用或不属于当前公司")
        for item in sorted({l["item"] for l in row["lines"]}):
            if self.records.get_in_transaction(c, ctx, "mdm.item", item)["state"] != "active":
                fail("ITEM_INACTIVE", "报价或合同中有已停用物料")
        return customer

    def _derive(self, c, ctx, row, entity, incoming):
        self.records._authorize(c, ctx, entity + ":create")
        derived = self.records._create_in_transaction(c, ctx, self.records._definition(entity), incoming, source=row)
        if Decimal(row["total"]) != Decimal(derived["total"]):
            fail("SALES_TOTAL_MISMATCH", "转换前后含税金额不一致，请复核税率及单价精度")
        row["links"].append({"entity": entity, "id": derived["id"], "relation": "derived"})
        return derived

    def _accept(self, c, ctx, quote, customer, day):
        if Decimal(quote.get("tax_rate") or "0") != 13:
            fail("CONTRACT_TAX_MISMATCH", "当前合同模板按 13% 计税，不能自动承接其他税率")
        if quote.get("opportunity"):
            opp = self.records.get_in_transaction(c, ctx, OPPORTUNITY, quote["opportunity"])
            if (opp["state"] not in {"proposal", "negotiation"} or opp["currency"] != quote["currency"]
                    or opp["customer"] != quote["customer"] or opp["company_id"] != ctx.company_id):
                fail("OPPORTUNITY_MISMATCH", "商机须在报价或谈判阶段且所属客户和币种一致")
            self.records.transition_in_transaction(c, ctx, OPPORTUNITY, opp["id"], "win",
                                                   expected_version=opp["data_version"])
        self._derive(c, ctx, quote, CONTRACT, {
            "name": f"{quote['code']} 供货合同", "customer": quote["customer"], "quote": quote["id"],
            "currency": quote["currency"], "start_date": day.isoformat(),
            "end_date": (day + timedelta(days=365)).isoformat(),
            "payment_terms": customer.get("payment_terms") or "net30",
            "lines": [{k: l[k] for k in ("item", "qty", "price", "discount")} for l in quote["lines"]]})

    def _order(self, c, ctx, contract, day, warehouse):
        if not contract["start_date"] <= day.isoformat() <= contract["end_date"]:
            fail("CONTRACT_EXPIRED", "合同不在履约有效期内")
        if contract.get("currency") != "CNY":
            fail("FX_REQUIRED", "外币订单需要核定汇率，不可自动套用人民币汇率")
        if Decimal(contract["ordered_amount"]):
            fail("CONTRACT_ALLOCATED", "合同已有关联订单")
        if warehouse is None:
            options = [w["id"] for w in self.repo.scan(c, "records.mdm.warehouse", ctx.tenant_id)
                       if w["company_id"] == ctx.company_id and w["state"] == "active"
                       and w.get("type") == "finished" and self.records._visible(c, ctx, w)]
            if len(options) != 1:
                issue("warehouse", "choose_warehouse", "请选择一个已启用的成品仓")
            warehouse = options[0]
        if not isinstance(warehouse, str) or not warehouse.strip():
            issue("warehouse", "invalid", "请指定成品仓标识")
        wh = self.records.get_in_transaction(c, ctx, "mdm.warehouse", warehouse)
        if wh["type"] != "finished" or wh["company_id"] != ctx.company_id:
            issue("warehouse", "warehouse_type", "销售订单需使用本公司的成品仓")
        order = self._derive(c, ctx, contract, ORDER, {
            "customer": contract["customer"], "contract": contract["id"], "warehouse": warehouse,
            "currency": contract["currency"], "delivery_date": min((day + timedelta(days=14)).isoformat(),
            contract["end_date"]), "lines": _order_lines(contract)})
        contract["ordered_amount"] = order["total"]

    def _release(self, c, ctx, order, reason):
        if order["state"] not in {"draft", "approved", "withdrawn", "rejected"} or not order.get("contract"):
            fail("DOMAIN_EFFECT_UNAVAILABLE", "仅支持撤销由合同生成且尚未履约的销售订单")
        source = self.repo.get(c, self.records.collection(CONTRACT), ctx.tenant_id, order["contract"], lock=True)
        if (source["state"] != "signed" or source["company_id"] != ctx.company_id
                or {"entity": ORDER, "id": order["id"], "relation": "derived"} not in source["links"]
                or Decimal(source["ordered_amount"]) != Decimal(order["total"])
                or any(Decimal(order[k]) for k in ("shipped_amount", "invoiced_amount", "received_amount"))):
            fail("CONTRACT_ALLOCATION_MISMATCH", "订单已履约或与原合同额度不匹配")
        self.records._save(c, ctx, self.records._definition(CONTRACT), {**source, "ordered_amount": "0"},
                           "order_cancelled", source, reason=reason)

    def apply(self, c, ctx, row, transition, reason, *, warehouse=None):
        entity, action = row["entity"], transition["action"]
        if entity not in self.entities:
            return False
        if entity == OPPORTUNITY and action == "advance":
            if row["state"] == "needs_analysis" and Decimal(row["amount"]) <= 0:
                fail("AMOUNT_REQUIRED", "进入报价阶段前请填写正数商机金额")
            return True
        if entity in {ORDER, DELIVERY, RETURN}:
            return self.fulfillment.apply(c, ctx, row, action, reason)
        if entity not in {QUOTE, CONTRACT}:
            return False
        if action == "approve" and ctx.user_id in {row["created_by"], row.get("submitted_by")}:
            raise PlatformError(403, "SOD_VIOLATION", "报价及合同审核须由独立审批人完成")
        if action == "terminate":
            if Decimal(row["ordered_amount"]):
                fail("CONTRACT_ALLOCATED", "请先撤销未履约的关联订单")
            return True
        if action not in {"send", "accept", "sign", "to_order"}:
            return False
        if action in {"send", "accept", "sign"} and not (reason or "").strip():
            issue("reason", "evidence_required", "请在原因中登记线下送达、接受或签署凭据编号，系统不会代发或用印")
        day = date.fromisoformat(self.today())
        customer = self._active(c, ctx, row)
        if Decimal(row["total"]) <= 0 or not row.get("currency"):
            fail("INVALID_SALES_TOTAL", "报价或合同须指定币种且金额应大于零")
        if entity == QUOTE and row["valid_until"] < day.isoformat():
            fail("QUOTE_EXPIRED", "报价已超过有效期")
        if action == "accept":
            self._accept(c, ctx, row, customer, day)
        elif action == "sign":
            if row["end_date"] < day.isoformat():
                fail("CONTRACT_EXPIRED", "合同已过期")
            row["signed_at"] = day.isoformat()
        elif action == "to_order":
            self._order(c, ctx, row, day, warehouse)
        return True
