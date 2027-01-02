"""Supplier-local transactional authority, independent of procurement roots."""

import json

from hive.enterprise.materials import RecordMaterials
from hive.enterprise.processes import PROCESSES
from hive.enterprise.records import (
    HISTORY,
    RECORDS,
    SCHEMA_HISTORY,
    RecordService,
    current_user,
    lock_key,
    stable_id,
)
from hive.enterprise.revenue_base import COLUMNS, ReadProjection
from hive.enterprise.supplier_governance_contract import (
    APPLY_ACTION,
    COMMANDS,
    CREATE_ACTION,
    DATA_FIELD,
    FACT_KINDS,
    OPERATION_SOURCE,
    PAYLOAD_TYPES,
    PROTOCOL,
    SOURCE_KEYS,
    SOURCE_LABELS,
)
from hive.enterprise.supplier_governance_models import SupplierSourceCreate
from hive.store import AccessError, ConflictError, NotFoundError, utc_now


class SupplierGovernanceBase:
    def __init__(self, store, materials=None):
        self.store = store
        self.records = RecordService(store)
        self.materials = materials or RecordMaterials(store)

    def admit(self, c, user):
        from hive.enterprise.tool_intents import admit_tool_effect
        from hive.enterprise.tool_read_access import authority_admission_guard

        authority_admission_guard(self.store, c, user.tenant_id)
        user = current_user(self.store, c, user)
        return admit_tool_effect(c, self.store, user)

    def rows(self, c, user, kind, field=None, value=None):
        query = f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=?"
        parameters = [kind, user.tenant_id]
        if field:
            query += " AND " + self.store._json_field(field) + "=?"
            parameters.append(self.store._query_argument(value, True))
        return [
            self.store._document(row)
            for row in ReadProjection(c).execute(query + " ORDER BY created_at,id", parameters)
        ]

    def raw(self, c, user, kind, identifier):
        row = (
            ReadProjection(c)
            .execute(
                f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (kind, identifier, user.tenant_id),
            )
            .fetchone()
        )
        if row is None:
            raise NotFoundError("所选供应商治理依据不可用。")
        return self.store._document(row)

    def record(self, c, user, identifier, *, write=False):
        record = self.store._get(c if write else ReadProjection(c), RECORDS, identifier, user, write=write)
        self.records.policy.require(ReadProjection(c), user, record, "domain" if write else "read", full=True)
        return record

    def present(self, c, user, record):
        return self.records._present(self.records.policy.present(ReadProjection(c), user, record))

    @staticmethod
    def view(row):
        return {
            key: value
            for key, value in row.items()
            if key
            not in {
                "tenant_id",
                "owner_id",
                "scope",
                "task_id",
                "source_access",
                "source_values_digest",
                "source_revision_id",
                "identity_digest",
                "source_material",
                "kind",
            }
        }

    @staticmethod
    def version(row, version):
        if type(version) is not int or row["version"] != version:
            raise ConflictError("资料版本已变化，请保留输入并重新核对。")

    @staticmethod
    def refs(values):
        result = []
        for value in values:
            if isinstance(value, dict) and set(value) == {"kind", "id"}:
                kind, identifier = value["kind"], value["id"]
            elif isinstance(value, (tuple, list)) and len(value) == 2:
                kind, identifier = value
            else:
                raise ConflictError("供应商依据须使用完整真实类型引用。")
            if (
                not isinstance(kind, str)
                or not kind.startswith("enterprise_")
                or not isinstance(identifier, str)
                or not identifier
            ):
                raise ConflictError("供应商依据类型或标识无效。")
            result.append((kind, identifier))
        return sorted(set(result))

    @classmethod
    def payload(cls, key, value):
        try:
            data = json.loads(value) if isinstance(value, str) else value
            if (
                key not in SOURCE_KEYS
                or not isinstance(data, dict)
                or set(data) != {"format_version", "protocol", "record_ids", "fact_refs", "data"}
                or type(data["format_version"]) is not int
                or data["format_version"] != 1
                or data["protocol"] != PROTOCOL
                or not isinstance(data["record_ids"], list)
                or any(not isinstance(i, str) or not i for i in data["record_ids"])
                or len(data["record_ids"]) != len(set(data["record_ids"]))
                or not isinstance(data["fact_refs"], list)
                or not isinstance(data["data"], dict)
                or set(data["data"]) != {"payload_type", "request", "display"}
                or data["data"]["payload_type"] != PAYLOAD_TYPES[key]
                or not isinstance(data["data"]["display"], dict)
            ):
                raise ValueError("wrong envelope")
            cls.refs(data["fact_refs"])
            request = SupplierSourceCreate.model_validate(data["data"]["request"])
            if OPERATION_SOURCE[request.data.operation] != key or not (
                data["record_ids"] or data["fact_refs"]
            ):
                raise ValueError("wrong operation or empty roots")
        except (ValueError, TypeError, KeyError) as error:
            raise ConflictError("供应商治理来源须使用完整指定类型、实际引用及版本协议。") from error
        return data

    def first(self, c, user, record):
        rows = [
            r for r in self.rows(c, user, HISTORY, "record_id", record["id"]) if r.get("record_version") == 1
        ]
        if len(rows) != 1:
            raise ConflictError("供应商依据缺少唯一真实首次版本。")
        return rows[0]

    def revision_record(self, c, user, record, revision):
        if revision.get("record_id") != record["id"]:
            raise ConflictError("原始资料指针不一致。")
        schema = self.raw(
            c,
            user,
            SCHEMA_HISTORY,
            stable_id(user.tenant_id, "schema-revision", record["object_key"], revision["schema_revision"]),
        )
        if (
            schema.get("schema_key") != record["object_key"]
            or schema.get("revision") != revision["schema_revision"]
        ):
            raise ConflictError("原始定义与资料版本不一致。")
        historical = {**record, "values": revision["values"], "schema_snapshot": schema["fields"]}
        self.records.policy.require(ReadProjection(c), user, historical, "read", full=True)
        return historical

    def record_refs(self, record, values=None):
        values = record.get("values", {}) if values is None else values
        ids = {
            values[f["key"]]
            for f in record.get("schema_snapshot", [])
            if f.get("reference_key") and values.get(f["key"])
        }
        facts = []
        if record["object_key"] in SOURCE_KEYS:
            payload = self.payload(record["object_key"], values.get(DATA_FIELD))
            ids.update(payload["record_ids"])
            facts.extend(self.refs(payload["fact_refs"]))
        return ids, facts

    def context(self, c, user, record_ids=(), fact_refs=()):
        """Only explicit roots expand; unapproved drafts never enter discovery."""
        ids = set(record_ids)
        pending = set(self.refs(fact_refs))
        seen_ids = set()
        seen_facts = set()
        while ids - seen_ids or pending - seen_facts:
            for identifier in sorted(ids - seen_ids):
                record = self.record(c, user, identifier)
                seen_ids.add(identifier)
                new_ids, new_facts = self.record_refs(record)
                ids.update(new_ids)
                pending.update(new_facts)
                first = self.first(c, user, record)
                historical = self.revision_record(c, user, record, first)
                new_ids, new_facts = self.record_refs(historical)
                ids.update(new_ids)
                pending.update(new_facts)
                if record["object_key"] in SOURCE_KEYS and record.get("domain_locks", {}).get(
                    "supplier_governance"
                ):
                    self.approved(c, user, record)
                    self.verify_materials(c, user, record)
            for kind, identifier in sorted(pending - seen_facts):
                row = self.raw(c, user, kind, identifier)
                seen_facts.add((kind, identifier))
                if kind in FACT_KINDS:
                    if not self.store._readable(row, user):
                        raise AccessError("当前无权完整读取供应商治理依据。")
                    source = self.record(c, user, row["source_id"])
                    self.frozen_access(c, user, row.get("source_access"))
                    revision = self.raw(c, user, HISTORY, row["source_revision_id"])
                    if (
                        source["id"] != row["source_id"]
                        or revision.get("record_id") != source["id"]
                        or stable_id(revision.get("values")) != row.get("source_values_digest")
                    ):
                        raise ConflictError("供应商事实来源与原始摘要不一致。")
                    self.revision_record(c, user, source, revision)
                    if kind != COMMANDS or source.get("domain_locks", {}).get("supplier_governance"):
                        self.approved(c, user, source)
                        self.verify_materials(c, user, source, expected=row.get("source_material"))
                    ids.update(row.get("record_ids", []))
                    ids.add(source["id"])
                    pending.update(self.refs(row.get("fact_refs", [])))
                else:
                    more_ids, more_refs = self.foreign(c, user, row)
                    ids.update(more_ids)
                    pending.update(more_refs)
        return ids

    def foreign(self, c, user, row):
        """Validate a selected external domain only when explicitly referenced."""
        from hive.enterprise.organisation import UNITS

        kind = row["kind"]
        if not self.store._readable(row, user):
            raise AccessError("当前无权读取所选业务依据。")
        if kind == UNITS:
            return set(), []
        if kind == "enterprise_finance_buyer_entities":
            from hive.enterprise.procurement_finance_profiles import ProcurementFinanceProfiles

            ProcurementFinanceProfiles(self.store, self.materials).basis(c, user, kind, row["id"])
        elif kind == "enterprise_purchase_order_issues":
            from hive.enterprise.procurement_sourcing import ORDER_FIELDS, ProcurementSourcingService

            ProcurementSourcingService(self.store, self.materials)._check_fact(c, user, row, kind)
            source = self.record(c, user, row["source_id"])
            keys = (*ORDER_FIELDS, "purchase_id", "supplier_id", "selected_quote_id", "previous_issue_id")
            if any(row.get(key) != source["values"].get(key) for key in keys) or row["order_id"] != stable_id(
                user.tenant_id, "purchase-order", source["values"]["purchase_id"]
            ):
                raise ConflictError("单笔订单发行事实与实际批准原来源不一致。")
        elif kind == "enterprise_procurement_lot_order_issues":
            from hive.enterprise.procurement_lot_orders import ProcurementLotService

            ProcurementLotService(self.store, self.materials).check_issue(c, user, row)
        elif kind in {
            "enterprise_receipt_postings",
            "enterprise_procurement_receipt_bindings",
            "enterprise_procurement_receipt_posts",
            "enterprise_procurement_returns",
        }:
            from hive.enterprise.procurement_effects import ProcurementEffects

            effects = ProcurementEffects(self.store, self.materials)
            if row.get("purchase_id"):
                effects.require_all(c, user, row["purchase_id"])
            if kind == "enterprise_procurement_receipt_bindings":
                from hive.enterprise.procurement_batch_receipts import ProcurementBatchReceiptService

                ProcurementBatchReceiptService(self.store, self.materials).check_binding(c, user, row)
            if kind == "enterprise_receipt_postings":
                from decimal import Decimal

                receipt = self.record(c, user, row["receipt_id"])
                self.approved(c, user, receipt)
                values = receipt["values"]
                if (
                    receipt["object_key"] != "purchase_receipt"
                    or values.get("request_id") != row["purchase_id"]
                    or Decimal(str(values["accepted_quantity"])) != Decimal(row["accepted_quantity"])
                    or Decimal(str(values.get("rejected_quantity", 0))) != Decimal(row["rejected_quantity"])
                    or any(values.get(key) != row.get(key) for key in ("received_date", "evidence"))
                ):
                    raise ConflictError("实际验收登记与原标准批准收货依据不一致。")
                if receipt.get("material_ids"):
                    self.verify_materials(c, user, receipt)
            if kind == "enterprise_procurement_returns":
                effects.check_fact(c, user, row)
        else:
            from hive.enterprise.procurement_finance_contract import FACT_KINDS as FINANCE_KINDS

            if kind not in FINANCE_KINDS:
                raise ConflictError("此类型尚未接入供应商治理的实际依据验证。")
            # This adapter is used only by an explicit financial reference, never
            # by standalone supplier identity, documents or admission reads.
            from hive.enterprise.procurement_settlement_base import SettlementBase

            SettlementBase(self.store, self.materials).context(c, user, fact_refs=[(kind, row["id"])])
        return {row[k] for k in ("source_id", "purchase_id", "receipt_id", "supplier_id") if row.get(k)}, []

    def require_record_refs(self, c, user, record, values_override=None):
        ids, refs = self.record_refs(record, values_override)
        if record.get("id"):
            ids.add(record["id"])
        return self.context(c, user, ids, refs)

    @staticmethod
    def mask(record):
        fields = set(record.get("values", {})) | {f["key"] for f in record.get("schema_snapshot", [])}
        return {
            **{k: record[k] for k in ("id", "tenant_id", "owner_id", "scope", "object_key")},
            "values": {},
            "schema_snapshot": [{"key": k} for k in sorted(fields)],
        }

    def frozen_access(self, c, user, mask):
        if not isinstance(mask, dict) or mask.get("tenant_id") != user.tenant_id or not mask.get("id"):
            raise ConflictError("供应商事实缺少原始访问范围。")
        if not self.store._readable(mask, user):
            raise AccessError("当前无权读取原供应商资料范围。")
        self.records.policy.require(ReadProjection(c), user, mask, "read", full=True)
        return self.record(c, user, mask["id"])

    def approved(self, c, user, source, *, require_active_reviewers=None):
        if (
            source.get("status") != "approved"
            or source.get("active_process_id")
            or not source.get("last_process_id")
        ):
            raise ConflictError("供应商治理依据须完成实际标准人工审批。")
        process = self.raw(c, user, PROCESSES, source["last_process_id"])
        if any(
            (
                process.get("status") != "completed",
                process.get("record_id") != source["id"],
                process.get("object_key") != source["object_key"],
                process.get("snapshot") != source["values"],
                process.get("schema_snapshot") != source["schema_snapshot"],
                process.get("record_scope") != source["scope"],
                process.get("record_title") != source["title"],
            )
        ):
            raise ConflictError("治理内容与真实标准审批固定依据不一致。")
        actual = {h["actor_id"] for h in process.get("history", []) if h.get("action") == "approve"}
        if source["object_key"] in SOURCE_KEYS:
            if not actual:
                raise ConflictError("治理决定须有实际人工批准人。")
            payload = self.payload(source["object_key"], source["values"].get(DATA_FIELD))
            request = SupplierSourceCreate.model_validate(payload["data"]["request"])
            required = set(getattr(request.data, "reviewer_user_ids", []))
            if not required <= actual:
                raise ConflictError("指定评审人须实际在本次标准流程中批准，不能用文字冒认。")
            if require_active_reviewers is None:
                require_active_reviewers = not source.get("domain_locks", {}).get("supplier_governance")
            if require_active_reviewers:
                for identifier in required | actual:
                    reviewer = current_user(self.store, ReadProjection(c), self.store.principal(identifier))
                    if reviewer.tenant_id != user.tenant_id:
                        raise AccessError("评审人不属于本团队。")
            first = self.first(c, user, source)
            from hive.enterprise.tool_review_context import require_bridge_review

            require_bridge_review(source, first, process)
            commands = [
                r for r in self.rows(c, user, COMMANDS, "source_id", source["id"]) if r.get("generated")
            ]
            if (
                len(commands) != 1
                or stable_id(first["values"]) != commands[0].get("source_values_digest")
                or stable_id(source["values"]) != commands[0].get("source_values_digest")
                or source["values"].get("request_digest") != commands[0].get("fingerprint")
            ):
                raise ConflictError("来源须由治理服务生成且沿用完整原请求。")
        return process, sorted(actual)

    def verify_materials(self, c, user, source, selected=None, expected=None):
        materials = []
        for identifier in source.get("material_ids", []):
            material = self.materials.get_locked(ReadProjection(c), user, identifier)
            if material["record_id"] != source["id"]:
                raise ConflictError("原件不属于当前治理来源。")
            self.materials._verify_bytes(material, self.materials._path(material))
            materials.append(material)
        if selected is not None:
            materials = [m for m in materials if m["id"] == selected]
        if not materials or not any(m["bytes"] > 0 for m in materials):
            raise ConflictError("须有审批前上传的真实非空治理原件。")
        proof = {
            k: next(m for m in materials if m["bytes"] > 0)[k] for k in ("id", "sha256", "bytes", "version")
        }
        if expected and not any(all(m.get(k) == v for k, v in expected.items()) for m in materials):
            raise ConflictError("事实的实际原件版本或内容已不一致。")
        return proof

    def lock(self, c, user, record_ids, writable=()):
        return {i: self.record(c, user, i, write=i in set(writable)) for i in sorted(set(record_ids))}

    def command(self, c, user, action, key):
        if action not in {CREATE_ACTION, APPLY_ACTION, "supplier_governance_case_action"}:
            raise ValueError("不支持此治理命令动作。")
        identifier = stable_id(user.tenant_id, "supplier-governance-command", action, key)
        lock_key(self.store, c, identifier)
        rows = self.rows(c, user, COMMANDS, "command_id", identifier)
        if len(rows) > 1:
            raise ConflictError("治理原请求回执不唯一。")
        return identifier, rows[0] if rows else None

    def make_source(self, c, user, body, record_ids, fact_refs, command_id, display):
        from hive.enterprise.tool_intents import tool_execution_origin

        execution_origin = tool_execution_origin(c, self.store)
        kind = OPERATION_SOURCE[body.data.operation]
        schema = self.records._schema(ReadProjection(c), user, kind)
        envelope = {
            "format_version": 1,
            "protocol": PROTOCOL,
            "record_ids": sorted(set(record_ids)),
            "fact_refs": [{"kind": k, "id": i} for k, i in self.refs(fact_refs)],
            "data": {"payload_type": PAYLOAD_TYPES[kind], "request": body.model_dump(), "display": display},
        }
        self.payload(kind, envelope)
        extra = dict(body.extra_values)
        if {DATA_FIELD, "reason", "request_digest"} & set(extra):
            raise ValueError("自定义字段不能改写固定治理依据。")
        values = {
            **extra,
            DATA_FIELD: json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            "reason": body.reason,
            "request_digest": stable_id(body.model_dump()),
        }
        candidate = {
            "tenant_id": user.tenant_id,
            "owner_id": user.user_id,
            "scope": body.scope,
            "object_key": kind,
            "_creating": True,
            "schema_snapshot": schema["fields"],
            "values": {},
        }
        self.records.policy.values(ReadProjection(c), user, candidate, values, creating=True)
        self.records._validate(ReadProjection(c), user, schema, values)
        source = self.store._create(
            c,
            RECORDS,
            {
                "object_key": kind,
                "title": SOURCE_LABELS[kind],
                "values": values,
                "schema_revision": schema["revision"],
                "schema_snapshot": schema["fields"],
                "status": "draft",
                "active_process_id": None,
                **({"execution_origin": execution_origin, "bridge_origin_required": {
                    "protocol": "enterprise_tool_source_v1", "origin_digest": stable_id(execution_origin),
                }} if execution_origin is not None else {}),
            },
            user,
            body.scope,
            None,
            stable_id(user.tenant_id, "supplier-governance-source", command_id),
        )
        self.records._revision(c, user, source, "supplier_governance_created")
        return source

    def mark_effective(self, c, user, source):
        current = self.record(c, user, source["id"], write=True)
        if not current.get("domain_locks", {}).get("supplier_governance"):
            current = self.store._update(
                c,
                current,
                user,
                {"domain_locks": {**current.get("domain_locks", {}), "supplier_governance": True}},
                current["version"],
            )
            self.records._revision(c, user, current, "supplier_governance_effective")
        source.update(current)

    def fact(self, c, user, kind, identifier, source, values, record_ids=(), fact_refs=(), material=None):
        if kind not in FACT_KINDS:
            raise ValueError("未知供应商治理事实。")
        if kind != COMMANDS:
            _, approval_actors = self.approved(c, user, source)
            self.verify_materials(c, user, source, expected=material)
            self.mark_effective(c, user, source)
        else:
            approval_actors = []
        if "actual_reviewers" in values:
            values = {**values, "actual_reviewers": approval_actors}
        first = self.first(c, user, source)
        return self.store._create(
            c,
            kind,
            {
                **values,
                "source_id": source["id"],
                "source_revision_id": first["id"],
                "source_values_digest": stable_id(first["values"]),
                "source_access": self.mask(source),
                "source_material": material,
                "record_ids": sorted(set(record_ids) | {source["id"]}),
                "fact_refs": [{"kind": k, "id": i} for k, i in self.refs(fact_refs)],
                "actor_id": user.user_id,
                "actual_approval_actor_ids": approval_actors,
                "recorded_at": utc_now(),
            },
            user,
            source["scope"],
            None,
            identifier,
        )

    def save_command(
        self,
        c,
        user,
        command_id,
        fingerprint,
        action,
        source,
        result_kind,
        result_id,
        record_ids=(),
        fact_refs=(),
        generated=False,
        material=None,
    ):
        return self.fact(
            c,
            user,
            COMMANDS,
            command_id,
            source,
            {
                "command_id": command_id,
                "fingerprint": fingerprint,
                "action": action,
                "result_kind": result_kind,
                "result_id": result_id,
                "generated": generated,
                "anchor_ids": sorted(set(record_ids) | {source["id"]}),
            },
            record_ids=record_ids,
            fact_refs=fact_refs,
            material=material,
        )

    def validate_replay(self, c, user, command):
        self.context(c, user, fact_refs=[(COMMANDS, command["id"])])
        source = self.record(c, user, command["source_id"])
        if command["result_kind"] != RECORDS:
            self.context(c, user, fact_refs=[(command["result_kind"], command["result_id"])])
        elif source.get("domain_locks", {}).get("supplier_governance"):
            self.approved(c, user, source)
            self.verify_materials(c, user, source)

    def replay(self, c, user, command, fingerprint=None, anchor=None):
        if command is None:
            return None
        self.validate_replay(c, user, command)
        if fingerprint is not None and command["fingerprint"] != fingerprint:
            raise ConflictError("原请求标识已用于不同完整治理请求。")
        if anchor is not None and anchor not in command["anchor_ids"]:
            raise ConflictError("原请求不属于所选治理依据。")
        source = self.record(c, user, command["source_id"])
        result = (
            self.present(c, user, self.record(c, user, command["result_id"]))
            if command["result_kind"] == RECORDS
            else self.view(self.raw(c, user, command["result_kind"], command["result_id"]))
        )
        return {
            "found": True,
            "record": self.present(c, user, source),
            "result": result,
            "result_kind": command["result_kind"],
            "replayed": True,
            "anchor": {"kind": "record", "id": anchor or source["id"], "record_id": source["id"]},
        }
