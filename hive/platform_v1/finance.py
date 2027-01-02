"""Company-scoped general ledger. All mutations use the RecordsService transaction."""
from __future__ import annotations

import calendar
from copy import deepcopy
from datetime import date
from uuid import uuid4

from fastapi import Request

from .contracts import PlatformError, now_iso
from .validation import compute_formulas, decimal_value, issue

ACCOUNT = "fin.account"
PERIOD = "fin.period"
VOUCHER = "fin.voucher"
JOURNALS = "gl_journals"
SOURCE_POSTINGS = frozenset({"ar", "receipt", "ap", "payment", "inventory"})


def month(code):
    try:
        first = date.fromisoformat(f"{code}-01")
        if first.isoformat()[:7] != code:
            raise ValueError
    except (TypeError, ValueError):
        issue("period", "month", "期间须为有效自然月，格式 YYYY-MM")
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    return first.isoformat(), last.isoformat()


def cents(value, path):
    num, denom = decimal_value(value, path).as_integer_ratio()
    amount, remainder = divmod(num * 100, denom)
    if remainder or amount < 0:
        issue(path, "amount", "本币金额不得为负且精确到分")
    return amount


def check_lines(row, *, require_balance=True):
    debit = credit = 0
    if len(row["lines"]) < 2:
        issue("lines", "min", "凭证至少需要两条分录")
    for i, line in enumerate(row["lines"]):
        key = f"lines.{i}."
        if line.get("currency") != "CNY" or decimal_value(line.get("fx_rate"), key + "fx_rate") != 1:
            issue(key + "currency", "base_currency", "目前仅支持本币人民币且汇率为 1 的分录")
        dr = cents(line.get("debit"), key + "debit")
        cr = cents(line.get("credit"), key + "credit")
        if bool(dr) == bool(cr):
            issue(key + "debit", "one_side", "每条分录只能填写一个正数金额，另一侧为零")
        debit += dr
        credit += cr
    if require_balance and debit != credit:
        issue("lines", "unbalanced", "凭证借贷合计必须相等")
    if (debit != cents(row["total_debit"], "total_debit") or
            credit != cents(row["total_credit"], "total_credit")):
        issue("lines", "totals", "凭证合计与分录不一致")


