"""Opt-in monthly inventory cost closing, independent of physical fulfillment.

Prepare one balanced company voucher, submitted/reviewed/posted by the existing
GL workflow. A new delivery or return invalidates the preview and any earlier
draft for the month. Previous periods never acquire a new rule implicitly.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import Query, Request

from .authorization import ReadPermissions
from .contracts import PlatformError, now_iso
from .cost_projection import project
from .finance import ACCOUNT, JOURNALS, PERIOD, VOUCHER, cents, month
from .finance_ledger import _money, company_fields, verify_journal
from .fulfillment import DELIVERY, RETURN, conflict, link
from .persistence import stable_id
from .purchase_matching import AP
from .subledger import CONFIGURE, _facts
from .validation import compute_formulas, issue, validate_required

RULES = "gl.cost_rules"
REVISIONS = "gl.cost_rule_versions"
BATCHES = "gl.monthly_costs"
SOURCES = "gl.cost_basis"
FIELDS = {
    AP: {"code", "invoice_date", "supplier", "item", "price", "qty", "amount", "purchase_order"},
    "erp.receipt": {"code", "warehouse", "item", "lot", "qty", "purchase_order"},
    DELIVERY: {"code", "warehouse", "item", "lot", "qty", "delivered_at"},
    RETURN: {"code", "delivery", "item", "lot", "qty", "disposition"},
    VOUCHER: {"code", "period", "date", "debit", "credit", "total_debit", "total_credit", "account", "aux_supplier"},
    ACCOUNT: {"name", "code", "type", "direction", "aux"},
}


def _require(ok):
    if not ok:
        conflict("COST_MISMATCH", "销售成本结转单、来源凭证与结转规则不一致")


def _key(ctx, period):
    return stable_id(ctx.company_id, period)


def visible_costs(auth, eff):
    return all(company_fields(auth, eff, entity, fields) for entity, fields in FIELDS.items())


def _spec(projection, accounts):
    rows = [("销售成本", accounts["cost"], None, projection["cost"])]
    if projection["loss"]:
        rows.append(("退货报废损失", accounts["loss"], None, projection["loss"]))
    rows.extend(("销售存货结转", a, supplier, value) for a, supplier, value in projection["inventory"])
    _require(sum(value for _, _, _, value in rows) == 0)
    return [{"summary": label, "account": account, "debit": _money(max(value, 0)),
             "credit": _money(max(-value, 0)), "currency": "CNY", "fx_rate": "1",
             "aux_customer": None, "aux_project": None, "aux_supplier": supplier}
            for label, account, supplier, value in rows if value]


class SalesCosts:
    def __init__(self, records):
        self.records, self.gl, self.repo = records, records.finance, records.repo

    def _access(self, c, ctx):
        scope = ReadPermissions(self.records.authorization, ctx, c)
        scope.require(PERIOD + ":read")
        if not visible_costs(scope.auth, scope.eff):
            raise PlatformError(403, "COST_SCOPE", "需要本公司采购、销售出入库、凭证与科目完整读取权限")
        return scope

    def _lock(self, c, ctx):
        for kind in ("procurement:", "sales:"):
            self.repo.lock(c, ctx.tenant_id, kind + str(ctx.company_id))
        self.gl.lock(c, ctx)

    def _load(self, c, ctx, collection, identifier):
        row = self.repo.get(c, collection, ctx.tenant_id, identifier, missing_ok=True)
        if row:
            _require(row["company_id"] == ctx.company_id)
        return row

    def _put(self, c, ctx, collection, identifier, data, old=None):
        if old is not None:
            return self.repo.replace(c, collection, ctx.tenant_id, identifier, data, expected_version=old["data_version"])
        return self.repo.insert(c, collection, ctx.tenant_id, data, document_id=identifier, owner_id=ctx.user_id,
                                company_id=ctx.company_id, dept_id=ctx.dept_id)

    def _rule(self, c, ctx, period):
        key = _key(ctx, period)
        rule = self._load(c, ctx, RULES, key)
        if rule:
            old = self._load(c, ctx, REVISIONS, stable_id(key, rule["data_version"]))
            _require(old and old["data_version"] == 1 and old["period"] == period and old["period"] == rule["period"]
                     and old["enabled"] == rule["enabled"] and old["accounts"] == rule["accounts"])
        return rule

    def _chart(self, c, ctx):
        chart = list(self.gl.rows(c, ctx, ACCOUNT))
        parents = {a["code"][:n] for a in chart for n in range(4, len(a["code"]), 2)}
        return {a["id"]: a for a in chart if a["code"] not in parents and a["state"] == "active"
                and a["type"] in {"cost", "expense"} and a["direction"] == "debit"
                and not a.get("foreign_currency") and not a.get("aux")}

    def configured(self, c, ctx, period):
        return self._rule(c, ctx, period) is not None

    def _validate_mapping(self, c, ctx, mapping):
        chart = self._chart(c, ctx)
        if (set(mapping) != {"cost", "loss"} or not all(isinstance(v, str) and v in chart for v in mapping.values())
                or mapping["cost"] == mapping["loss"] or chart[mapping["loss"]]["type"] != "expense"):
            issue("accounts", "rule", "请分别选择有效的成本类或费用类科目及独立的报废损失费用科目")

    def configure(self, c, ctx, period, body):
        self._lock(c, ctx)
        self._access(c, ctx)
        self.gl._period(c, ctx, period)
        old = self._rule(c, ctx, period)
        key = _key(ctx, period)
        batch = self._load(c, ctx, BATCHES, key)
        if batch and batch["active"]:
            conflict("COST_IN_USE", "已有本期成本凭证，请先核对或撤销原结转")
        if (set(body) != {"version", "enabled", "accounts"} or type(body["enabled"]) is not bool
                or type(body["version"]) is not int or not isinstance(body["accounts"], dict)):
            issue("accounts", "rule", "请提交期间规则版本、是否启用及成本和报废科目")
        if body["version"] != (old["data_version"] if old else 0):
            conflict("VERSION_CONFLICT", "本期成本规则已变更，请重新读取")
        mapping = body["accounts"]
        self._validate_mapping(c, ctx, mapping)
        data = {"period": period, "enabled": body["enabled"], "accounts": mapping,
                "changed_at": now_iso(), "changed_by": ctx.user_id}
        saved = self._put(c, ctx, RULES, key, data, old)
        version = saved["data_version"]
        self._put(c, ctx, REVISIONS, stable_id(key, version), data)
        result = {"version": version, "enabled": saved["enabled"]}
        self.repo.append_event(c, ctx.tenant_id, ctx.user_id, "finance.cost_rule.published", key, result,
                               company_id=ctx.company_id, dept_id=ctx.dept_id, source_version=version)
        return result

    def _basis(self, c, ctx, voucher, batch):
        proof = self._load(c, ctx, SOURCES, voucher["id"])
        _require(proof and proof["data_version"] == 1 and batch and batch["active"]
                 and batch["voucher_id"] == voucher["id"] and proof["fingerprint"] == _facts(voucher)
                 and voucher["source"] == "inventory" and batch["period"] == proof["period"] == voucher["period"]
                 and batch["digest"] == proof["digest"] and batch["rule_version"] == proof["rule_version"])
        if voucher["state"] == "posted":
            verify_journal(self._load(c, ctx, JOURNALS, voucher["id"]), voucher)
        return proof

    def _inspect(self, c, ctx, period):
        key = _key(ctx, period)
        rule, batch = self._rule(c, ctx, period), self._load(c, ctx, BATCHES, key)
        projection = project(self.gl, c, ctx, period)
        enabled = bool(rule and rule["enabled"])
        summary = {**projection["summary"], "enabled": enabled}
        version = rule["data_version"] if rule else 0
        current = None
        if batch and batch["active"]:
            current = self._load(c, ctx, self.records.collection(VOUCHER), batch["voucher_id"])
            _require(enabled and current and not current.get("deleted_at")
                     and current["state"] in {"draft", "pending_approval", "approved", "posted"})
            proof = self._basis(c, ctx, current, batch)
            _require(proof["rule_version"] == version)
            if proof["digest"] != projection["digest"]:
                status = "stale"
            else:
                _require(proof["ap_ids"] == projection["ap_ids"] and not summary["unvalued"])
                lines = _spec(projection, rule["accounts"])
                _require(len(lines) == len(current["lines"]) and all(
                    all(str(actual[k]) == str(value) if k not in {"debit", "credit"} else
                        cents(actual[k], k) == cents(value, k) for k, value in expected.items())
                    for actual, expected in zip(current["lines"], lines, strict=True)))
                status = current["state"]
        elif not enabled:
            status = "disabled"
        elif summary["unvalued"]:
            status = "unvalued"
        elif not _spec(projection, rule["accounts"]):
            status = "balanced"
        else:
            status = "ready"
        summary.update(status=status, blocking=enabled and status not in {"posted", "balanced"})
        preview = stable_id(ctx.tenant_id, key, ctx.user_id, ctx.assignment_id, version,
                            batch["data_version"] if batch else 0, projection["digest"],
                            current["data_version"] if current else 0)
        return projection, summary, preview, rule, batch, current

    def preview(self, ctx, period, offset, limit):
        with self.repo.read() as c:
            scope = self._access(c, ctx)
            state = self.gl._period(c, ctx, period, require_open=False)
            data, summary, token, rule, _, voucher = self._inspect(c, ctx, period)
            chart = sorted(self._chart(c, ctx).values(), key=lambda a: a["code"])
            return {"summary": summary, "offset": offset, "limit": limit,
                    "items": data["entries"][offset:offset + limit], "preview": token,
                    "period_state": state, "version": rule["data_version"] if rule else 0,
                    "accounts": rule["accounts"] if rule else {},
                    "choices": [{k: a[k] for k in ("id", "code", "name", "type")} for a in chart],
                    "voucher": {k: voucher[k] for k in ("id", "code", "state")} if voucher else None,
                    "can_configure": scope.auth.decision(scope.eff, CONFIGURE)["allowed"]}

    def origins(self, ctx, period, entity, identifier, preview, offset, limit):
        with self.repo.read() as c:
            scope = self._access(c, ctx)
            self.gl._period(c, ctx, period, require_open=False)
            data, _, token, *_ = self._inspect(c, ctx, period)
            if token != preview:
                conflict("COST_STALE", "结转依据发生变化，请先重新核对")
            rows = data["origins"].get((entity, identifier))
            if not rows:
                raise PlatformError(404, "NOT_FOUND", "未找到可见的成本来源")
            page = rows[offset:offset + limit]

            def names(kind, ids):
                records = self.repo.get_many(c, self.records.collection(kind), ctx.tenant_id, ids)
                if any(x.get("deleted_at") or x["company_id"] != ctx.company_id
                       or not scope.visible(x) for x in records.values()):
                    raise PlatformError(403, "COST_SCOPE", "成本依据包含受限记录")
                return {i: {"id": i, "code": r["code"]} for i, r in records.items()}

            refs = {pair for item in page for pair in item["documents"]}
            receipts = names("erp.receipt", {r["receipt"] for r in page})
            invoices = names(AP, {i for i, _ in refs})
            vouchers = names(VOUCHER, {v for _, v in refs})
            _require(all(r["receipt"] in receipts for r in page)
                     and all(i in invoices and v in vouchers for i, v in refs))
            items = [{**r, "receipt": receipts[r["receipt"]],
                      "documents": [{"invoice": invoices[i], "voucher": vouchers[v]} for i, v in r["documents"]]}
                     for r in page]
            return {"items": items, "total": len(rows), "offset": offset, "limit": limit}

    def prepare(self, c, ctx, period, body):
        self._lock(c, ctx)
        self._access(c, ctx)
        state = self.gl._period(c, ctx, period)
        if set(body) != {"preview", "confirmed"} or body["confirmed"] is not True:
            issue("confirmed", "required", "请先核对本期签收和退货依据")
        data, summary, token, rule, batch, _ = self._inspect(c, ctx, period)
        if token != body["preview"]:
            conflict("COST_STALE", "本期成本依据、规则或凭证已变化，请重新核对")
        if summary["status"] != "ready":
            conflict("COST_NOT_READY", "请先启用规则，完成核价，并核对已有结转")
        self._validate_mapping(c, ctx, rule["accounts"])
        period_row, = [p for p in self.gl.rows(c, ctx, PERIOD) if p["code"] == period]
        day = min(self.gl.today(), period_row["end"])
        if day < period_row["start"]:
            issue("period", "date", "不能提前结转未来期间")
        definition = self.records._definition(VOUCHER)
        row = self.records._new_record(c, ctx, definition)
        row.update(date=day, period=period, period_status=state, type="general", source="inventory",
                   source_ref=period_row["code"], links=[link(period_row, "source")],
                   lines=[{"id": uuid4().hex, **entry} for entry in _spec(data, rule["accounts"])])
        self.records._authorize(c, ctx, VOUCHER + ":create", row)
        compute_formulas(definition, row, today=self.gl.today())
        validate_required(definition, row, today=self.gl.today())
        self.gl._verify(c, ctx, row)
        basis = {"period": period, "digest": data["digest"], "rule_version": rule["data_version"]}
        self._put(c, ctx, SOURCES, row["id"], {**basis, "ap_ids": data["ap_ids"], "fingerprint": _facts(row)})
        self._put(c, ctx, BATCHES, _key(ctx, period), {**basis, "active": True, "voucher_id": row["id"]}, batch)
        self.records._save(c, ctx, definition, row, "cost_draft", reason="签收及退货成本结转 " + period)
        return {"voucher_id": row["id"], "state": row["state"], "period": period}

    def reverse(self, c, ctx, period, body):
        self._lock(c, ctx)
        self._access(c, ctx)
        self.gl._period(c, ctx, period)
        if (set(body) != {"preview", "confirmed", "reason"} or body["confirmed"] is not True
                or not isinstance(body["reason"], str) or not 1 <= len(body["reason"].strip()) <= 500):
            issue("reason", "required", "请确认并说明撤销本期结转的原因")
        _, _, token, _, batch, old = self._inspect(c, ctx, period)
        if not old or body["preview"] != token:
            conflict("COST_STALE", "结转凭证已变化或不存在，请重新核对")
        self.records._authorize(c, ctx, VOUCHER + ":reverse", old)
        updated = deepcopy(old)
        if old["state"] in {"draft", "approved"}:
            if old["state"] == "approved" and old["created_by"] == ctx.user_id:
                raise PlatformError(403, "SOD_VIOLATION", "已审核的结转凭证须由另一人复核撤销")
            updated["state"] = "cancelled"
        elif old["state"] == "posted":
            self.gl._reverse(c, ctx, updated, body["reason"].strip())
            updated["state"] = "reversed"
        else:
            conflict("COST_WORKFLOW", "凭证仍在审核中，请先撤回审批或退回")
        self.records._save(c, ctx, self.records._definition(VOUCHER), updated, "cost_reversal",
                           old, reason=body["reason"].strip())
        self._put(c, ctx, BATCHES, _key(ctx, period), {**batch, "active": False}, batch)
        return {"voucher_id": old["id"], "state": updated["state"], "period": period}

    def verify(self, c, ctx, voucher, action):
        if action in {"cancel", "reverse"}:
            conflict("SOURCE_LOCKED", "请从销售成本结转中撤销凭证")
        batch = self._load(c, ctx, BATCHES, _key(ctx, voucher["period"]))
        self._basis(c, ctx, voucher, batch)
        if action in {"submit", "approve", "post"}:
            summary = self._inspect(c, ctx, voucher["period"])[1]
            if summary["status"] == "stale":
                conflict("COST_STALE", "本期新增了签收、退货或成本调整，请重新结转")

    def guard_source(self, c, ctx, invoice):
        for batch in self.repo.scan(c, BATCHES, ctx.tenant_id):
            if batch["company_id"] != ctx.company_id or not batch["active"]:
                continue
            proof = self._load(c, ctx, SOURCES, batch["voucher_id"])
            _require(proof and proof["data_version"] == 1)
            if invoice["id"] in proof["ap_ids"]:
                conflict("COST_APPLIED", "本张采购发票已用于销售成本结转，请先核对结转凭证")

    def guard_day(self, c, ctx, day):
        if (self._rule(c, ctx, day[:7]) or {}).get("enabled"):
            self.gl._period(c, ctx, day[:7])

    def control(self, c, ctx, period):
        if not (self._rule(c, ctx, period) or {}).get("enabled"):
            batch = self._load(c, ctx, BATCHES, _key(ctx, period))
            _require(not batch or not batch["active"])
            return {"enabled": False, "blocking": False, "status": "disabled"}
        return self._inspect(c, ctx, period)[1]


def install_costs(router, services, context, command):
    costs = services.records.costs
    path = "/finance/sales-costs/{period}"

    @router.get(path)
    def cost_preview(request: Request, period: str, offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=200)):
        month(period)
        return costs.preview(context(request), period, offset, limit)

    @router.get(path + "/sources/{entity}/{identifier}")
    def cost_origins(request: Request, period: str, entity: str, identifier: str, preview: str,
                     offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        month(period)
        return costs.origins(context(request), period, entity, identifier, preview, offset, limit)

    def write(request, period, body, permission, handler):
        month(period)
        return command(request, "finance.costs." + handler.__name__, {"period": period, "input": body}, permission,
                       lambda c, ctx: handler(c, ctx, period, body), before_replay=costs._access)

    @router.put(path)
    def cost_rule(request: Request, period: str, body: dict):
        return write(request, period, body, CONFIGURE, costs.configure)

    @router.post(path + "/prepare")
    def cost_prepare(request: Request, period: str, body: dict):
        return write(request, period, body, VOUCHER + ":create", costs.prepare)

    @router.post(path + "/reverse")
    def cost_reverse(request: Request, period: str, body: dict):
        return write(request, period, body, VOUCHER + ":reverse", costs.reverse)




