"""Account-scoped advance history, candidate invoices and immutable application commands."""
from __future__ import annotations

from fastapi import Query, Request

from .advance_book import position
from .advances import can_read_balances
from .ar_adjustments import original_revision, readable
from .authorization import ReadPermissions
from .contracts import PlatformError
from .customer_refunds import RECEIPT_FIELDS
from .finance import VOUCHER, cents
from .finance_ledger import _money
from .receivables import INVOICE, RECEIPT, OPEN

PATH = "/finance/receipts/{receipt_id}/allocations"


def candidates(service, ctx, receipt_id, *, offset, limit, query):
    records, repo = service.records, service.repo
    with repo.read() as c:
        receipt = records.get_in_transaction(c, ctx, RECEIPT, receipt_id, action="allocate")
        readable(records, c, ctx, receipt, RECEIPT_FIELDS)
        scope = ReadPermissions(records.authorization, ctx, c)
        scope.require(INVOICE + ":read")
        if not can_read_balances(scope, records._definition(RECEIPT), records._definition(INVOICE)):
            raise PlatformError(403, "ADJUSTMENT_FIELDS", "当前任职无法查看应收核销所需字段")
        records.refunds.deposit_proof(c, ctx, receipt)
        revision = original_revision(records, c, ctx, receipt)
        history = service.history(c, ctx, receipt)
        # A source becoming unreadable must not leave its identity discoverable
        # through history, free balance arithmetic or searches.
        invoices = repo.get_many(c, records.collection(INVOICE), ctx.tenant_id, (r["invoice_id"] for r in history))
        vouchers = repo.get_many(c, records.collection(VOUCHER), ctx.tenant_id, (r["voucher_id"] for r in history))
        entries = []
        may_reverse = scope.visible(receipt, "reverse")
        for row in reversed(history):
            invoice, voucher = invoices.get(row["invoice_id"]), vouchers[row["voucher_id"]]
            if not invoice or not scope.visible(invoice) or invoice["company_id"] != ctx.company_id:
                raise PlatformError(403, "ADJUSTMENT_FIELDS", "核销记录包含当前任职不可见的来源")
            result = {key: row[key] for key in ("id", "code", "invoice_id", "amount", "settled_date",
                                                  "state", "reverse_of", "reason")}
            mutable = voucher["state"] in {"draft", "rejected", "withdrawn"}
            result.update(version=row["data_version"], invoice_code=invoice["code"], invoice_version=invoice["data_version"],
                          can_withdraw=row["state"] == "pending" and mutable
                          and (row["owner_id"] == ctx.user_id or may_reverse))
            if scope.visible(voucher):
                result.update(voucher_id=voucher["id"], voucher_state=voucher["state"])
                if (row["state"] == "pending" and voucher["state"] == "approved"
                        and ctx.user_id != row["requested_by"] and may_reverse and scope.visible(voucher, "cancel")):
                    result.update(can_withdraw=True, approved_voucher_version=voucher["data_version"])
            if row["state"] == "withdrawn":
                result.update(withdrawn_reason=row["withdrawn_reason"], withdrawn_at=row["withdrawn_at"])
            if row["state"] == "posted" and not row["reverse_of"]:
                result["reversible"] = _money(service.reversible(c, ctx, receipt, invoice, history, row["id"]))
            entries.append(result)

        day = records.finance.today()
        term = query.strip().casefold()
        page, total = [], 0
        for inv in repo.customer_invoices(c, ctx.tenant_id, ctx.company_id, receipt["customer"]):
            if (inv["state"] not in OPEN or inv["currency"] != receipt["currency"] or inv["invoice_date"] > day
                    or term not in inv["code"].casefold() or not scope.visible(inv)):
                continue
            if offset <= total < offset + limit:
                pending = position(service.history(c, ctx, inv)).held
                available = cents(inv["open_amount"], "open_amount") - pending
                if available < 0:
                    raise PlatformError(409, "ADVANCE_HELD", "应收单在途核销超过可用余额")
                data = {key: inv[key] for key in ("id", "code", "open_amount", "invoice_date", "due_date")}
                data.update(version=inv["data_version"], reserved=_money(pending), available=_money(available))
                try:
                    target = original_revision(records, c, ctx, inv)
                    service.ensure_chart(c, ctx, revision, target)
                except PlatformError as exc:
                    if exc.code not in {"ORIGINAL_NOT_POSTED", "ADVANCE_ACCOUNTS"}:
                        raise
                    data["blocked"] = exc.message
                page.append(data)
            total += 1
        return {**service.balance(c, ctx, receipt, history), "version": receipt["data_version"],
                "settled_date": day, "items": entries, "invoices": page, "total": total,
                "offset": offset, "limit": limit, "query": query}


def install_advances(router, services, context):
    service = services.records.advances

    @router.get(PATH)
    def customer_allocations(request: Request, receipt_id: str, limit: int = Query(20, ge=1, le=100),
                             offset: int = Query(0, ge=0), q: str = Query("", max_length=160)):
        return candidates(service, context(request), receipt_id, limit=limit, offset=offset, query=q)

    @router.post(PATH)
    def allocate_deposit(request: Request, receipt_id: str, body: dict):
        return service.command(context(request), receipt_id, body, request.headers.get("Idempotency-Key"))

    @router.post(PATH + "/{application_id}/withdraw")
    def withdraw_allocation(request: Request, receipt_id: str, application_id: str, body: dict):
        return service.command(context(request), receipt_id, body, request.headers.get("Idempotency-Key"),
                               withdraw=application_id)

    @router.post(PATH + "/{application_id}/reverse")
    def correct_allocation(request: Request, receipt_id: str, application_id: str, body: dict):
        return service.command(context(request), receipt_id, body, request.headers.get("Idempotency-Key"),
                               reverse=application_id)

