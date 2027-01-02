"""Read the company's posting journal, with independent reconciliation to vouchers."""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256

from .contracts import PlatformError, now_iso
from .finance import ACCOUNT, JOURNALS, PERIOD, VOUCHER, cents, check_lines, month
from .persistence import canonical_json


def _money(value):
    integer, remainder = divmod(abs(value), 100)
    return ("-" if value < 0 else "") + f"{integer}.{remainder:02d}"


def journal_data(voucher):
    # Capture immutable accounting facts, not transition state (posted -> reversed).
    facts = {key: deepcopy(voucher.get(key)) for key in (
        "date", "period", "code", "type", "source", "source_ref", "reversal_of", "lines",
        "total_debit", "total_credit", "posted_by", "posted_at", "approved_by", "created_by",
    )}
    facts["voucher_id"] = voucher["id"]
    return {**facts, "fingerprint": sha256(canonical_json(facts).encode()).hexdigest()}


def _mismatch():
    raise PlatformError(409, "LEDGER_INCONSISTENT", "凭证与过账流水不一致，已停止汇总，请先核对账簿")


def verify_journal(entry, voucher):
    if (not entry or entry["id"] != voucher["id"] or entry["data_version"] != 1
            or entry["tenant_id"] != voucher["tenant_id"] or entry["company_id"] != voucher["company_id"]
            or entry["dept_id"] != voucher["dept_id"] or entry["owner_id"] != voucher.get("posted_by")
            or any(entry.get(k) != v for k, v in journal_data(voucher).items())):
        _mismatch()
    check_lines(entry)


def _reconcile(finance, c, ctx, company, *, eff=None):
    journals = {r["id"]: r for r in finance.rows(c, ctx, JOURNALS, company)}
    posted, open_counts = {}, defaultdict(int)
    for v in finance.rows(c, ctx, VOUCHER, company):
        if v["state"] not in {"posted", "reversed"}:
            if v["state"] != "cancelled":
                open_counts[v["date"][:7]] += 1
            continue
        if eff and not finance.records.authorization.decision(eff, VOUCHER + ":read", v)["allowed"]:
            raise PlatformError(403, "LEDGER_SCOPE", "当前权限不涵盖完整账簿")
        entry = journals.pop(v["id"], None)
        verify_journal(entry, v)
        posted[v["id"]] = v
    if journals:
        _mismatch()
    for v in posted.values():
        if v["state"] == "reversed":
            opposite = posted.get(v.get("reversal_id"))
            if not opposite or opposite.get("reversal_of") != v["id"]:
                _mismatch()
        if v.get("reversal_of"):
            original = posted.get(v["reversal_of"])
            if (not original or original["state"] != "reversed" or original.get("reversal_id") != v["id"]
                    or len(v["lines"]) != len(original["lines"])):
                _mismatch()
            for reverse, line in zip(v["lines"], original["lines"], strict=True):
                expected = {**line, "id": reverse["id"], "debit": line["credit"], "credit": line["debit"]}
                if reverse != expected:
                    _mismatch()
    return posted.values(), open_counts


def close_checks(finance, c, ctx, period):
    from .sales_reconciliation import sales_control
    from .purchase_reconciliation import purchase_control
    entries, pending = _reconcile(finance, c, ctx, ctx.company_id)
    sales = sales_control(finance, c, ctx, period)
    purchases = purchase_control(finance, c, ctx, period)
    costs = finance.records.costs.control(c, ctx, period)
    bank = finance.records.bank.control(c, ctx, period)
    prior = sum(p["code"] < period and p["state"] != "closed" for p in finance.rows(c, ctx, PERIOD))
    count = 0
    debit = credit = 0
    for v in entries:
        if v["period"] == period:
            count += 1
            debit += cents(v["total_debit"], "total_debit")
            credit += cents(v["total_credit"], "total_credit")
    return {"checked_at": now_iso(), "unposted_vouchers": pending[period],
            "prior_unclosed": prior, "posted_vouchers": count,
            "debit": _money(debit), "credit": _money(credit),
            "sales": sales, "purchases": purchases, "bank": bank, "costs": costs,
            "blocking": bool(prior or pending[period] or sales["drafts"] or purchases["drafts"] or costs["blocking"]
                             or sales.get("pending_returns") or sales.get("pending_refunds") or sales.get("unmatched_refunds")
                             or sales.get("advance_pending")
                             or purchases["unverified_transfers"] or purchases["unmatched_payments"] or debit != credit)}