class Finance:
    entities = frozenset({ACCOUNT, PERIOD, VOUCHER})

    def __init__(self, records, today):
        self.records, self.repo, self.today = records, records.repo, today

    def lock(self, c, ctx):
        if not ctx.company_id:
            raise PlatformError(403, "COMPANY_REQUIRED", "请先选择入账公司")
        self.repo.lock(c, ctx.tenant_id, "gl:" + ctx.company_id)

    def rows(self, c, ctx, entity, company=None):
        collection = JOURNALS if entity == JOURNALS else self.records.collection(entity)
        for raw in c.execute(
            "SELECT * FROM platform_documents WHERE tenant_id=? AND collection=? AND company_id=? ORDER BY id",
            (ctx.tenant_id, collection, company or ctx.company_id),
        ):
            row = self.repo._document(raw)
            if not row.get("deleted_at"):
                yield row

    def _scope(self, ctx, row):
        if row.get("tenant_id") != ctx.tenant_id or row.get("company_id") != ctx.company_id:
            raise PlatformError(403, "FIN_COMPANY_MISMATCH", "请切换到该账簿所属公司的任职后再操作")

    def _in_use(self, c, ctx, code):
        return (self.records.costs.configured(c, ctx, code)
                or any(v.get("period") == code or v["date"][:7] == code for v in self.rows(c, ctx, VOUCHER))
                or any((row.get(field) or "")[:7] == code
                       for entity, field in (("fin.ar_invoice", "invoice_date"), ("fin.receipt", "received_date"),
                                             ("fin.ap_invoice", "invoice_date"), ("fin.payment", "settled_date"),
                                             ("fin.bank_statement", "date"))
                       for row in self.rows(c, ctx, entity)))

    def _account(self, c, ctx, row, before):
        code = row["code"]
        if not code.isascii():
            issue("code", "digits", "科目编码须使用半角数字")
        accounts = [r for r in self.rows(c, ctx, ACCOUNT) if r["id"] != row["id"]]
        if before and (code != before["code"] or row["type"] != before["type"]):
            if any(r["code"].startswith(before["code"]) for r in accounts):
                raise PlatformError(409, "ACCOUNT_HAS_CHILDREN", "存在下级科目的父级不能变更编码或类别")
        protected = ("code", "type", "direction", "aux", "foreign_currency")
        related = {r["id"] for r in accounts if code.startswith(r["code"])}
        if any(r["type"] != row["type"] and
               (code.startswith(r["code"]) or r["code"].startswith(code)) for r in accounts):
            issue("type", "account_type", "上下级科目类别必须一致")
        if before and any(row.get(k) != before.get(k) for k in protected):
            related.add(row["id"])
        if related and any(line["account"] in related for v in self.rows(c, ctx, VOUCHER)
                           for line in v["lines"]):
            raise PlatformError(409, "ACCOUNT_IN_USE", "已被凭证使用的科目不能改变核算属性或转为非末级科目")

    def _period(self, c, ctx, code, *, require_open=True):
        matches = [p for p in self.rows(c, ctx, PERIOD) if p["code"] == code]
        if len(matches) != 1:
            raise PlatformError(409, "PERIOD_REQUIRED", "请先建立对应公司唯一的会计期间")
        period = matches[0]
        if (period["start"], period["end"]) != month(code):
            raise PlatformError(409, "PERIOD_INVALID", "会计期间与自然月边界不符")
        if require_open and period["state"] != "open":
            raise PlatformError(409, "PERIOD_NOT_OPEN", "该会计期间已关闭或正在关账")
        return period["state"]

    def _voucher_accounts(self, c, ctx, row):
        chart = {r["id"]: r for r in self.rows(c, ctx, ACCOUNT)}
        parents = {a["code"][:n] for a in chart.values() for n in range(4, len(a["code"]), 2)}
        refs = {"customer": "mdm.customer", "supplier": "mdm.supplier", "project": "pm.project"}
        checked = set()
        for i, line in enumerate(row["lines"]):
            account = chart.get(line["account"])
            key = f"lines.{i}."
            if not account or account["state"] != "active" or account["code"] in parents:
                issue(key + "account", "leaf_account", "请使用本公司有效的末级会计科目")
            if account["id"] not in checked:
                self.records._authorize(c, ctx, ACCOUNT + ":read", account)
                checked.add(account["id"])
            aux = set(account.get("aux") or [])
            if aux - refs.keys():
                issue(key + "account", "aux_unsupported", "部门与员工辅助核算尚未接通，请使用已支持的科目")
            for dim, entity in refs.items():
                value = line.get("aux_" + dim)
                if bool(value) != (dim in aux):
                    issue(key + "aux_" + dim, "aux_dimension", "辅助核算维度必须与科目设置一致")
                if value:
                    ref = self.records.get_in_transaction(c, ctx, entity, value)
                    self._scope(ctx, ref)
                    if ref.get("state") in {"inactive", "cancelled", "disabled", "archived"}:
                        issue(key + "aux_" + dim, "aux_inactive", "辅助核算对象已停用")

    def validate(self, c, ctx, record, before=None):
        entity = record["entity"]
        if entity not in self.entities:
            return
        self._scope(ctx, record)
        self.lock(c, ctx)  # Also covers workflow completion outside RecordsService._write.
        if entity == ACCOUNT:
            self._account(c, ctx, record, before)
        elif entity == PERIOD:
            code = record["code"]
            if (record["start"], record["end"]) != month(code):
                issue("start", "month_bounds", "会计期间须覆盖完整自然月")
            if any(p["code"] == code and p["id"] != record["id"] for p in self.rows(c, ctx, PERIOD)):
                raise PlatformError(409, "PERIOD_DUPLICATE", "该公司已有此会计期间")
            if before and before["code"] != code and self._in_use(c, ctx, before["code"]):
                raise PlatformError(409, "PERIOD_IN_USE", "已有财务单据的会计期间不能变更")
        elif record["state"] == "draft":
            record["source"] = record.get("source") or "manual"
            record["period"] = record["date"][:7]
            # Cancellation and rejection must remain possible while closing.
            if before is None or any(record[k] != before[k] for k in ("date", "lines", "type")):
                record["period_status"] = self._period(c, ctx, record["period"])
                check_lines(record, require_balance=False)
                self._voucher_accounts(c, ctx, record)

    def check_delete(self, c, ctx, old):
        if old["entity"] not in self.entities:
            return
        self._scope(ctx, old)
        if old["entity"] == ACCOUNT and any(
            a["id"] != old["id"] and a["code"].startswith(old["code"]) for a in self.rows(c, ctx, ACCOUNT)
        ):
            raise PlatformError(409, "ACCOUNT_HAS_CHILDREN", "请先处理下级科目")
        if old["entity"] == PERIOD and self._in_use(c, ctx, old["code"]):
            raise PlatformError(409, "PERIOD_IN_USE", "已有财务单据的会计期间不可删除")

    def _verify(self, c, ctx, row):
        if row["period"] != row["date"][:7]:
            issue("period", "period_date", "凭证期间与日期不一致")
        row["period_status"] = self._period(c, ctx, row["period"])
        check_lines(row)
        self._voucher_accounts(c, ctx, row)

    def _post(self, c, ctx, row):
        from .finance_ledger import journal_data
        row.update(posted_by=ctx.user_id, posted_at=now_iso())
        self.repo.insert(c, JOURNALS, ctx.tenant_id, journal_data(row), document_id=row["id"],
                         owner_id=ctx.user_id, company_id=ctx.company_id, dept_id=row["dept_id"])

    def _reverse(self, c, ctx, original, reason):
        from .finance_ledger import verify_journal
        self._period(c, ctx, original["period"])
        self.records._authorize(c, ctx, VOUCHER + ":post")
        if original.get("reversal_of"):
            raise PlatformError(409, "REVERSAL_OF_REVERSAL", "冲销凭证不能再次冲销，请提交新的调整凭证")
        journal = self.repo.get(c, JOURNALS, ctx.tenant_id, original["id"], missing_ok=True)
        verify_journal(journal, original)
        defn = self.records._definition(VOUCHER)
        row = self.records._new_record(c, ctx, defn)
        today = self.today()
        if today < original["date"]:
            raise PlatformError(409, "REVERSAL_DATE", "冲销日期不能早于原凭证日期")
        lines = [dict(deepcopy(line), id=uuid4().hex, debit=line["credit"], credit=line["debit"])
                 for line in original["lines"]]
        # Source cancellation removes the original month's business effect. Keep
        # its offset in that same open period even if a correction happens later.
        # A manual adjusting entry remains dated today. _post records actual time.
        effective = original["date"] if original.get("source") in SOURCE_POSTINGS else today
        row.update(date=effective, period=effective[:7], type=original["type"], source="reversal",
                   source_ref=original["code"], reversal_of=original["id"], state="posted", lines=lines)
        row["links"].append({"entity": VOUCHER, "id": original["id"], "relation": "source"})
        self.records._authorize(c, ctx, VOUCHER + ":create", row)
        compute_formulas(defn, row, today=today)
        self._verify(c, ctx, row)
        self._post(c, ctx, row)
        self.records._save(c, ctx, defn, row, "reversal_posted", reason=reason)
        original["links"].append({"entity": VOUCHER, "id": row["id"], "relation": "reversal"})
        original.update(reversed_by=ctx.user_id, reversed_at=row["posted_at"], reversal_id=row["id"])

    def apply(self, c, ctx, record, transition, reason):
        action, entity = transition["action"], record["entity"]
        if entity == PERIOD and action in {"start_close", "close", "reopen"}:
            from .finance_ledger import close_checks
            if action == "reopen":
                if any(p["code"] > record["code"] and p["state"] != "open" for p in self.rows(c, ctx, PERIOD)):
                    raise PlatformError(409, "LATER_PERIOD_CLOSED", "请先按时间倒序重新开放后续期间")
                record.pop("close_checks", None)
            else:
                checks = close_checks(self, c, ctx, record["code"])
                if action == "close" and checks["blocking"]:
                    visible = self.records.authorization.project(
                        ctx, self.records._definition(PERIOD), {**record, "close_checks": checks}, c=c)
                    raise PlatformError(409, "PERIOD_BLOCKED", "请核对未过账凭证、待处理子账、收支核验及以前期间的关闭情况",
                                        details=visible.get("close_checks"))
                record["close_checks"] = checks
            return True
        if entity != VOUCHER:
            return False
        if record.get("source") == "inventory":
            self.records.costs.verify(c, ctx, record, action)
        if record.get("source") in {"ar", "receipt", "ap", "payment"}:
            bound = self.records.payables if record["source"] in {"ap", "payment"} else self.records.receivables
            binding = bound.posting.verify(c, ctx, record)
            if binding["entity"] == "ar.advance_application" and action in {"submit", "approve", "post"}:
                self.records.advances.verify_posting(c, ctx, record, binding, action)
            if action in {"cancel", "reverse"}:
                raise PlatformError(409, "SOURCE_LOCKED", "请从来源业务单据更正，避免总账与业务子账分离")
        if action in {"submit", "approve", "post"}:
            self._verify(c, ctx, record)
            if action == "approve":
                if ctx.user_id == record.get("submitted_by"):
                    raise PlatformError(403, "SOD_VIOLATION", "提交人不能审核自己的凭证")
                record.update(approved_by=ctx.user_id, approved_at=now_iso())
            if action == "post":
                if not record.get("approved_by") or record["approved_by"] == record["created_by"]:
                    raise PlatformError(409, "REVIEW_REQUIRED", "需要独立审核后方可过账")
                self._post(c, ctx, record)
        elif action == "reverse":
            self._reverse(c, ctx, record, reason)
        elif action not in {"reject", "cancel"}:
            return False
        return True


def install_finance_routes(router, services, context):
    @router.get("/finance/trial-balance")
    def trial_balance(request: Request, company: str | None = None, period: str | None = None):
        from .finance_ledger import report
        return report(services.records.finance, context(request), company, period)

    @router.get("/finance/ledger")
    def ledger(request: Request, account: str, company: str | None = None, period: str | None = None):
        from .finance_ledger import report
        return report(services.records.finance, context(request), company, period, account=account)

