"""Company and role scoped, per-document aging for both subledgers."""
from datetime import date

from fastapi import Query, Request

from . import catalog
from .authorization import ReadPermissions
from .contracts import PlatformError
from .finance import cents
from .finance_ledger import _money, company_fields
from .fulfillment import CUSTOMER
from .purchase_matching import AP, PAYMENT
from .receivables import INVOICE, OPEN

BUCKETS = ("current", "days_1_30", "days_31_60", "days_61_90", "over_90")


def _party_names(records, c, scope, entity, ids):
    obj = catalog.definition(entity)
    name = next(f for f in obj["fields"] if f["key"] == "name")
    if scope.auth.field_access(scope.ctx, obj, name, eff=scope.eff) not in {"read", "write"}:
        return {}
    rows = records.repo.get_many(c, records.collection(entity), scope.ctx.tenant_id, ids)
    return {key: row["name"] for key, row in rows.items() if not row.get("deleted_at") and scope.visible(row)}


def aging(records, ctx, offset, limit, bucket, *, purchases=False):
    if bucket is not None and bucket not in BUCKETS:
        raise PlatformError(422, "INVALID_BUCKET", "账龄区间无效")
    if purchases:
        entity, counterparty, master, fallback = AP, "supplier", "mdm.supplier", "受限供应商"
        states = {"approved", "partially_paid"}
    else:
        entity, counterparty, master, fallback = INVOICE, "customer", CUSTOMER, "受限客户"
        states = OPEN
    day = date.fromisoformat(records.finance.today())
    totals = {key: {"amount": 0, "count": 0} for key in BUCKETS}
    with records.repo.read() as c:
        auth = records.authorization
        scope = ReadPermissions(auth, ctx, c)
        scope.require(entity + ":read")
        definition = catalog.definition(entity)
        fields = {"code", counterparty, "due_date", "total", "paid_amount", "open_amount", "currency"}
        for f in definition["fields"]:
            if f["key"] in fields and auth.field_access(ctx, definition, f, eff=scope.eff) not in {"read", "write"}:
                raise PlatformError(403, "AGING_FIELD", "账龄依赖的字段受限，不能展示汇总")
        # Partial visibility must never result in an inflated available balance.
        may_hold = purchases and company_fields(auth, scope.eff, PAYMENT, {"amount", "invoice", "supplier"})
        holds = records.payments._holds(c, ctx) if may_hold else {}
        reserved = 0
        results = []
        for row in records.finance.rows(c, ctx, entity):
            if row["state"] not in states or not scope.visible(row):
                continue
            days = (day - date.fromisoformat(row["due_date"])).days
            band = BUCKETS[sum(days > start for start in (0, 30, 60, 90))]
            due = cents(row["open_amount"], "open_amount")
            held = holds.get(row["id"], 0)
            if ((not purchases and row["currency"] != "CNY") or not 0 <= held <= due or due <= 0
                    or due + cents(row["paid_amount"], "paid_amount")
                    + (0 if purchases else cents(row.get("credited_amount") or "0", "credited_amount"))
                    != cents(row["total"], "total")):
                raise PlatformError(409, "AGING_INCONSISTENT", "核销和未结余额勾稽不符，请先复核子账")
            totals[band]["count"] += 1
            totals[band]["amount"] += due
            reserved += held
            if not bucket or bucket == band:
                # Do not retain document lines, workflow or parties outside this page.
                results.append((row["due_date"], row["id"], row["code"], row[counterparty], days, due, held))
        results.sort()
        page = results[offset:offset + limit]
        names = _party_names(records, c, scope, master, (r[3] for r in page))
        items = []
        for due_date, identifier, code, party, days, due, held in page:
            item = {"id": identifier, "code": code, "due_date": due_date,
                    counterparty: names.get(party, fallback), "overdue_days": max(0, days), "open_amount": _money(due)}
            if may_hold:
                item.update(reserved_amount=_money(held), available_amount=_money(due - held))
            items.append(item)
    remaining = sum(x["amount"] for x in totals.values())
    result = {"as_of": day.isoformat(), "currency": "CNY", "items": items, "total": len(results),
              "offset": offset, "limit": limit, "open_amount": _money(remaining),
              "overdue_amount": _money(sum(totals[k]["amount"] for k in BUCKETS[1:])),
              "buckets": {k: {**v, "amount": _money(v["amount"])} for k, v in totals.items()}}
    if may_hold:
        result.update(reserved_amount=_money(reserved), available_amount=_money(remaining - reserved))
    return result


def install_aging(router, services, context):
    @router.get("/finance/receivables-aging")
    def current_aging(request: Request, offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=200),
                      bucket: str | None = None):
        return aging(services.records, context(request), offset, limit, bucket)

    @router.get("/finance/payables-aging")
    def supplier_aging(request: Request, offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=200),
                       bucket: str | None = None):
        return aging(services.records, context(request), offset, limit, bucket, purchases=True)