def company_fields(auth, eff, entity, fields):
    """Check complete company coverage for totals derived from multiple records."""
    from .authorization import matches
    from .catalog import definition

    permission = entity + ":read"
    # A snapshot cannot be recalculated against a resource-conditioned rule
    # after some of its historical source rows have changed.
    if not auth.decision(eff, permission)["allowed"] or auth._rules(eff, permission)[1]:
        return False
    entitled = False
    for row in eff["roles"]:
        role, source = row["role"], row["source"]
        if source.get("dept_id") or not any(matches(p, permission) for p in role.get("perms", [])):
            continue
        scope = role.get("scope")
        for pattern, override in role.get("scopes", {}).items():
            if matches(pattern + ":*", permission):
                scope = override
        if scope in {"tenant", "company"}:
            entitled = True
            break
    if not entitled:
        return False
    obj = definition(entity)
    configured = [*obj["fields"], *(obj.get("lines") or {}).get("fields", [])]
    return all(auth.field_access(eff["ctx"], obj, f, eff=eff) in {"read", "write"}
               for f in configured if f["key"] in fields)


def visible_checks(auth, eff, period, checks):
    """Filter a stored company-wide check using the reader's *current* rights."""
    from .receivables import INVOICE, RECEIPT

    if not isinstance(checks, dict) or period.get("company_id") != eff["ctx"].company_id:
        return None

    def may_read(entity, fields):
        return company_fields(auth, eff, entity, fields)

    if not may_read(VOUCHER, {"period", "date", "debit", "credit", "total_debit", "total_credit"}):
        return None
    result = dict(checks)
    from .sales_costs import visible_costs
    if not visible_costs(auth, eff):
        result.pop("costs", None)
    receipts = may_read(RECEIPT, {"received_date", "amount", "applied_amount", "unapplied", "refunded"})
    if not (may_read(INVOICE, {"invoice_date", "amount", "tax", "total"}) and receipts):
        result.pop("sales", None)
    if result.get("sales") and not (may_read(INVOICE, {"paid_amount", "open_amount", "customer"})
                                     and may_read(RECEIPT, {"customer", "bank_ref"})):
        result["sales"] = {k: v for k, v in result["sales"].items() if not k.startswith("advance_")}
    if result.get("sales") and not may_read("erp.sales_return", {"credit_amount", "customer"}):
        result["sales"] = {k: v for k, v in result["sales"].items() if k not in {
            "return_credit", "receivable_offset", "released_to_advance", "pending_returns", "quantity_only_returns"}}
    if not (receipts and may_read("fin.bank_statement", {"date", "amount", "direction", "matched_ref"})):
        result.pop("bank", None)
    payments = may_read("fin.payment", {"amount", "bank_txn", "invoice"})
    if not (payments and may_read("fin.ap_invoice", {"invoice_date", "amount", "tax", "total", "paid_amount"})):
        result.pop("purchases", None)
    if not payments and result.get("bank"):
        result["bank"] = {k: v for k, v in result["bank"].items() if k != "verified_expense"}
    return result


