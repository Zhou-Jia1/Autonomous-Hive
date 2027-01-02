"""Reconstruct signed delivery and physical return costs without side effects."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

from .contracts import PlatformError
from .finance import JOURNALS, VOUCHER, cents
from .finance_ledger import _money, verify_journal
from .fulfillment import DELIVERY, RETURN, TRACE, conflict, num
from .lot_cost import Piece, reconstruct_lot
from .persistence import stable_id
from .purchase_matching import ACTIVE_AP, AP, applied


def _require(ok):
    if not ok:
        conflict("COST_TRACE", "签收、退货或已过账采购凭证与原始耗用不符，请先核对相关单据")


def _posted_costs(gl, c, ctx, period):
    """Cost of each receipt line, split by original inventory account and dimension.

    Only net input amount on a posted AP voucher counts. A later accounting
    period cannot retroactively supply cost to a period already being closed.
    """
    posting = gl.records.payables.posting
    book = defaultdict(list)
    for inv in gl.rows(c, ctx, AP):
        if inv["state"] not in ACTIVE_AP or inv["invoice_date"][:7] > period:
            continue
        parts = applied(gl.repo, c, ctx, inv)
        ids = [r["id"] for r in inv["links"] if r["entity"] == VOUCHER and r["relation"] == "derived"]
        _require(len(ids) == 1)
        voucher = gl.repo.get(c, gl.records.collection(VOUCHER), ctx.tenant_id, ids[0], missing_ok=True)
        _require(voucher and not voucher.get("deleted_at") and voucher["company_id"] == ctx.company_id)
        if voucher["state"] != "posted":
            continue
        binding = posting.verify(c, ctx, voucher)
        _require(binding["entity"] == AP and binding["source_id"] == inv["id"]
                 and voucher["source"] == "ap" and voucher["date"] == inv["invoice_date"])
        verify_journal(gl.repo.get(c, JOURNALS, ctx.tenant_id, voucher["id"], missing_ok=True), voucher)
        rule = gl.repo.get(c, posting.revision_collection, ctx.tenant_id,
                           stable_id(ctx.company_id, binding["rule_version"]), missing_ok=True)
        _require(rule and rule["company_id"] == ctx.company_id and rule["data_version"] == 1 and rule["enabled"])
        inventory = rule["accounts"]["inventory"]
        lines = [l for l in voucher["lines"] if l["account"] == inventory]
        _require(len(lines) == 1 and cents(lines[0]["debit"], "debit") == cents(inv["amount"], "amount")
                 and not cents(lines[0]["credit"], "credit") and lines[0].get("aux_supplier") in (None, inv["supplier"]))
        billed = {r["id"]: r for r in inv["lines"]}
        offset = defaultdict(Decimal)
        distributed = 0
        for part in parts:
            line = billed.get(part["line"])
            qty = Decimal(part["qty"])
            _require(line and qty > 0)
            start = offset[line["id"]]
            offset[line["id"]] += qty
            slice_ = Piece(part["receipt"], part["receipt_line"], start, start + qty, Decimal(line["qty"]))
            _require(slice_.end <= slice_.accepted)
            value = slice_.value(cents(line["amount"], "amount"))
            distributed += value
            book[slice_.receipt, slice_.line].append((inv["id"], voucher["id"], inventory,
                lines[0].get("aux_supplier"), line["item"], qty, value))
        _require(distributed == cents(inv["amount"], "amount") and
                 all(offset[k] == Decimal(v["qty"]) for k, v in billed.items()))
    return book


def _date(source, trace):
    if source["entity"] == DELIVERY:
        return source["delivered_at"]
    if source.get("received_on"):
        return source["received_on"]
    # Older rows use the immutable return intake creation instant, not the
    # latest update (which can belong to a different accounting month).
    _require(trace is not None)
    return datetime.fromisoformat(trace["created_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()


def _sources(gl, c, ctx, period):
    for entity, states in ((DELIVERY, {"delivered"}), (RETURN, {"completed", "closed"})):
        for row in gl.rows(c, ctx, entity):
            if row["state"] not in states:
                continue
            trace = gl.repo.get(c, TRACE if entity == DELIVERY else "inventory.return_trace",
                                ctx.tenant_id, row["id"], missing_ok=True)
            day = _date(row, trace)
            if day[:7] != period:
                continue
            _require(trace and trace["company_id"] == ctx.company_id and trace["data_version"] == 1)
            if entity == DELIVERY:
                _require(trace["order"] == row["sales_order"] and set(trace["lines"]) == {r["id"] for r in row["lines"]})
                for line in row["lines"]:
                    _require(all(line[k] == trace["lines"][line["id"]][k] for k in ("item", "lot", "qty")))
                warehouse = row["warehouse"]
            else:
                _require(trace["delivery"] == row["delivery"])
                original = gl.repo.get(c, gl.records.collection(DELIVERY), ctx.tenant_id, row["delivery"], missing_ok=True)
                _require(original and original["company_id"] == ctx.company_id and original["state"] == "delivered"
                         and original["delivered_at"] <= day and not original.get("deleted_at"))
                warehouse = original["warehouse"]
            yield row, warehouse, day


def _fragments(row, line, ledger):
    key = row["id"], line["id"]
    if row["entity"] == DELIVERY:
        pieces = ledger.exits.get(key)
        kind = "sale"
    else:
        back = ledger.intakes.get(key)
        _require(back and back[0] == {"restock": "available", "quarantine": "quarantine",
                                     "scrap": "damaged"}.get(line["disposition"]))
        kind = "loss" if back[0] == "damaged" else "return"
        pieces = back[1]
    _require(pieces and sum(p.qty for p in pieces) == Decimal(line["qty"]))
    return kind, pieces


def _value(book, item, piece):
    # Within one accepted intake we can have several AP invoices. Distribute
    # each original account's cumulative cost, not an averaged sale price.
    values = book.get((piece.receipt, piece.line), [])
    prices = defaultdict(int)
    assigned = Decimal(0)
    basis = []
    for invoice, voucher, account, supplier, sku, qty, net in values:
        _require(sku == item)
        assigned += qty
        prices[account, supplier] += net
        basis.append((invoice, voucher, account, supplier or "", num(qty), net))
    _require(assigned <= piece.accepted)
    if assigned < piece.accepted:
        conflict("UNPRICED_STOCK", "来源收货尚未足额开票并过账，请先核对采购发票及凭证")
    amounts = [(a, s, piece.value(total)) for (a, s), total in prices.items()]
    return amounts, sorted(basis)


def project(gl, c, ctx, period):
    with localcontext() as precision:
        precision.prec = 100
        return _project(gl, c, ctx, period)


def _project(gl, c, ctx, period):
    book, lots = _posted_costs(gl, c, ctx, period), {}
    entries, evidence, inventory, ap_ids, origins = [], [], defaultdict(int), set(), {}
    sold = restored = loss = 0
    for row, warehouse, day in sorted(_sources(gl, c, ctx, period), key=lambda v: (v[2], v[0]["id"])):
        event = {"entity": row["entity"], "id": row["id"], "code": row["code"], "date": day}
        facts, changes, totals, source_lines = [], defaultdict(int), defaultdict(int), []
        try:
            for line in row["lines"]:
                coord = warehouse, line["item"], line["lot"]
                if coord not in lots:
                    lots[coord] = reconstruct_lot(gl.repo, c, ctx, *coord)
                kind, pieces = _fragments(row, line, lots[coord])
                for piece in pieces:
                    amounts, basis = _value(book, line["item"], piece)
                    facts.append([line["id"], coord, kind, piece.receipt, piece.line, num(piece.begin),
                                  num(piece.end), num(piece.accepted), basis])
                    ap_ids.update(v[0] for v in basis)
                    delta = sum(value for _, _, value in amounts)
                    source_lines.append({"receipt": piece.receipt, "lot": line["lot"], "qty": num(piece.qty),
                                         "cost": _money(delta if kind == "sale" else -delta), "kind": kind,
                                         "documents": sorted({(v[0], v[1]) for v in basis})})
                    for account, supplier, value in amounts:
                        totals[kind] += value
                        if kind != "loss":
                            changes[account, supplier] += value if kind == "return" else -value
        except PlatformError as error:
            if error.code not in {"UNPRICED_STOCK", "LEGACY_STOCK", "UNKNOWN_COST_MOVE"}:
                raise
            entries.append({**event, "amount": None, "reason": error.message, "status": error.code})
            continue
        for key, delta in changes.items():
            inventory[key] += delta
        sold += totals["sale"]
        restored += totals["return"]
        loss += totals["loss"]
        signed = totals["sale"] - totals["return"] - totals["loss"]
        entries.append({**event, "amount": _money(signed), "status": "valued", "reason": None})
        evidence.append((event, facts))
        origins[row["entity"], row["id"]] = source_lines
    _require(sum(inventory.values()) + sold - restored == 0)
    pending = sum(e["status"] != "valued" for e in entries)
    summary = {"period": period, "total": len(entries), "unvalued": pending,
               "delivered_cost": _money(sold), "returned_cost": _money(restored + loss),
               "disposal_loss": _money(loss), "net_cost": _money(sold - restored - loss) if not pending else None}
    return {"digest": stable_id("fifo-v1", evidence, entries), "ap_ids": sorted(ap_ids),
            "entries": entries, "summary": summary, "origins": origins, "cost": sold - restored - loss, "loss": loss,
            "inventory": [(k[0], k[1], value) for k, value in sorted(
                inventory.items(), key=lambda v: (v[0][0], v[0][1] or "")) if value]}


