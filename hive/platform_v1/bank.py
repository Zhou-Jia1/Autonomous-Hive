"""Company statement reconciliation. Only supplied evidence, never a bank transfer."""
from __future__ import annotations

import csv
from io import StringIO
from unicodedata import normalize as unicode_normalize

from fastapi import Request

from .authorization import ReadPermissions
from .contracts import PlatformError
from .finance import cents
from .finance_ledger import _money
from .fulfillment import conflict, link
from .persistence import stable_id
from .purchase_matching import PAYMENT
from .validation import issue, normalize, validate_required

STATEMENT = "fin.bank_statement"
RECEIPT = "fin.receipt"
HEADERS = ("ref", "date", "direction", "amount", "counterparty", "memo")
HEADER_CN = ("流水号", "日期", "方向", "金额", "对方户名", "摘要")
MATCHES = "bank_matches"
MAX_BYTES = 4 * 1024 * 1024


def _ref(value):
    # Same uniqueness semantics as RecordsService. Exact references are still
    # required for linking a real payment to the supplied statement.
    return unicode_normalize("NFKC", value).strip().casefold()


def _facts(row):
    return [row.get(k) or None for k in HEADERS]


def _csv(body, definition):
    if set(body) != {"csv"} or not isinstance(body["csv"], str):
        issue("csv", "format", "请提供 UTF-8 格式的银行流水 CSV")
    text = body["csv"].removeprefix("\ufeff")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise PlatformError(413, "FILE_TOO_LARGE", "请将流水文件拆分为每份不超过 4 MiB 后导入")
    fields = {f["key"]: f for f in definition["fields"]}
    reader = csv.reader(StringIO(text, newline=""), strict=True)
    try:
        if tuple(s.strip() for s in next(reader, ())) not in (HEADERS, HEADER_CN):
            issue("csv", "headers", "表头应为流水号、日期、方向、金额、对方户名、摘要")
        for cells in reader:
            if not cells or not any(x.strip() for x in cells):
                continue
            if len(cells) != len(HEADERS):
                issue("csv", "columns", f"第 {reader.line_num} 行列数不符")
            values = dict(zip(HEADERS, (v.strip() for v in cells), strict=True))
            values["direction"] = {"收入": "in", "支出": "out"}.get(values["direction"], values["direction"])
            try:
                yield reader.line_num, {k: normalize(fields[k], v) for k, v in values.items()}
            except PlatformError as exc:
                raise PlatformError(exc.status, exc.code, f"第 {reader.line_num} 行，{exc.message}", exc.fields) from exc
    except csv.Error as exc:
        issue("csv", "syntax", f"第 {reader.line_num} 行 CSV 格式不正确")


