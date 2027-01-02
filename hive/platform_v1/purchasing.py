"""Purchase orders, receipt posting, physical inventory and incoming inspection.

No nested commits or privileged client payloads. Only the posting paths below
create inventory movements, allocation facts and receipt-backed inspections.
"""
from __future__ import annotations

import copy
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP, localcontext
import unicodedata

from .contracts import PlatformError
from .inventory import InventoryLedger
from .validation import decimal_text, decimal_value, issue, validate_required


PR = "erp.purchase_request"
PO = "erp.purchase_order"
GR = "erp.receipt"
QC = "mes.inspection"
ALLOCATIONS = "inventory.allocations"
ORDER_ALLOCATIONS = "procurement.allocations"
OPEN = {"approved", "confirmed", "partially_received"}


def link(row, relation):
    return {"entity": row["entity"], "id": row["id"], "relation": relation}


def number(value):
    return decimal_text(decimal_value(value))


def conflict(code, text):
    raise PlatformError(409, code, text)


def _allocate(po, lines):
    """Fill normal order capacities first, then each line's cumulative 2% tolerance.

    Allocation keys are server-owned immutable line IDs, so split deliveries,
    repeated SKUs, different prices and reordered drafts cannot mix sources.
    """
    remaining = {p["id"]: Decimal(p["qty"]) - Decimal(p["received_qty"]) for p in po["lines"]}
    output = {}
    for line in lines:
        wanted = Decimal(line["qty"])
        good = wanted - Decimal(line.get("damaged_qty") or "0")
        matched = [p for p in po["lines"] if p["item"] == line["item"]]
        if not matched:
            issue("lines", "item_mismatch", "收货物料不在订单中")
        splits = []
        for tolerance in (False, True):
            for p in matched:
                if not wanted:
                    break
                extra = ((Decimal(p["qty"]) * Decimal("0.02")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                         if tolerance else Decimal(0))
                take = min(wanted, remaining[p["id"]] + extra)
                if take <= 0:
                    continue
                accepted = min(take, good)
                splits.append({"source": p["id"], "qty": number(take), "good": number(accepted),
                               "unit_price": p["price"]})
                good -= accepted
                remaining[p["id"]] -= take
                wanted -= take
        if wanted:
            conflict("OVER_RECEIPT", "累计实收超出订单明细的 2% 容差")
        output[line["id"]] = {"splits": splits, "moves": [], "inspection": None}
    return output


def _adjust(po, allocation, *, received=False, accepted=Decimal(0), reverse=False):
    order_lines = {p["id"]: p for p in po["lines"]}
    for split in allocation["splits"]:
        p = order_lines[split["source"]]
        delta = min(Decimal(split["good"]), accepted)
        accepted -= delta
        sign = -1 if reverse else 1
        if received:
            p["received_qty"] = number(Decimal(p["received_qty"]) + sign * Decimal(split["qty"]))
        p["accepted_qty"] = number(Decimal(p["accepted_qty"]) + sign * delta)
        if not (Decimal(p["invoiced_qty"]) <= Decimal(p["accepted_qty"]) <= Decimal(p["received_qty"])):
            conflict("DOWNSTREAM_QUANTITY", "已收、合格或已开票数量不允许本次调整")
    if accepted:
        conflict("ALLOCATION_MISMATCH", "合格数量超过对应收货明细")


class Purchasing:
    entities = frozenset({PR, PO, GR, QC})

    @staticmethod
    def destination(entity, action):
        return {(PR, "to_order"): PO, (PO, "receive"): GR}.get((entity, action))

    def __init__(self, records):
        self.records = records
        self.repo = records.repo
        self.ledger = InventoryLedger(records)

    def _source(self, c, ctx, entity, identifier, *, master=False):
        row = self.repo.get(c, self.records.collection(entity), ctx.tenant_id, identifier,
                            lock=True, missing_ok=True)
        if (not row or row.get("deleted_at") or (row["company_id"] != ctx.company_id
                                                and row["scope"] != "tenant")):
            conflict("SOURCE_UNAVAILABLE", "来源单据不存在或与当前组织不一致")
        if master and row["state"] != "active":
            conflict("MASTER_INACTIVE", "关联主数据已停用或冻结")
        return row

    def _active(self, c, ctx, po):
        supplier = self._source(c, ctx, "mdm.supplier", po["supplier"], master=True)
        if supplier.get("qualified_until") and supplier["qualified_until"] < po["order_date"]:
            conflict("SUPPLIER_EXPIRED", "供应商资质已于下单日前过期")
        self._source(c, ctx, "mdm.warehouse", po["warehouse"], master=True)
        return {i: self._source(c, ctx, "mdm.item", i, master=True)
                for i in sorted({p["item"] for p in po["lines"]})}

    @staticmethod
    def check_delete(row):
        if row["entity"] == QC and row.get("receipt"):
            conflict("SOURCE_LOCKED", "收货派生的检验单仅能随原收货单冲销")
        if row["entity"] == PO and row.get("purchase_request"):
            conflict("SOURCE_LOCKED", "请作废关联采购订单，以便退回申请数量")

    def validate(self, c, ctx, row, before):
        entity = row["entity"]
        if entity not in self.entities:
            return
        if row["company_id"] != ctx.company_id:
            raise PlatformError(403, "COMPANY_MISMATCH", "请切换至单据所属公司操作")
        if entity == PO:
            if row["expected_date"] < row["order_date"]:
                issue("expected_date", "date_order", "预计到货日不能早于下单日")
            if not row.get("currency") or not row.get("fx_rate") or Decimal(row["fx_rate"]) <= 0:
                issue("fx_rate", "currency", "请设置有效币种与正数汇率")
            if row["currency"] == "CNY" and Decimal(row["fx_rate"]) != 1:
                issue("fx_rate", "local_currency", "人民币订单汇率应为 1")
            if row.get("purchase_request") or (before and before.get("purchase_request")):
                source = {"entity": PR, "id": row.get("purchase_request"), "relation": "source"}
                if source not in row["links"]:
                    conflict("SOURCE_LOCKED", "请由已批准的采购申请生成订单，不可手填或改写来源")
                if before:
                    def allocations(order):
                        return {p["id"]: (p["item"], p["qty"]) for p in order["lines"]}
                    if row["supplier"] != before["supplier"] or allocations(row) != allocations(before):
                        conflict("SOURCE_LOCKED", "改换供应商、物料或数量前需先作废原单释放申请占用")
        elif entity == GR:
            if before and row["purchase_order"] != before["purchase_order"]:
                issue("purchase_order", "source_locked", "收货单来源订单不可更改")
            po = self._source(c, ctx, PO, row["purchase_order"])
            if row["warehouse"] != po["warehouse"]:
                issue("warehouse", "source_mismatch", "收货仓库必须与订单一致")
            if row["receipt_date"] < po["order_date"]:
                issue("receipt_date", "date_order", "收货日期不能早于下单日期")
            if not before and po["state"] not in OPEN:
                conflict("PO_NOT_RECEIVABLE", "采购订单不在可收货状态")
            row["supplier"] = po["supplier"]
            if not before:
                row["links"] = [link(po, "source")]
            items = {p["item"] for p in po["lines"]}
            for i, line in enumerate(row["lines"]):
                if line["item"] not in items:
                    issue(f"lines.{i}.item", "source_mismatch", "物料不在采购订单中")
                if Decimal(line.get("damaged_qty") or "0") > Decimal(line["qty"]):
                    issue(f"lines.{i}.damaged_qty", "damaged_qty", "破损数量不能大于实收数量")
        elif row.get("receipt") or (before and before.get("receipt")):
            if not before or any(before.get(k) != row.get(k) for k in
                                 ("type", "receipt", "item", "lot", "warehouse", "work_order", "qty", "inspector")):
                conflict("SOURCE_LOCKED", "收货检验的来源、批次、送检数量与检验员由系统维护")
            if before.get("inspector") and before["inspector"] != ctx.user_id:
                raise PlatformError(403, "INSPECTOR_MISMATCH", "只能由接手的检验员录入结果")
            if before["state"] == "pending" and any(before.get(k) != row.get(k) for k in
                                                      ("accepted_qty", "rejected_qty", "result", "defects")):
                conflict("INSPECTION_NOT_STARTED", "请先开始检验，再录入结果")

    def apply(self, c, ctx, row, transition, reason, *, warehouse=None):
        entity, action = row["entity"], transition["action"]
        if entity not in self.entities:
            return False
        with localcontext() as precision:
            precision.prec = 80
            if entity == PR:
                if action == "approve" and ctx.user_id in {row["created_by"], row.get("submitted_by")}:
                    raise PlatformError(403, "SOD_VIOLATION", "采购申请不得由制单人或提交人自行批准")
                if action == "to_order":
                    self._orders(c, ctx, row, warehouse)
                    return True
                if action == "close":
                    for ref in row["links"]:
                        if (ref["entity"] == PO and self._source(c, ctx, PO, ref["id"])["state"]
                                not in {"closed", "cancelled"}):
                            conflict("ORDERS_OPEN", "关联采购订单尚未全部关闭或作废")
                    return True
            if entity == PO:
                if action in {"submit", "approve", "confirm", "receive"}:
                    self._active(c, ctx, row)
                if action == "approve" and ctx.user_id in {row["created_by"], row.get("submitted_by")}:
                    raise PlatformError(403, "SOD_VIOLATION", "采购订单不得由制单人或提交人自行批准")
                if action == "cancel" and any(Decimal(p["received_qty"]) for p in row["lines"]):
                    conflict("HAS_RECEIPTS", "已收货的订单不能直接作废")
                if action == "cancel" and row.get("purchase_request"):
                    self._release(c, ctx, row, reason)
                if action == "receive":
                    self._derive_receipt(c, ctx, row)
                if action in {"close", "short_close"}:
                    self._check_close(c, ctx, row)
                return action in {"approve", "confirm", "cancel", "receive", "close", "short_close"}
            if entity == GR and action in {"post", "reverse"}:
                self._post(c, ctx, row, reverse=action == "reverse", reason=reason)
                return True
            if entity == QC and row.get("receipt"):
                if action == "cancel":
                    self.check_delete(row)
                if action == "start":
                    row["inspector"] = ctx.user_id
                    return True
                if action == "record":
                    self._complete(c, ctx, row)
                    return True
                conflict("DOMAIN_EFFECT_UNAVAILABLE", "来料让步审批与退货流程尚未打通")
            if transition.get("effect") == "qc.complete":
                conflict("DOMAIN_EFFECT_UNAVAILABLE", "仅支持收货派生的来料检验")
        return False

    def _orders(self, c, ctx, request, warehouse):
        if warehouse is None:
            available = [w["id"] for w in self.repo.scan(c, "records.mdm.warehouse", ctx.tenant_id)
                         if w["company_id"] == ctx.company_id and w["state"] == "active"
                         and w.get("type") == "raw" and self.records._visible(c, ctx, w)]
            if len(available) != 1:
                issue("warehouse", "choose_warehouse", "请为本次采购选择一个已启用的收货仓库")
            warehouse = available[0]
        elif not isinstance(warehouse, str) or not warehouse.strip():
            issue("warehouse", "invalid", "收货仓库标识无效")
        grouped = {}
        for line in request["lines"]:
            qty = Decimal(line["qty"]) - Decimal(line["ordered_qty"])
            if qty <= 0:
                continue
            item = self._source(c, ctx, "mdm.item", line["item"], master=True)
            supplier = line.get("supplier") or item.get("default_supplier")
            if not supplier:
                conflict("SUPPLIER_REQUIRED", "存在没有建议供应商、物料也没有默认供应商的申请明细")
            grouped.setdefault(supplier, []).append((line, qty))
        if not grouped:
            conflict("NOTHING_TO_ORDER", "采购申请已全部转单")
        for supplier, entries in grouped.items():
            lines = [{"item": p["item"], "qty": number(qty), "price": p["est_price"]} for p, qty in entries]
            order = self.records._create_in_transaction(c, ctx, self.records._definition(PO),
                {"purchase_request": request["id"], "supplier": supplier, "warehouse": warehouse,
                 "expected_date": request["need_date"], "lines": lines}, source=request)
            facts = []
            for (p, qty), generated in zip(entries, order["lines"], strict=True):
                p["ordered_qty"] = number(Decimal(p["ordered_qty"]) + qty)
                facts.append({"request_line": p["id"], "order_line": generated["id"], "qty": number(qty)})
            self.repo.insert(c, ORDER_ALLOCATIONS, ctx.tenant_id, {"request_id": request["id"], "lines": facts},
                             document_id=order["id"], company_id=ctx.company_id, dept_id=order["dept_id"])
            request["links"].append(link(order, "derived"))
        request["state"] = "completed"

    def _release(self, c, ctx, po, reason):
        original = self._source(c, ctx, PR, po["purchase_request"])
        allocation = self.repo.get(c, ORDER_ALLOCATIONS, ctx.tenant_id, po["id"])
        if allocation["request_id"] != original["id"] or original["state"] not in {"completed", "approved"}:
            conflict("SOURCE_LOCKED", "关联申请不可释放或来源不一致")
        request = copy.deepcopy(original)
        indexed = {p["id"]: p for p in request["lines"]}
        for f in allocation["lines"]:
            line = indexed.get(f["request_line"])
            if not line or Decimal(line["ordered_qty"]) < Decimal(f["qty"]):
                conflict("ALLOCATION_MISMATCH", "申请剩余占用与订单来源明细不符")
            line["ordered_qty"] = number(Decimal(line["ordered_qty"]) - Decimal(f["qty"]))
        request["state"] = "approved"
        self.records._save(c, ctx, self.records._definition(PR), request, "order_cancelled", original, reason=reason)

    def _receipts(self, c, ctx, po):
        return (r for r in self.repo.scan(c, self.records.collection(GR), ctx.tenant_id)
                if r["company_id"] == ctx.company_id and r["purchase_order"] == po["id"] and not r.get("deleted_at"))

    def _derive_receipt(self, c, ctx, po):
        if any(r["state"] == "draft" for r in self._receipts(c, ctx, po)):
            conflict("OPEN_RECEIPT", "已有待过账的收货草稿，请先处理")
        lines = [{"item": p["item"], "qty": number(Decimal(p["qty"]) - Decimal(p["received_qty"]))}
                 for p in po["lines"] if Decimal(p["qty"]) > Decimal(p["received_qty"])]
        if not lines:
            conflict("NOTHING_TO_RECEIVE", "采购订单已全部收货")
        receipt = self.records._create_in_transaction(c, ctx, self.records._definition(GR),
            {"purchase_order": po["id"], "warehouse": po["warehouse"], "lines": lines}, source=po)
        po["links"].append(link(receipt, "derived"))

    def _check_close(self, c, ctx, po):
        for receipt in self._receipts(c, ctx, po):
            if receipt["state"] == "draft":
                conflict("OPEN_RECEIPT", "请先处理未过账收货草稿")
            if receipt["state"] == "posted":
                for relation in receipt["links"]:
                    if (relation["entity"] == QC and
                            self._source(c, ctx, QC, relation["id"])["state"] != "completed"):
                        conflict("QC_PENDING", "收货检验尚未完成")

    def _derive(self, c, ctx, source, entity, values):
        # Only trusted, fixed fields from posted source facts reach this path.
        # Receiving staff never receive permission to write arbitrary MES data.
        definition = self.records._definition(entity)
        derived = self.records._new_record(c, ctx, definition)
        derived.update(values, links=[link(source, "source")])
        validate_required(definition, derived, today=derived.get("receipt_date", ""))
        saved = self.records._save(c, ctx, definition, derived, "created")
        source["links"].append(link(saved, "derived"))
        return saved

    def _post(self, c, ctx, receipt, *, reverse, reason):
        old = self._source(c, ctx, PO, receipt["purchase_order"])
        self.records._authorize(c, ctx, PO + ":read", old)
        po = copy.deepcopy(old)
        if reverse:
            if po["state"] not in {"received", "partially_received"}:
                conflict("PO_NOT_REVERSIBLE", "采购订单已关闭或不在可冲销状态")
            self._reverse(c, ctx, receipt, po, reason)
        else:
            if po["state"] not in OPEN:
                conflict("PO_NOT_RECEIVABLE", "当前采购订单不允许收货")
            self._receive(c, ctx, receipt, po)
            if link(receipt, "derived") not in po["links"]:
                po["links"].append(link(receipt, "derived"))
        if all(Decimal(p["received_qty"]) >= Decimal(p["qty"]) for p in po["lines"]):
            po["state"] = "received"
        elif any(Decimal(p["received_qty"]) for p in po["lines"]):
            po["state"] = "partially_received"
        else:
            po["state"] = "approved"
        action = "receipt_reversed" if reverse else "receipt_posted"
        self.records._save(c, ctx, self.records._definition(PO), po, action, old, reason=reason)

    def _receive(self, c, ctx, receipt, po):
        masters = self._active(c, ctx, po)
        note = receipt.get("delivery_note")
        if note:
            def norm(text):
                return unicodedata.normalize("NFKC", text or "").strip().casefold()
            for r in self.repo.scan(c, self.records.collection(GR), ctx.tenant_id):
                if (r["state"] == "posted" and r["company_id"] == ctx.company_id and
                        r["supplier"] == po["supplier"] and norm(r.get("delivery_note")) == norm(note)):
                    conflict("DUPLICATE_DELIVERY", "该供应商送货单已过账")
        allocations = _allocate(po, receipt["lines"])
        for idx, line in enumerate(receipt["lines"], start=1):
            line["lot"] = (line.get("lot") or "").strip() or f"{receipt['code']}-{idx:04d}"
            item = masters[line["item"]]
            damaged = Decimal(line.get("damaged_qty") or "0")
            good = Decimal(line["qty"]) - damaged
            slot = allocations[line["id"]]
            check = good > 0 and item["type"] in {"raw", "spare"} and item.get("inspect_on_receipt") is not False
            for qty, bucket, desc in ((good, "quarantine" if check else "available", "采购收货待检" if check else "采购入库"),
                                      (damaged, "damaged", "收货破损")):
                if qty:
                    slot["moves"].append(self.ledger.move(c, ctx, source=receipt, receipt=receipt,
                        line=line, start="outside", end=bucket, qty=qty, reason=desc))
            if check:
                qc = self._derive(c, ctx, receipt, QC, {
                    "type": "incoming", "item": line["item"], "lot": line["lot"], "receipt": receipt["id"],
                    "warehouse": receipt["warehouse"], "qty": number(good), "accepted_qty": "0", "rejected_qty": "0",
                    "sample_size": min(20, int((good / 10).to_integral_value(rounding=ROUND_CEILING)))})
                slot["inspection"] = qc["id"]
            _adjust(po, slot, received=True, accepted=Decimal(0) if check else good)
        self.repo.insert(c, ALLOCATIONS, ctx.tenant_id, {"purchase_order": po["id"], "lines": allocations,
            "currency": po["currency"], "fx_rate": po["fx_rate"]}, document_id=receipt["id"],
            company_id=ctx.company_id, dept_id=receipt["dept_id"])

    def _reverse(self, c, ctx, receipt, po, reason):
        self.records.payables.check_receipt_reversal(c, ctx, receipt)
        trace = self.repo.get(c, ALLOCATIONS, ctx.tenant_id, receipt["id"])
        for line in receipt["lines"]:
            slot = trace["lines"][line["id"]]
            good = Decimal(line["qty"]) - Decimal(line.get("damaged_qty") or "0")
            if slot["inspection"]:
                qc = self._source(c, ctx, QC, slot["inspection"])
                if qc["state"] != "pending":
                    conflict("INSPECTED", "检验已开始或已完成，不能直接冲销")
                self.records._save(c, ctx, self.records._definition(QC), {**qc, "state": "cancelled"},
                                   "cancel", qc, reason=reason)
                good = Decimal(0)
            for move_id in slot["moves"]:
                self.ledger.reverse(c, ctx, receipt, line, move_id)
            _adjust(po, slot, received=True, accepted=good, reverse=True)

    def _complete(self, c, ctx, qc):
        accepted, rejected = (Decimal(qc.get(k) or "0") for k in ("accepted_qty", "rejected_qty"))
        if accepted + rejected != Decimal(qc["qty"]):
            conflict("QTY_MISMATCH", "合格与不合格合计必须等于送检数")
        expected = "pass" if not rejected else ("fail" if not accepted else "partial")
        if qc.get("result") != expected:
            issue("result", "inconsistent", "判定与合格、不合格数量不一致")
        receipt = self._source(c, ctx, GR, qc["receipt"])
        if receipt["state"] != "posted":
            conflict("RECEIPT_NOT_POSTED", "收货单不在已过账状态")
        trace = self.repo.get(c, ALLOCATIONS, ctx.tenant_id, receipt["id"])
        line = next((l for l in receipt["lines"] if trace["lines"][l["id"]]["inspection"] == qc["id"]), None)
        if (not line or line["lot"] != qc["lot"] or line["item"] != qc["item"]
                or receipt["warehouse"] != qc["warehouse"]):
            conflict("ALLOCATION_MISMATCH", "检验单与原收货批次不匹配")
        old = self._source(c, ctx, PO, receipt["purchase_order"])
        po = copy.deepcopy(old)
        _adjust(po, trace["lines"][line["id"]], accepted=accepted)
        for qty, bucket, desc in ((accepted, "available", "检验合格放行"), (rejected, "damaged", "检验不合格隔离")):
            if qty:
                self.ledger.move(c, ctx, source=qc, receipt=receipt, line=line, start="quarantine",
                                 end=bucket, qty=qty, reason=desc)
        if rejected:
            self._derive(c, ctx, qc, "mes.ncr", {"inspection": qc["id"], "item": qc["item"], "lot": qc["lot"],
                "qty": number(rejected), "defect": "、".join(qc.get("defects") or []) or "来料检验不合格",
                "disposition": "return"})
        self.records._save(c, ctx, self.records._definition(PO), po, "inspection_completed", old)
