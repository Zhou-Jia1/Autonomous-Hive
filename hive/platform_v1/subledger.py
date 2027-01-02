"""Versioned, company-specific posting instructions for the sales subledger.

A posting rule can only produce a constrained, immutable draft. Approval
and posting remain separate GL commands and never run as the sales user.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
from uuid import uuid4

from fastapi import Request

from .contracts import PlatformError, now_iso
from .finance import ACCOUNT, VOUCHER, cents, check_lines
from .fulfillment import conflict, link, num
from .persistence import stable_id
from .validation import compute_formulas, decimal_value, issue, validate_required

PROFILE = "gl_sales_rules"
REVISIONS = "gl_sales_rule_versions"
BINDINGS = "gl_source_bindings"
CONFIGURE = "fin.posting_rule:update"
REQUIRED = {"receivable", "revenue", "bank"}
# Account type and normal direction. Supplier code numbers are never assumed.
ROLES = {
    "receivable": ("asset", "debit"), "revenue": ("revenue", "credit"),
    "output_tax": ("liability", "credit"), "advance": ("liability", "credit"),
    "bank": ("asset", "debit"), "cash": ("asset", "debit"),
    "draft": ("asset", "debit"), "online": ("asset", "debit"),
}
LABELS = {"receivable": "应收账款", "revenue": "销售收入", "output_tax": "销项税",
          "advance": "预收款", "bank": "银行存款", "cash": "现金", "draft": "承兑汇票", "online": "线上收款"}
SALES_SOURCES = frozenset({"ar", "receipt"})
PURCHASE_SOURCES = frozenset({"ap", "payment"})
BOUND = SALES_SOURCES | PURCHASE_SOURCES | {"inventory"}


def _facts(row):
    return stable_id(*[row.get(k) for k in ("id", "company_id", "date", "period", "code",
        "source", "source_ref", "type", "lines", "total_debit", "total_credit")])


def _money(cents_value):
    return num(Decimal(cents_value) / 100)


class PostingRules:
    """Versioned company chart + sealed journal draft mechanism shared by subledgers."""

    def _validate_mapping(self, mapping, rate):
        raise NotImplementedError

    def _entries(self, source, add):
        raise NotImplementedError

    def __init__(self, records):
        self.records, self.repo, self.gl = records, records.repo, records.finance

    def _profile(self, c, ctx, *, required=True):
        row = self.repo.get(c, self.profile_collection, ctx.tenant_id, ctx.company_id, missing_ok=True)
        if required:
            if not row or not row["enabled"] or row["company_id"] != ctx.company_id:
                conflict(self.missing_rule, f"请由财务负责人在账簿与报表中启用本公司的{self.name}记账规则")
            saved = self.repo.get(c, self.revision_collection, ctx.tenant_id, stable_id(ctx.company_id, row["data_version"]),
                                  missing_ok=True)
            if (not saved or saved["data_version"] != 1 or saved["company_id"] != ctx.company_id
                    or any(row[k] != saved[k] for k in ("accounts", "order_tax_rate", "enabled"))):
                conflict("RULE_MISMATCH", f"{self.name}记账规则与发布记录不一致")
        return row

    def rate(self, c, ctx):
        return self._profile(c, ctx)["order_tax_rate"]

    def _chart(self, c, ctx, *, authorize):
        accounts = list(self.gl.rows(c, ctx, ACCOUNT))
        parents = {a["code"][:n] for a in accounts for n in range(4, len(a["code"]), 2)}
        if authorize:
            self.records._authorize(c, ctx, CONFIGURE)
            self.records._authorize(c, ctx, ACCOUNT + ":read")
        result = {}
        for a in accounts:
            if (a["state"] != "active" or a["code"] in parents or a.get("foreign_currency")
                    or set(a.get("aux") or []) - {self.dimension}):
                continue
            if authorize:
                if not self.records._visible(c, ctx, a):
                    continue
                visible = self.records._project(c, ctx, self.records._definition(ACCOUNT), a)
                if any(visible["_access"].get(f) in {"none", "mask"} for f in ("name", "code", "type", "direction", "aux")):
                    continue
            result[a["id"]] = a
        return result

    def settings(self, ctx):
        with self.repo.read() as c:
            accounts = self._chart(c, ctx, authorize=True)
            rule = self._profile(c, ctx, required=False)
            return {"company_id": ctx.company_id, "version": rule["data_version"] if rule else 0,
                    "enabled": bool(rule and rule["enabled"]),
                    "order_tax_rate": rule["order_tax_rate"] if rule else "",
                    "accounts": {k: v for k, v in (rule["accounts"] if rule else {}).items() if v in accounts},
                    "roles": [{"key": k, "label": self.labels[k], "required": k in self.required,
                               "choices": [{"id": a["id"], "code": a["code"], "name": a["name"]}
                                           for a in sorted(accounts.values(), key=lambda x: x["code"])
                                           if (a["type"], a["direction"]) == self.roles[k]]}
                              for k in self.roles]}

    def configure(self, c, ctx, body):
        self.gl.lock(c, ctx)
        old = self._profile(c, ctx, required=False)
        if set(body) != {"version", "enabled", "order_tax_rate", "accounts"} or type(body["enabled"]) is not bool:
            raise PlatformError(422, "RULE_INPUT", "请提交版本、启用状态、订单税率和科目映射")
        if type(body["version"]) is not int or body["version"] != (old["data_version"] if old else 0):
            conflict("VERSION_CONFLICT", "记账规则已变更，请刷新后核对")
        rate = decimal_value(body["order_tax_rate"], "order_tax_rate")
        if not 0 <= rate <= 100:
            issue("order_tax_rate", "range", "订单税率须在 0 到 100 之间")
        mapping = body["accounts"]
        self._validate_mapping(mapping, rate)
        chart = self._chart(c, ctx, authorize=True)
        for role, ref in mapping.items():
            a = chart.get(ref)
            if not a or (a["type"], a["direction"]) != self.roles[role]:
                issue("accounts." + role, "role", self.labels[role] + "须选择本公司启用的对应类别末级科目")
        values = {"accounts": mapping, "order_tax_rate": num(rate), "enabled": body["enabled"],
                  "changed_by": ctx.user_id, "changed_at": now_iso()}
        if old:
            row = self.repo.replace(c, self.profile_collection, ctx.tenant_id, ctx.company_id, values, expected_version=body["version"])
        else:
            row = self.repo.insert(c, self.profile_collection, ctx.tenant_id, values, document_id=ctx.company_id,
                                   company_id=ctx.company_id, owner_id=ctx.user_id)
        version = row["data_version"]
        self.repo.insert(c, self.revision_collection, ctx.tenant_id, values, document_id=stable_id(ctx.company_id, version),
                         owner_id=ctx.user_id, company_id=ctx.company_id, dept_id=ctx.dept_id)
        self.repo.append_event(c, ctx.tenant_id, ctx.user_id, self.topic, ctx.company_id,
                               {"version": version, "enabled": row["enabled"]}, company_id=ctx.company_id,
                               dept_id=ctx.dept_id, source_version=version)
        return {"version": version, "enabled": row["enabled"]}

    def draft(self, c, ctx, source, *, origin=None, revision=None):
        """Deterministic postings from validated active records, no arbitrary account input."""
        rule = self._profile(c, ctx)
        if revision is not None:
            # Voiding historical revenue or returning a deposit must clear
            # the same accounts even if the profile has since been remapped.
            prior = self.repo.get(c, self.revision_collection, ctx.tenant_id,
                                  stable_id(ctx.company_id, revision), missing_ok=True)
            if not prior or prior["company_id"] != ctx.company_id or prior["data_version"] != 1 or not prior["enabled"]:
                conflict("RULE_MISMATCH", "无法验证原记账规则")
            rule = {**prior, "data_version": revision}
        chart = self._chart(c, ctx, authorize=False)
        items = []
        def add(role, amount, debit):
            if not amount:
                return
            ref = rule["accounts"].get(role)
            account = chart.get(ref)
            if not account or (account["type"], account["direction"]) != self.roles[role]:
                conflict("POSTING_ACCOUNT", "请财务负责人核对记账规则中的" + self.labels[role] + "科目")
            items.append({"id": uuid4().hex, "account": ref, "summary": self.labels[role] + " " + source["code"],
                          "debit": _money(amount) if debit else "0", "credit": "0" if debit else _money(amount),
                          "currency": "CNY", "fx_rate": "1",
                          "aux_customer": source["customer"] if "customer" in (account.get("aux") or []) else None,
                          "aux_project": None, "aux_supplier": source["supplier"] if "supplier" in (account.get("aux") or []) else None})
        tag, day = self._entries(source, add)
        period_status = self.gl._period(c, ctx, day[:7])
        defn = self.records._definition(VOUCHER)
        row = self.records._new_record(c, ctx, defn)
        row.update(date=day, period=day[:7], period_status=period_status, type="general", source=tag,
                   source_ref=source["code"], lines=items, links=[link(origin or source, "source")])
        compute_formulas(defn, row, today=self.gl.today())
        validate_required(defn, row, today=self.gl.today())
        check_lines(row)
        self.repo.insert(c, BINDINGS, ctx.tenant_id, {
            "entity": source["entity"], "source_id": source["id"], "rule_version": rule["data_version"],
            "fingerprint": _facts(row)}, document_id=row["id"], company_id=ctx.company_id,
            owner_id=ctx.user_id, dept_id=ctx.dept_id)
        self.records._save(c, ctx, defn, row, "subledger_draft", reason=source["code"])
        source["links"].append(link(row, "derived"))
        return row

    def verify(self, c, ctx, row):
        binding = self.repo.get(c, BINDINGS, ctx.tenant_id, row["id"], missing_ok=True)
        if (not binding or binding["company_id"] != ctx.company_id or binding["data_version"] != 1
                or binding["fingerprint"] != _facts(row)):
            conflict("POSTING_MISMATCH", "业务凭证与记账依据不一致")
        return binding

    def undo(self, c, ctx, source, reason):
        targets = [x["id"] for x in source["links"] if x["entity"] == VOUCHER and x["relation"] == "derived"]
        if len(targets) != 1:
            conflict("POSTING_MISMATCH", "未找到唯一的来源凭证")
        old = self.records.purchasing._source(c, ctx, VOUCHER, targets[0])
        binding = self.verify(c, ctx, old)
        if binding["entity"] != source["entity"] or binding["source_id"] != source["id"]:
            conflict("POSTING_MISMATCH", "来源凭证绑定不符")
        self.gl._period(c, ctx, old["period"])
        updated = deepcopy(old)
        if old["state"] in {"draft", "withdrawn", "rejected"}:
            updated["state"] = "cancelled"
        elif old["state"] == "posted":
            self.records._authorize(c, ctx, VOUCHER + ":reverse", old)
            self.gl._reverse(c, ctx, updated, reason)
            updated["state"] = "reversed"
        else:
            conflict("POSTING_IN_REVIEW", "来源凭证正在审核或待过账，请先完成凭证处理")
        self.records._save(c, ctx, self.records._definition(VOUCHER), updated, "source_reversal", old, reason=reason)


class SalesPosting(PostingRules):
    name = "销售"
    missing_rule = "SALES_RULE_REQUIRED"
    profile_collection, revision_collection = PROFILE, REVISIONS
    topic = "finance.sales_rule.published"
    roles, labels, required = ROLES, LABELS, REQUIRED
    dimension = "customer"

    def _validate_mapping(self, mapping, rate):
        required = REQUIRED | ({"output_tax"} if rate else set())
        if (not isinstance(mapping, dict) or not required <= set(mapping) <= set(ROLES)
                or any(not isinstance(x, str) or not x for x in mapping.values())):
            issue("accounts", "mapping", "请配置应收、收入、银行科目，有税业务还须设置销项税科目")
        if mapping["receivable"] in {mapping.get(k) for k in ("bank", "cash", "draft", "online")}:
            issue("accounts", "mapping", "应收账款不能兼作收款科目")
        if mapping.get("advance") and mapping["advance"] == mapping.get("output_tax"):
            issue("accounts", "mapping", "预收款与销项税须使用不同科目")

    def _entries(self, source, add):
        if source["entity"] == "fin.ar_invoice":
            tag, day = "ar", source["invoice_date"]
            add("receivable", cents(source["total"], "total"), True)
            add("revenue", cents(source["amount"], "amount"), False)
            add("output_tax", cents(source["tax"], "tax"), False)
        elif source["entity"] == "fin.receipt":
            tag, day = "receipt", source["received_date"]
            add(source["method"], cents(source["amount"], "amount"), True)
            add("receivable", cents(source["applied_amount"], "applied_amount"), False)
            add("advance", cents(source["unapplied"], "unapplied"), False)
        elif source["entity"] == "ar.customer_refund":
            tag, day = "receipt", source["settled_date"]
            add("advance", cents(source["amount"], "amount"), True)
            add("bank", cents(source["amount"], "amount"), False)
        elif source["entity"] == "ar.advance_application":
            tag, day = "ar", source["settled_date"]
            amount = cents(source["amount"], "amount")
            reverse = bool(source["reverse_of"])
            add("receivable" if reverse else "advance", amount, True)
            add("advance" if reverse else "receivable", amount, False)
        elif source["entity"] == "ar.return_credit":
            tag, day = "ar", source["settled_date"]
            add("revenue", cents(source["net"], "net"), True)
            add("output_tax", cents(source["tax"], "tax"), True)
            add("receivable", cents(source["offset"], "offset"), False)
            add("advance", cents(source["released"], "released"), False)
        else:
            conflict("POSTING_SOURCE", "不支持的销售记账来源")
        return tag, day


class PurchasePosting(PostingRules):
    name = "采购"
    missing_rule = "PURCHASE_RULE_REQUIRED"
    profile_collection, revision_collection = "gl_purchase_rules", "gl_purchase_rule_versions"
    topic = "finance.purchase_rule.published"
    dimension = "supplier"
    roles = {"inventory": ("asset", "debit"), "input_tax": ("liability", "debit"),
             "payable": ("liability", "credit"), "bank": ("asset", "debit")}
    labels = {"inventory": "采购存货", "input_tax": "进项税", "payable": "应付账款", "bank": "银行存款"}
    required = {"inventory", "payable", "bank"}

    def _validate_mapping(self, mapping, rate):
        required = self.required | ({"input_tax"} if rate else set())
        if (not isinstance(mapping, dict) or not required <= set(mapping) <= set(self.roles)
                or any(not isinstance(v, str) or not v for v in mapping.values())
                or len(set(mapping.values())) != len(mapping)):
            issue("accounts", "mapping", "请分别配置采购存货、应付、银行科目，有税业务还须设置进项税科目")

    def _entries(self, source, add):
        if source["entity"] == "fin.ap_invoice":
            add("inventory", cents(source["amount"], "amount"), True)
            add("input_tax", cents(source["tax"], "tax"), True)
            add("payable", cents(source["total"], "total"), False)
            return "ap", source["invoice_date"]
        if source["entity"] == "fin.payment":
            amount = cents(source["amount"], "amount")
            add("payable", amount, True)
            add("bank", amount, False)
            return "payment", source["settled_date"]
        conflict("POSTING_SOURCE", "不支持的采购记账来源")


def install_sales_posting(router, services, context, command):
    posting = services.records.receivables.posting

    @router.get("/finance/sales-posting")
    def profile(request: Request):
        return posting.settings(context(request))

    @router.put("/finance/sales-posting")
    def configure(request: Request, body: dict):
        return command(request, "finance.sales-posting", body, CONFIGURE,
                       lambda c, ctx: posting.configure(c, ctx, body))

    @router.get("/finance/purchase-posting")
    def purchase_profile(request: Request):
        return services.records.payables.posting.settings(context(request))

    @router.put("/finance/purchase-posting")
    def configure_purchase(request: Request, body: dict):
        return command(request, "finance.purchase-posting", body, CONFIGURE,
                       lambda c, ctx: services.records.payables.posting.configure(c, ctx, body))

