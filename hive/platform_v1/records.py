"""Transactional business records with strict contracts and fail-closed effects.

Every command, history snapshot and outbox event commits on one repository
connection. The original department and company are immutable record facts.
"""
from __future__ import annotations

import copy
import hashlib
import json
import unicodedata
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import catalog
from .bank import BankReconciliation, STATEMENT
from .contracts import PlatformError
from .purchasing import Purchasing
from .sales import Sales
from .finance import Finance, PERIOD
from .record_views import RecordView
from .receivables import Receivables, INVOICE
from .payables import Payables
from .purchase_matching import AP, PAYMENT
from .supplier_payments import SupplierPayments
from .customer_refunds import CustomerRefunds
from .advances import AdvanceApplications
from .return_credits import ReturnCredits
from .sales_costs import SalesCosts
from .subledger import BOUND
from .validation import (NUMERIC_TYPES, compute_formulas, decimal_value, empty,
                         evaluate, expression_values, issue, normalize, validate_required)

_META = frozenset({"id", "tenant_id", "company_id", "dept_id", "owner_id", "data_version", "created_at", "updated_at"})
_RESERVED = _META | {"entity", "state", "scope", "created_by", "updated_by", "submitted_by", "links", "shares",
                     "workflow_instance_id", "deleted_at", "_access", "version"}


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def _canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise PlatformError(422, "INVALID_INPUT", "请求内容不是有效JSON") from exc


def _normal_text(value):
    return unicodedata.normalize("NFKC", str(value)).strip().casefold()


def _payload(record):
    return {key: copy.deepcopy(value) for key, value in record.items() if key not in _META}


