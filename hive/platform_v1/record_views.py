"""Projection of a single page with permission-scoped, batched references."""
from collections import defaultdict

from . import catalog
from .authorization import ReadPermissions
from .subledger import BOUND

_EVIDENCE = {
    ("fin.payment", "execute"): "请登记线下转账的银行交易参考号，等待独立复核。系统不会发起转账。",
    ("crm.quote", "send"): "请登记线下送达凭据编号。",
    ("crm.quote", "accept"): "请登记客户确认凭据编号。",
    ("crm.contract", "sign"): "请登记线下签署凭据编号。",
    ("erp.delivery", "deliver"): "请登记客户签收凭据编号，系统不会向承运商发送请求。",
    ("erp.sales_return", "close"): "请核对退货凭据和已开票的抵减金额，确认后将释放对应授信。此操作不会发起付款。",
}
_CONFIRM = {
    ("fin.ap_invoice", "match"): "将确认应付、回写采购订单，并按采购记账规则生成待审核凭证。",
    ("fin.ap_invoice", "reverse"): "将退回本张发票占用的合格数量，并同步处理关联凭证。",
    ("fin.ar_invoice", "issue"): "登记内部应收并生成待审核凭证，不会调用税控系统或开出外部发票。",
    ("fin.receipt", "confirm"): "请核实到账流水。确认后将核销应收、回写订单，并生成待审核凭证。",
    ("fin.ar_invoice", "reverse"): "将同步冲销应收、订单开票额和关联凭证，不会调用税控平台。",
    ("fin.receipt", "reverse"): "将同步撤销本笔核销、恢复信用占用并冲销关联凭证，不会向银行发起退款。",
}


def title(defn, record):
    for key in (defn.get("titleField"), defn.get("codeField"), "code"):
        if key and record.get(key) and record.get("_access", {}).get(key) not in {"none", "mask"}:
            return str(record[key])
    return defn["name"] + " · " + record["id"][:8]


