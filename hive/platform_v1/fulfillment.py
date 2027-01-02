"""Fulfilment in the same transaction as order, workflow, stock and audit changes.

A reservation belongs to a specific order line and lot. Delivery drafts only
earmark that reservation, so concurrent drafts cannot consume the same units.
"""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP, localcontext

from .contracts import PlatformError
from .validation import decimal_text, decimal_value, issue

ORDER = "erp.sales_order"
DELIVERY = "erp.delivery"
RETURN = "erp.sales_return"
CUSTOMER = "mdm.customer"
PLAN = "inventory.sales_reservations"
TRACE = "inventory.shipped_lines"
RELEASABLE = {"approved", "partially_shipped"}


def conflict(code, message):
    raise PlatformError(409, code, message)


def num(value):
    return decimal_text(decimal_value(value))


def share(amount, part, qty):
    """Round cumulative value so the final shipment/return picks up residual cents."""
    with localcontext() as context:
        context.prec = 90
        return (Decimal(amount) * part / Decimal(qty)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def link(row, relation):
    return {"entity": row["entity"], "id": row["id"], "relation": relation}


class Fulfillment:
    def __init__(self, sales):
        self.sales = sales
        self.records, self.repo = sales.records, sales.repo
        self.ledger = self.records.purchasing.ledger
        self._source = self.records.purchasing._source

    def _save(self, c, ctx, old, row, action, reason=None):
        return self.records._save(c, ctx, self.records._definition(old["entity"]), row, action, old, reason=reason)

    def _plan(self, c, ctx, order):
        plan = self.repo.get(c, PLAN, ctx.tenant_id, order["id"], lock=True, missing_ok=True)
        if (not plan or plan["company_id"] != ctx.company_id or plan["warehouse"] != order["warehouse"]
                or set(plan["holds"]) != {line["id"] for line in order["lines"]}):
            conflict("RESERVATION_MISMATCH", "订单与库存预留凭据不一致")
        for line in order["lines"]:
            reserved = sum(map(Decimal, plan["holds"][line["id"]].values()))
            if reserved != Decimal(line["reserved_qty"]) or reserved < 0:
                conflict("RESERVATION_MISMATCH", "预留数量与订单不符")
        return plan

    def _store_plan(self, c, ctx, order, plan):
        if "data_version" in plan:
            return self.repo.replace(c, PLAN, ctx.tenant_id, order["id"], plan, expected_version=plan["data_version"])
        return self.repo.insert(c, PLAN, ctx.tenant_id, plan, document_id=order["id"],
                                company_id=ctx.company_id, dept_id=order["dept_id"])

    def _credit(self, c, ctx, order, delta, *, check=False):
        customer = self._source(c, ctx, CUSTOMER, order["customer"], master=check)
        if customer["company_id"] != ctx.company_id:
            conflict("CREDIT_SCOPE", "授信与订单公司不符")
        used = Decimal(customer["credit_used"])
        limit = Decimal(customer.get("credit_limit") or "0")
        if check:
            order["credit_hold"] = bool(limit > 0 and used + Decimal(order["total"]) > limit)
        if delta:
            if used + delta < 0:
                conflict("CREDIT_MISMATCH", "信用占用不足，未释放额度")
            self._save(c, ctx, customer, {**customer, "credit_used": num(used + delta)},
                       "credit_reserved" if delta > 0 else "credit_released", order["code"])

    def _move(self, c, ctx, source, order, line, qty, start, end, reason, delivery=None):
        self.ledger.move(c, ctx, source=source, receipt=order, line=line, qty=qty, start=start, end=end,
                         reason=reason, sales_order_id=order["id"], delivery_id=delivery)

    def _reserve(self, c, ctx, order, plan):
        needed = {l["item"] for l in order["lines"] if
                  Decimal(l["qty"]) > Decimal(l["shipped_qty"]) + Decimal(l["reserved_qty"])}
        lots = self.ledger.available_lots(c, ctx, order["warehouse"], needed)
        shortages = []
        for i, line in enumerate(order["lines"]):
            held = plan["holds"][line["id"]]
            want = Decimal(line["qty"]) - Decimal(line["shipped_qty"]) - Decimal(line["reserved_qty"])
            if want < 0:
                conflict("RESERVATION_MISMATCH", "订单已发数与预留数之和超出订购数量")
            for lot in lots[line["item"]]:
                if not want:
                    break
                qty = min(want, lot["qty"])
                if not qty:
                    continue
                self._move(c, ctx, order, order, {**line, "lot": lot["lot"]}, qty, "available", "reserved", "销售预留")
                held[lot["lot"]] = num(Decimal(held.get(lot["lot"], "0")) + qty)
                line["reserved_qty"] = num(Decimal(line["reserved_qty"]) + qty)
                lot["qty"] -= qty
                want -= qty
            if want:
                shortages.append(f"第 {i+1} 行缺 {num(want)}")
        order["shortage"] = "；".join(shortages) or None
        self._store_plan(c, ctx, order, plan)

    def _release(self, c, ctx, order, plan):
        if plan["drafts"]:
            conflict("OPEN_DELIVERIES", "仍有待发运的发货单，请先发运或作废")
        for line in order["lines"]:
            held = plan["holds"][line["id"]]
            for lot, value in held.items():
                if Decimal(value):
                    self._move(c, ctx, order, order, {**line, "lot": lot}, Decimal(value),
                               "reserved", "available", "销售释放预留")
            held.clear()
            line["reserved_qty"] = "0"
        order["shortage"] = None
        self._store_plan(c, ctx, order, plan)

    @staticmethod
    def _free(plan, exclude=None):
        free = {(line, lot): Decimal(n) for line, lots in plan["holds"].items() for lot, n in lots.items()}
        for identifier, lines in plan["drafts"].items():
            if identifier == exclude:
                continue
            for entry in lines.values():
                key = (entry["line"], entry["lot"])
                if key not in free or free[key] < Decimal(entry["qty"]):
                    conflict("RESERVATION_MISMATCH", "发货单占用与预留批次不符")
                free[key] -= Decimal(entry["qty"])
        return free

    def _create_delivery(self, c, ctx, order):
        self._source(c, ctx, "mdm.warehouse", order["warehouse"], master=True)
        plan = self._plan(c, ctx, order)
        self._reserve(c, ctx, order, plan)
        free = self._free(plan)
        lines = [{"item": line["item"], "lot": lot, "qty": num(free[line["id"], lot])}
                 for line in order["lines"] for lot in plan["holds"][line["id"]] if free[line["id"], lot] > 0]
        if not lines:
            conflict("NOTHING_TO_SHIP", "暂无可发货的预留批次，请核对库存及待发运单据")
        derived = self.records._create_in_transaction(c, ctx, self.records._definition(DELIVERY),
            {"sales_order": order["id"], "warehouse": order["warehouse"], "lines": lines[:1000]}, source=order)
        order["links"].append(link(derived, "derived"))

    def _bind(self, c, ctx, order, row, before):
        if before and row["lines"] == before["lines"]:
            return
        if order["state"] not in RELEASABLE:
            conflict("SO_NOT_SHIPPABLE", "请在订单可发货时更新明细")
        plan = self._plan(c, ctx, order)
        existing = plan["drafts"].get(row["id"], {})
        remaining = self._free(plan, row["id"])
        bound = {}
        for i, line in enumerate(row["lines"]):
            requested = Decimal(line["qty"])
            previous = existing.get(line["id"])
            choices = [(l["id"], lot) for l in order["lines"] if l["item"] == line["item"]
                       for lot in plan["holds"][l["id"]] if (not line.get("lot") or lot == line["lot"])
                       and remaining[l["id"], lot] >= requested and (not previous or
                       (previous["line"], previous["lot"]) == (l["id"], lot))]
            if not choices or requested <= 0:
                issue(f"lines.{i}.qty", "unreserved", "物料、批次或数量与该订单可发预留不一致")
            ref, lot = choices[0]
            line["lot"] = lot
            remaining[ref, lot] -= requested
            bound[line["id"]] = {"line": ref, "lot": lot, "qty": line["qty"]}
        plan["drafts"][row["id"]] = bound
        self._store_plan(c, ctx, order, plan)

    def validate(self, c, ctx, row, before, source=None):
        entity = row["entity"]
        if entity == ORDER:
            if row.get("currency") != "CNY" or Decimal(row.get("fx_rate") or "0") != 1:
                issue("currency", "currency", "当前销售履约支持人民币本币订单且汇率须为 1")
            if any(Decimal(l["qty"]) <= 0 or Decimal(l["price"]) < 0 for l in row["lines"]):
                issue("lines", "quantity", "数量必须大于零且单价不得为负")
        elif entity == DELIVERY:
            if not before and not any(l == {"entity": ORDER, "id": row["sales_order"], "relation": "source"}
                                      for l in row["links"]):
                conflict("SOURCE_LOCKED", "请从已审批的销售订单生成发货单")
            order = source or self._source(c, ctx, ORDER, row["sales_order"])
            if order["entity"] != ORDER or order["id"] != row["sales_order"] or order["company_id"] != ctx.company_id:
                conflict("SOURCE_LOCKED", "来源订单不匹配")
            if (before and row["sales_order"] != before["sales_order"]) or row["warehouse"] != order["warehouse"]:
                conflict("SOURCE_LOCKED", "发货单不能改换订单或仓库")
            row["customer"] = order["customer"]
            self._bind(c, ctx, order, row, before)
        elif entity == RETURN:
            if before and before["delivery"] != row["delivery"]:
                conflict("SOURCE_LOCKED", "退货单不能更换原发货单")
            delivery = self._source(c, ctx, DELIVERY, row["delivery"])
            if delivery["state"] != "delivered":
                conflict("NOT_DELIVERED", "只有已签收的发货单可以办理退货")
            row["customer"] = delivery["customer"]
            row["links"] = [link(delivery, "source")]
            if not before or before["lines"] != row["lines"]:
                self._match_returns(c, ctx, row, deepcopy(delivery))

    def _order_action(self, c, ctx, row, action, reason):
        if action in {"submit", "approve"}:
            if not Decimal(row["total"]):
                issue("lines", "total", "请填写有效销售金额")
            if row.get("contract"):
                source = self._source(c, ctx, "crm.contract", row["contract"])
                if (source["state"] != "signed" or not source["start_date"] <= self.sales.today() <= source["end_date"]
                        or Decimal(source["ordered_amount"]) != Decimal(row["total"])):
                    conflict("CONTRACT_EXPIRED", "关联合同失效或占用金额不符")
            self._source(c, ctx, "mdm.warehouse", row["warehouse"], master=True)
            for item in sorted({line["item"] for line in row["lines"]}):
                self._source(c, ctx, "mdm.item", item, master=True)
            self._credit(c, ctx, row, Decimal(0), check=True)
            if action == "approve":
                if ctx.user_id in {row["created_by"], row.get("submitted_by")}:
                    raise PlatformError(403, "SOD_VIOLATION", "销售订单须由独立审核人批准")
                if row["credit_hold"]:
                    self.records._authorize(c, ctx, ORDER + ":override_credit", row)
                    row["credit_approved_by"] = ctx.user_id
                row["credit_hold"] = False
                self._credit(c, ctx, row, Decimal(row["total"]))
                self._reserve(c, ctx, row, {"holds": {l["id"]: {} for l in row["lines"]},
                                            "warehouse": row["warehouse"], "drafts": {}})
        elif action in {"cancel", "short_close", "close"}:
            if row["state"] in {"approved", "shipped", "partially_shipped"}:
                plan = self._plan(c, ctx, row)
                if action != "cancel":
                    for item in row["links"]:
                        if item["entity"] == DELIVERY and self._source(c, ctx, DELIVERY, item["id"])["state"] == "shipped":
                            conflict("DELIVERY_PENDING", "存在尚未签收的发货单")
                self._release(c, ctx, row, plan)
                self._credit(c, ctx, row, Decimal(row["shipped_amount"]) - Decimal(row["total"]))
            if action == "cancel" and row.get("contract"):
                self.sales._release(c, ctx, row, reason)
        elif action == "ship":
            self._create_delivery(c, ctx, row)
        elif action in {"hold", "release_hold"}:
            row["credit_hold"] = action == "hold"
            if action == "release_hold" and any(Decimal(l["shipped_qty"]) for l in row["lines"]):
                row["state"] = "partially_shipped"
        else:
            return False
        return True

    def _delivery_action(self, c, ctx, row, action, reason):
        order = self._source(c, ctx, ORDER, row["sales_order"])
        if action == "deliver":
            if not (reason or "").strip():
                issue("reason", "evidence_required", "请填写签收凭据编号或线下签收记录")
            row["delivered_at"] = self.sales.today()
            self.records.costs.guard_day(c, ctx, row["delivered_at"])
            return True
        plan = self._plan(c, ctx, order)
        bound = plan["drafts"].get(row["id"])
        if not bound or set(bound) != {l["id"] for l in row["lines"]}:
            conflict("RESERVATION_MISMATCH", "发货预留明细不完整")
        if action == "cancel":
            del plan["drafts"][row["id"]]
            self._store_plan(c, ctx, order, plan)
            return True
        if order["state"] not in RELEASABLE:
            conflict("SO_NOT_SHIPPABLE", "订单已冻结或关闭，不能继续出库")
        if not row.get("carrier"):
            issue("carrier", "required", "请在拣货前指定承运方")
        if row["carrier"] not in {"own", "self"} and not (row.get("tracking_no") or "").strip():
            issue("tracking_no", "required", "请在拣货前登记物流单号")
        self._source(c, ctx, "mdm.warehouse", row["warehouse"], master=True)
        self._source(c, ctx, CUSTOMER, order["customer"], master=True)
        self._free(plan)
        if action == "pick":
            return True
        if action != "ship":
            return False
        updated = deepcopy(order)
        by_id = {l["id"]: l for l in updated["lines"]}
        trace, amount = {}, Decimal(order["shipped_amount"])
        for line in row["lines"]:
            record = bound[line["id"]]
            ref = record["line"]
            original = by_id[ref]
            lot, qty = line["lot"], Decimal(line["qty"])
            held = Decimal(plan["holds"][ref][lot])
            shipped = Decimal(original["shipped_qty"])
            if (line["item"] != original["item"] or record["lot"] != lot or record["qty"] != line["qty"]
                    or not 0 < qty <= held or shipped + qty > Decimal(original["qty"])):
                conflict("RESERVATION_MISMATCH", "发货明细超过对应订单行预留")
            self._move(c, ctx, row, order, line, qty, "reserved", "outside", "销售发运", row["id"])
            plan["holds"][ref][lot] = num(held - qty)
            original["reserved_qty"] = num(Decimal(original["reserved_qty"]) - qty)
            original["shipped_qty"] = num(shipped + qty)
            delta = share(original["amount"], shipped + qty, original["qty"]) - share(
                original["amount"], shipped, original["qty"])
            trace[line["id"]] = {**record, "amount": num(delta), "item": line["item"]}
            amount += delta
        row["ship_date"] = self.sales.today()
        del plan["drafts"][row["id"]]
        self._store_plan(c, ctx, order, plan)
        self.repo.insert(c, TRACE, ctx.tenant_id, {"order": order["id"], "lines": trace}, document_id=row["id"],
                         company_id=ctx.company_id, dept_id=row["dept_id"])
        updated["shipped_amount"] = num(amount)
        complete = all(Decimal(l["qty"]) == Decimal(l["shipped_qty"]) for l in updated["lines"])
        if amount > Decimal(order["total"]) or (complete and amount != Decimal(order["total"])):
            conflict("SHIP_VALUE", "发运金额与订单金额不一致")
        updated["state"] = "shipped" if complete else "partially_shipped"
        self._save(c, ctx, order, updated, "shipment_posted", row["code"])
        return True

    def _match_returns(self, c, ctx, row, delivery):
        trace = self.repo.get(c, TRACE, ctx.tenant_id, delivery["id"], missing_ok=True)
        if not trace or trace["company_id"] != ctx.company_id or trace["order"] != delivery["sales_order"]:
            conflict("RETURN_TRACE", "无法验证原出库批次与金额")
        credit = Decimal(0)
        splits = []
        for i, line in enumerate(row["lines"]):
            if line.get("disposition") not in {"quarantine", "restock", "scrap"}:
                issue(f"lines.{i}.disposition", "required", "请选择退货处置方式")
            want = Decimal(line["qty"])
            candidates = [l for l in delivery["lines"] if l["item"] == line["item"] and
                          (not line.get("lot") or l["lot"] == line["lot"]) and Decimal(l["qty"]) > Decimal(l["returned_qty"])]
            if not candidates or want <= 0:
                conflict("OVER_RETURN", "物料或批次无可退数量")
            if len({l["lot"] for l in candidates}) > 1:
                issue(f"lines.{i}.lot", "ambiguous", "该物料涉及多个批次，请指定原发货批次并拆行填写")
            line["lot"] = candidates[0]["lot"]
            for shipped in candidates:
                prior = Decimal(shipped["returned_qty"])
                actual = min(want, Decimal(shipped["qty"]) - prior)
                origin = trace["lines"].get(shipped["id"])
                if not origin or any(origin[k] != shipped[k] for k in ("item", "qty", "lot")):
                    conflict("RETURN_TRACE", "退货来源与原发货记录不符")
                credit += share(origin["amount"], prior + actual, shipped["qty"]) - share(
                    origin["amount"], prior, shipped["qty"])
                shipped["returned_qty"] = num(prior + actual)
                splits.append({"line": line["id"], "delivery_line": shipped["id"],
                               "order_line": origin["line"], "qty": num(actual)})
                want -= actual
                if not want:
                    break
            if want:
                conflict("OVER_RETURN", "退货数量超过原发货批次剩余可退数量")
        return credit, splits

    def _receive(self, c, ctx, row):
        row["received_on"] = self.sales.today()
        self.records.costs.guard_day(c, ctx, row["received_on"])
        source = self._source(c, ctx, DELIVERY, row["delivery"])
        delivery = deepcopy(source)
        order = self._source(c, ctx, ORDER, delivery["sales_order"])
        credit, splits = self._match_returns(c, ctx, row, delivery)
        self._source(c, ctx, "mdm.warehouse", delivery["warehouse"], master=True)
        for line in row["lines"]:
            dest = {"restock": "available", "scrap": "damaged", "quarantine": "quarantine"}[line["disposition"]]
            if dest != "quarantine":
                self.records._authorize(c, ctx, "erp.stock:update")
            self._move(c, ctx, row, order, line, Decimal(line["qty"]), "outside", dest, "销售退货", delivery["id"])
        row["credit_amount"] = num(credit)
        self.repo.insert(c, "inventory.return_trace", ctx.tenant_id, {"lines": splits, "delivery": delivery["id"]},
                         document_id=row["id"], company_id=ctx.company_id, dept_id=row["dept_id"])
        delivery["links"].append(link(row, "derived"))
        self._save(c, ctx, source, delivery, "returned", row["code"])

    def apply(self, c, ctx, row, action, reason):
        with localcontext() as precision:
            precision.prec = 90
            if row["entity"] == ORDER:
                return self._order_action(c, ctx, row, action, reason)
            if row["entity"] == DELIVERY:
                return self._delivery_action(c, ctx, row, action, reason)
            if action == "approve" and ctx.user_id in {row["created_by"], row.get("submitted_by")}:
                raise PlatformError(403, "SOD_VIOLATION", "退货单须由独立审核人批准")
            if action == "complete":
                self._receive(c, ctx, row)
                return True
            return False


