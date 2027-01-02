"""Approved procurement returns, replacement commitments and explicit cost credits.

Physical return, commitment change and financial correction are separate facts.
Historical purchase, receipt, cost and assignment rows are never rewritten.
"""
from decimal import Decimal

from fastapi import Depends, Query

from hive.enterprise.materials import RecordMaterials
from hive.enterprise.procurement import POSTINGS, RESERVATIONS, ProcurementService, exact_sum, rendered
from hive.enterprise.procurement_effects import (
    ADJUSTMENT_REVERSALS,
    ADJUSTMENTS,
    CHANGES,
    COMMANDS,
    HEADS,
    RETURNS,
    ProcurementEffects,
)
from hive.enterprise.procurement_operations_models import (
    ApplyChange,
    ApplyCostAdjustment,
    ConfirmReturn,
    CreateChange,
    CreateCostAdjustment,
    CreateReturn,
    ReverseCostAdjustment,
)
from hive.enterprise.records import RECORDS, RecordService, current_user, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.identity import active_principal, membership_guard
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

ACTIONS = {"return_create", "return_confirm", "change_create", "change_apply",
           "adjustment_create", "adjustment_apply", "adjustment_reverse"}
BOUNDARY = "本地实际退货、批准采购变更和明确成本调整；不代表库存出入库、供应商到账、银行付款或专业财务入账。"