class RecordsService:
    def __init__(self, repo, authorization=None, workflow=None):
        self.repo = repo
        self.authorization = authorization
        self.workflow = workflow
        self.purchasing = Purchasing(self)
        self.sales = Sales(self, today)
        self.finance = Finance(self, today)
        self.receivables = Receivables(self, today)
        self.payables = Payables(self, today)
        self.payments = SupplierPayments(self)
        self.costs = SalesCosts(self)
        self.bank = BankReconciliation(self)
        self.refunds = CustomerRefunds(self)
        self.credits = ReturnCredits(self)
        self.advances = AdvanceApplications(self)

    @staticmethod
    def collection(entity):
        return f"records.{entity}"

    def _authorize(self, c, ctx, permission, record=None):
        if self.authorization is None:
            raise PlatformError(403, "AUTHORIZATION_UNAVAILABLE", "权限服务尚未就绪")
        return self.authorization.require(ctx, permission, record=record, c=c)

    def _visible(self, c, ctx, record, action="read"):
        return (not record.get("deleted_at") and record.get("tenant_id") == ctx.tenant_id
                and self.authorization.visible(ctx, record, action=action, c=c))

    def _project(self, c, ctx, defn, record):
        projected = self.authorization.project(ctx, defn, copy.deepcopy(record), c=c)
        if projected.get("links"):
            # A workflow participant can have access to just one side of a
            # handoff. Re-check even historical snapshots and command replays.
            links = []
            for link in projected["links"]:
                target = self.repo.get(c, self.collection(link["entity"]), ctx.tenant_id,
                                       link["id"], missing_ok=True)
                if target and self._visible(c, ctx, target):
                    links.append({key: link[key] for key in ("entity", "id", "relation")})
            projected["links"] = links
        # Keep the BOM/routing business revision distinct from the concurrency
        # revision; their legacy schema used the same key for both concepts.
        projected["version"] = record["data_version"]
        projected.pop("data_version", None)
        return projected

    def _all(self, c, entity, tenant_id):
        offset = 0
        while True:
            batch = self.repo.list(c, self.collection(entity), tenant_id, limit=1000, offset=offset)
            yield from batch
            if len(batch) < 1000:
                break
            offset += len(batch)

    def get_in_transaction(self, c, ctx, entity, record_id, *, action="read", workflow_internal=False, lock=False):
        catalog.definition(entity)
        record = self.repo.get(c, self.collection(entity), ctx.tenant_id, record_id, missing_ok=True, lock=lock)
        if record is None or record.get("deleted_at"):
            raise PlatformError(404, "NOT_FOUND", "记录不存在或不可访问")
        self._authorize(c, ctx, f"{entity}:{action}", record)
        if not self._visible(c, ctx, record, action):
            raise PlatformError(404, "NOT_FOUND", "记录不存在或不可访问")
        return record

    def get(self, ctx, entity, record_id, *, view=False):
        with self.repo.read() as c:
            record = self.get_in_transaction(c, ctx, entity, record_id)
            defn = self._definition(entity)
            return RecordView(self, c, ctx, defn).page([record], enrich=view, detail=True)[0]

    def _definition(self, entity):
        defn = catalog.definition(entity)
        if entity in catalog.SCHEMA_CONFLICTS:
            field = next(f for f in defn["fields"] if f["key"] == "version")
            field["key"] = "business_version"
            defn["dedupe"] = [["business_version" if name == "version" else name for name in group]
                               for group in defn.get("dedupe", [])]
        return defn

    def _check_version(self, record, expected_version):
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
            raise PlatformError(422, "VERSION_REQUIRED", "请提供正整数记录版本")
        if record["data_version"] != expected_version:
            raise PlatformError(409, "VERSION_CONFLICT", "记录已修改，请刷新后合并修改",
                                details={"current_version": record["data_version"],
                                         "updated_at": record.get("updated_at")})

    def _input(self, defn, incoming, *, create=False):
        if not isinstance(incoming, dict):
            raise PlatformError(422, "INVALID_INPUT", "业务字段必须为对象")
        value = copy.deepcopy(incoming)
        if defn["key"] in catalog.SCHEMA_CONFLICTS and create and "version" in value:
            if "business_version" in value and value["business_version"] != value["version"]:
                issue("business_version", "conflict", "业务版本输入不一致")
            value["business_version"] = value.pop("version")
        known = {f["key"] for f in defn["fields"]} | ({"lines"} if defn.get("lines") else set())
        for key in value:
            if key not in known:
                issue(key, "unknown_field" if key not in _RESERVED else "managed_field", "字段未知或由服务端维护")
        return value

    def _apply(self, c, ctx, defn, record, incoming, *, create=False):
        values = self._input(defn, incoming, create=create)
        # Field authorization inspects individual line keys and must never
        # receive a malformed iterable before structural validation.
        if "lines" in values:
            lines = values["lines"]
            if not isinstance(lines, list) or len(lines) > 1000:
                issue("lines", "array", "明细必须为最多1000行的数组")
            for i, line in enumerate(lines):
                if not isinstance(line, dict):
                    issue(f"lines.{i}", "object", "明细行必须为对象")
        self.authorization.writable(ctx, defn, values, record=record, c=c)
        editable = create or catalog.state_editable(defn, record["state"])
        for f in defn["fields"]:
            key = f["key"]
            if create:
                if "default" in f:
                    record[key] = normalize(f, f["default"])
                if f.get("defaultExpr"):
                    scope = {**expression_values(defn["fields"], record), "user": {"id": ctx.user_id}}
                    record[key] = normalize(f, evaluate(f["defaultExpr"], scope, today=today()))
                if f.get("system") and f["type"] in NUMERIC_TYPES:
                    record.setdefault(key, 0 if f["type"] == "int" else "0")
            if key not in values:
                continue
            if f.get("system") or f.get("formula"):
                issue(key, "managed_field", "字段由服务端维护")
            if not editable and record["state"] not in f.get("editableIn", []):
                raise PlatformError(409, "RECORD_LOCKED", "当前状态不允许修改记录")
            record[key] = normalize(f, values[key])
        if "lines" in values:
            if not editable:
                raise PlatformError(409, "RECORD_LOCKED", "当前状态不允许修改明细")
            self._apply_lines(c, ctx, defn, record, values["lines"])
        elif create and defn.get("lines"):
            record["lines"] = []
        return values

    def _apply_lines(self, c, ctx, defn, record, incoming):
        old = {line["id"]: line for line in record.get("lines", []) if line.get("id")}
        out, used = [], set()
        fields = defn["lines"]["fields"]
        known = {f["key"] for f in fields}
        for index, data in enumerate(incoming):
            path = f"lines.{index}."
            if set(data) - known - {"id"}:
                issue(path[:-1], "unknown_field", "明细含未知字段")
            line_id = data.get("id")
            if line_id is not None and (not isinstance(line_id, str) or line_id not in old or line_id in used):
                issue(path + "id", "line_identity", "明细标识未知或重复")
            line_id = line_id or uuid.uuid4().hex
            used.add(line_id)
            line = {"id": line_id}
            for f in fields:
                key = f["key"]
                if key in data and (f.get("system") or f.get("formula")):
                    # Echoing a previously projected, unchanged computed value is
                    # useful for form editors; alteration remains forbidden.
                    if key not in old.get(line_id, {}) or data[key] != old[line_id][key]:
                        issue(path + key, "managed_field", "明细字段由服务端维护")
                if f.get("system"):
                    if line_id in old:
                        line[key] = old[line_id].get(key)
                    elif f["type"] in NUMERIC_TYPES:
                        line[key] = 0 if f["type"] == "int" else "0"
                elif not f.get("formula"):
                    line[key] = normalize(f, data.get(key, old.get(line_id, {}).get(key, f.get("default"))), path + key)
            out.append(line)
        record["lines"] = out

    def _validate(self, c, ctx, defn, record, before=None, *, source=None):
        compute_formulas(defn, record, today=today())
        validate_required(defn, record, today=today())
        self._references(c, ctx, defn, record, before)
        self._unique(c, ctx, defn, record)
        self._business_rules(c, ctx, defn, record)
        self.purchasing.validate(c, ctx, record, before)
        self.sales.validate(ctx, record, before, c=c, source=source)
        self.finance.validate(c, ctx, record, before)
        self.receivables.validate(c, ctx, record, before, source)
        self.payables.validate(c, ctx, record, before)
        self.bank.validate(c, ctx, record, before)

    def _references(self, c, ctx, defn, record, before):
        def check(fields, values, old=None, prefix=""):
            for f in fields:
                value, key = values.get(f["key"]), f["key"]
                if empty(value) or f.get("formula"):
                    continue
                if old and value == old.get(key):
                    continue
                path = prefix + key
                if f["type"] == "ref":
                    target = self.repo.get(c, self.collection(f["ref"]), ctx.tenant_id, value, missing_ok=True)
                    if not target or target.get("deleted_at") or not self._visible(c, ctx, target):
                        issue(path, "ref", "引用不存在或不可访问")
                    target_def = catalog.definition(f["ref"])
                    self._authorize(c, ctx, f"{f['ref']}:read", target)
                    if target_def.get("master") and target_def.get("lifecycle", {}).get("states", {}).get("active") and target["state"] != "active":
                        issue(path, "ref_inactive", "新引用的主数据须为生效状态")
                    if target_def["scope"] != "tenant" and target.get("company_id") != record["company_id"]:
                        issue(path, "ref_company", "禁止隐含跨公司业务引用")
                elif f["type"] in {"dept", "company"}:
                    collection = "org_departments" if f["type"] == "dept" else "org_companies"
                    target = self.repo.get(c, collection, ctx.tenant_id, value, missing_ok=True)
                    if not target or not target.get("active", True):
                        issue(path, "ref", "组织引用不存在或已停用")
                    company_id = target.get("company_id") if f["type"] == "dept" else target["id"]
                    if company_id != record["company_id"]:
                        issue(path, "ref_company", "组织引用不属于记录公司")
                elif f["type"] == "user":
                    from hive.identity import active_principal
                    from hive.store import AccessError, Principal
                    try:
                        active_principal(self.repo.store, c, Principal(value, ctx.tenant_id, "", ""))
                    except AccessError:
                        issue(path, "ref", "人员不存在、不可用或不属于本租户")
                    profile = self.repo.get(c, "org_profiles", ctx.tenant_id, value, missing_ok=True)
                    if profile and profile.get("status", "active") != "active":
                        issue(path, "ref", "人员已停用或离职")
                elif f["type"] == "file" and value:
                    raise PlatformError(409, "ATTACHMENTS_UNAVAILABLE", "附件可信归属和存储服务尚未接入")
        check(defn["fields"], record, before)
        if defn.get("lines"):
            old = {line.get("id"): line for line in (before or {}).get("lines", [])}
            for index, line in enumerate(record.get("lines", [])):
                check(defn["lines"]["fields"], line, old.get(line["id"]), f"lines.{index}.")

    def _unique(self, c, ctx, defn, record):
        groups = [[f["key"]] for f in defn["fields"] if f.get("unique")] + defn.get("dedupe", [])
        relevant = [g for g in groups if all(not empty(record.get(key)) for key in g)]
        if not relevant:
            return
        for other in self._all(c, defn["key"], ctx.tenant_id):
            if other["id"] == record["id"] or other.get("deleted_at"):
                continue
            if defn["scope"] != "tenant" and other.get("company_id") != record["company_id"]:
                continue
            for group in relevant:
                if all(_normal_text(record[key]) == _normal_text(other.get(key, "")) for key in group):
                    # No duplicate title or id is disclosed from another owner's
                    # private record, even though the uniqueness rule still holds.
                    raise PlatformError(409, "DUPLICATE", "唯一字段或业务组合已存在",
                                        fields=[{"field": key, "code": "unique", "message": "已存在"} for key in group])

    def _business_rules(self, c, ctx, defn, record):
        key = defn["key"]
        for start, end in [("start_date", "end_date"), ("start", "end")]:
            if record.get(start) and record.get(end) and record[start] > record[end]:
                issue(end, "date_order", "结束时间不得早于开始时间")
        if key == "mdm.fx_rate":
            if record.get("from") == record.get("to"):
                issue("to", "currency_pair", "汇率的源币种与目标币种必须不同")
            if Decimal(record["rate"]) <= 0:
                issue("rate", "positive", "汇率必须大于零")
            record["pair"] = f"{record['from']}/{record['to']}"
        if key == "mdm.uom" and record.get("ratio") is not None and Decimal(record["ratio"]) <= 0:
            issue("ratio", "positive", "计量换算系数必须大于零")
        if key in {"crm.quote", "crm.contract"} and record.get("opportunity"):
            source = self.repo.get(c, self.collection("crm.opportunity"), ctx.tenant_id, record["opportunity"], missing_ok=True)
            if source and source.get("customer") != record.get("customer"):
                issue("customer", "source_mismatch", "客户必须与来源商机一致")
        if key == "crm.followup" and record.get("opportunity"):
            source = self.repo.get(c, self.collection("crm.opportunity"), ctx.tenant_id, record["opportunity"], missing_ok=True)
            if source and source.get("customer") != record.get("customer"):
                issue("customer", "source_mismatch", "跟进客户必须与商机客户一致")

    def _allocate_code(self, c, ctx, defn):
        # A real transactionally locked counter, partitioned by tenant/company and
        # day. No MAX(existing_code)+1 race and no browser-generated authority.
        key = f"{ctx.company_id}.{defn['numbering']}.{today()}"
        counter = self.repo.get(c, "record_sequences", ctx.tenant_id, key, lock=True, missing_ok=True)
        if counter:
            value = counter["value"] + 1
            self.repo.replace(c, "record_sequences", ctx.tenant_id, key, {"value": value}, expected_version=counter["data_version"])
        else:
            value = 1
            self.repo.insert(c, "record_sequences", ctx.tenant_id, {"value": value}, document_id=key, owner_id=ctx.user_id)
        return f"{defn['numbering']}-{today().replace('-', '')}-{value:06d}"

    def _save(self, c, ctx, defn, record, action, before=None, *, reason=None):
        record["updated_by"] = ctx.user_id
        if before:
            saved = self.repo.replace(c, self.collection(defn["key"]), ctx.tenant_id, record["id"], _payload(record),
                                      expected_version=before["data_version"])
        else:
            saved = self.repo.insert(c, self.collection(defn["key"]), ctx.tenant_id, _payload(record), document_id=record["id"],
                                     owner_id=ctx.user_id, company_id=record["company_id"], dept_id=record["dept_id"])
        changed = [key for key in set(saved) | set(before or {}) if key not in _META and saved.get(key) != (before or {}).get(key)]
        self.repo.insert(c, "record_history", ctx.tenant_id,
                         {"entity": defn["key"], "record_id": saved["id"], "record_version": saved["data_version"],
                          "action": action, "actor_id": ctx.user_id, "reason": reason, "snapshot": saved,
                          "changed_fields": sorted(changed)}, owner_id=ctx.user_id,
                         company_id=saved["company_id"], dept_id=saved["dept_id"])
        self.repo.append_event(c, ctx.tenant_id, ctx.user_id, f"{defn['key']}.{action}", saved["id"],
                               {"entity": defn["key"], "record_id": saved["id"], "version": saved["data_version"],
                                "changed_fields": sorted(changed), "assignment_id": ctx.assignment_id},
                               company_id=saved["company_id"], dept_id=saved["dept_id"], source_version=saved["data_version"])
        return saved

    def _write(self, ctx, entity, action, command, idempotency_key, operation, *, before_replay=None):
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
            raise PlatformError(422, "IDEMPOTENCY_REQUIRED", "写入必须提供有效幂等键")
        defn = self._definition(entity)
        fingerprint = hashlib.sha256(_canonical({"entity": entity, "action": action, "command": command,
            "context": {key: getattr(ctx, key) for key in ("user_id", "tenant_id", "company_id", "dept_id", "position_id", "assignment_id", "device")}}).encode()).hexdigest()
        command_id = hashlib.sha256(f"{ctx.user_id}\n{idempotency_key}".encode()).hexdigest()
        # Generating a receipt uses read access to the source and create
        # access to the destination, as specified by the registry transition.
        destination = self._destination(entity, action)
        source_action = "read" if destination else action
        with self.repo.transaction() as c:
            # A conditional policy (e.g. a large payment) must evaluate the
            # stored resource, never the caller's payload or an empty object.
            # The operation and replay path recheck after acquiring the locks.
            current_id = command.get("id") if action != "create" else None
            resource = (self.repo.get(c, self.collection(entity), ctx.tenant_id, current_id, missing_ok=True)
                        if isinstance(current_id, str) and current_id else None)
            self._authorize(c, ctx, f"{entity}:{source_action}", resource)
            if (entity in self.purchasing.entities or entity in self.payables.entities
                    or entity in {PERIOD, STATEMENT, "fin.voucher"}):
                self.repo.lock(c, ctx.tenant_id, "procurement:" + str(ctx.company_id))
            # Closing inspects both ledgers. Serialize it in the same order as
            # invoice commands so PostgreSQL cannot mix two shipment revisions.
            if entity in self.sales.entities or entity in self.receivables.entities or entity in {PERIOD, STATEMENT, "fin.voucher"}:
                self.repo.lock(c, ctx.tenant_id, "sales:" + str(ctx.company_id))
            if (entity in self.finance.entities or entity in self.receivables.entities
                    or entity in self.payables.entities or entity in {STATEMENT, "erp.sales_return"} or destination in {INVOICE, AP}):
                self.finance.lock(c, ctx)
            self.repo.lock(c, ctx.tenant_id, "records:" + entity)
            self.repo.lock(c, ctx.tenant_id, "record-command:" + command_id)
            previous = self.repo.get(c, "record_commands", ctx.tenant_id, command_id, lock=True, missing_ok=True)
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise PlatformError(409, "IDEMPOTENCY_CONFLICT", "幂等键已绑定其他操作或请求内容")
                saved = previous["result"]
                current = self.repo.get(c, self.collection(entity), ctx.tenant_id, saved["id"], missing_ok=True)
                if current is None or not self.authorization.visible(ctx, current, action="read", c=c):
                    raise PlatformError(404, "NOT_FOUND", "记录不存在或不可访问")
                self._authorize(c, ctx, f"{entity}:{source_action}", current)
                if before_replay:
                    before_replay(c, current)
                if destination:
                    self._authorize(c, ctx, destination + ":create")
            else:
                saved = operation(c, defn)
                self.repo.insert(c, "record_commands", ctx.tenant_id, {"fingerprint": fingerprint, "result": saved,
                    "operation": f"{entity}:{action}", "assignment_id": ctx.assignment_id}, document_id=command_id,
                    owner_id=ctx.user_id, company_id=ctx.company_id, dept_id=ctx.dept_id)
            if action == "delete":
                return {"id": saved["id"], "deleted": True, "version": saved["data_version"]}
            return self._project(c, ctx, defn, saved)

    def _new_record(self, c, ctx, defn):
        record = {"id": uuid.uuid4().hex, "entity": defn["key"], "tenant_id": ctx.tenant_id,
                "company_id": ctx.company_id, "dept_id": ctx.dept_id, "owner_id": ctx.user_id,
                "scope": defn["scope"], "state": defn.get("lifecycle", {}).get("initial", "active"),
                "created_by": ctx.user_id, "updated_by": ctx.user_id, "links": [], "shares": []}
        if defn.get("codeField") and defn.get("numbering"):
            record[defn["codeField"]] = self._allocate_code(c, ctx, defn)
        return record

    def _create_in_transaction(self, c, ctx, defn, incoming, *, source=None):
        record = self._new_record(c, ctx, defn)
        self._apply(c, ctx, defn, record, incoming, create=True)
        if source:
            record["links"].append({"entity": source["entity"], "id": source["id"], "relation": "source"})
        self._validate(c, ctx, defn, record, source=source)
        self._authorize(c, ctx, defn["key"] + ":create", record)
        return self._save(c, ctx, defn, record, "created")

    def create(self, ctx, entity, incoming, *, idempotency_key):
        return self._write(ctx, entity, "create", incoming, idempotency_key,
                           lambda c, defn: self._create_in_transaction(c, ctx, defn, incoming))

    def update(self, ctx, entity, record_id, incoming, version=None, *, expected_version=None, idempotency_key):
        expected = expected_version if expected_version is not None else version
        def operation(c, defn):
            old = self.get_in_transaction(c, ctx, entity, record_id, action="update")
            self._check_version(old, expected)
            if entity == "fin.voucher" and (old["state"] != "draft" or old.get("source") in BOUND):
                raise PlatformError(409, "RECORD_LOCKED", "只有手工草稿凭证可以修改，业务凭证请从来源单据更正")
            record = copy.deepcopy(old)
            self._apply(c, ctx, defn, record, incoming)
            self._validate(c, ctx, defn, record, old)
            return self._save(c, ctx, defn, record, "updated", old)
        return self._write(ctx, entity, "update", {"id": record_id, "version": expected, "input": incoming}, idempotency_key, operation)

    def _destination(self, entity, action):
        if (entity, action) == ("erp.purchase_order", "invoice"):
            return AP
        if (entity, action) == (AP, "pay"):
            return PAYMENT
        if (entity, action) == ("erp.sales_order", "invoice"):
            return INVOICE
        if (entity, action) == ("erp.sales_order", "ship"):
            return "erp.delivery"
        return self.purchasing.destination(entity, action)

    def _referenced_by(self, c, ctx, entity, record_id):
        for defn in catalog.definitions():
            refs = [f["key"] for f in defn["fields"] if f.get("ref") == entity]
            line_refs = [f["key"] for f in defn.get("lines", {}).get("fields", []) if f.get("ref") == entity]
            if not refs and not line_refs:
                continue
            for candidate in self._all(c, defn["key"], ctx.tenant_id):
                if candidate.get("deleted_at") or candidate["id"] == record_id and defn["key"] == entity:
                    continue
                if (entity == "erp.purchase_order" and defn["key"] == "erp.receipt"
                        and candidate["state"] in {"cancelled", "reversed"}):
                    continue
                if (entity == "erp.purchase_request" and defn["key"] == "erp.purchase_order"
                        and candidate["state"] == "cancelled"):
                    continue
                if (entity == "erp.sales_order" and defn["key"] == "erp.delivery"
                        and candidate["state"] == "cancelled"):
                    continue
                if any(candidate.get(key) == record_id for key in refs) or any(line.get(key) == record_id for line in candidate.get("lines", []) for key in line_refs):
                    return True
        return False

    def remove(self, ctx, entity, record_id, version=None, *, expected_version=None, idempotency_key):
        expected = expected_version if expected_version is not None else version
        def operation(c, defn):
            old = self.get_in_transaction(c, ctx, entity, record_id, action="delete")
            self._check_version(old, expected)
            self.purchasing.check_delete(old)
            self.sales.check_delete(old)
            self.finance.check_delete(c, ctx, old)
            self.bank.check_delete(c, ctx, old)
            if (entity in self.payables.entities and old.get("links") or
                    entity == "fin.voucher" and old.get("source") in BOUND or
                    entity == INVOICE and old.get("sales_order")):
                raise PlatformError(409, "SOURCE_LOCKED", "来源派生单据不能删除，请从来源更正或作废")
            if defn.get("lifecycle") and old["state"] != defn["lifecycle"]["initial"]:
                raise PlatformError(409, "DELETE_NOT_ALLOWED", "仅初始草稿可以删除，其他状态请使用正式生命周期操作")
            if self._referenced_by(c, ctx, entity, record_id):
                raise PlatformError(409, "REFERENCED", "已有其他业务记录引用，不能删除")
            record = {**old, "deleted_at": now()}
            return self._save(c, ctx, defn, record, "deleted", old)
        return self._write(ctx, entity, "delete", {"id": record_id, "version": expected}, idempotency_key, operation)

    delete = remove

    def _effect(self, c, ctx, defn, record, transition, reason, *, warehouse=None, confirmed=False):
        effect = transition.get("effect")
        if effect and effect not in catalog.IMPLEMENTED_EFFECTS | catalog.PARTIAL_EFFECTS:
            raise PlatformError(409, "DOMAIN_EFFECT_UNAVAILABLE", "此领域操作尚未实现，状态未推进",
                                details={"entity": defn["key"], "effect": effect})
        action = transition["action"]
        if self.payables.apply(c, ctx, record, action, reason) or self.payments.apply(c, ctx, record, action, reason):
            return
        if self.bank.apply(c, ctx, record, action, reason, confirmed=confirmed):
            return
        if self.receivables.apply(c, ctx, record, action, reason):
            return
        if self.finance.apply(c, ctx, record, transition, reason):
            return
        if self.purchasing.apply(c, ctx, record, transition, reason, warehouse=warehouse):
            return
        if self.sales.apply(c, ctx, record, transition, reason, warehouse=warehouse):
            return
        allowed = defn["system"] in {"mdm", "crm"} or action in {"submit", "approve", "reject", "withdraw", "cancel"}
        if not allowed or defn["key"] in {"crm.contract", "crm.campaign"} and action in {"complete", "close"}:
            raise PlatformError(409, "DOMAIN_EFFECT_UNAVAILABLE", "领域完成规则尚未验收，不能仅修改状态")
        if effect == "master.activate":
            self._validate(c, ctx, defn, record)
        elif effect == "opportunity.lose":
            record["lost_reason"] = reason

    def transition_in_transaction(self, c, ctx, entity, record_id, action, payload=None, *, expected_version, workflow_internal=False):
        defn = self._definition(entity)
        destination = self._destination(entity, action)
        source_action = "read" if destination else action
        old = self.get_in_transaction(c, ctx, entity, record_id, action=source_action, workflow_internal=workflow_internal)
        self._check_version(old, expected_version)
        transition = catalog.transition_for(defn, action, old["state"])
        self._authorize(c, ctx, transition.get("permission", f"{entity}:{action}"),
                        old if source_action == action else None)
        if transition.get("internal") and not workflow_internal:
            raise PlatformError(403, "INTERNAL_TRANSITION", "此操作仅由绑定的审批流程执行")
        payload = payload or {}
        allowed = {"reason", "confirm", "confirmed"}
        refund = (entity, action) == ("fin.receipt", "refund")
        if refund:
            allowed.update({"bank_ref", "amount"})
        if (entity, action) == ("erp.sales_return", "close"):
            allowed.add("credit_preview")
        if action == "to_order" and entity in {"erp.purchase_request", "crm.contract"}:
            allowed.add("warehouse")
        if not isinstance(payload, dict) or set(payload) - allowed:
            raise PlatformError(422, "INVALID_INPUT", "状态操作参数无效")
        reason = payload.get("reason")
        if reason is not None and (not isinstance(reason, str) or len(reason) > 2000):
            issue("reason", "reason", "原因应为最多2000字文本")
        if transition.get("reason") and (not reason or not reason.strip()):
            issue("reason", "required", "此操作必须填写原因")
        if transition.get("sensitive") and payload.get("confirm") is not True and payload.get("confirmed") is not True and not workflow_internal:
            raise PlatformError(422, "CONFIRMATION_REQUIRED", "敏感操作需要显式确认")
        sod = transition.get("sod")
        if sod and ctx.user_id == old.get("created_by" if sod == "creator" else "submitted_by"):
            raise PlatformError(403, "SOD_VIOLATION", "此操作要求与发起人职责分离")
        if refund:
            # The browser's original guard knew only the initial advance.
            # Use locked receipts, released credits and outstanding holds.
            return self.refunds.request(c, ctx, old, payload)
        if transition.get("guard") and not evaluate(
                transition["guard"], expression_values(defn["fields"], old), today=today()):
            raise PlatformError(422, "GUARD_FAILED", transition.get("guardMsg", "业务条件未满足"))
        if action == "cancel" and self._referenced_by(c, ctx, entity, record_id):
            raise PlatformError(409, "HAS_DOWNSTREAM", "存在下游引用，不能直接作废")
        record = copy.deepcopy(old)
        self._validate(c, ctx, defn, record, old)
        if "credit_preview" in payload:
            self.credits.apply(c, ctx, record, payload)
        else:
            self._effect(c, ctx, defn, record, transition, reason, warehouse=payload.get("warehouse"),
                         confirmed=payload.get("confirm") is True or payload.get("confirmed") is True)
        target = transition["to"]
        if (entity == "erp.sales_order" and action == "release_hold"
                and record["state"] == "partially_shipped"):
            target = record["state"]
        if target == "@next":
            states = list(defn["lifecycle"]["states"])
            target = states[states.index(old["state"]) + 1]
        record["state"] = target or record["state"]
        if transition.get("workflow"):
            if self.workflow is None:
                raise PlatformError(409, "WORKFLOW_UNAVAILABLE", "审批引擎尚未就绪，提交未生效")
            record["submitted_by"] = ctx.user_id
            saved = self._save(c, ctx, defn, record, action, old, reason=reason)
            self.workflow.start_in_transaction(c, ctx, transition["workflow"], entity, saved)
            # Immediate conditions or an end node can already have concluded
            # the same transaction. Return that authoritative current version.
            return self.repo.get(c, self.collection(entity), ctx.tenant_id, record_id)
        if action == "withdraw" and old.get("workflow_instance_id"):
            if self.workflow is None or not hasattr(self.workflow, "withdraw_in_transaction"):
                raise PlatformError(409, "WORKFLOW_UNAVAILABLE", "审批撤回协调尚未就绪")
            self.workflow.withdraw_in_transaction(c, ctx, old["workflow_instance_id"], reason=reason)
        compute_formulas(defn, record, today=today())
        self.receivables.adjust_tax(c, ctx, record)
        return self._save(c, ctx, defn, record, action, old, reason=reason)

    def bind_workflow(self, c, ctx, entity, record_id, instance_id, *, expected_version):
        old = self.repo.get(c, self.collection(entity), ctx.tenant_id, record_id, lock=True)
        self._check_version(old, expected_version)
        if old["state"] != "pending_approval":
            raise PlatformError(409, "WORKFLOW_RECORD_MISMATCH", "仅审批中的单据可以绑定流程。")
        record = {**old, "workflow_instance_id": instance_id}
        return self._save(c, ctx, self._definition(entity), record, "workflow_bound", old)

    def transition(self, ctx, entity, record_id, action, payload=None, version=None, *, expected_version=None, idempotency_key):
        expected = expected_version if expected_version is not None else version
        return self._write(ctx, entity, action, {"id": record_id, "version": expected, "payload": payload or {}}, idempotency_key,
            lambda c, _: self.transition_in_transaction(c, ctx, entity, record_id, action, payload, expected_version=expected))

    def complete_workflow(self, c, ctx, entity, record_id, outcome, instance_id, *, expected_version):
        record = self.repo.get(c, self.collection(entity), ctx.tenant_id, record_id)
        if record.get("workflow_instance_id") != instance_id or record["state"] != "pending_approval":
            raise PlatformError(409, "WORKFLOW_RECORD_MISMATCH", "审批与当前业务记录绑定不匹配")
        action = {"approved": "approve", "rejected": "reject", "approve": "approve", "reject": "reject"}.get(outcome)
        if not action:
            raise PlatformError(422, "WORKFLOW_OUTCOME_INVALID", "不支持的审批结论")
        # This method is in-process only. The workflow service verifies assigned
        # task ownership and SoD before entering it on the same transaction.
        return self.transition_in_transaction(c, ctx, entity, record_id, action,
            {"reason": "审批流程结论", "confirmed": True}, expected_version=expected_version, workflow_internal=True)

    def list(self, ctx, entity, query=None, *, view=False, export=None, **kwargs):
        query = {**(query or {}), **kwargs}
        defn = self._definition(entity)
        limit, offset = query.get("limit", 50), query.get("offset", 0)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200 or isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise PlatformError(422, "QUERY_INVALID", "分页参数无效")
        known = {f["key"]: f for f in defn["fields"]}
        sort = query.get("sort", "created_at")
        if sort not in known and sort not in {"created_at", "updated_at", "state", "id", "version"}:
            raise PlatformError(422, "QUERY_INVALID", "排序字段无效")
        if query.get("order", "desc") not in {"asc", "desc"}:
            raise PlatformError(422, "QUERY_INVALID", "排序方向无效")
        filters = query.get("filters") or {}
        if not isinstance(filters, dict) or any(k not in known for k in filters):
            raise PlatformError(422, "QUERY_INVALID", "过滤字段无效")
        if any(not isinstance(values, list) or len(values) > 100 for values in filters.values()):
            raise PlatformError(422, "QUERY_INVALID", "过滤条件应为数组")
        states = query.get("state") or []
        if isinstance(states, str):
            states = [states]
        if not isinstance(states, list) or any(not isinstance(s, str) for s in states):
            raise PlatformError(422, "QUERY_INVALID", "状态条件无效")
        search = query.get("search", "")
        if not isinstance(search, str) or len(search) > 500:
            raise PlatformError(422, "QUERY_INVALID", "搜索词无效")
        with self.repo.read() as c:
            presentation = RecordView(self, c, ctx, defn)
            scope = presentation.scope
            scope.require(entity + ":read")
            if export is not None:
                scope.require(entity + ":export")
                export.begin(scope, defn)
            # Check the field plan even on empty or fully filtered collections.
            # Nested JSON can carry additional access rules (e.g. close totals).
            readable = {k for k, field in known.items() if field["type"] != "json"
                        and self.authorization.field_access(ctx, defn, field, eff=scope.eff) in {"read", "write"}}
            if (sort in known and sort not in readable) or not filters.keys() <= readable:
                raise PlatformError(403, "FIELD_FORBIDDEN", "禁止通过受限字段过滤或排序")
            searchable = [k for k, field in known.items() if k in readable and not field.get("sensitive")]
            needle = _normal_text(search)
            required = {k: {str(v) for v in values} for k, values in filters.items()}
            numeric = sort in known and known[sort]["type"] in NUMERIC_TYPES
            owner = ctx.user_id if query.get("mine") else None
            ordered, counts = [], {}
            for row in self.repo.scan(c, self.collection(entity), ctx.tenant_id, owner_id=owner):
                if not scope.visible(row) or export is not None and not scope.visible(row, "export"):
                    continue
                if any(str(row.get(k)) not in values for k, values in required.items()):
                    continue
                if needle and needle not in _normal_text(" ".join(str(row.get(k, "")) for k in searchable)):
                    continue
                state = row["state"]
                counts[state] = counts.get(state, 0) + 1
                if not states or state in states:
                    value = row.get("data_version" if sort == "version" else sort)
                    if value is not None:
                        value = Decimal(str(value)) if numeric or sort == "version" else str(value)
                    # Retain only small sort keys, never all lines or reference data.
                    ordered.append((value is not None, value, row["id"]))
            ordered.sort(reverse=query.get("order", "desc") == "desc")
            if export is not None:
                # Reuse one SQL snapshot even across multiple export pages.
                # Avoid resolving any unneeded links or loading all lines at once.
                count = len(ordered) if export.download else min(200, len(ordered))
                for start in range(0, count, 200):
                    ids = [item[2] for item in ordered[start:min(start + 200, count)]]
                    found = self.repo.get_many(c, self.collection(entity), ctx.tenant_id, ids)
                    for record in presentation.page([found[i] for i in ids], enrich=True, references_only=True):
                        export.write(record)
                return {"total": len(ordered), "rows": count}
            ids = [item[2] for item in ordered[offset:offset + limit]]
            found = self.repo.get_many(c, self.collection(entity), ctx.tenant_id, ids)
            page = presentation.page([found[i] for i in ids], enrich=view)
            result = {"items": page, "total": len(ordered), "offset": offset, "limit": limit}
            if view:
                result.update(state_counts=counts, data_scope="self" if owner else "custom")
            return result

    def history(self, ctx, entity, record_id, *, limit=100, offset=0):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200 or isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise PlatformError(422, "QUERY_INVALID", "历史分页参数无效")
        defn = self._definition(entity)
        with self.repo.read() as c:
            current = self.get_in_transaction(c, ctx, entity, record_id)
            self._authorize(c, ctx, f"{entity}:history", current)
            total, page = self.repo.record_history(c, ctx.tenant_id, entity, record_id, limit, offset)
            entries = []
            snapshots = RecordView(self, c, ctx, defn).page([entry["snapshot"] for entry in page])
            for entry, projected in zip(page, snapshots, strict=True):
                entries.append({"id": entry["id"], "version": entry["record_version"], "at": entry["created_at"],
                    "action": entry["action"], "actor_id": entry["actor_id"], "reason": entry.get("reason"),
                    "snapshot": projected,
                    "changed_fields": [key for key in entry["changed_fields"] if key in projected]})
            return {"items": entries, "total": total, "offset": offset, "limit": limit}


RecordService = RecordsService