class BankReconciliation:
    def __init__(self, records):
        self.records = records
        self.repo, self.gl = records.repo, records.finance

    def _validate(self, ctx, row):
        self.gl._scope(ctx, row)
        ref = row.get("ref") or ""
        if not ref.strip() or any(not char.isprintable() for char in ref):
            issue("ref", "invalid", "流水号不能为空或包含控制字符")
        row["ref"] = ref.strip()
        if not cents(row["amount"], "amount"):
            issue("amount", "positive", "银行流水金额须为正数，方向单独选择")
        if row["date"] > self.gl.today():
            issue("date", "future", "不能登记未来的银行流水")

    def validate(self, c, ctx, row, before):
        if row["entity"] == STATEMENT:
            self._validate(ctx, row)
            self.gl._period(c, ctx, row["date"][:7])
            if before and any(row.get(k) != before.get(k) for k in HEADERS):
                conflict("STATEMENT_LOCKED", "流水原始字段不可更改")
        if row["entity"] == RECEIPT and row["state"] == "confirmed":
            if any(x["entity"] == STATEMENT for x in row["links"]):
                conflict("RECEIPT_RECONCILED", "请先从已匹配的银行流水取消匹配，再冲销收款单")

    def check_delete(self, c, ctx, row):
        if row["entity"] == STATEMENT:
            self.gl._scope(ctx, row)
            self.gl._period(c, ctx, row["date"][:7])
            if (row["links"] or row["state"] != "unmatched" or self.records.payments.protects_statement(c, ctx, row)
                    or self.records.refunds.protects_statement(c, ctx, row)):
                conflict("STATEMENT_MATCHED", "已匹配流水不可删除")

    def _access(self, c, ctx):
        scope = ReadPermissions(self.records.authorization, ctx, c)
        scope.require(STATEMENT + ":create")
        scope.require(STATEMENT + ":read")
        defn = self.records._definition(STATEMENT)
        for f in defn["fields"]:
            if f["key"] in HEADERS and scope.auth.field_access(ctx, defn, f, eff=scope.eff) != "write":
                raise PlatformError(403, "BANK_FIELD", "银行流水字段权限不完整，无法导入")
        return scope, defn

    def batch(self, c, ctx, body, *, save=False, preview=None):
        """Parse, validate all rows and recompute the preview inside the write transaction."""
        if save:
            self.gl.lock(c, ctx)
            self.repo.lock(c, ctx.tenant_id, "records:" + STATEMENT)
        scope, defn = self._access(c, ctx)
        existing = {_ref(r["ref"]): r for r in self.gl.rows(c, ctx, STATEMENT)}
        new, seen, months = [], set(), set()
        totals = {"in": 0, "out": 0}
        for line, fields in _csv(body, defn):
            row = {**self.records._new_record(c, ctx, defn), **fields}
            try:
                validate_required(defn, row, today=self.gl.today())
                self._validate(ctx, row)
                if not scope.visible(row, "create") or not scope.visible(row):
                    raise PlatformError(403, "BANK_SCOPE", "当前任职不能导入该流水")
                ref = _ref(row["ref"])
                if ref in seen:
                    conflict("BATCH_DUPLICATE", "文件内出现重复流水号")
                seen.add(ref)
                if old := existing.get(ref):
                    if not scope.visible(old) or _facts(old) != _facts(row):
                        conflict("STATEMENT_CONFLICT", "流水号已存在，无法按相同内容跳过")
                    continue
                period = row["date"][:7]
                if period not in months:
                    self.gl._period(c, ctx, period)
                    months.add(period)
                totals[row["direction"]] += cents(row["amount"], "amount")
                new.append(row)
            except PlatformError as exc:
                raise PlatformError(exc.status, exc.code, f"第 {line} 行，{exc.message}", exc.fields) from exc
        if not seen:
            issue("csv", "empty", "流水文件没有有效明细")
        token = stable_id(ctx.tenant_id, ctx.company_id, ctx.user_id, ctx.assignment_id, body,
                          [_facts(r) for r in new])
        if save:
            if preview != token:
                conflict("PREVIEW_OUTDATED", "文件、重复行或当前任职发生变化，请重新预览")
            for row in new:
                self.records._save(c, ctx, defn, row, "imported", reason="银行流水导入批次 " + token[:16])
        return {"preview": token, "rows": len(seen), "new": len(new), "skipped": len(seen) - len(new),
                "income": _money(totals["in"]), "expense": _money(totals["out"]), "saved": save,
                "company_id": ctx.company_id, "currency": "CNY"}

    def _pair(self, c, ctx, row):
        scope = ReadPermissions(self.records.authorization, ctx, c)
        outgoing = row["direction"] == "out"
        entity = PAYMENT if outgoing else RECEIPT
        scope.require(entity + ":read")
        needed = {"bank_txn", "payee"} if outgoing else {"bank_ref", "received_date"}
        statement_fields = {"ref", "direction", "date", "amount", "matched_ref"}
        if outgoing:
            statement_fields.add("counterparty")
        for name, keys in ((entity, {"code", "amount", "method", "currency"} | needed),
                           (STATEMENT, statement_fields)):
            defn = self.records._definition(name)
            if any(scope.auth.field_access(ctx, defn, f, eff=scope.eff) in {"mask", "none"}
                   for f in defn["fields"] if f["key"] in keys):
                raise PlatformError(403, "BANK_FIELD", "核对所需字段受限")
        if outgoing:
            pairs = [r for r in self.gl.rows(c, ctx, PAYMENT)
                     if r["state"] in {"executing", "executed", "reconciled"}
                     and r["method"] == "bank" and r["currency"] == "CNY" and r["bank_txn"] == row["ref"]
                     and cents(r["amount"], "amount") == cents(row["amount"], "amount")
                     and _ref(r["payee"]) == _ref(row.get("counterparty") or "")]
            if len(pairs) != 1 or not scope.visible(pairs[0]):
                conflict("OUTGOING_EVIDENCE_REQUIRED", "未找到唯一可核对的供应商付款，请检查交易号、户名和金额")
            return pairs[0]
        pairs = [r for r in self.gl.rows(c, ctx, RECEIPT) if r["state"] == "confirmed"
                 and r["method"] == "bank" and r["currency"] == "CNY" and r["bank_ref"] == row["ref"]
                 and r["received_date"] == row["date"]
                 and cents(r["amount"], "amount") == cents(row["amount"], "amount")]
        if len(pairs) != 1 or not scope.visible(pairs[0]):
            conflict("NO_MATCH", "没有唯一可见的已确认银行收款单，请核对流水号、方向、日期、币种和金额")
        return pairs[0]

    @staticmethod
    def _proof(row, source):
        if row["direction"] == "out":
            return stable_id("payment", row["company_id"], row["id"], _facts(row), source["id"],
                             source["code"], source["bank_txn"], source["settled_date"], source["amount"],
                             source["currency"], source["method"], source["payee"])
        return stable_id(row["company_id"], row["id"], _facts(row), source["id"], source["code"],
                         source["bank_ref"], source["received_date"], source["amount"],
                         source["currency"], source["method"])

    def control(self, c, ctx, period):
        """Prove both links and the original receipt for every matched statement."""
        def check(valid):
            if not valid:
                conflict("BANK_INCONSISTENT", "银行流水与匹配单据、对账凭据不一致，请先核对")

        evidence = {r["statement_id"]: r for r in self.repo.scan(c, MATCHES, ctx.tenant_id)
                    if r["company_id"] == ctx.company_id and r["active"]}
        deposits = {r["id"]: r for r in self.gl.rows(c, ctx, RECEIPT)
                    if r["state"] == "confirmed" and r["method"] == "bank"}
        payouts = {r["id"]: r for r in self.gl.rows(c, ctx, PAYMENT)
                   if r["state"] in {"executed", "reconciled"}}
        matched_sources = set()
        income = expense = unmatched = matched = verified = paid = 0
        for row in self.gl.rows(c, ctx, STATEMENT):
            current = row["date"][:7] == period
            amount = cents(row["amount"], "amount")
            if current:
                if row["direction"] == "in":
                    income += amount
                else:
                    expense += amount
            if row["state"] == "unmatched":
                check(not row.get("matched_ref") and not row["links"])
                unmatched += int(current)
                continue
            proof = evidence.pop(row["id"], None)
            check(row["state"] == "matched" and proof)
            outgoing = row["direction"] == "out"
            if proof.get("source_kind") == "ar.customer_refund":
                check(outgoing)
                self.records.refunds.bank_control(c, ctx, row, proof)
                if current:
                    matched += 1
                    paid += amount
                continue
            source = (payouts if outgoing else deposits).get(proof["source_id"])
            if outgoing:
                check(source and source["state"] == "reconciled")
                self.records.payments.proof(c, ctx, source, row)
            else:
                check(source and row["ref"] == source["bank_ref"] and row["date"] == source["received_date"])
            check(source and source["id"] not in matched_sources and row["matched_ref"] == source["code"]
                  and proof["proof"] == self._proof(row, source)
                  and row["links"] == [link(source, "source")] and link(row, "derived") in source["links"]
                  and amount == cents(source["amount"], "amount") and source["currency"] == "CNY")
            matched_sources.add(source["id"])
            if current:
                matched += 1
                if outgoing:
                    paid += amount
                else:
                    verified += amount
        check(not evidence)
        for key, source in payouts.items():
            check((source["state"] == "reconciled") == (key in matched_sources))
            check(sum(x["entity"] == STATEMENT for x in source["links"]) == int(key in matched_sources))
        for key, source in deposits.items():
            check(sum(x["entity"] == STATEMENT for x in source["links"]) == int(key in matched_sources))
        return {"income": _money(income), "expense": _money(expense),
                **({"verified_expense": _money(paid)} if paid else {}),
                "matched": matched, "unmatched": unmatched, "verified_income": _money(verified),
                "receipts_without_statement": sum(r["received_date"][:7] == period and k not in matched_sources
                                                  for k, r in deposits.items())}

    def apply(self, c, ctx, row, action, reason, *, confirmed=False):
        if row["entity"] != STATEMENT or action not in {"match", "unmatch"}:
            return False
        if row["direction"] == "out":
            refund = self.records.refunds.find(c, ctx, row["ref"])
            if refund:
                return self.records.refunds.reconcile(c, ctx, refund, row, action, confirmed)
        source = self._pair(c, ctx, row)
        if source["entity"] == RECEIPT and action == "unmatch" and (
                source.get("released_amount") or self.records.refunds.active(c, ctx, source)
                or self.records.advances.active(c, ctx, source)):
            conflict("REFUND_EXISTS", "原收款已用于预收核销、退货结算或客户退款，不能解除到账核对")
        if source["entity"] == PAYMENT:
            if source["state"] == "executing":
                if action != "match":
                    conflict("MATCH_INCONSISTENT", "付款结果尚未核实")
                if not confirmed:
                    raise PlatformError(422, "CONFIRMATION_REQUIRED", "需复核支出并明确确认核销应付及生成凭证")
                source = self.records.payments.settle(c, ctx, source, row)
            else:
                self.records.payments.proof(c, ctx, source, row)
            if source["state"] != ("executed" if action == "match" else "reconciled"):
                conflict("MATCH_INCONSISTENT", "付款状态与流水不一致")
        key = stable_id(STATEMENT, row["id"])
        prior = self.repo.get(c, MATCHES, ctx.tenant_id, key, missing_ok=True)
        fact = self._proof(row, source)
        to_source, to_stmt = link(source, "source"), link(row, "derived")
        revised = {**source, "links": list(source["links"])}
        if action == "match":
            if ((prior and prior["active"]) or any(x["entity"] == STATEMENT for x in source["links"])
                    or row["links"] or row.get("matched_ref")):
                conflict("ALREADY_MATCHED", "已有对账关联，请先核对原匹配")
            row["matched_ref"] = source["code"]
            row["links"].append(to_source)
            revised["links"].append(to_stmt)
        else:
            if (not prior or not prior["active"] or prior["proof"] != fact
                    or row["matched_ref"] != source["code"] or row["links"] != [to_source]
                    or to_stmt not in source["links"]):
                conflict("MATCH_INCONSISTENT", "对账凭据与原始单据不符，未取消匹配")
            row["matched_ref"] = None
            row["links"].remove(to_source)
            revised["links"].remove(to_stmt)
        data = {"statement_id": row["id"], "source_id": source["id"], "proof": fact,
                "active": action == "match", "actor_id": ctx.user_id}
        if prior:
            self.repo.replace(c, MATCHES, ctx.tenant_id, key, data, expected_version=prior["data_version"])
        else:
            self.repo.insert(c, MATCHES, ctx.tenant_id, data, document_id=key, owner_id=ctx.user_id,
                             company_id=ctx.company_id, dept_id=ctx.dept_id)
        if source["entity"] == PAYMENT:
            revised["state"] = "reconciled" if action == "match" else "executed"
        self.records._save(c, ctx, self.records._definition(source["entity"]), revised, "bank_" + action, source, reason=reason)
        return True


def install_bank_routes(router, services, context, command):
    bank = services.records.bank

    @router.post("/finance/bank-statements/preview")
    def preview_statements(request: Request, body: dict):
        ctx = context(request)
        with services.repo.read() as c:
            return bank.batch(c, ctx, body)

    @router.post("/finance/bank-statements/import")
    def import_statements(request: Request, body: dict):
        if set(body) != {"csv", "preview"} or not isinstance(body["preview"], str):
            issue("preview", "required", "请先预览本次导入")
        return command(request, "finance.bank-statements.import", body, STATEMENT + ":create",
                       lambda c, ctx: bank.batch(c, ctx, {"csv": body["csv"]}, save=True, preview=body["preview"]),
                       before_replay=lambda c, ctx: bank._access(c, ctx))

