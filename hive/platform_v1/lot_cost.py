"""Physical-lot FIFO provenance, independent of posting date and sales price."""
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext

from .contracts import PlatformError
from .fulfillment import DELIVERY, ORDER, RETURN, conflict
from .inventory import BUCKETS, STOCK, stock_key
from .purchasing import GR, QC


@dataclass(frozen=True, slots=True)
class Piece:
    receipt: str
    line: str
    begin: Decimal
    end: Decimal
    accepted: Decimal

    @property
    def qty(self):
        return self.end - self.begin

    def value(self, units: int) -> int:
        """Allocate original integral cents using cumulative half-up rounding."""
        def through(position):
            n1, d1 = position.as_integer_ratio()
            n2, d2 = self.accepted.as_integer_ratio()
            numerator, denominator = n1 * d2, d1 * n2
            return (2 * units * numerator + denominator) // (2 * denominator)
        return through(self.end) - through(self.begin)


def _require(ok):
    if not ok:
        conflict("LOT_TRACE", "库存流水、批次余额或出入库来源不一致，无法确认成本")


def _take(queue, amount):
    parts = []
    while amount > 0:
        _require(queue)
        current = queue.popleft()
        if current.qty > amount:
            boundary = current.begin + amount
            queue.appendleft(replace(current, begin=boundary))
            current = replace(current, end=boundary)
        amount -= current.qty
        parts.append(current)
    return parts


class LotHistory:
    """Every physical sale consumes a FIFO interval of accepted stock.

    Internal reservations change buckets but do not remove economic units.
    Returns take the original shipment's remaining intervals, never new prices.
    """
    def __init__(self):
        self.exits = {}
        self.intakes = {}
        self.consumed = set()
        self.identities = {}
        self._returns = defaultdict(deque)
        self._queue = deque()
        self._originals = {}

    def _step(self, row, returns):
        start, end = row["from"], row["to"]
        doc, line = row["doc"]["id"], row["line_id"]
        entity, qty = row["doc"]["entity"], Decimal(row["qty"])
        _require(qty > 0 and start != end)
        if entity in {GR, QC}:
            receipt = row["receipt_id"]
            _require((entity == GR and receipt == doc) or entity == QC)
            if row.get("reverses"):
                original = self._originals.get(row["reverses"])
                _require(original and original == (receipt, line, start, qty) and end == "outside")
                if start == "available":
                    a = (receipt, line)
                    _require(a not in self.consumed)
                    self._queue.remove(Piece(*a, Decimal(0), qty, qty))
                del self._originals[row["reverses"]]
                return
            _require(start == ("outside" if entity == GR else "quarantine"))
            _require(end in {"quarantine", "damaged", "available"})
            self._originals[row["id"]] = (receipt, line, end, qty)
            if end == "available":
                _require((receipt, line) not in self.identities)
                self.identities[receipt, line] = row["id"]
                self._queue.append(Piece(receipt, line, Decimal(0), qty, qty))
            return
        if entity == ORDER:
            _require({start, end} == {"available", "reserved"})
            return
        if entity == DELIVERY:
            _require(start == "reserved" and end == "outside" and row.get("delivery_id") == doc
                     and (doc, line) not in self.exits)
            parts = _take(self._queue, qty)
            self.exits[doc, line] = parts
            self._returns[doc, line].extend(parts)
            self.consumed.update((p.receipt, p.line) for p in parts)
            return
        if entity == RETURN:
            _require(start == "outside" and end in {"available", "quarantine", "damaged"}
                     and (doc, line) not in self.intakes)
            origin = returns(doc)
            _require(origin and origin["data_version"] == 1 and origin["delivery"] == row["delivery_id"])
            parts = []
            for split in origin["lines"]:
                if split["line"] == line:
                    amount = Decimal(split["qty"])
                    _require(amount > 0)
                    parts.extend(_take(self._returns[origin["delivery"], split["delivery_line"]], amount))
            _require(sum(p.qty for p in parts) == qty)
            self.intakes[doc, line] = (end, parts)
            if end == "available":
                self._queue.extend(parts)
            return
        conflict("UNKNOWN_COST_MOVE", "批次含未接入成本核算的变动类型，须核对来源")

    @classmethod
    def reconstruct(cls, stock, rows, returns):
        # No inference from local clocks. Even if records are identical in
        # quantity, an unordered prior shipment can change the cent residual.
        with localcontext() as math:
            math.prec = 100
            history, balance = cls(), dict.fromkeys(BUCKETS, Decimal(0))
            _require(stock and stock["data_version"] == len(rows))
            if any("stock_version" not in row for row in rows):
                conflict("LEGACY_STOCK", "旧批次缺少可靠变动顺序，需先核对历史库存来源")
            for version, row in enumerate(rows, 1):
                _require(row["stock_version"] == version and row["data_version"] == 1
                         and row["stock_id"] == stock["id"] and all(
                             row[k] == stock[k] for k in ("tenant_id", "company_id", "warehouse", "item", "lot")))
                start, end, qty = row["from"], row["to"], Decimal(row["qty"])
                if start != "outside":
                    _require(start in balance and balance[start] >= qty)
                    balance[start] -= qty
                if end != "outside":
                    _require(end in balance)
                    balance[end] += qty
                history._step(row, returns)
            _require(all(Decimal(stock[k]) == v for k, v in balance.items()))
            _require(sum(p.qty for p in history._queue) == balance["available"] + balance["reserved"])
            return history


def reconstruct_lot(repo, c, ctx, warehouse, item, lot):
    key = stock_key(ctx.company_id, warehouse, item, lot)
    stock = repo.get(c, STOCK, ctx.tenant_id, key, missing_ok=True)
    field, number = repo.store._json_text_field, repo.store._json_number
    rows = [repo._document(row) for row in c.execute(
        f"""SELECT * FROM platform_documents WHERE tenant_id=? AND company_id=?
            AND collection='inventory.moves' AND {field('stock_id')}=? ORDER BY {number('stock_version')}""",
        (ctx.tenant_id, ctx.company_id, key))]
    def returns(identifier):
        result = repo.get(c, "inventory.return_trace", ctx.tenant_id, identifier, missing_ok=True)
        return result if result and result["company_id"] == ctx.company_id else None
    try:
        return LotHistory.reconstruct(stock, rows, returns)
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise PlatformError(409, "LOT_TRACE", "批次成本来源格式异常") from exc

