"""Inventory balances and immutable, document-backed transfers in one transaction."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, localcontext
import hashlib
import json

from .contracts import PlatformError, now_iso
from .validation import decimal_text, decimal_value


BUCKETS = ("available", "reserved", "in_transit", "quarantine", "damaged")
STOCK = "inventory.stock"
MOVES = "inventory.moves"


def stock_key(company, warehouse, item, lot):
    raw = json.dumps([company, warehouse, item, lot], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


class InventoryLedger:
    def __init__(self, records):
        self.records = records
        self.repo = records.repo

    def lock_warehouse(self, c, ctx, warehouse):
        # Multi-lot purchasing and sales can visit the same lots in opposite
        # order. Take the same warehouse lock before any individual stock lock.
        self.repo.lock(c, ctx.tenant_id, "inventory:" + stock_key(ctx.company_id, warehouse, "", ""))

    def available_lots(self, c, ctx, warehouse, items):
        """Return a transaction-local FIFO snapshot, never balances for a different company."""
        self.lock_warehouse(c, ctx, warehouse)
        field = self.repo.store._json_text_field
        lots = defaultdict(list)
        # Keep SQL variable counts bounded even for a 1000-line order.
        identifiers = sorted(set(items))
        for offset in range(0, len(identifiers), 250):
            chunk = identifiers[offset:offset + 250]
            sql = f"""SELECT {field('item')} AS item, {field('lot')} AS lot,
                             {field('available')} AS available FROM platform_documents
                      WHERE tenant_id=? AND collection=? AND company_id=? AND {field('warehouse')}=?
                        AND {field('item')} IN ({','.join('?' for _ in chunk)})
                      ORDER BY created_at,id"""
            for row in c.execute(sql, (ctx.tenant_id, STOCK, ctx.company_id, warehouse, *chunk)):
                qty = Decimal(row["available"])
                if qty > 0:
                    lots[row["item"]].append({"lot": row["lot"], "qty": qty})
        return lots

    def move(self, c, ctx, *, source, receipt, line, start, end, qty, reason, reverses=None,
             sales_order_id=None, delivery_id=None):
        """Private posting primitive. Only validated effects supply these values."""
        if (qty <= 0 or start == end or start not in (*BUCKETS, "outside")
                or end not in (*BUCKETS, "outside") or not line["lot"]):
            raise PlatformError(409, "INVALID_MOVE", "库存变动的数量、批次或方向无效")
        if any(r["tenant_id"] != ctx.tenant_id or r["company_id"] != ctx.company_id
               for r in (receipt, source)):
            raise PlatformError(403, "STOCK_SCOPE", "库存变动必须属于当前公司")
        who = {"company_id": ctx.company_id, "dept_id": receipt["dept_id"]}
        dims = {"warehouse": receipt["warehouse"], "item": line["item"], "lot": line["lot"]}
        key = stock_key(ctx.company_id, **dims)
        self.lock_warehouse(c, ctx, dims["warehouse"])
        self.repo.lock(c, ctx.tenant_id, "stock:" + key)
        original = self.repo.get(c, STOCK, ctx.tenant_id, key, lock=True, missing_ok=True)
        balance = dict(original) if original else {**dims, **dict.fromkeys(BUCKETS, "0")}
        if start != "outside":
            left = Decimal(balance[start]) - qty
            if left < 0:
                raise PlatformError(409, "STOCK_INSUFFICIENT", "对应仓库、物料与批次的库存不足，无法出库或冲销")
            balance[start] = decimal_text(left)
        if end != "outside":
            balance[end] = decimal_text(decimal_value(Decimal(balance[end]) + qty))
        if original:
            self.repo.replace(c, STOCK, ctx.tenant_id, key, balance, expected_version=original["data_version"])
        else:
            self.repo.insert(c, STOCK, ctx.tenant_id, balance, document_id=key, **who)

        doc = {k: source[k] for k in ("entity", "id", "code")}
        reference = {"receipt_id": receipt["id"]}
        if sales_order_id is not None:
            if receipt["entity"] != "erp.sales_order" or receipt["id"] != sales_order_id:
                raise PlatformError(409, "MOVE_MISMATCH", "销售移动与订单不一致")
            reference = {"sales_order_id": sales_order_id}
            if delivery_id is not None:
                reference["delivery_id"] = delivery_id
        # The balance CAS is the order of movements *within this physical lot*.
        # Never use worker wall clock or randomly generated ids as FIFO order.
        facts = {**dims, "stock_id": key, "stock_version": original["data_version"] + 1 if original else 1,
                 "from": start, "to": end, "qty": decimal_text(qty),
                 "reason": reason, "at": now_iso(), "doc": doc, "actor": ctx.user_id,
                 **reference, "line_id": line["id"], "reverses": reverses}
        move = self.repo.insert(c, MOVES, ctx.tenant_id, facts, **who)
        version = source["data_version"] + 1
        self.repo.append_event(c, ctx.tenant_id, ctx.user_id, "erp.inventory.moved", move["id"],
                               {"entity": doc["entity"], "record_id": doc["id"], "version": version,
                                "move_id": move["id"], "stock_id": key, **reference,
                                "assignment_id": ctx.assignment_id},
                               source_version=version, company_id=ctx.company_id, dept_id=source["dept_id"])
        return move["id"]

    def reverse(self, c, ctx, receipt, line, move_id):
        move = self.repo.get(c, MOVES, ctx.tenant_id, move_id)
        if (move["company_id"] != ctx.company_id or move["doc"]["entity"] != "erp.receipt"
                or move["doc"]["id"] != receipt["id"] or move["line_id"] != line["id"]
                or move["warehouse"] != receipt["warehouse"] or move["item"] != line["item"]
                or move["lot"] != line["lot"] or move["from"] != "outside"):
            raise PlatformError(409, "MOVE_MISMATCH", "库存原始凭据与收货明细不符")
        if move["to"] == "available":
            self.lock_warehouse(c, ctx, receipt["warehouse"])
            field = self.repo.store._json_text_field
            spent = c.execute(f"""SELECT 1 FROM platform_documents WHERE tenant_id=? AND company_id=?
                AND collection='inventory.moves' AND {field('stock_id')}=? AND {field('from')}='reserved'
                AND {field('to')}='outside' LIMIT 1""", (ctx.tenant_id, ctx.company_id, move["stock_id"])).fetchone()
            if spent:
                from .lot_cost import reconstruct_lot
                history = reconstruct_lot(self.repo, c, ctx, receipt["warehouse"], line["item"], line["lot"])
                if (receipt["id"], line["id"]) in history.consumed:
                    raise PlatformError(409, "RECEIPT_CONSUMED", "该笔收货已发生销售出库，不能用同批次的其他收货冲抵")
        self.move(c, ctx, source=receipt, receipt=receipt, line=line, start=move["to"], end="outside",
                  qty=Decimal(move["qty"]), reason="采购收货冲销", reverses=move_id)

    def _visible(self, c, ctx, collection, entity):
        # Balances and moves cannot inherit creator ownership or a share on a
        # source document. Only the current company's inventory scope matters.
        auth = self.records.authorization
        eff = auth.effective(ctx, c=c)
        for r in self.repo.scan(c, collection, ctx.tenant_id):
            if r["company_id"] != ctx.company_id:
                continue
            if auth._visible(eff, {**r, "entity": entity, "scope": "company"}, "read", c=c):
                yield r

    def rows(self, ctx, *, moves=False, item=None, warehouse=None, lot=None, doc=None):
        with self.repo.read() as c:
            self.records._authorize(c, ctx, "erp.stock:read")
            rows = self._visible(c, ctx, MOVES if moves else STOCK, "erp.stock")
            cache = {}

            def master(entity, identifier):
                key = (entity, identifier)
                if key not in cache:
                    record = self.repo.get(c, self.records.collection(entity), ctx.tenant_id, identifier, missing_ok=True)
                    cache[key] = (self.records._project(c, ctx, self.records._definition(entity), record)
                                  if record and self.records._visible(c, ctx, record) else {})
                return cache[key]

            def matches(r):
                return ((not item or r["item"] == item) and (not warehouse or r["warehouse"] == warehouse)
                        and (not lot or r["lot"] == lot) and (not doc or r["doc"]["id"] == doc))

            selected = (r for r in rows if matches(r))
            if moves:
                from heapq import nlargest
                selected = nlargest(300, selected, key=lambda r: (r["at"], r["id"]))
            result = []
            for row in selected:
                if not moves and not any(Decimal(row[b]) for b in BUCKETS):
                    continue
                sku = master("mdm.item", row["item"])
                wh = master("mdm.warehouse", row["warehouse"])
                dto = {k: row[k] for k in ("company_id", "item", "warehouse", "lot", "updated_at")}
                dto.update(item_title=sku.get("name") or "物料", warehouse_title=wh.get("name") or "仓库")
                if moves:
                    dto.update({k: row[k] for k in ("id", "at", "from", "to", "qty", "reason", "reverses")})
                    origin = row["doc"]
                    ref = master(origin["entity"], origin["id"])
                    if doc and not ref:
                        continue
                    dto.update(reversal_of=row["reverses"], doc={
                        "entity": origin["entity"], "id": ref.get("id", ""), "code": ref.get("code", "受限单据")})
                else:
                    dto.update({k: row[k] for k in BUCKETS})
                    threshold = sku.get("safety_stock")
                    dto.update(key=row["id"], version=row["data_version"],
                               safety_stock=threshold if threshold and threshold != "***" else "0")
                result.append(dto)
            return result

    def invariants(self, ctx):
        with self.repo.read() as c, localcontext() as precision:
            precision.prec = 64
            self.records._authorize(c, ctx, "core.monitor:read")
            totals = defaultdict(lambda: dict.fromkeys(BUCKETS, Decimal(0)))
            problems = []
            count = 0
            for move in self._visible(c, ctx, MOVES, "core.monitor"):
                count += 1
                qty = Decimal(move["qty"])
                row = totals[move["stock_id"]]
                if move["from"] != "outside":
                    row[move["from"]] -= qty
                if move["to"] != "outside":
                    row[move["to"]] += qty
            checked = 0
            for row in self._visible(c, ctx, STOCK, "core.monitor"):
                checked += 1
                expected = totals.pop(row["id"], None)
                if expected is None or any(Decimal(row[b]) != expected[b] or expected[b] < 0 for b in BUCKETS):
                    problems.append({"key": row["id"], "problem": "余额为负或与库存流水不一致"})
            problems.extend({"key": key, "problem": "流水缺少对应库存余额"} for key in totals)
            return {"problems": problems, "checked_rows": checked, "moves": count}
