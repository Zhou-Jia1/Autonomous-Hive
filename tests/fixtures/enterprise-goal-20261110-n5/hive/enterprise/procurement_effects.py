"""Read-only procurement fact projections shared by purchase and project ledgers.

No service constructors or incidental SELECT * locks occur in these readers.
Every current and historical reference is authorized before validity is inspected.
"""
from decimal import Decimal

from hive.enterprise.materials import RecordMaterials
from hive.enterprise.procurement import COLUMNS, POSTINGS, RESERVATIONS, exact_sum, number, rendered
from hive.enterprise.records import RECORDS, RecordService, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.store import AccessError, ConflictError, NotFoundError

COMMANDS = "enterprise_procurement_operation_commands"
HEADS = "enterprise_procurement_heads"
CHANGES = "enterprise_procurement_changes"
RETURNS = "enterprise_procurement_returns"
ADJUSTMENTS = "enterprise_procurement_cost_adjustments"
ADJUSTMENT_REVERSALS = "enterprise_procurement_adjustment_reversals"
OPERATION_KEYS = {"purchase_return", "purchase_change", "purchase_cost_adjustment"}


class ProcurementEffects:
    def __init__(self, store, materials=None):
        self.store = store
        self.records = RecordService(store)
        self.materials = materials or RecordMaterials(store)

    def rows(self, connection, user, kind, field=None, value=None):
        from hive.enterprise.read_scope import actor_key, scoped_value

        return scoped_value(connection, ('procurement-rows', actor_key(self.store, user), kind, field, stable_id(value)),
            lambda: self._rows(connection, user, kind, field, value))

    def _rows(self, connection, user, kind, field=None, value=None):
        query = f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=?"
        args = [kind, user.tenant_id]
        if field:
            query += " AND " + self.store._json_field(field) + "=?"
            args.append(self.store._query_argument(value, True))
        return [self.store._document(row) for row in connection.execute(query + " ORDER BY created_at,id", args)]

    def raw(self, connection, user, kind, identifier):
        from hive.enterprise.read_scope import actor_key, scoped_value

        return scoped_value(connection, ('procurement-fact', actor_key(self.store, user), kind, identifier),
            lambda: self._raw(connection, user, kind, identifier))

    def _raw(self, connection, user, kind, identifier):
        row = connection.execute(f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=? AND id=?",
                                 (kind, user.tenant_id, identifier)).fetchone()
        if row is None:
            raise NotFoundError("采购操作历史来源不存在。")
        return self.store._document(row)

    def record(self, connection, user, identifier):
        connection = ReadProjection(connection)
        record = self.store._get(connection, RECORDS, identifier, user)
        self.records.policy.require(connection, user, record, "read", full=True)
        return record

    @staticmethod
    def content(record):
        return stable_id({key: record.get(key) for key in (
            "values", "schema_snapshot", "schema_revision", "object_key", "status", "scope", "owner_id", "material_ids")})

    def facts(self, connection, user, purchase_id):
        return {kind: self.rows(connection, user, kind, "purchase_id", purchase_id)
                for kind in (CHANGES, RETURNS, ADJUSTMENTS, ADJUSTMENT_REVERSALS)}

    def sources(self, connection, user, purchase_id):
        query = "SELECT " + COLUMNS + " FROM documents WHERE kind=? AND tenant_id=? AND "
        query += "data::jsonb->'values'->>'purchase_id'=?" if hasattr(self.store, "pool") else "json_extract(data,'$.values.purchase_id')=?"
        return [item for row in connection.execute(query + " ORDER BY created_at,id", (RECORDS, user.tenant_id, purchase_id))
                if (item := self.store._document(row)).get("object_key") in OPERATION_KEYS]

    def operation_reference_ids(self, connection, user, purchase_id):
        """Authorize complete typed references and materials, even on invalid facts."""
        from hive.enterprise.read_scope import actor_key, scoped_value

        return scoped_value(connection, ('procurement-operation-refs', actor_key(self.store, user), purchase_id),
            lambda: self._operation_reference_ids(connection, user, purchase_id))

    def _operation_reference_ids(self, connection, user, purchase_id):
        connection = ReadProjection(connection)
        from hive.enterprise.project_cost import ASSIGNMENTS, BASELINES, COSTS, REVERSALS
        from hive.enterprise.project_cost import HEADS as COST_HEADS

        ids = {purchase_id}
        facts = self.facts(connection, user, purchase_id)
        all_facts = [item for entries in facts.values() for item in entries]
        postings = self.rows(connection, user, POSTINGS, "purchase_id", purchase_id)
        ids.update(item["receipt_id"] for item in postings)
        costs = self.rows(connection, user, COSTS, "purchase_id", purchase_id)
        cost_ids = {item["id"] for item in costs}
        all_facts += costs
        all_facts += [item for item in self.rows(connection, user, REVERSALS) if item.get("entry_id") in cost_ids]
        assignments = self.rows(connection, user, ASSIGNMENTS, "purchase_id", purchase_id)
        reservations = self.rows(connection, user, RESERVATIONS, "purchase_id", purchase_id)
        ids.update(item["budget_record_id"] for item in reservations)
        projects = {item["project_id"] for item in assignments + costs}
        projects.update(item["parent_project_id"] for item in reservations if item.get("parent_project_id"))
        ids.update(projects)
        for project_id in projects:
            for baseline in self.rows(connection, user, BASELINES, "project_id", project_id):
                all_facts.append(baseline)
            for head in self.rows(connection, user, COST_HEADS, "project_id", project_id):
                all_facts.append(head)
        material_ids = set()
        for fact in all_facts:
            ids.update(fact.get("snapshots", {}))
            if fact.get("source_id"):
                ids.add(fact["source_id"])
            for field in ("material_id", "actual_material_id"):
                if fact.get(field):
                    material_ids.add(fact[field])
        records, pending = {}, set(ids)
        while pending:
            identifier = min(pending)
            pending.remove(identifier)
            record = self.record(connection, user, identifier)
            records[identifier] = record
            material_ids.update(record.get("material_ids", []))
            for field in record.get("schema_snapshot", []):
                target = record.get("values", {}).get(field["key"]) if field.get("reference_key") else None
                if target and target not in records:
                    pending.add(target)
        for identifier in sorted(material_ids):
            material = self.materials.get_locked(connection, user, identifier)
            if material["record_id"] not in records:
                records[material["record_id"]] = self.record(connection, user, material["record_id"])
        return set(records)

    def check_fact(self, connection, user, fact):
        """Call only after operation_reference_ids has authorized the whole chain."""
        for identifier, fingerprint in fact.get("snapshots", {}).items():
            record = self.record(connection, user, identifier)
            if self.content(record) != fingerprint:
                raise ConflictError("采购操作固定的批准来源或材料已变化。")
            for material_id in record.get("material_ids", []):
                material = self.materials.get_locked(ReadProjection(connection), user, material_id)
                self.materials._verify_bytes(material, self.materials._path(material))
        if fact.get("material_id"):
            material = self.materials.get_locked(ReadProjection(connection), user, fact["material_id"])
            if any(material.get(key) != fact.get("material_" + key) for key in ("sha256", "bytes", "version")):
                raise ConflictError("采购操作固定实文件已变化。")
            self.materials._verify_bytes(material, self.materials._path(material))

    def validated_facts(self, connection, user, purchase_id):
        self.operation_reference_ids(connection, user, purchase_id)
        facts = self.facts(ReadProjection(connection), user, purchase_id)
        for entries in facts.values():
            for fact in entries:
                self.check_fact(ReadProjection(connection), user, fact)
        return facts

    def effective_purchase(self, connection, user, purchase):
        changes = self.validated_facts(connection, user, purchase["id"])[CHANGES]
        heads = self.rows(connection, user, HEADS, "purchase_id", purchase["id"])
        if len(heads) > 1:
            raise ConflictError("采购有效头不唯一。")
        if heads:
            head = heads[0]
            change = next((item for item in changes if item["id"] == head["change_id"]), None)
            if change is None:
                raise ConflictError("采购有效头缺少批准变更事实。")
            if any(head.get(key) != change.get(key) for key in ("quantity", "budget", "currency", "unit", "delivery_date", "state")):
                raise ConflictError("采购有效头与其不可变批准变更事实不一致。")
            return {key: head.get(key) for key in ("quantity", "budget", "currency", "unit", "delivery_date", "state", "change_id")}
        values = purchase["values"]
        return {"quantity": rendered(number(values.get("quantity"), "采购数量", positive=True)),
                "budget": (rendered(number(values["budget"], "采购预算", currency=values.get("currency")))
                           if values.get("budget") is not None else None),
                "currency": values.get("currency"), "unit": values.get("unit", ""),
                "delivery_date": values.get("delivery_date"), "state": "active", "change_id": None}

    def returned_quantity(self, connection, user, purchase_id, posting_id=None):
        returns = self.validated_facts(connection, user, purchase_id)[RETURNS]
        return exact_sum(Decimal(item["quantity"]) for item in returns if posting_id is None or item["posting_id"] == posting_id)

    def adjusted_cost(self, connection, user, cost_entry):
        purchase_id = cost_entry.get("purchase_id")
        if not purchase_id:
            return Decimal(cost_entry["amount"])
        facts = self.validated_facts(connection, user, purchase_id)
        adjustments, reversals = facts[ADJUSTMENTS], facts[ADJUSTMENT_REVERSALS]
        from hive.enterprise.project_cost import REVERSALS
        if self.rows(connection, user, REVERSALS, "entry_id", cost_entry["id"]):
            return Decimal(0)
        reversed_ids = {item["adjustment_id"] for item in reversals}
        credit = exact_sum(Decimal(item["amount"]) for item in adjustments
                           if item["cost_entry_id"] == cost_entry["id"] and item["id"] not in reversed_ids)
        result = exact_sum([Decimal(cost_entry["amount"]), credit.copy_negate()])
        if result < 0:
            raise ConflictError("采购调整超过原成本净余额。")
        return result

    def require_all(self, connection, user, purchase_id):
        try:
            return self.operation_reference_ids(connection, user, purchase_id)
        except (AccessError, NotFoundError) as error:
            raise AccessError("当前无权完整读取采购及其全部历史来源和材料。") from error