class ProcurementOperationsService:
    def __init__(self, store, materials=None):
        self.store = store
        self.materials = materials or RecordMaterials(store)
        self.records = RecordService(store)
        self.procurement = ProcurementService(store)
        self.effects = ProcurementEffects(store, self.materials)

    def _admit(self, connection, user):
        membership_guard(self.store, connection, user.tenant_id)
        return current_user(self.store, connection, user)

    def _rows(self, connection, user, kind, field=None, value=None):
        return self.effects.rows(connection, user, kind, field, value)

    def _raw(self, connection, user, kind, identifier):
        return self.effects.raw(connection, user, kind, identifier)

    def _record(self, connection, user, identifier, *, write=False):
        record = self.store._get(connection, RECORDS, identifier, user)
        self.records.policy.require(connection, user, record, "domain" if write else "read", full=True)
        return record

    def _create(self, connection, user, main, kind, identifier, values):
        return self.store._create(connection, kind, {**values, "actor_id": user.user_id,
            "recorded_at": utc_now()}, user, main["scope"], None, identifier)

    def _command(self, connection, user, action, key):
        identifier = stable_id(user.tenant_id, "procurement-operation-command", action, key)
        lock_key(self.store, connection, identifier)
        rows = self._rows(connection, user, COMMANDS, "command_id", identifier)
        return identifier, rows[0] if rows else None

    def _save(self, connection, user, main, identifier, fingerprint, action, result, reference_ids):
        purchase_id = result.get("purchase", {}).get("id", main["values"].get("purchase_id", main["id"]))
        purchase = self._record(ReadProjection(connection), user, purchase_id)
        label, kind = self._command_result(action)
        # Keep selected roots, not the growing history closure supplied by callers.
        # Immutable ledgers reconstruct their snapshots and historical references.
        reference_ids = {main["id"], purchase_id}
        reference_ids.update(main["values"][field["key"]] for field in main.get("schema_snapshot", [])
                             if field.get("reference_key") and main["values"].get(field["key"]))
        reference_values = {key: main["values"][key]
                            for key in ("posting_id", "expected_change_id", "return_id", "cost_entry_id")
                            if main["values"].get(key)}
        self._create(connection, user, main, COMMANDS, identifier, {
            "format_version": 2, "command_id": identifier, "fingerprint": fingerprint, "action": action,
            "purchase_id": purchase_id, "record_id": main["id"], "source_record_id": main["id"],
            "reference_ids": sorted(reference_ids), "reference_values": reference_values,
            "result_kind": kind, "result_id": result[label]["id"],
            "frozen_access": [self._access_snapshot(record) for record in (main, purchase)],
        })

    @staticmethod
    def _command_result(action):
        if action in {"return_create", "change_create", "adjustment_create"}:
            return "record", RECORDS
        return {"return_confirm": ("return", RETURNS), "change_apply": ("change", CHANGES),
                "adjustment_apply": ("adjustment", ADJUSTMENTS),
                "adjustment_reverse": ("reversal", ADJUSTMENT_REVERSALS)}[action]

    @staticmethod
    def _access_snapshot(record):
        # Field names retain the original full-read requirement after migration.
        # Policy checks need no business values or complete schema definitions.
        fields = {field["key"] for field in record.get("schema_snapshot", [])} | set(record.get("values", {}))
        return {**{key: record[key] for key in ("id", "tenant_id", "owner_id", "scope", "object_key")},
                "schema_snapshot": [{"key": key} for key in sorted(fields)], "values": {}}

    def _validate_pointer(self, command):
        strings = ("command_id", "fingerprint", "action", "record_id", "source_record_id", "purchase_id",
                   "result_kind", "result_id")
        reference_ids, reference_values = command.get("reference_ids"), command.get("reference_values")
        frozen = command.get("frozen_access")
        if (any(not isinstance(command.get(key), str) or not command[key] for key in strings)
                or command["action"] not in ACTIONS
                or not isinstance(reference_ids, list)
                or any(not isinstance(item, str) or not item for item in reference_ids)
                or not isinstance(reference_values, dict)
                or set(reference_values) - {"posting_id", "expected_change_id", "return_id", "cost_entry_id"}
                or any(not isinstance(value, str) or not value for value in reference_values.values())
                or not isinstance(frozen, list) or len(frozen) != 2):
            raise ConflictError("采购操作命令的固定结果指针格式不完整。")
        for record in frozen:
            if (not isinstance(record, dict)
                    or any(not isinstance(record.get(key), str) or not record[key]
                           for key in ("id", "tenant_id", "owner_id", "scope", "object_key"))
                    or record["scope"] not in {"private", "team"}
                    or record.get("values") != {} or not isinstance(record.get("schema_snapshot"), list)
                    or not record["schema_snapshot"]
                    or any(not isinstance(field, dict) or set(field) != {"key"}
                           or not isinstance(field["key"], str) or not field["key"]
                           for field in record["schema_snapshot"])):
                raise ConflictError("采购操作命令缺少固定的来源权限范围。")
        source_id, purchase_id = command["source_record_id"], command["purchase_id"]
        if (source_id != command["record_id"] or source_id == purchase_id
                or {item["id"] for item in frozen} != {source_id, purchase_id}
                or not {source_id, purchase_id} <= set(reference_ids)
                or command["result_kind"] != self._command_result(command["action"])[1]):
            raise ConflictError("采购操作命令的固定来源指针不一致。")

    def _replay(self, connection, user, command, fingerprint=None, *, record_id=None):
        if not command:
            return None
        version = command.get("format_version", 1)
        if type(version) is not int or version not in {1, 2}:
            raise ConflictError("采购操作命令格式不受支持。")
        if version == 2:
            self._validate_pointer(command)
        # Historical refs and all newly introduced facts bind recovery as well.
        self.effects.require_all(connection, user, command["purchase_id"])
        if version == 2:
            self._operation_value_refs(connection, user, command["reference_values"])
            self._context(connection, user, command["purchase_id"], command["reference_ids"])
        else:
            for identifier in command["reference_ids"]:
                self._record(ReadProjection(connection), user, identifier)
        requires_domain = command["action"] != "return_confirm"
        source = self._record(ReadProjection(connection), user, command["record_id"], write=requires_domain)
        purchase = self._record(ReadProjection(connection), user, command["purchase_id"], write=requires_domain)
        if version == 2:
            # A created draft can change after commit. Its current public values
            # require current references as well as the command's original ones.
            self._context(connection, user, source["values"].get("purchase_id", purchase["id"]), {source["id"]})
            frozen_records = command.get("frozen_access", [])
            if (command.get("source_record_id") != source["id"] or len(frozen_records) != 2
                    or {item.get("id") for item in frozen_records} != {source["id"], purchase["id"]}):
                raise ConflictError("采购操作命令缺少固定的来源权限范围。")
        else:
            frozen_records = [command["result"].get(key) for key in ("record", "purchase")]
            frozen_records += command["result"].get("summary", {}).get("source_records", [])
        for frozen in frozen_records:
            if not frozen:
                continue
            if not self.store._readable(frozen, user):
                raise AccessError("当前无权读取原命令固定的历史资料范围。")
            self.records.policy.require(ReadProjection(connection), user, frozen, "read", full=True)
        if record_id is not None and record_id not in {command["record_id"], command["purchase_id"]}:
            raise ConflictError("原命令属于其他采购来源。")
        if command["action"] == "return_confirm":
            # A completed physical receipt is historical evidence. A newly
            # authenticated incarnation of the same person may read it; the
            # original generation remains mandatory for a NEW confirmation.
            if user.user_id != source["values"].get("responsible_user_id"):
                raise AccessError("仅原实际退回确认人可恢复自己的确认回执。")
            active_principal(self.store, ReadProjection(connection), user)
        for entries in self.effects.facts(connection, user, command["purchase_id"]).values():
            for fact in entries:
                self.effects.check_fact(connection, user, fact)
        if fingerprint is not None and command["fingerprint"] != fingerprint:
            raise ConflictError("原请求标识已用于不同采购操作完整请求。")
        if version == 1:
            return {**command["result"], "replayed": True}
        label, kind = self._command_result(command["action"])
        if command.get("result_kind") != kind:
            raise ConflictError("采购操作命令的结果类型不一致。")
        if kind == RECORDS:
            if command.get("result_id") != source["id"]:
                raise ConflictError("采购操作命令的来源结果不一致。")
            return {"record": self._present(connection, user, source), "replayed": True}
        entry = self._raw(ReadProjection(connection), user, kind, command["result_id"])
        if entry.get("source_id") != source["id"] or entry.get("purchase_id") != purchase["id"]:
            raise ConflictError("采购操作命令的不可变事实来源不一致。")
        return {**self._result(connection, user, label, entry, source, purchase), "replayed": True}

    def _source(self, connection, user, identifier, kind, *, approved=True, write=False):
        source = self._record(connection, user, identifier, write=write)
        if source["object_key"] != kind:
            raise ValueError("请选择对应的独立采购操作来源。")
        if approved:
            if source["status"] != "approved" or source.get("active_process_id"):
                raise ConflictError("采购操作来源须完成真实标准审批且无活动流程。")
            from hive.enterprise.processes import PROCESSES
            process_id = source.get("last_process_id")
            if not process_id:
                raise ConflictError("采购操作来源缺少真实标准审批回执。")
            process = self._raw(ReadProjection(connection), user, PROCESSES, process_id)
            if any((process.get("status") != "completed", process.get("record_id") != source["id"],
                    process.get("object_key") != kind, process.get("snapshot") != source["values"],
                    process.get("schema_snapshot") != source["schema_snapshot"],
                    process.get("record_scope") != source["scope"], process.get("record_title") != source["title"])):
                raise ConflictError("采购操作内容与真实审批固定来源不一致。")
        return source

    @staticmethod
    def _version(record, expected):
        ProcurementService._version(record, expected)

    @staticmethod
    def _same_scope(records):
        records = list(records)
        if len({item["scope"] for item in records}) != 1 or (
                records[0]["scope"] == "private" and len({item["owner_id"] for item in records}) != 1):
            raise AccessError("采购操作全链须具有相同可见范围和私有所有者。")

    def _approved_purchase(self, purchase):
        self.procurement._kind(purchase, "purchase_request")
        if purchase["status"] != "approved" or purchase.get("active_process_id"):
            raise ConflictError("原采购须完成审批且无活动流程。")

    def _responsible(self, connection, user, source):
        values = source["values"]
        if user.user_id != values.get("responsible_user_id"):
            raise AccessError("实际退货须由当前指定负责人本人确认。")
        if user.identity_version != values.get("responsible_identity_version"):
            raise ConflictError("负责人身份代际已变化，须新建并批准新的本人退货来源。")
        return active_principal(self.store, ReadProjection(connection), user)

    def _context(self, connection, user, purchase_id, extra_ids=()):
        """Read all references before source/business-invalid checks and sorted locks."""
        identifiers = self.effects.require_all(connection, user, purchase_id) | set(extra_ids)
        pending = set(extra_ids)
        while pending:
            identifier = pending.pop()
            record = self._record(ReadProjection(connection), user, identifier)
            if record.get("object_key") in {"purchase_return", "purchase_change", "purchase_cost_adjustment"}:
                targets = self._operation_value_refs(connection, user, record["values"])
                pending.update(targets - identifiers)
                identifiers.update(targets)
            for field in record.get("schema_snapshot", []):
                target = record["values"].get(field["key"]) if field.get("reference_key") else None
                if target and target not in identifiers:
                    identifiers.add(target)
                    pending.add(target)
            for material_id in record.get("material_ids", []):
                self.materials.get_locked(ReadProjection(connection), user, material_id)
        return identifiers

    def _operation_value_refs(self, connection, user, values):
        """Ledger-valued proposed references have the same ACL as typed records."""
        from hive.enterprise.project_cost import COSTS
        identifiers = set()
        for field, kind in (("posting_id", POSTINGS), ("expected_change_id", CHANGES),
                            ("return_id", RETURNS), ("cost_entry_id", COSTS)):
            if not values.get(field):
                continue
            fact = self._raw(ReadProjection(connection), user, kind, values[field])
            identifiers.update(fact.get("snapshots", {}))
            if fact.get("source_id"):
                identifiers.add(fact["source_id"])
            if fact.get("receipt_id"):
                identifiers.add(fact["receipt_id"])
            if fact.get("purchase_id"):
                identifiers.update(self.effects.require_all(connection, user, fact["purchase_id"]))
            if fact.get("material_id"):
                self.materials.get_locked(ReadProjection(connection), user, fact["material_id"])
        for identifier in sorted(identifiers):
            self._record(ReadProjection(connection), user, identifier)
        return identifiers

    def _project_context(self, connection, user, purchase_id):
        from hive.enterprise.project_cost import ASSIGNMENTS, COSTS, ProjectCostService
        projects = {item["project_id"] for kind in (ASSIGNMENTS, COSTS)
                    for item in self._rows(connection, user, kind, "purchase_id", purchase_id)}
        projects.update(item["parent_project_id"] for item in self._rows(connection, user, RESERVATIONS, "purchase_id", purchase_id)
                        if item.get("parent_project_id"))
        if len(projects) > 1:
            raise ConflictError("采购已有不一致项目归属，不能变更。")
        if not projects:
            return None, None, set()
        project_id = next(iter(projects))
        costs = ProjectCostService(self.store, self.materials)
        baseline = costs._baseline(ReadProjection(connection), user, project_id)
        ids = {project_id}
        if baseline:
            ids.update(baseline["snapshots"])
        for entry in self._rows(connection, user, COSTS, "project_id", project_id):
            ids.update(entry["snapshots"])
            if entry.get("purchase_id"):
                ids.update(self.effects.require_all(connection, user, entry["purchase_id"]))
        if baseline:
            for child in costs._children(ReadProjection(connection), user, project_id, baseline["budget_id"]):
                ids.update(self.effects.require_all(connection, user, child["purchase_id"]))
        ids = self._context(connection, user, purchase_id, ids)
        return project_id, baseline, ids

    def _lock(self, connection, user, identifiers, writable, project_id=None):
        from hive.enterprise.procurement_allocation_effects import AllocationEffects

        identifiers, writable = set(identifiers), set(writable)
        allocation = AllocationEffects(self.store, self.materials)
        snapshots = {identifier: self._record(ReadProjection(connection), user, identifier)
                     for identifier in sorted(set(identifiers))}
        origins = {identifier for identifier, record in snapshots.items()
                   if record.get("object_key") == "purchase_request"}
        from hive.enterprise.procurement_settlement_base import SettlementBase
        from hive.enterprise.procurement_financial_floor import FinancialFloor

        finance = SettlementBase(self.store, self.materials)
        if FinancialFloor(finance).has_finance(connection, user, origins):
            extra = finance.context(connection, user, record_ids=identifiers, origin_ids=origins)
            return finance.lock(connection, user, set(identifiers) | extra, writable, origins)
        if any(allocation.head(connection, user, identifier) for identifier in origins):
            # A merged lot may connect several projects. Acquire their complete
            # shared guard set before any of the original single-project locks.
            extra = allocation.context(connection, user, origin_ids=origins, source_ids=set(identifiers))
            return allocation.lock(connection, user, set(identifiers) | extra, writable, origins)
        if project_id:
            lock_key(self.store, connection, stable_id(user.tenant_id, "project-execution-project", project_id))
        return {identifier: self._record(connection, user, identifier, write=identifier in writable)
                for identifier in sorted(set(identifiers))}

    def _current_baseline(self, connection, user, project_id, baseline, identifiers):
        if not project_id:
            return None
        from hive.enterprise.project_cost import ProjectCostService
        current = ProjectCostService(self.store, self.materials)._baseline(ReadProjection(connection), user, project_id)
        if ((current["id"] if current else None) != (baseline["id"] if baseline else None)
                or (current and not set(current["snapshots"]) <= set(identifiers))):
            raise ConflictError("项目有效基线已变化，请刷新后重新操作。")
        return current

    def _financial_valid(self, connection, user, project_id, baseline):
        if not project_id:
            return
        from hive.enterprise.project_cost import COSTS, ProjectCostService
        costs = ProjectCostService(self.store, self.materials)
        project = self._record(ReadProjection(connection), user, project_id)
        if project.get("status") != "approved" or project.get("active_process_id"):
            raise ConflictError("项目须为当前有效批准来源。")
        if baseline:
            costs._check_fact(connection, user, baseline)
        for entry in self._rows(connection, user, COSTS, "project_id", project_id):
            costs._check_fact(connection, user, entry)

    def _touch(self, connection, user, records, identifiers, action, fact_id):
        action = "procurement_operation_" + action.removeprefix("procurement_")
        for identifier in sorted(set(identifiers)):
            record = records[identifier]
            locks = {**record.get("domain_locks", {}), "procurement_operations": True}
            records[identifier] = self.store._update(connection, record, user, {"domain_locks": locks}, record["version"])
            self.records._revision(connection, user, records[identifier], action)

    def _new_source(self, connection, user, purchase, kind, values, command_id):
        schema = self.records._schema(ReadProjection(connection), user, kind)
        candidate = {"tenant_id": user.tenant_id, "owner_id": user.user_id, "scope": purchase["scope"],
                     "object_key": kind, "_creating": True, "schema_snapshot": schema["fields"], "values": {}}
        self.records.policy.values(ReadProjection(connection), user, candidate, values, creating=True)
        self.records._validate(ReadProjection(connection), user, schema, values)
        source = self.store._create(connection, RECORDS, {
            "object_key": kind, "title": {"purchase_return": "采购退货", "purchase_change": "采购批准变更",
                                         "purchase_cost_adjustment": "采购成本调整"}[kind] + " · " + purchase["title"],
            "values": values, "schema_revision": schema["revision"], "schema_snapshot": schema["fields"],
            "status": "draft", "active_process_id": None,
        }, user, purchase["scope"], None, stable_id(user.tenant_id, "procurement-operation-source", command_id))
        self._same_scope([purchase, source])
        self.records._revision(connection, user, source, "procurement_operation_created")
        return source

    def _present(self, connection, user, record):
        return self.records._present(self.records.policy.present(ReadProjection(connection), user, record))

    def _material(self, connection, user, source, identifier):
        material = self.materials.get_locked(ReadProjection(connection), user, identifier)
        if material["record_id"] != source["id"] or identifier not in source.get("material_ids", []) or material["bytes"] <= 0:
            raise ConflictError("须使用本操作来源审批前上传的非空实际凭据。")
        self.materials._verify_bytes(material, self.materials._path(material))
        return {"material_id": identifier, **{"material_" + field: material[field] for field in ("sha256", "bytes", "version")}}

    def _submitted_material(self, connection, user, identifier):
        try:
            return self.materials.get_locked(ReadProjection(connection), user, identifier)
        except NotFoundError as error:
            raise ValueError("指定的实际凭据文件不存在。") from error

    def _source_values(self, source, model):
        data = {key: value for key, value in source["values"].items() if key in model.model_fields}
        return model.model_validate({**data, "version": 1, "idempotency_key": "approved-source-validation"})

    def create_return(self, user, request):
        body = request if isinstance(request, CreateReturn) else CreateReturn.model_validate(request)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, command = self._command(connection, user, "return_create", body.idempotency_key)
            ids = self._context(connection, user, body.purchase_id)
            ids |= self._operation_value_refs(connection, user, body.model_dump())
            replay = self._replay(connection, user, command, fingerprint)
            if replay:
                return replay
            records = self._lock(connection, user, ids, {body.purchase_id})
            purchase = records[body.purchase_id]
            self._approved_purchase(purchase)
            self._version(purchase, body.version)
            posting = self._raw(connection, user, POSTINGS, body.posting_id)
            if posting["purchase_id"] != purchase["id"] or posting["status"] != "posted":
                raise ValueError("退货须对应本采购真实合格验收登记。")
            receipt = records.get(posting["receipt_id"]) or self._record(ReadProjection(connection), user, posting["receipt_id"])
            self._same_scope([purchase, receipt])
            if body.unit != posting.get("unit") or body.unit != purchase["values"].get("unit"):
                raise ValueError("退货计量单位须与原合格验收一致，不能隐式换算。")
            if Decimal(body.quantity) > exact_sum([Decimal(posting["accepted_quantity"]),
                    self.effects.returned_quantity(connection, user, purchase["id"], posting["id"]).copy_negate()]):
                raise ConflictError("退货数量超过原合格验收可退余额。")
            responsible = active_principal(self.store, ReadProjection(connection), Principal(body.responsible_user_id, user.tenant_id, "", ""))
            for record in records.values():
                self.records.policy.require(ReadProjection(connection), responsible, record, "read", full=True)
            values = body.model_dump(exclude={"version", "idempotency_key"})
            values.update(receipt_id=posting["receipt_id"], request_digest=fingerprint,
                          responsible_identity_version=responsible.identity_version)
            source = self._new_source(connection, user, purchase, "purchase_return", values, command_id)
            result = {"record": self._present(connection, user, source), "replayed": False}
            self._save(connection, user, source, command_id, fingerprint, "return_create", result, ids | {source["id"]})
            return result

    def confirm_return(self, user, source_id, request):
        body = request if isinstance(request, ConfirmReturn) else ConfirmReturn.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, command = self._command(connection, user, "return_confirm", body.idempotency_key)
            initial = self._record(ReadProjection(connection), user, source_id)
            purchase_id = initial["values"]["purchase_id"]
            ids = self._context(connection, user, purchase_id, {source_id})
            # Submitted materials are also authorized before stale/invalid checks.
            self._submitted_material(connection, user, body.material_id)
            replay = self._replay(connection, user, command, fingerprint)
            if replay:
                return replay
            records = self._lock(connection, user, ids, set())
            source = self._source(connection, user, source_id, "purchase_return")
            purchase = records[purchase_id]
            approved = self._source_values(source, CreateReturn)
            self._approved_purchase(purchase)
            self._same_scope([source, purchase, records[source["values"]["receipt_id"]]])
            self._responsible(connection, user, source)
            self._version(source, body.version)
            self._version(purchase, body.purchase_version)
            if self._rows(connection, user, RETURNS, "source_id", source_id):
                raise ConflictError("此退货来源已经实际确认。")
            posting = self._raw(connection, user, POSTINGS, approved.posting_id)
            if (posting["purchase_id"] != purchase_id or posting["receipt_id"] != source["values"]["receipt_id"]
                    or approved.unit != posting.get("unit") or approved.unit != purchase["values"].get("unit")):
                raise ConflictError("退货与原采购、合格验收或计量单位不一致。")
            remaining = exact_sum([Decimal(posting["accepted_quantity"]),
                self.effects.returned_quantity(connection, user, purchase_id, posting["id"]).copy_negate()])
            if Decimal(approved.quantity) > remaining:
                raise ConflictError("累计实际退货不能超过对应合格验收数量。")
            material = self._material(connection, user, source, body.material_id)
            entry = self._create(connection, user, source, RETURNS, stable_id(user.tenant_id, "procurement-return", source_id), {
                "source_id": source_id, "purchase_id": purchase_id, "receipt_id": posting["receipt_id"], "posting_id": posting["id"],
                "quantity": approved.quantity, "unit": approved.unit, "reason": approved.reason,
                "responsible_user_id": user.user_id, "responsible_identity_version": user.identity_version,
                "returned_date": body.returned_date, "evidence": body.evidence, "status": "confirmed", **material,
                "snapshots": {key: self.effects.content(records[key]) for key in (source_id, purchase_id, posting["receipt_id"])},
            })
            self._touch(connection, user, records, {source_id, purchase_id}, "procurement_return_confirmed", entry["id"])
            result = self._result(connection, user, "return", entry, records[source_id], records[purchase_id])
            self._save(connection, user, records[source_id], command_id, fingerprint, "return_confirm", result, ids)
            return result

    def create_change(self, user, request):
        body = request if isinstance(request, CreateChange) else CreateChange.model_validate(request)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, command = self._command(connection, user, "change_create", body.idempotency_key)
            ids = self._context(connection, user, body.purchase_id)
            ids |= self._operation_value_refs(connection, user, body.model_dump())
            project_id, baseline, project_ids = self._project_context(connection, user, body.purchase_id)
            ids |= project_ids
            replay = self._replay(connection, user, command, fingerprint)
            if replay:
                return replay
            records = self._lock(connection, user, ids, {body.purchase_id}, project_id)
            baseline = self._current_baseline(connection, user, project_id, baseline, ids)
            purchase = records[body.purchase_id]
            self._approved_purchase(purchase)
            self._version(purchase, body.version)
            self._check_change(connection, user, purchase, body, project_id, baseline)
            values = body.model_dump(exclude={"version", "idempotency_key"}, exclude_none=True)
            values["request_digest"] = fingerprint
            source = self._new_source(connection, user, purchase, "purchase_change", values, command_id)
            result = {"record": self._present(connection, user, source), "replayed": False}
            self._save(connection, user, source, command_id, fingerprint, "change_create", result, ids | {source["id"]})
            return result

    def _net_accepted(self, connection, user, purchase_id):
        gross = exact_sum(Decimal(item["accepted_quantity"]) for item in self._rows(connection, user, POSTINGS, "purchase_id", purchase_id))
        return exact_sum([gross, self.effects.returned_quantity(connection, user, purchase_id).copy_negate()])

    def _check_change(self, connection, user, purchase, body, project_id, baseline):
        from hive.enterprise.procurement_allocation_effects import AllocationEffects

        AllocationEffects(self.store, self.materials).check_change(
            connection, user, purchase["id"], body.quantity, body.budget)
        from hive.enterprise.procurement_financial_floor import FinancialFloor
        from hive.enterprise.procurement_settlement_base import SettlementBase

        finance = FinancialFloor(SettlementBase(self.store, self.materials))
        if finance.has_finance(connection, user, [purchase['id']]):
            caps = {} if AllocationEffects(self.store, self.materials).head(connection, user, purchase['id']) else {(purchase['id'], None): body.budget}
            finance.evaluate(connection, user, [purchase['id']], cap_overrides=caps,
                             purchase_caps={purchase['id']: body.budget})
        self._financial_valid(connection, user, project_id, baseline)
        effective = self.effects.effective_purchase(connection, user, purchase)
        if effective["change_id"] != body.expected_change_id:
            raise ConflictError("采购有效变更头已变化，须明确指定当前被替代变更。")
        if body.unit != purchase["values"].get("unit") or body.currency != self.procurement._currency(purchase):
            raise ValueError("采购变更不得变更原计量单位或币种。")
        net = self._net_accepted(connection, user, purchase["id"])
        if Decimal(body.quantity) < net or (body.change_type == "terminate" and Decimal(body.quantity) != net):
            raise ConflictError("变更数量不能低于净合格验收；终止须明确等于当前净合格数量。")
        from hive.enterprise.project_cost import COSTS, ProjectCostService
        costs = ProjectCostService(self.store, self.materials)
        actual = exact_sum(self.effects.adjusted_cost(connection, user, entry)
            for entry in self._rows(connection, user, COSTS, "purchase_id", purchase["id"]) if costs._active(connection, user, entry))
        if Decimal(body.budget) < actual:
            raise ConflictError("采购承诺不得低于本采购当前认可实际成本。")
        if project_id:
            if baseline is None:
                raise ConflictError("采购项目缺少当前有效批准成本基线。")
            costs._check_fact(connection, user, baseline)
            actual, pending = costs._usage(connection, user, project_id, baseline["budget_id"], additions=[(purchase["id"], Decimal(body.budget))])
            if exact_sum([actual, pending]) > Decimal(baseline["amount"]):
                raise ConflictError("采购变更超过项目当前批准基线可用额度。")

    def apply_change(self, user, source_id, request):
        body = request if isinstance(request, ApplyChange) else ApplyChange.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, command = self._command(connection, user, "change_apply", body.idempotency_key)
            initial = self._record(ReadProjection(connection), user, source_id)
            purchase_id = initial["values"]["purchase_id"]
            ids = self._context(connection, user, purchase_id, {source_id})
            project_id, baseline, project_ids = self._project_context(connection, user, purchase_id)
            ids |= project_ids
            replay = self._replay(connection, user, command, fingerprint)
            if replay:
                return replay
            records = self._lock(connection, user, ids, {source_id, purchase_id, project_id} - {None}, project_id)
            baseline = self._current_baseline(connection, user, project_id, baseline, ids)
            source = self._source(connection, user, source_id, "purchase_change", write=True)
            purchase = records[purchase_id]
            approved = self._source_values(source, CreateChange)
            self._same_scope([source, purchase])
            self._approved_purchase(purchase)
            self._version(source, body.version)
            self._version(purchase, body.purchase_version)
            if self._rows(connection, user, CHANGES, "source_id", source_id):
                raise ConflictError("此批准采购变更已经应用。")
            self._check_change(connection, user, purchase, approved, project_id, baseline)
            old_id = purchase.get("domain_locks", {}).get("budget_reservation")
            old = self._raw(connection, user, RESERVATIONS, old_id) if old_id else None
            budget = records[old["budget_record_id"]] if old else None
            if old:
                self.procurement._kind(budget, "budget_plan")
                if old["status"] != "active" or old["purchase_id"] != purchase_id or old["currency"] != approved.currency:
                    raise ConflictError("采购原预算承诺不再有效。")
                if budget["status"] != "approved" or budget.get("active_process_id"):
                    raise ConflictError("采购资金预算须为当前有效批准来源。")
                if self.procurement._currency(budget) != approved.currency:
                    raise ConflictError("采购变更与原资金预算币种不一致。")
                if old.get("parent_project_id") != project_id:
                    raise ConflictError("采购承诺项目归属不一致，不能重新归入其他项目。")
                state = self.procurement._budget_state(connection, user, budget)
                if not project_id and Decimal(approved.budget) > exact_sum([state["available"], Decimal(old["amount"])]):
                    raise ConflictError("采购变更超过部门预算可用额度。")
            elif project_id:
                raise ConflictError("已归属项目的采购缺少原资金占用引用，请先核对。")
            entry_id = stable_id(user.tenant_id, "procurement-change", source_id)
            reservation_id = stable_id(user.tenant_id, "procurement-change-reservation", entry_id) if old else None
            delivery_date = approved.delivery_date
            if delivery_date is None:
                delivery_date = self.effects.effective_purchase(connection, user, purchase)["delivery_date"]
            entry = self._create(connection, user, source, CHANGES, entry_id, {
                "source_id": source_id, "purchase_id": purchase_id, "project_id": project_id,
                "previous_change_id": approved.expected_change_id, "quantity": approved.quantity, "budget": approved.budget,
                "currency": approved.currency, "unit": approved.unit, "delivery_date": delivery_date,
                "state": "terminated" if approved.change_type == "terminate" else "active", "change_type": approved.change_type,
                "reason": approved.reason, "old_reservation_id": old_id, "reservation_id": reservation_id,
                "funding_state": "reserved" if old else "not_reserved",
                "snapshots": {key: self.effects.content(records[key]) for key in {source_id, purchase_id, *([budget["id"]] if budget else [])}},
            })
            if old:
                self.store._update(connection, old, user, {"status": "superseded", "superseded_by": reservation_id}, old["version"])
                self._create(connection, user, purchase, RESERVATIONS, reservation_id, {
                    "purchase_id": purchase_id, "budget_record_id": old["budget_record_id"], "amount": approved.budget,
                    "currency": approved.currency, "status": "active", "reserved_at": utc_now(),
                    "source_kind": old.get("source_kind", "purchase"), "parent_project_id": old.get("parent_project_id"),
                    "previous_reservation_id": old_id, "change_id": entry_id,
                })
                records[purchase_id] = self.store._update(connection, purchase, user,
                    {"domain_locks": {**purchase.get("domain_locks", {}), "budget_reservation": reservation_id}}, purchase["version"])
                mapping = dict(budget.get("domain_locks", {}).get("budget_reservations", {}))
                mapping.pop(old_id, None)
                mapping[reservation_id] = True
                records[budget["id"]] = self.store._update(connection, budget, user,
                    {"domain_locks": {**budget.get("domain_locks", {}), "budget_reservations": mapping}}, budget["version"])
            heads = self._rows(connection, user, HEADS, "purchase_id", purchase_id)
            head_values = {key: entry[key] for key in ("purchase_id", "quantity", "budget", "currency", "unit", "delivery_date", "state")}
            head_values["change_id"] = entry_id
            if heads:
                self.store._update(connection, heads[0], user, head_values, heads[0]["version"])
            else:
                self._create(connection, user, purchase, HEADS, stable_id(user.tenant_id, "procurement-head", purchase_id), head_values)
            self._touch(connection, user, records, {source_id, purchase_id, project_id} - {None}, "procurement_change_applied", entry_id)
            result = self._result(connection, user, "change", entry, records[source_id], records[purchase_id])
            self._save(connection, user, records[source_id], command_id, fingerprint, "change_apply", result, ids)
            return result

    def _adjustment_context(self, connection, user, values):
        from hive.enterprise.project_cost import COSTS, ProjectCostService
        returned = self._raw(connection, user, RETURNS, values.return_id)
        cost = self._raw(connection, user, COSTS, values.cost_entry_id)
        # Both independent chains are authorized before testing their relation.
        ids = self._context(connection, user, values.purchase_id)
        ids |= self._context(connection, user, returned["purchase_id"])
        if cost.get("purchase_id"):
            ids |= self._context(connection, user, cost["purchase_id"])
        ids.update(cost["snapshots"])
        for identifier in sorted(ids):
            self._record(ReadProjection(connection), user, identifier)
        self.effects.check_fact(connection, user, returned)
        costs = ProjectCostService(self.store, self.materials)
        costs._check_fact(connection, user, cost)
        if (returned["purchase_id"] != values.purchase_id or cost.get("purchase_id") != values.purchase_id
                or cost.get("receipt_posting_id") != returned["posting_id"] or values.currency != cost["currency"]):
            raise ValueError("调整须对应本采购实际退货的同一验收成本及币种。")
        if not costs._active(connection, user, cost):
            raise ConflictError("原成本已整笔冲销，不能再作退货成本调整。")
        return returned, cost, ids

    def create_cost_adjustment(self, user, request):
        body = request if isinstance(request, CreateCostAdjustment) else CreateCostAdjustment.model_validate(request)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, command = self._command(connection, user, "adjustment_create", body.idempotency_key)
            self._context(connection, user, body.purchase_id)
            self._operation_value_refs(connection, user, body.model_dump())
            replay = self._replay(connection, user, command, fingerprint)
            if replay:
                return replay
            _returned, cost, ids = self._adjustment_context(connection, user, body)
            project_id, _baseline, project_ids = self._project_context(connection, user, body.purchase_id)
            ids |= project_ids
            records = self._lock(connection, user, ids, {body.purchase_id}, project_id)
            purchase = records[body.purchase_id]
            self._approved_purchase(purchase)
            self._version(purchase, body.version)
            if Decimal(body.amount) > self.effects.adjusted_cost(connection, user, cost):
                raise ConflictError("明确调整金额超过原成本当前净余额。")
            values = body.model_dump(exclude={"version", "idempotency_key"})
            values["request_digest"] = fingerprint
            source = self._new_source(connection, user, purchase, "purchase_cost_adjustment", values, command_id)
            result = {"record": self._present(connection, user, source), "replayed": False}
            self._save(connection, user, source, command_id, fingerprint, "adjustment_create", result, ids | {source["id"]})
            return result

    def apply_cost_adjustment(self, user, source_id, request):
        with self.store._transaction() as connection:
            return self.apply_cost_adjustment_locked(connection, user, source_id, request)

    def apply_cost_adjustment_locked(self, connection, user, source_id, request):
        body = request if isinstance(request, ApplyCostAdjustment) else ApplyCostAdjustment.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        user = self._admit(connection, user)
        command_id, command = self._command(connection, user, "adjustment_apply", body.idempotency_key)
        initial = self._record(ReadProjection(connection), user, source_id)
        purchase_id = initial["values"]["purchase_id"]
        ids = self._context(connection, user, purchase_id, {source_id})
        self._submitted_material(connection, user, body.material_id)
        replay = self._replay(connection, user, command, fingerprint)
        if replay:
            return replay
        approved = self._source_values(initial, CreateCostAdjustment)
        returned, cost, adjustment_ids = self._adjustment_context(connection, user, approved)
        ids |= adjustment_ids
        origin = stable_id(user.tenant_id, "procurement-adjustment-origin", approved.source_system, approved.source_reference)
        lock_key(self.store, connection, origin)
        project_id, baseline, project_ids = self._project_context(connection, user, purchase_id)
        ids |= project_ids
        records = self._lock(connection, user, ids, {source_id, purchase_id, project_id}, project_id)
        baseline = self._current_baseline(connection, user, project_id, baseline, ids)
        self._financial_valid(connection, user, project_id, baseline)
        source = self._source(connection, user, source_id, "purchase_cost_adjustment", write=True)
        approved = self._source_values(source, CreateCostAdjustment)
        self._approved_purchase(records[purchase_id])
        self._version(source, body.version)
        self._version(records[purchase_id], body.purchase_version)
        self._version(records[project_id], body.project_version)
        self._same_scope([source, records[purchase_id], records[project_id], records[cost["source_id"]]])
        if self._rows(connection, user, ADJUSTMENTS, "source_id", source_id) or self._rows(connection, user, ADJUSTMENTS, "origin_key", origin):
            raise ConflictError("成本调整来源或原始贷项凭证已登记，冲销也不能复用。")
        if Decimal(approved.amount) > self.effects.adjusted_cost(connection, user, cost):
            raise ConflictError("累计成本调整不能超过活动原成本净余额。")
        from hive.enterprise.project_cost import ProjectCostService
        costs = ProjectCostService(self.store, self.materials)
        if not costs._active(connection, user, cost):
            raise ConflictError("原成本已整笔冲销。")
        if baseline is None:
            raise ConflictError("项目缺少当前有效批准基线。")
        costs._check_fact(connection, user, baseline)
        material = self._material(connection, user, source, body.material_id)
        entry = self._create(connection, user, source, ADJUSTMENTS, stable_id(user.tenant_id, "procurement-cost-adjustment", source_id), {
            "source_id": source_id, "purchase_id": purchase_id, "project_id": project_id,
            "return_id": returned["id"], "posting_id": returned["posting_id"], "cost_entry_id": cost["id"],
            "amount": approved.amount, "currency": approved.currency, "source_system": approved.source_system,
            "source_reference": approved.source_reference, "origin_key": origin, "reason": approved.reason,
            "evidence": body.evidence, **material,
            "snapshots": {key: self.effects.content(records[key]) for key in {source_id, purchase_id, project_id, *cost["snapshots"]}},
        })
        from hive.enterprise.procurement_financial_floor import FinancialFloor
        from hive.enterprise.procurement_settlement_base import SettlementBase

        FinancialFloor(SettlementBase(self.store, self.materials)).validate_existing_transition(connection, user, [purchase_id])
        # Lower actual cost can increase pending commitment; verify the same
        # aggregate formula after inserting the credit, within this transaction.
        actual, pending = costs._usage(connection, user, project_id, baseline["budget_id"])
        if exact_sum([actual, pending]) > Decimal(baseline["amount"]):
            raise ConflictError("成本调整后的实际成本与待履行承诺超过批准项目基线。")
        self._touch(connection, user, records, {source_id, purchase_id, project_id}, "procurement_cost_adjusted", entry["id"])
        result = self._result(connection, user, "adjustment", entry, records[source_id], records[purchase_id])
        self._save(connection, user, records[source_id], command_id, fingerprint, "adjustment_apply", result, ids)
        return result

    def reverse_cost_adjustment(self, user, adjustment_id, request):
        with self.store._transaction() as connection:
            return self.reverse_cost_adjustment_locked(connection, user, adjustment_id, request)

    def reverse_cost_adjustment_locked(self, connection, user, adjustment_id, request):
        body = request if isinstance(request, ReverseCostAdjustment) else ReverseCostAdjustment.model_validate(request)
        fingerprint = stable_id(adjustment_id, body.model_dump())
        user = self._admit(connection, user)
        command_id, command = self._command(connection, user, "adjustment_reverse", body.idempotency_key)
        adjustment = self._raw(connection, user, ADJUSTMENTS, adjustment_id)
        purchase_id, source_id, project_id = (adjustment[key] for key in ("purchase_id", "source_id", "project_id"))
        ids = self._context(connection, user, purchase_id, {source_id})
        _, baseline, project_ids = self._project_context(connection, user, purchase_id)
        ids |= project_ids
        replay = self._replay(connection, user, command, fingerprint)
        if replay:
            return replay
        records = self._lock(connection, user, ids, {source_id, purchase_id, project_id}, project_id)
        baseline = self._current_baseline(connection, user, project_id, baseline, ids)
        self._financial_valid(connection, user, project_id, baseline)
        self.effects.check_fact(connection, user, adjustment)
        self._version(records[project_id], body.version)
        self._version(records[purchase_id], body.purchase_version)
        if self._rows(connection, user, ADJUSTMENT_REVERSALS, "adjustment_id", adjustment_id):
            raise ConflictError("此成本调整已经冲销。")
        from hive.enterprise.project_cost import COSTS, ProjectCostService
        costs = ProjectCostService(self.store, self.materials)
        cost = self._raw(connection, user, COSTS, adjustment["cost_entry_id"])
        costs._check_fact(connection, user, cost)
        if not costs._active(connection, user, cost):
            raise ConflictError("原成本已整笔冲销，不能通过冲销调整恢复。")
        if cost.get("purchase_receipt_id"):
            from hive.enterprise.procurement_allocation_effects import AllocationEffects

            AllocationEffects(self.store, self.materials).check_cost(
                connection, user, cost["purchase_receipt_id"], Decimal(adjustment["amount"]))
        effective = self.effects.effective_purchase(connection, user, records[purchase_id])
        revived = exact_sum([self.effects.adjusted_cost(connection, user, cost), Decimal(adjustment["amount"])])
        purchase_cost = exact_sum(self.effects.adjusted_cost(connection, user, item)
            for item in self._rows(connection, user, COSTS, "purchase_id", purchase_id) if costs._active(connection, user, item))
        if revived > Decimal(cost["amount"]) or exact_sum([purchase_cost, Decimal(adjustment["amount"])]) > Decimal(effective["budget"]):
            raise ConflictError("冲销调整恢复的成本超过原成本或当前采购批准承诺。")
        entry = self._create(connection, user, records[source_id], ADJUSTMENT_REVERSALS,
            stable_id(user.tenant_id, "procurement-adjustment-reversal", adjustment_id), {
                "source_id": source_id, "purchase_id": purchase_id, "project_id": project_id,
                "adjustment_id": adjustment_id, "cost_entry_id": cost["id"], "amount": adjustment["amount"],
                "currency": adjustment["currency"], "reason": body.reason, "snapshots": adjustment["snapshots"],
            })
        from hive.enterprise.procurement_financial_floor import FinancialFloor
        from hive.enterprise.procurement_settlement_base import SettlementBase

        FinancialFloor(SettlementBase(self.store, self.materials)).validate_existing_transition(connection, user, [purchase_id])
        if baseline is None:
            raise ConflictError("项目缺少有效批准基线。")
        costs._check_fact(connection, user, baseline)
        actual, pending = costs._usage(connection, user, project_id, baseline["budget_id"])
        if exact_sum([actual, pending]) > Decimal(baseline["amount"]):
            raise ConflictError("冲销调整恢复的实际成本与待履行承诺超过项目批准基线。")
        self._touch(connection, user, records, {source_id, purchase_id, project_id}, "procurement_adjustment_reversed", entry["id"])
        result = self._result(connection, user, "reversal", entry, records[source_id], records[purchase_id])
        self._save(connection, user, records[source_id], command_id, fingerprint, "adjustment_reverse", result, ids)
        return result

    @staticmethod
    def _view(entry):
        hidden = {"kind", "tenant_id", "owner_id", "scope", "task_id", "snapshots", "origin_key", "version", "created_at", "updated_at"}
        return {key: value for key, value in entry.items() if key not in hidden}

    def _full_summary(self, connection, user, record, purchase):
        connection = ReadProjection(connection)
        from hive.enterprise.procurement_allocation_effects import AllocationEffects

        managed = AllocationEffects(self.store, self.materials).head(connection, user, purchase["id"]) is not None
        self.effects.require_all(connection, user, purchase["id"])
        effective = self.effects.effective_purchase(connection, user, purchase)
        facts = self.effects.facts(connection, user, purchase["id"])
        for entries in facts.values():
            for entry in entries:
                self.effects.check_fact(connection, user, entry)
        gross = exact_sum(Decimal(entry["accepted_quantity"]) for entry in self._rows(connection, user, POSTINGS, "purchase_id", purchase["id"]))
        returned = self.effects.returned_quantity(connection, user, purchase["id"])
        project_id, baseline, _ = self._project_context(connection, user, purchase["id"])
        self._financial_valid(connection, user, project_id, baseline)
        from hive.enterprise.project_cost import COSTS
        cost_entries = [{**{key: entry.get(key) for key in ("id", "project_id", "source_id", "purchase_id", "purchase_receipt_id", "receipt_posting_id", "amount", "currency")},
                         "effective_amount": rendered(self.effects.adjusted_cost(connection, user, entry))}
                        for entry in self._rows(connection, user, COSTS, "purchase_id", purchase["id"])]
        reversed_ids = {entry["adjustment_id"] for entry in facts[ADJUSTMENT_REVERSALS]}
        sources = []
        for source in self.effects.sources(connection, user, purchase["id"]):
            try:
                self._context(connection, user, purchase["id"], {source["id"]})
                sources.append(self._present(connection, user, source))
            except (AccessError, NotFoundError):
                continue
        return {"record_id": record["id"], "purchase_id": purchase["id"], "record_version": record["version"],
            "purchase_version": purchase["version"], "project_id": project_id,
            "project_version": self._record(connection, user, project_id)["version"] if project_id else None,
            "effective": effective, "gross_accepted_quantity": rendered(gross), "returned_quantity": rendered(returned),
            "net_accepted_quantity": rendered(exact_sum([gross, returned.copy_negate()])),
            "returns": [self._view(entry) for entry in facts[RETURNS]], "changes": [self._view(entry) for entry in facts[CHANGES]],
            "cost_adjustments": [{**self._view(entry), "active": entry["id"] not in reversed_ids} for entry in facts[ADJUSTMENTS]],
            "adjustment_reversals": [self._view(entry) for entry in facts[ADJUSTMENT_REVERSALS]],
            "cost_entries": cost_entries, "source_records": sources,
            "postings": [self.procurement._posting_view(entry) for entry in self._rows(connection, user, POSTINGS, "purchase_id", purchase["id"])],
            "allocation_managed": managed,
            "receipt_route_reason": "原需求已纳入分配，请从执行批次统一办理收货。" if managed else "",
            "totals_visibility": "full", "basis_valid": True, "boundary": BOUNDARY}

    def _summary(self, connection, user, record, purchase):
        try:
            return self._full_summary(connection, user, record, purchase)
        except (AccessError, NotFoundError, ConflictError):
            # Never return a partial number, source identifier or material when
            # any historical source is hidden or its fixed evidence is invalid.
            return {"record_id": record["id"], "purchase_id": purchase["id"],
                "record_version": record["version"], "purchase_version": purchase["version"],
                "project_id": None, "project_version": None, "effective": None,
                "gross_accepted_quantity": None, "returned_quantity": None, "net_accepted_quantity": None,
                "returns": [], "changes": [], "cost_adjustments": [], "adjustment_reversals": [],
                "cost_entries": [], "source_records": [], "postings": [],
                "totals_visibility": "restricted", "basis_valid": False, "boundary": BOUNDARY}

    def _result(self, connection, user, label, entry, source, purchase):
        return {label: self._view(entry), "record": self._present(connection, user, source),
                "purchase": self._present(connection, user, purchase),
                "summary": self._full_summary(connection, user, source, purchase), "replayed": False}

    def summary(self, user, record_id):
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            record = self._record(connection, user, record_id)
            purchase_id = record_id if record["object_key"] == "purchase_request" else record["values"].get("purchase_id")
            if not purchase_id:
                raise ValueError("请选择采购申请或独立采购操作来源。")
            purchase = self._record(connection, user, purchase_id)
            self.procurement._kind(purchase, "purchase_request")
            return self._summary(connection, user, record, purchase)

    def command_status(self, user, record_id, action, key):
        if action not in ACTIONS or not key.strip() or len(key) > 160:
            raise ValueError("无效采购操作命令查询。")
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            record = self._record(connection, user, record_id)
            purchase_id = record_id if record["object_key"] == "purchase_request" else record["values"].get("purchase_id")
            if purchase_id:
                self.effects.require_all(connection, user, purchase_id)
            identifier = stable_id(user.tenant_id, "procurement-operation-command", action, key)
            rows = self._rows(connection, user, COMMANDS, "command_id", identifier)
            if not rows:
                return {"found": False}
            result = self._replay(connection, user, rows[0], record_id=record_id)
            return {"found": True, **result}