def _access(finance, c, ctx, company, detail):
    auth = finance.records.authorization
    eff = auth.effective(ctx, c=c)
    # A partial ledger gives misleading totals. Refuse it rather than removing
    # restricted lines, even if the visible subset would appear balanced.
    fields = {ACCOUNT: {"code", "type", "direction", "name"},
              VOUCHER: {"period", "account", "debit", "credit", "total_debit", "total_credit"}}
    if detail:
        fields[VOUCHER].update({"date", "code", "source_ref", "summary", "source"})
    for entity, needed in fields.items():
        sample = {"entity": entity, "tenant_id": ctx.tenant_id, "company_id": company,
                  "scope": "company", "dept_id": None}
        if not auth._visible(eff, sample, "read", c=c):
            raise PlatformError(403, "LEDGER_SCOPE", "需要本公司完整的科目与凭证读取权限")
        definition = finance.records._definition(entity)
        for field in [*definition["fields"], *definition.get("lines", {}).get("fields", [])]:
            if field["key"] in needed and auth.field_access(ctx, definition, field, eff=eff) in {"mask", "none"}:
                raise PlatformError(403, "LEDGER_FIELD", "账簿所需字段受限，无法显示汇总")
    org = finance.repo.get(c, "org_companies", ctx.tenant_id, company, missing_ok=True)
    if not org or not org.get("active", True):
        raise PlatformError(404, "NOT_FOUND", "账簿不存在或不可访问")
    return eff


def report(finance, ctx, company=None, period=None, *, account=None):
    company = company or ctx.company_id
    if not company:
        raise PlatformError(422, "COMPANY_REQUIRED", "请选择账簿所属公司")
    if period is not None:
        month(period)
    with finance.repo.read() as c:
        eff = _access(finance, c, ctx, company, account is not None)
        chart = {r["id"]: r for r in finance.rows(c, ctx, ACCOUNT, company)}
        if any(not finance.records.authorization.decision(eff, ACCOUNT + ":read", r)["allowed"]
               for r in chart.values()):
            raise PlatformError(403, "LEDGER_SCOPE", "部分科目受限，无法显示汇总")
        if account is not None and account not in chart:
            raise PlatformError(404, "NOT_FOUND", "科目不存在或不可访问")
        entries, _ = _reconcile(finance, c, ctx, company, eff=eff)
    rows, detail, sums = [], [], defaultdict(lambda: [0, 0, 0])
    for v in sorted(entries, key=lambda e: (e["date"], e["code"], e["id"])):
        if period and v["period"] > period:
            continue
        for line in v["lines"]:
            ref = line["account"]
            if ref not in chart:
                _mismatch()
            dr, cr = cents(line["debit"], "debit"), cents(line["credit"], "credit")
            if period and v["period"] < period:
                sums[ref][0] += dr - cr
                continue
            sums[ref][1] += dr
            sums[ref][2] += cr
            if ref == account:
                detail.append({"date": v["date"], "voucher": v["code"], "voucher_id": v["id"],
                               "summary": line["summary"], "debit": _money(dr), "credit": _money(cr),
                               "source": v.get("source_ref") or v.get("source")})
    if account is not None:
        return detail
    balances, movement = defaultdict(int), defaultdict(int)
    for a in sorted(chart.values(), key=lambda r: r["code"]):
        opening, dr, cr = sums[a["id"]]
        net = opening + dr - cr
        sign = 1 if a["direction"] == "debit" else -1
        rows.append({"account": a["code"], "account_id": a["id"], "name": a["name"],
                     "direction": a["direction"], "type": a["type"], "opening": _money(sign * opening),
                     "debit": _money(dr), "credit": _money(cr), "closing": _money(sign * net)})
        balances[a["type"]] += net
        movement[a["type"]] += dr - cr
    # P&L covers the selected period. Balance sheet includes cumulative retained
    # earnings, including periods preceding the selected month.
    revenue, expense = -movement["revenue"], movement["expense"] + movement["cost"]
    assets, liabilities = balances["asset"], -balances["liability"]
    equity = -balances["equity"] - balances["revenue"] - balances["expense"] - balances["cost"]
    statements = {"revenue": _money(revenue), "expense": _money(expense), "profit": _money(revenue - expense),
                  "assets": _money(assets), "liabilities": _money(liabilities), "equity": _money(equity),
                  "balanced": assets == liabilities + equity}
    return {"company": company, "period": period, "rows": rows, "statements": statements}

