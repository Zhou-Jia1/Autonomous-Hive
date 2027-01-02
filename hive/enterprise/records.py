"""Versioned business schemas and records, with transaction-bound validation."""

from __future__ import annotations

import csv
import io
import json
import math
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hive.enterprise.decimal_values import decimal_value, numeric_signature
from hive.store import AccessError, ConflictError, NotFoundError
from hive.transaction_primitives import lock_key, stable_id

SCHEMAS = "enterprise_schemas"
RECORDS = "enterprise_records"
HISTORY = "enterprise_record_revisions"
INSTALLATIONS = "enterprise_app_installations"
SCHEMA_HISTORY = "enterprise_schema_versions"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class BusinessField(Contract):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    label: str = Field(min_length=1, max_length=100)
    type: Literal["string", "text", "number", "integer", "decimal", "boolean", "date", "enum"] = "string"
    required: bool = False
    options: list[str] = Field(default_factory=list, max_length=200)
    minimum: int | float | str | None = None
    maximum: int | float | str | None = None
    decimal_places: int | None = Field(default=None, strict=True, ge=0, le=78)
    max_length: int = Field(default=20000, ge=1, le=100000)
    unique: bool = False
    reference_key: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,63}$")

    @model_validator(mode="before")
    @classmethod
    def numeric_contract(cls, data):
        if isinstance(data, dict):
            kind = data.get("type", "string")
            for key in ("minimum", "maximum"):
                value = data.get(key)
                if value is None:
                    continue
                if kind == "decimal":
                    decimal_value(value)
                elif isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError("非decimal字段的上下限须为有限JSON数字。")
                elif isinstance(value, float) and not math.isfinite(value):
                    raise ValueError("字段上下限须为有限数字。")
        return data

    @model_validator(mode="after")
    def consistent(self):
        if self.type == "enum" and (not self.options or len(self.options) != len(set(self.options))):
            raise ValueError("枚举字段需要非重复的选项。")
        if self.decimal_places is not None and self.type != "decimal":
            raise ValueError("仅decimal字段可以设置decimal_places。")
        lower = decimal_value(self.minimum) if self.type == "decimal" and self.minimum is not None else self.minimum
        upper = decimal_value(self.maximum) if self.type == "decimal" and self.maximum is not None else self.maximum
        if lower is not None and upper is not None and lower > upper:
            raise ValueError("字段最小值不能大于最大值。")
        if self.reference_key and self.type != "string":
            raise ValueError("关联字段必须使用字符串类型。")
        return self


class SchemaCreate(Contract):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    fields: list[BusinessField] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def distinct(self):
        keys = [field.key for field in self.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("业务字段标识不能重复。")
        return self


class RecordCreate(Contract):
    object_key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    title: str = Field(min_length=1, max_length=200)
    values: dict[str, Any] = Field(default_factory=dict)
    scope: Literal["private", "team"] = "private"
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=160)


class RecordEdit(Contract):
    version: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    values: dict[str, Any] | None = None