class RecordView:
    def __init__(self, service, c, ctx, defn):
        self.service, self.c, self.ctx, self.defn = service, c, ctx, defn
        self.auth = service.authorization
        self.scope = ReadPermissions(self.auth, ctx, c)
        self.eff = self.scope.eff
        self.names = {}

    def page(self, rows, *, enrich=False, detail=False, references_only=False):
        """Resolve titles and links once per entity; no lookup for off-page rows."""
        self.names.clear()
        targets = defaultdict(set)
        projected = []
        for raw in rows:
            record = self.scope.project(self.defn, raw)
            record["version"] = record.pop("data_version")
            projected.append(record)
            if references_only:
                record.pop("links", None)
            for link in record.get("links", []):
                targets[link["entity"]].add(link["id"])
            if not enrich:
                continue
            for field in self.defn["fields"]:
                key = field["key"]
                if (field["type"] == "ref" and record.get(key)
                        and record["_access"].get(key) not in {"none", "mask"}):
                    targets[field["ref"]].add(record[key])
            if detail:
                for field in (self.defn.get("lines") or {}).get("fields", []):
                    if field["type"] != "ref" or self.auth.field_access(
                            self.ctx, self.defn, field, eff=self.eff) in {"none", "mask"}:
                        continue
                    targets[field["ref"]].update(
                        line[field["key"]] for line in record.get("lines", []) if line.get(field["key"]))
        for entity, ids in targets.items():
            found = self.service.repo.get_many(self.c, self.service.collection(entity), self.ctx.tenant_id, ids)
            definition = self.service._definition(entity) if enrich else None
            for identifier, other in found.items():
                if self.scope.visible(other):
                    self.names[entity, identifier] = (
                        title(definition, self.scope.project(definition, other)) if enrich else "")
        for raw, record in zip(rows, projected, strict=True):
            if record.get("links"):
                record["links"] = [
                    {k: link[k] for k in ("entity", "id", "relation")}
                    for link in record["links"] if (link["entity"], link["id"]) in self.names
                ]
            if enrich:
                if references_only:
                    record.update(_title=title(self.defn, record), _titles=self._titles(record, detail))
                else:
                    self.enrich(raw, record, detail=detail)
        return projected

    def _name(self, entity, identifier):
        return self.names.get((entity, identifier), "受限记录")

    def _titles(self, record, detail):
        titles = {}
        for f in self.defn["fields"]:
            key = f["key"]
            if (f["type"] == "ref" and record.get(key)
                    and record["_access"].get(key) not in {"none", "mask"}):
                titles[key] = self._name(f["ref"], record[key])
        if detail:
            for f in (self.defn.get("lines") or {}).get("fields", []):
                if f["type"] != "ref" or self.auth.field_access(self.ctx, self.defn, f, eff=self.eff) in {"none", "mask"}:
                    continue
                for line in record.get("lines", []):
                    value = line.get(f["key"])
                    if value:
                        titles[f["ref"] + ":" + value] = self._name(f["ref"], value)
        return titles

    def enrich(self, raw, projected, *, detail=False):
        entity = self.defn["key"]
        projected.update(_title=title(self.defn, projected), _titles=self._titles(projected, detail),
                         _via="当前任职及数据权限")
        if not detail:
            return projected

        def allowed(action):
            return self.scope.visible(raw, action)

        same_company = raw["company_id"] == self.ctx.company_id or raw.get("scope") == "tenant"
        editable = []
        if same_company and allowed("update"):
            initial = catalog.state_editable(self.defn, raw["state"])
            editable = [f["key"] for f in self.defn["fields"] if not f.get("system") and not f.get("formula")
                        and (initial or raw["state"] in f.get("editableIn", []))
                        and projected["_access"].get(f["key"]) == "write"]
            if initial and self.defn.get("lines"):
                editable.append("lines")
        if entity == "erp.delivery":
            editable = [k for k in editable if k not in {"sales_order", "warehouse"}]
        if entity == "fin.ar_invoice":
            editable = [k for k in editable if k not in {"sales_order", "golden_tax_no", "service_ticket", "project"}]
        if entity == "fin.ap_invoice":
            editable = [k for k in editable if k not in {"supplier", "purchase_order"}]
        if entity == "fin.payment":
            editable = [k for k in editable if k not in {"supplier", "type", "payee", "payee_account"}]
        bound = entity == "fin.voucher" and raw.get("source") in BOUND
        derived = entity == "fin.ar_invoice" and raw.get("sales_order")
        if derived:
            editable = [k for k in editable if k in {"invoice_date", "due_date"}]
        projected["_editable"] = [] if bound else editable
        projected["_can"] = {action: allowed(action) for action in ("print", "share", "attach", "history")}
        if same_company and entity == "fin.receipt" and raw["state"] == "confirmed":
            projected["_can"]["refund_history"] = allowed("refund") or allowed("reverse")
            from .advances import can_read_balances
            from .finance import cents
            projected["_can"]["advance_history"] = (
                allowed("allocate") and raw["method"] == "bank" and raw["currency"] == "CNY"
                and can_read_balances(self.scope, self.defn, self.service._definition("fin.ar_invoice"))
                and bool(cents(raw["unapplied"], "unapplied") or cents(raw.get("released_amount") or 0, "released_amount"))
            )
        if same_company and entity == "erp.sales_return" and raw["state"] == "closed":
            projected["_can"]["credit_history"] = any(
                x["relation"] == "adjusted" and x["entity"] == "fin.ar_invoice" for x in raw["links"]
            ) and self.auth.decision(self.eff, "fin.ar_invoice:read")["allowed"]
        if detail and self.defn.get("lifecycle") and projected["_can"]["history"]:
            states = self.service.repo.recent_states(self.c, self.ctx.tenant_id, entity, raw["id"], raw["company_id"])
            if states and states[-1] == raw["state"]:
                projected["_state_history"] = states
        if entity == "fin.payment" and same_company and raw.get("type") == "supplier":
            independent = self.ctx.user_id not in {raw["created_by"], raw.get("submitted_by")}
            projected["_can"]["void_approval"] = independent and raw["state"] == "approved" and allowed("cancel")
            projected["_can"]["bank_rejection"] = independent and raw["state"] == "executing" and allowed("mark_failed")
        projected["_can"]["delete"] = bool(same_company and allowed("delete")
            and (not self.defn.get("lifecycle") or raw["state"] == self.defn["lifecycle"]["initial"])
            and entity != "erp.delivery" and not bound and not derived
            and not (entity in self.service.payables.entities and raw.get("links")))
        actions = []
        for step in self.defn.get("lifecycle", {}).get("transitions", []):
            if step.get("internal") or raw["state"] not in step["from"]:
                continue
            action, effect = step["action"], step.get("effect")
            if entity == "fin.ap_invoice":
                if action == "match" and projected.get("match_status") != "matched":
                    continue
                if action == "submit" and projected.get("match_status") != "variance":
                    continue
            permission = step.get("permission", entity + ":" + action)
            source = self.service._destination(entity, action)
            block = None
            if not same_company:
                block = "请切换到单据所属公司"
            elif effect and effect not in catalog.IMPLEMENTED_EFFECTS | catalog.PARTIAL_EFFECTS:
                block = "该业务操作尚未接通"
            elif bound and action in {"cancel", "reverse"}:
                block = "请从来源业务单据更正"
            elif entity == "fin.payment" and raw.get("type") != "supplier" and action != "cancel":
                block = "目前只支持供应商付款登记"
            elif (entity, action) == ("erp.sales_return", "close") and not self.auth.decision(
                    self.eff, "fin.ar_invoice:reverse")["allowed"]:
                block = "需要应收冲销权限"
            elif not allowed("read" if source else action) or not self.auth.decision(
                    self.eff, permission, None if source else raw)["allowed"]:
                block = "当前任职无此操作权限"
            elif step.get("sod") and self.ctx.user_id == raw.get(
                    "created_by" if step["sod"] == "creator" else "submitted_by"):
                block = "需由另一位有权人员操作"
            evidence = _EVIDENCE.get((entity, action))
            label = {("fin.ar_invoice", "issue"): "登记内部应收", ("fin.payment", "execute"): "登记银行交易号"}.get(
                (entity, action), step["label"])
            confirm = evidence or _CONFIRM.get((entity, action)) or step.get("confirm")
            if (entity, action) == ("fin.receipt", "refund"):
                label = "登记客户退款"
                confirm = "登记已在银行办理的支出，等待另一人核对流水。登记不会操作银行账户。"
            if (entity, action) == ("erp.sales_return", "close"):
                label = "财务核对退货"
            outgoing = entity == "fin.bank_statement" and raw.get("direction") == "out"
            if outgoing and action == "match":
                label = "复核支出"
                confirm = "按交易号、户名和金额核对供应商付款或客户退款。首次确认会更新结算余额并生成待审核凭证。"
            if outgoing and action == "unmatch":
                confirm = "仅解除对账关联，已付金额和凭证保持不变，不会撤销转账。"
            actions.append({"action": action, "label": label, "to": step.get("to") or "",
                            "reason": bool(step.get("reason") or evidence), "sensitive": bool(step.get("sensitive") or outgoing),
                            "confirm": confirm,
                            "tone": step.get("tone", "default"),
                            "allowed": not block, "blocked_reason": block})
        projected["_actions"] = actions
        return projected