def install_procurement_operations_routes(app, store, principal, materials=None):
    service = ProcurementOperationsService(store, materials)

    @app.get("/api/enterprise/procurement-operations/summary")
    def summary(record_id: str = Query(min_length=1, max_length=100), user=Depends(principal)):
        return service.summary(user, record_id)

    @app.post("/api/enterprise/procurement-operations/returns")
    def create_return(body: CreateReturn, user=Depends(principal)):
        return service.create_return(user, body)

    @app.post("/api/enterprise/procurement-operations/returns/{source_id}/confirm")
    def confirm_return(source_id: str, body: ConfirmReturn, user=Depends(principal)):
        return service.confirm_return(user, source_id, body)

    @app.post("/api/enterprise/procurement-operations/changes")
    def create_change(body: CreateChange, user=Depends(principal)):
        return service.create_change(user, body)

    @app.post("/api/enterprise/procurement-operations/changes/{source_id}/apply")
    def apply_change(source_id: str, body: ApplyChange, user=Depends(principal)):
        return service.apply_change(user, source_id, body)

    @app.post("/api/enterprise/procurement-operations/cost-adjustments")
    def create_adjustment(body: CreateCostAdjustment, user=Depends(principal)):
        return service.create_cost_adjustment(user, body)

    @app.post("/api/enterprise/procurement-operations/cost-adjustments/{source_id}/apply")
    def apply_adjustment(source_id: str, body: ApplyCostAdjustment, user=Depends(principal)):
        return service.apply_cost_adjustment(user, source_id, body)

    @app.post("/api/enterprise/procurement-operations/cost-adjustments/{adjustment_id}/reverse")
    def reverse_adjustment(adjustment_id: str, body: ReverseCostAdjustment, user=Depends(principal)):
        return service.reverse_cost_adjustment(user, adjustment_id, body)

    @app.get("/api/enterprise/procurement-operations/command-status")
    def command_status(record_id: str, action: str, idempotency_key: str = Query(min_length=1, max_length=160), user=Depends(principal)):
        return service.command_status(user, record_id, action, idempotency_key)

    return service