class SchemaEdit(Contract):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    fields: list[BusinessField] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def distinct(self):
        keys = [field.key for field in self.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("业务字段标识不能重复。")
        return self


class RecordMigration(Contract):
    version: int = Field(ge=1)
    target_revision: int = Field(ge=1)
    values: dict[str, Any]


def current_user(store, connection, principal, *, admin=False):
    from hive.identity import active_principal

    return active_principal(store, connection, principal, admin=admin, lock=True)


class RecordService:
    def __init__(self, store):
        self.store = store
        from hive.enterprise.permissions import AccessPolicy

        self.policy = AccessPolicy(store)

    def _has_procurement_reference_guard(self, connection, principal, record):
        from hive.enterprise.procurement_finance_contract import SOURCE_KEYS as FINANCE_SOURCE_KEYS
        from hive.enterprise.procurement_purpose_contract import SOURCE_KEYS as PURPOSE_SOURCE_KEYS
        from hive.enterprise.supplier_governance_contract import SOURCE_KEYS as SUPPLIER_SOURCE_KEYS
        if record.get('object_key') in SUPPLIER_SOURCE_KEYS:
            return True
        if record.get('object_key') in FINANCE_SOURCE_KEYS | PURPOSE_SOURCE_KEYS:
            return True
        if record.get("object_key") in {"purchase_return", "purchase_change", "purchase_cost_adjustment",
                                        "supplier_quote", "purchase_order_source", "procurement_allocation_plan",
                                        "procurement_lot_order_source"}:
            return True
        if record.get("object_key") == "purchase_receipt" and record.get("id"):
            from hive.enterprise.procurement_allocation_effects import AllocationEffects

            return AllocationEffects(self.store).is_bound_receipt(connection, principal, record["id"])
        return False

    def _require_procurement_operation_refs(self, connection, principal, record, values_override=None):
        from hive.enterprise.procurement_finance_contract import SOURCE_KEYS as FINANCE_SOURCE_KEYS
        from hive.enterprise.procurement_purpose_contract import SOURCE_KEYS as PURPOSE_SOURCE_KEYS
        from hive.enterprise.supplier_governance_contract import SOURCE_KEYS as SUPPLIER_SOURCE_KEYS
        if record.get('object_key') in SUPPLIER_SOURCE_KEYS:
            from hive.enterprise.supplier_governance_base import SupplierGovernanceBase

            SupplierGovernanceBase(self.store).require_record_refs(connection, principal, record, values_override)
            return
        if record.get('object_key') in FINANCE_SOURCE_KEYS | PURPOSE_SOURCE_KEYS:
            from hive.enterprise.procurement_settlement_base import SettlementBase

            SettlementBase(self.store).require_record_refs(connection, principal, record, values_override)
            return
        if record.get("object_key") in {"procurement_allocation_plan", "procurement_lot_order_source"} or (
                record.get("object_key") == "purchase_receipt"
                and self._has_procurement_reference_guard(connection, principal, record)):
            from hive.enterprise.procurement_allocation_effects import AllocationEffects

            AllocationEffects(self.store).require_record_refs(connection, principal, record, values_override=values_override)
            return
        if record.get("object_key") in {"supplier_quote", "purchase_order_source"}:
            from hive.enterprise.procurement_sourcing import ProcurementSourcingService

            ProcurementSourcingService(self.store).require_record_refs(
                connection, principal, record, values_override=values_override)
            return
        if record.get("object_key") not in {"purchase_return", "purchase_change", "purchase_cost_adjustment"}:
            return
        from hive.enterprise.procurement_operations import ProcurementOperationsService
        from hive.enterprise.revenue_base import ReadProjection

        connection = ReadProjection(connection)
        values = record.get("values", {}) if values_override is None else values_override
        service = ProcurementOperationsService(self.store)
        purchase_id = values.get("purchase_id")
        ids = service._operation_value_refs(connection, principal, values)
        ids.update(values[key] for key in ("purchase_id", "receipt_id") if values.get(key))
        for field in record.get("schema_snapshot", []):
            if field.get("reference_key") and values.get(field["key"]):
                ids.add(values[field["key"]])
        if purchase_id:
            ids = service._context(connection, principal, purchase_id, ids)
        else:
            for identifier in sorted(ids):
                service._record(connection, principal, identifier)
        # K3 return/credit sources can now refer to actual receipts created by a
        # multi-origin batch. The public source/file/process entry must retain
        # that receipt's complete authority closure as well as its old root.
        from hive.enterprise.procurement_allocation_effects import (
            PREPARATIONS,
            RECEIPT_BINDINGS,
            AllocationEffects,
        )

        allocation = AllocationEffects(self.store)
        has_batch = not purchase_id or any(allocation.rows(connection, principal, kind, "purchase_id", purchase_id)
                                           for kind in (PREPARATIONS, RECEIPT_BINDINGS))
        bound = [identifier for identifier in ids if allocation.is_bound_receipt(connection, principal, identifier)] if has_batch else []
        if bound:
            allocation.context(connection, principal, source_ids=bound)

    def schemas(self, principal):
        return self.store.list(SCHEMAS, principal)

    @staticmethod
    def _present(record):
        result = dict(record)
        material_ids = result.pop("material_ids", None)
        if material_ids is not None:
            result["has_materials"] = bool(material_ids)
        locks = dict(record.get("domain_locks", {}))
        if isinstance(locks.get("budget_reservations"), dict):
            # Ledger IDs/counts can belong to purchases private to other users.
            # The generic record API only needs to expose whether editing is locked.
            locks["budget_reservations"] = bool(locks["budget_reservations"])
            result["domain_locks"] = locks
        for key, value in locks.items():
            if key.startswith("revenue_"):
                locks[key] = bool(value)
                result["domain_locks"] = locks
        return result

    def _schema(self, connection, principal, key):
        return self.store._get(connection, SCHEMAS, stable_id(principal.tenant_id, "schema", key), principal)

    def publish_schema(self, principal, request):
        body = request if isinstance(request, SchemaCreate) else SchemaCreate.model_validate(request)
        with self.store._transaction() as connection:
            principal = self.store._admit(connection, principal)
            principal = current_user(self.store, connection, principal, admin=True)
            return self._publish_schema(connection, principal, body)

    def _schema_revision(self, connection, principal, schema):
        document_id = stable_id(principal.tenant_id, "schema-revision", schema["key"], schema["revision"])
        row = connection.execute(
            "SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (SCHEMA_HISTORY, document_id, principal.tenant_id),
        ).fetchone()
        if row:
            return
        self.store._create(
            connection,
            SCHEMA_HISTORY,
            {
                "schema_key": schema["key"],
                "revision": schema["revision"],
                "name": schema["name"],
                "description": schema.get("description", ""),
                "fields": schema["fields"],
                "schema_version": schema["version"],
                "actor_id": principal.user_id,
            },
            principal,
            "team",
            None,
            document_id,
        )

    def revise_schema(self, principal, key, request):
        body = request if isinstance(request, SchemaEdit) else SchemaEdit.model_validate(request)
        with self.store._transaction() as connection:
            principal = self.store._admit(connection, principal)
            principal = current_user(self.store, connection, principal, admin=True)
            schema = self._schema(connection, principal, key)
            if body.version != schema["version"]:
                raise ConflictError("业务对象定义已变更，请刷新后再发布。")
            # Adding a unique field must not silently publish a contradictory contract.
            fields = [field.model_dump() for field in body.fields]
            unique = [field["key"] for field in fields if field["unique"]]
            if unique:
                seen = {field: set() for field in unique}
                rows = connection.execute(
                    "SELECT data FROM documents WHERE kind=? AND tenant_id=?", (RECORDS, principal.tenant_id)
                )
                for row in rows:
                    record = json.loads(row["data"])
                    if record["object_key"] != key or record["status"] == "archived":
                        continue
                    for field in unique:
                        value = record["values"].get(field)
                        if value is None or value == "":
                            continue
                        original = next((item for item in record.get("schema_snapshot", [])
                                         if item["key"] == field), {})
                        numeric = numeric_signature(value, original.get("type"))
                        signature = stable_id("numeric", numeric) if numeric is not None else stable_id(value)
                        if signature in seen[field]:
                            raise ConflictError("存量数据存在重复值，不能发布新的唯一性规则。")
                        seen[field].add(signature)
            self._schema_revision(connection, principal, schema)
            updated = self.store._update(
                connection,
                schema,
                principal,
                {
                    "name": body.name if body.name is not None else schema["name"],
                    "description": body.description
                    if body.description is not None
                    else schema.get("description", ""),
                    "fields": fields,
                    "revision": schema["revision"] + 1,
                },
                body.version,
            )
            self._schema_revision(connection, principal, updated)
            return updated

    def schema_history(self, principal, key):
        schema = self.store.get(SCHEMAS, stable_id(principal.tenant_id, "schema", key), principal)
        versions = [row for row in self.store.list(SCHEMA_HISTORY, principal) if row["schema_key"] == key]
        if not any(row["revision"] == schema["revision"] for row in versions):
            versions.append(
                {
                    "schema_key": key,
                    "revision": schema["revision"],
                    "fields": schema["fields"],
                    "name": schema["name"],
                    "description": schema.get("description", ""),
                    "schema_version": schema["version"],
                    "snapshot_source": "current_definition",
                }
            )
        return sorted(versions, key=lambda row: row["revision"])

    def _publish_schema(self, connection, principal, body, app_key=None):
        document_id = stable_id(principal.tenant_id, "schema", body.key)
        lock_key(self.store, connection, document_id)
        row = connection.execute(
            "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (SCHEMAS, document_id, principal.tenant_id),
        ).fetchone()
        if row:
            existing = self.store._document(row)
            wanted = body.model_dump()
            comparable = {**existing, "fields": [BusinessField.model_validate(field).model_dump()
                                                   for field in existing["fields"]]}
            if any(comparable.get(key) != value for key, value in wanted.items()):
                raise ConflictError("同名业务对象已经存在不同定义，请使用新的对象标识。")
            return existing
        schema = self.store._create(
            connection,
            SCHEMAS,
            {**body.model_dump(), "revision": 1, "app_key": app_key},
            principal,
            "team",
            None,
            document_id,
        )
        self._schema_revision(connection, principal, schema)
        return schema

    def install(self, principal, app):
        with self.store._transaction() as connection:
            principal = self.store._admit(connection, principal)
            principal = current_user(self.store, connection, principal, admin=True)
            install_id = stable_id(principal.tenant_id, "app", app["key"])
            lock_key(self.store, connection, install_id)
            schemas = [
                self._publish_schema(connection, principal, SchemaCreate.model_validate(schema), app["key"])
                for schema in app["schemas"]
            ]
            row = connection.execute(
                "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (INSTALLATIONS, install_id, principal.tenant_id),
            ).fetchone()
            installation = (
                self.store._document(row)
                if row
                else self.store._create(
                    connection,
                    INSTALLATIONS,
                    {
                        "key": app["key"],
                        "name": app["name"],
                        "package_version": 1,
                        "object_keys": [schema["key"] for schema in schemas],
                    },
                    principal,
                    "team",
                    None,
                    install_id,
                )
            )
            return {"app": installation, "schemas": schemas}

    def records(self, principal, object_key=None, search="", status=None, offset=0, limit=200):
        from hive.enterprise.read_scope import scope_reads

        with self.store._read_snapshot() as connection:
            connection = scope_reads(connection)
            principal = self.policy._current(connection, principal)
            rows = []
            contexts = {}
            query = (
                "SELECT kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at "
                "FROM documents WHERE kind=? AND tenant_id=? AND (owner_id=? OR scope='team')")
            arguments = [RECORDS, principal.tenant_id, principal.user_id]
            for field, value in [('object_key', object_key), ('status', status)]:
                if value:
                    query += ' AND ' + self.store._json_text_field(field) + '=?'
                    arguments.append(value)
            for raw in connection.execute(query, arguments):
                row = self.store._document(raw)
                if not self.store._parent_readable(connection, row, principal):
                    continue
                try:
                    key = row["object_key"]
                    if key not in contexts:
                        contexts[key] = self.policy._context(connection, principal, row)
                    visible = self.policy.present(connection, principal, row, context=contexts[key])
                    self._require_procurement_operation_refs(connection, principal, row)
                    rows.append(self._present(visible))
                except (AccessError, NotFoundError):
                    continue
        if object_key:
            rows = [row for row in rows if row["object_key"] == object_key]
        if status:
            rows = [row for row in rows if row["status"] == status]
        if search:
            terms = search.casefold().split()
            rows = [
                row
                for row in rows
                if all(
                    term in json.dumps([row["title"], row["values"]], ensure_ascii=False).casefold()
                    for term in terms
                )
            ]
        rows.sort(key=lambda row: (row["updated_at"], row["id"]), reverse=True)
        return rows[offset : offset + limit], len(rows)

    def get(self, principal, record_id):
        from hive.enterprise.read_scope import scope_reads

        with self.store._read_snapshot() as connection:
            connection = scope_reads(connection)
            record = self.store._get(connection, RECORDS, record_id, principal)
            presented = self.policy.present(connection, principal, record)
            self._require_procurement_operation_refs(connection, principal, record)
            return self._present(presented)

    def create_status(self, principal, key):
        from hive.enterprise.read_scope import scope_reads

        if not isinstance(key, str) or not key.strip() or len(key) > 160:
            raise ValueError("创建请求标识须为1至160个字符。")
        with self.store._read_snapshot() as connection:
            connection = scope_reads(connection)
            principal = self.policy._current(connection, principal)
            identifier = stable_id(principal.tenant_id, principal.user_id, "record", key)
            row = connection.execute(
                "SELECT kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at "
                "FROM documents WHERE kind=? AND id=? AND tenant_id=?", (RECORDS, identifier, principal.tenant_id)
            ).fetchone()
            if row is None:
                return {"found": False}
            record = self.store._document(row)
            self._require_procurement_operation_refs(connection, principal, record)
            return {"found": True, "record": self._present(self.policy.present(connection, principal, record))}

    def export_csv(self, principal, object_key):
        """Export only the current visible projection, including search-safe field masking."""
        rows, _ = self.records(principal, object_key=object_key, limit=2**63 - 1)
        rows = [row for row in rows if row["access"]["actions"]["export"]]
        keys = list(dict.fromkeys(key for row in rows for key in row["values"]))

        def cell(value):
            if value is None:
                return ""
            if isinstance(value, bool):
                return "是" if value else "否"
            if isinstance(value, (int, float)):
                return str(value)
            text = str(value)
            return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text

        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(["记录标识", "标题", "状态", *keys])
        for row in rows:
            writer.writerow([row["id"], cell(row["title"]), row["status"], *[cell(row["values"].get(k)) for k in keys]])
        return "\ufeff" + output.getvalue()

    def _reference(self, connection, principal, record_id):
        # References retain historical identity when the target is later archived.
        # A read must not take a write lock on another object's independently edited row.
        row = connection.execute(
            "SELECT id,kind,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at "
            "FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (RECORDS, record_id, principal.tenant_id),
        ).fetchone()
        if row is None:
            raise NotFoundError("关联业务记录不存在。")
        target = self.store._document(row)
        if not self.store._readable(target, principal) or not self.store._parent_readable(
            connection, target, principal
        ):
            raise AccessError("无权读取关联业务记录。")
        self.policy.require(connection, principal, target, "read")
        return target

    def _validate(self, connection, principal, schema, values, record_id=None):
        fields = {field["key"]: BusinessField.model_validate(field) for field in schema["fields"]}
        enforced_unique = {
            field["key"] for field in schema.get("enforced_unique_fields", []) if field.get("unique")
        }
        if set(values) - set(fields):
            raise ValueError("存在未定义的业务字段：" + "、".join(sorted(set(values) - set(fields))))
        if len(self.store._json(values).encode()) > 500000:
            raise ValueError("单条业务数据过大，请通过附件提交长资料。")
        for key, field in fields.items():
            value = values.get(key)
            if value is None or (field.type in {"string", "text"} and value == ""):
                if field.required:
                    raise ValueError(f"{field.label}不能为空。")
                continue
            valid = True
            if field.type in {"string", "text", "enum", "date"}:
                valid = isinstance(value, str) and len(value) <= field.max_length
            elif field.type == "boolean":
                valid = isinstance(value, bool)
            elif field.type == "integer":
                valid = isinstance(value, int) and not isinstance(value, bool)
            elif field.type == "number":
                try:
                    valid = (
                        isinstance(value, (int, float))
                        and not isinstance(value, bool)
                        and math.isfinite(value)
                    )
                except OverflowError:
                    valid = False
            elif field.type == "decimal":
                try:
                    numeric = decimal_value(value)
                    valid = field.decimal_places is None or numeric.as_tuple().exponent >= -field.decimal_places
                except ValueError as exc:
                    raise ValueError(f"{field.label}：{exc}") from exc
            if not valid:
                raise ValueError(f"{field.label}格式或长度不正确。")
            if field.type == "enum" and value not in field.options:
                raise ValueError(f"{field.label}不在有效选项中。")
            if field.type == "date":
                try:
                    if len(value) != 10:
                        raise ValueError()
                    date.fromisoformat(value)
                except ValueError as exc:
                    raise ValueError(f"{field.label}需要有效日期（YYYY-MM-DD）。") from exc
            if field.type in {"number", "integer", "decimal"}:
                comparable = decimal_value(value) if field.type == "decimal" else value
                lower = decimal_value(field.minimum) if field.type == "decimal" and field.minimum is not None else field.minimum
                upper = decimal_value(field.maximum) if field.type == "decimal" and field.maximum is not None else field.maximum
                if lower is not None and comparable < lower:
                    raise ValueError(f"{field.label}低于最小值。")
                if upper is not None and comparable > upper:
                    raise ValueError(f"{field.label}超过最大值。")
            if field.reference_key:
                target = self._reference(connection, principal, value)
                if target["object_key"] != field.reference_key or target["status"] == "archived":
                    raise ValueError(f"{field.label}关联对象类型或状态不正确。")
            if field.unique or key in enforced_unique:
                candidates = connection.execute(
                    "SELECT id,data FROM documents WHERE kind=? AND tenant_id=?",
                    (RECORDS, principal.tenant_id),
                )
                for row in candidates:
                    other = {**json.loads(row["data"]), "id": row["id"]}
                    if other["id"] == record_id or other["object_key"] != schema["key"] or other["status"] == "archived":
                        continue
                    same_value = other["values"].get(key) == value
                    original = next((item for item in other.get("schema_snapshot", [])
                                     if item["key"] == key), {})
                    decimal_unique = field.type == "decimal" or original.get("type") == "decimal" or any(
                        item["key"] == key and item["type"] == "decimal"
                        for item in schema.get("enforced_unique_fields", [])
                    )
                    if decimal_unique and other["values"].get(key) is not None:
                        signature = numeric_signature(value, field.type)
                        other_signature = numeric_signature(other["values"][key], original.get("type"))
                        if signature is not None and other_signature is not None:
                            same_value = signature == other_signature
                    if (
                        other["id"] != record_id
                        and other["object_key"] == schema["key"]
                        and other["status"] != "archived"
                        and same_value
                    ):
                        raise ConflictError(f"{field.label}已经存在。")

    def _revision(self, connection, principal, record, action):
        private_domain_audit = (record.get("object_key") == "budget_plan" and action in {
            "budget_reserved",
            "budget_released",
        }) or action.startswith(("revenue_", "project_cost_", "project_execution_", "project_review_", "procurement_"))
        self.store._create(
            connection,
            HISTORY,
            {
                "record_id": record["id"],
                "record_version": record["version"],
                "action": action,
                "actor_id": principal.user_id,
                "title": record["title"],
                "values": record["values"],
                "status": record["status"],
                "schema_revision": record["schema_revision"],
                **({"execution_origin": record["execution_origin"]}
                   if "execution_origin" in record else {}),
                **({"bridge_origin_required": record["bridge_origin_required"]}
                   if "bridge_origin_required" in record else {}),
            },
            principal,
            "private" if private_domain_audit else record["scope"],
            None,
        )
        self.store._event(
            connection,
            principal,
            None,
            "enterprise.record." + action,
            {"record_id": record["id"], "object_key": record["object_key"], "version": record["version"]},
            scope="private" if private_domain_audit else record["scope"],
            owner_id=principal.user_id if private_domain_audit else record["owner_id"],
            source_kind=RECORDS,
            source_id=record["id"],
        )

    def _lock_supplier_quote(self, connection, principal, record, values=None):
        """Lock policy and old/new supplier heads before any business row locks."""
        if record.get("object_key") != "supplier_quote":
            return
        from hive.enterprise.revenue_base import ReadProjection
        from hive.enterprise.supplier_eligibility import SupplierEligibilityService

        if record.get("id"):
            self.policy.require(ReadProjection(connection), principal, record, "read", full=True)
        candidates = [record.get("values", {}), values or {}]
        service = SupplierEligibilityService(self.store)
        service.lock_new_business(connection, principal, [])
        if record.get("id"):
            # A submit has no caller-supplied record version. Re-read after the
            # shared policy lock so a concurrent quote edit cannot change its
            # supplier between the discovery read and business row locking.
            current = self._reference(ReadProjection(connection), principal, record["id"])
            self.policy.require(ReadProjection(connection), principal, current, "read", full=True)
            candidates.append(current["values"])
        identifiers = {v.get("supplier_id") for v in candidates if isinstance(v.get("supplier_id"), str)}
        service.lock_new_business(connection, principal, identifiers)

    def _require_supplier_quote(self, connection, principal, record, operation, values=None):
        """Write-only admission; historical quote/file/process reads stay independent."""
        if record.get("object_key") != "supplier_quote":
            return
        from hive.enterprise.procurement import number, rendered
        from hive.enterprise.revenue_base import ReadProjection
        from hive.enterprise.supplier_eligibility import SupplierEligibilityService

        values = record.get("values", {}) if values is None else values
        if record.get("id"):
            # Conditional eligibility must never compare a caller-hidden amount
            # or other retained field, including on a title-only draft edit.
            self.policy.require(
                ReadProjection(connection), principal, {**record, "values": values}, "read", full=True
            )
        currency = values.get("currency")
        amount = rendered(number(values.get("total_amount"), "报价总额", currency=currency))
        quantity = rendered(number(values.get("quantity"), "报价数量", positive=True))
        SupplierEligibilityService(self.store).require_new_business(
            connection, principal, values.get("supplier_id"), [values.get("purchase_id")], operation,
            [{"purchase_id": values.get("purchase_id"), "amount": amount, "currency": currency,
              "quantity": quantity, "unit": values.get("unit")}],
        )

    def create(self, principal, request):
        body = request if isinstance(request, RecordCreate) else RecordCreate.model_validate(request)
        payload = body.model_dump(exclude={"scope", "idempotency_key"})
        fingerprint = stable_id(payload, body.scope)
        with self.store._transaction() as connection:
            from hive.enterprise.lifecycle import membership_guard

            membership_guard(self.store, connection, principal.tenant_id)
            principal = current_user(self.store, connection, principal)
            from hive.enterprise.revenue_base import ReadProjection

            schema = self._schema(ReadProjection(connection), principal, body.object_key)
            candidate = {"tenant_id": principal.tenant_id, "owner_id": principal.user_id,
                         "scope": body.scope, "object_key": body.object_key, "_creating": True,
                         "schema_snapshot": schema["fields"], "values": {}}
            self.policy.values(connection, principal, candidate, body.values, creating=True)
            document_id = None
            if body.idempotency_key:
                document_id = stable_id(
                    principal.tenant_id, principal.user_id, "record", body.idempotency_key
                )
                lock_key(self.store, connection, document_id)
                row = connection.execute(
                    "SELECT * FROM documents WHERE kind=? AND id=?", (RECORDS, document_id)
                ).fetchone()
                if row:
                    existing = self.store._get(connection, RECORDS, document_id, principal, write=True)
                    if existing.get("creation_fingerprint") != fingerprint:
                        raise ConflictError("相同提交标识不能用于不同业务数据。")
                    self._require_procurement_operation_refs(connection, principal, existing)
                    return self._present(self.policy.present(connection, principal, existing))
            self._lock_supplier_quote(connection, principal, candidate, body.values)
            schema = self._schema(connection, principal, body.object_key)
            candidate = {**candidate, "schema_snapshot": schema["fields"]}
            self.policy.values(connection, principal, candidate, body.values, creating=True)
            self._validate(connection, principal, schema, body.values)
            self._require_supplier_quote(connection, principal, candidate, "quote_create", body.values)
            self._require_procurement_operation_refs(connection, principal, {**candidate, "values": body.values})
            for field in schema["fields"]:
                reference = body.values.get(field["key"]) if field.get("reference_key") else None
                if reference and body.scope == "team":
                    target = self._reference(connection, principal, reference)
                    if target["scope"] != "team":
                        raise AccessError("团队业务记录不能引用私有业务资料。")
            record = self.store._create(
                connection,
                RECORDS,
                {
                    **payload,
                    "schema_revision": schema["revision"],
                    "schema_snapshot": schema["fields"],
                    "status": "draft",
                    "active_process_id": None,
                    "creation_fingerprint": fingerprint,
                },
                principal,
                body.scope,
                None,
                document_id,
            )
            self._revision(connection, principal, record, "created")
            return self._present(self.policy.present(connection, principal, record))

    def edit(self, principal, record_id, request):
        body = request if isinstance(request, RecordEdit) else RecordEdit.model_validate(request)
        snapshot = self.get(principal, record_id)
        with self.store._transaction() as connection:
            from hive.enterprise.lifecycle import membership_guard

            membership_guard(self.store, connection, principal.tenant_id)
            principal = current_user(self.store, connection, principal)
            # Keep schema and record lock order identical to creation.
            if snapshot["object_key"] == "supplier_quote":
                from hive.enterprise.revenue_base import ReadProjection

                unlocked = self.store._get(ReadProjection(connection), RECORDS, record_id, principal, write=True)
                self.policy.require(ReadProjection(connection), principal, unlocked, "update")
                proposed = unlocked["values"] if body.values is None else self.policy.values(
                    ReadProjection(connection), principal, unlocked, body.values
                )
                self._lock_supplier_quote(connection, principal, unlocked, proposed)
            schema = self._schema(connection, principal, snapshot["object_key"])
            record = self.store._get(connection, RECORDS, record_id, principal, write=True)
            self.policy.require(connection, principal, record, "update")
            self._require_procurement_operation_refs(connection, principal, record)
            if record.get("active_process_id") or record["status"] not in {"draft", "rejected"}:
                raise ConflictError("正在审批、已批准或已归档的记录不能直接编辑。")
            if record.get("domain_locks"):
                raise ConflictError("业务记录存在有效领域占用，请先按业务流程解除占用。")
            if body.version != record["version"]:
                raise ConflictError("业务记录已变更，请刷新后再编辑。")
            values = record["values"] if body.values is None else self.policy.values(
                connection, principal, record, body.values
            )
            self._validate(
                connection,
                principal,
                {**schema, "fields": record["schema_snapshot"], "enforced_unique_fields": schema["fields"]},
                values,
                record_id,
            )
            self._require_procurement_operation_refs(connection, principal, {**record, "values": values})
            self._require_supplier_quote(connection, principal, record, "quote_edit", values)
            if record["scope"] == "team":
                for field in record["schema_snapshot"]:
                    reference = values.get(field["key"]) if field.get("reference_key") else None
                    if reference and self._reference(connection, principal, reference)["scope"] != "team":
                        raise AccessError("团队业务记录不能引用私有业务资料。")
            record = self.store._update(
                connection,
                record,
                principal,
                {"values": values, "title": body.title if body.title is not None else record["title"]},
                body.version,
            )
            self._revision(connection, principal, record, "edited")
            return self._present(self.policy.present(connection, principal, record))

    def archive(self, principal, record_id, version):
        with self.store._transaction() as connection:
            from hive.enterprise.lifecycle import membership_guard

            membership_guard(self.store, connection, principal.tenant_id)
            principal = current_user(self.store, connection, principal)
            record = self.store._get(connection, RECORDS, record_id, principal, write=True)
            self.policy.require(connection, principal, record, "archive")
            self._require_procurement_operation_refs(connection, principal, record)
            if record.get("active_process_id"):
                raise ConflictError("活动流程中的业务记录不能归档。")
            if record.get("domain_locks"):
                raise ConflictError("业务记录存在有效领域占用，不能归档。")
            if record["status"] == "archived":
                raise ConflictError("业务记录已经归档。")
            record = self.store._update(connection, record, principal, {"status": "archived"}, version)
            self._revision(connection, principal, record, "archived")
            return self._present(self.policy.present(connection, principal, record))

    def migrate(self, principal, record_id, request):
        body = request if isinstance(request, RecordMigration) else RecordMigration.model_validate(request)
        snapshot = self.get(principal, record_id)
        with self.store._transaction() as connection:
            from hive.enterprise.lifecycle import membership_guard

            membership_guard(self.store, connection, principal.tenant_id)
            principal = current_user(self.store, connection, principal)
            if snapshot["object_key"] == "supplier_quote":
                from hive.enterprise.revenue_base import ReadProjection

                unlocked = self.store._get(ReadProjection(connection), RECORDS, record_id, principal, write=True)
                self.policy.require(ReadProjection(connection), principal, unlocked, "update", full=True)
                self._lock_supplier_quote(connection, principal, unlocked, body.values)
            schema = self._schema(connection, principal, snapshot["object_key"])
            record = self.store._get(connection, RECORDS, record_id, principal, write=True)
            previous_access = self.policy.require(connection, principal, record, "update", full=True)
            self._require_procurement_operation_refs(connection, principal, record)
            previous_fields = {field["key"] for field in record.get("schema_snapshot", [])} | set(record["values"])
            target = {**record, "schema_snapshot": schema["fields"], "values": body.values}
            access = self.policy.access(connection, principal, target)
            target_fields = {field["key"] for field in schema["fields"]} | set(body.values)
            if (previous_fields - set(previous_access["writable_fields"])
                    or target_fields - set(access["writable_fields"])):
                raise AccessError("迁移涉及不可写字段，请先核对字段授权。")
            if (
                record.get("active_process_id")
                or record.get("domain_locks")
                or record["status"] not in {"draft", "rejected"}
            ):
                raise ConflictError("仅无活动流程和领域占用的草稿或驳回记录可以迁移。")
            if record["version"] != body.version:
                raise ConflictError("业务记录已变更，请刷新后再迁移。")
            if (
                body.target_revision != schema["revision"]
                or body.target_revision <= record["schema_revision"]
            ):
                raise ConflictError("请选择当前最新且高于原记录的业务对象版本。")
            self._validate(connection, principal, schema, body.values, record_id)
            self._require_procurement_operation_refs(connection, principal, target)
            self._require_supplier_quote(connection, principal, target, "quote_edit")
            if record["scope"] == "team":
                for field in schema["fields"]:
                    ref = body.values.get(field["key"]) if field.get("reference_key") else None
                    if ref and self._reference(connection, principal, ref)["scope"] != "team":
                        raise AccessError("团队业务记录不能引用私有业务资料。")
            migrated = self.store._update(
                connection,
                record,
                principal,
                {
                    "values": body.values,
                    "schema_revision": schema["revision"],
                    "schema_snapshot": schema["fields"],
                },
                body.version,
            )
            self._revision(connection, principal, migrated, "migrated")
            return self._present(self.policy.present(connection, principal, migrated))

    def history(self, principal, record_id):
        from hive.enterprise.read_scope import scope_reads

        with self.store._read_snapshot() as connection:
            connection = scope_reads(connection)
            principal = self.policy._current(connection, principal)
            record = self.store._get(connection, RECORDS, record_id, principal)
            self.policy.require(connection, principal, record, "read")
            self._require_procurement_operation_refs(connection, principal, record)
            if record.get("object_key") == "budget_plan" and (
                principal.user_id == record["owner_id"] or principal.role == "admin"
            ):
                # Explicit parent-budget audit authority, not generic access to private data.
                rows = connection.execute(
                    "SELECT * FROM documents WHERE kind=? AND tenant_id=? AND "
                    + self.store._json_field("record_id")
                    + "=?",
                    (HISTORY, principal.tenant_id, self.store._query_argument(record_id, True)),
                )
                history = [self.store._document(row) for row in rows]
            else:
                history = [self.store._document(row) for row in connection.execute(
                    "SELECT kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at "
                    "FROM documents WHERE kind=? AND tenant_id=? AND (owner_id=? OR scope='team') AND "
                    + self.store._json_field("record_id") + "=?",
                    (HISTORY, principal.tenant_id, principal.user_id, self.store._query_argument(record_id, True)),
                )]
            # Historical values cannot reintroduce fields removed from the current
            # record contract. Field decisions use the current parent and owner.
            readable = set(self.policy.access(connection, principal, record)["readable_fields"])
            for item in history:
                historical = record
                if (self._has_procurement_reference_guard(connection, principal, record)
                        and item.get("schema_revision") != record.get("schema_revision")):
                    schema_id = stable_id(principal.tenant_id, "schema-revision", record["object_key"], item.get("schema_revision"))
                    try:
                        schema = self.store._get(connection, SCHEMA_HISTORY, schema_id, principal)
                    except NotFoundError as error:
                        raise AccessError("历史采购操作定义缺失，不能跳过旧关联权限检查。") from error
                    historical = {**record, "schema_snapshot": schema["fields"]}
                self._require_procurement_operation_refs(connection, principal, historical, item.get("values", {}))
            return sorted([
                {**item, "values": {key: value for key, value in item.get("values", {}).items()
                                    if key in readable}} for item in history
            ], key=lambda item: item["record_version"])
