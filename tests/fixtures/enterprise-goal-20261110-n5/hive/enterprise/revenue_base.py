"""Transaction, visibility and immutable-ledger primitives for local revenue."""

from decimal import Decimal

from hive.enterprise.procurement import exact_sum
from hive.enterprise.records import RecordService, current_user, lock_key, stable_id
from hive.identity import membership_guard
from hive.store import AccessError, ConflictError, NotFoundError, utc_now

RECORDS = "enterprise_records"
ACCEPTANCES = "enterprise_delivery_acceptances"
RECOGNITIONS = "enterprise_receivable_recognitions"
RECEIPTS = "enterprise_collection_receipts"
MATCHES = "enterprise_collection_matches"
REVERSALS = "enterprise_revenue_reversals"
COMMANDS = "enterprise_revenue_commands"
SOURCES = "enterprise_collection_sources"
COLUMNS = "kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at"
KINDS = {"acceptance": ACCEPTANCES, "recognition": RECOGNITIONS, "receipt": RECEIPTS, "match": MATCHES}
CHAIN = ("contract_id", "obligation_id", "project_id", "deliverable_id", "customer_id", "receivable_id")
BOUNDARY = "本地登记核对；人工来源凭据不代表银行到账、资金划转、正式财务入账或电子签署。"


class ReadProjection:
    """Keep trusted ACL/material readers from taking incidental business row locks.

    The PostgreSQL adapter translates SELECT * on documents to FOR UPDATE. Summary
    and visibility checks must instead read the same transaction without acquiring
    historical payer or sibling locks after the sorted write-lock set.
    """
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, parameters=()):
        query = query.strip()
        if query.startswith("SELECT * FROM documents WHERE"):
            query = query.replace("SELECT *", "SELECT " + COLUMNS, 1)
        return self.connection.execute(query, parameters)


class RevenueBase:
    def __init__(self, store, materials=None):
        self.store, self.materials = store, materials
        self.records = RecordService(store)

    def _admit(self, connection, user):
        membership_guard(self.store, connection, user.tenant_id)
        return current_user(self.store, connection, user)

    def _rows(self, connection, kind, user, field=None, value=None):
        query = f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=?"
        args = [kind, user.tenant_id]
        if field:
            query += " AND " + self.store._json_field(field) + "=?"
            args.append(self.store._query_argument(value, True))
        return [self.store._document(row) for row in connection.execute(query + " ORDER BY created_at,id", args)]

    def _ledger(self, connection, user, kind, entry_id):
        row = connection.execute(f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                                 (kind, entry_id, user.tenant_id)).fetchone()
        if row is None:
            raise NotFoundError("本地收入账项不存在。")
        return self.store._document(row)

    def _reversal(self, connection, user, entry_type, entry_id):
        rows = self._rows(connection, REVERSALS, user, "entry_id", entry_id)
        return next((r for r in rows if r["entry_type"] == entry_type), None)

    def _active(self, connection, user, entry_type, entry):
        return self._reversal(connection, user, entry_type, entry["id"]) is None

    @staticmethod
    def _reference(records):
        records = list(records)
        if len({r["scope"] for r in records}) != 1:
            raise AccessError("收入链条须具有相同可见范围。")
        if records[0]["scope"] == "private" and len({r["owner_id"] for r in records}) != 1:
            raise AccessError("私有收入链条须属于同一所有者。")

    def _locked(self, connection, user, references):
        ids = {value for field, value in references.items() if field in CHAIN and value}
        customers = {references.get("customer_id"), references.get("payer_customer_id")} - {None}
        ids |= customers | set(references.get("_extra_ids", []))
        result = {}
        for record_id in sorted(ids):
            record = self.store._get(connection, RECORDS, record_id, user)
            self.records.policy.require(connection, user, record,
                                        "read" if record.get("object_key") == "customer" else "domain",
                                        full=True)
            result[record_id] = record
        self._reference(result.values())
        for field in CHAIN:
            if references.get(field):
                expected = {"contract_id": "contract", "obligation_id": "contract_obligation",
                            "project_id": "project", "deliverable_id": "deliverable", "customer_id": "customer",
                            "receivable_id": "receivable"}[field]
                if result[references[field]].get("object_key") != expected:
                    raise ValueError("收入链条引用了错误业务对象。")
        if references.get("payer_customer_id"):
            self._customer(result[references["payer_customer_id"]])
        return result

    @staticmethod
    def _customer(customer):
        if customer.get("object_key") != "customer":
            raise ValueError("付款主体须关联正式本地客户档案。")
        for field in ("company_name", "customer_code"):
            if not isinstance(customer.get("values", {}).get(field), str) or not customer["values"][field].strip():
                raise ValueError("客户身份需要有效公司名称和唯一客户编码。")

    @staticmethod
    def _approved(records):
        records = list(records)
        if any(r.get("status") != "approved" or r.get("active_process_id") for r in records):
            raise ConflictError("收入链条所有业务资料须完成审批且无活动流程。")
        if any(any(not key.startswith("revenue_") and not (key in {"fulfillment", "project_controls"} and value is True)
                   for key, value in r.get("domain_locks", {}).items()) for r in records):
            raise ConflictError("业务资料存在其他领域锁，不能绕过现有业务保护。")

    @staticmethod
    def _version(record, expected):
        if record["version"] != expected:
            raise ConflictError("业务记录版本已变化，请刷新后再操作。")

    @staticmethod
    def _currency(record):
        value = record.get("values", {}).get("currency")
        if value not in {"CNY", "USD", "EUR", "HKD", "JPY"}:
            raise ValueError("需要明确有效币种，不能推导或隐式换汇。")
        return value

    def _command_id(self, connection, user, action, key):
        command_id = stable_id(user.tenant_id, "revenue-command", action, key)
        lock_key(self.store, connection, command_id)
        return command_id

    def _command(self, connection, user, command_id, fingerprint):
        rows = self._rows(connection, COMMANDS, user, "command_id", command_id)
        if not rows:
            return None
        if rows[0]["fingerprint"] != fingerprint:
            raise ConflictError("幂等键已用于不同的收入请求。")
        return rows[0]

    def _save_command(self, connection, user, record, command_id, fingerprint, action, entry):
        self.store._create(connection, COMMANDS, {
            "command_id": command_id, "fingerprint": fingerprint, "action": action,
            "result_id": entry["id"], "main_record_id": record["id"],
        }, user, record["scope"], None, command_id)

    def _create(self, connection, user, record, kind, entry_id, data):
        return self.store._create(connection, kind, {**data, "actor_id": user.user_id, "recorded_at": utc_now()},
                                  user, record["scope"], None, entry_id)

    def _touch(self, connection, user, records, entry_type, entry_id, *, remove=False):
        for record_id in sorted(records):
            record = records[record_id]
            if record["object_key"] == "customer":
                continue
            locks = dict(record.get("domain_locks", {}))
            name = "revenue_" + ("matches" if entry_type == "match" else entry_type + "s")
            pointers = dict(locks.get(name, {}))
            if remove:
                pointers.pop(entry_id, None)
            else:
                pointers[entry_id] = True
            if pointers:
                locks[name] = pointers
            else:
                locks.pop(name, None)
            record = self.store._update(connection, record, user, {"domain_locks": locks}, record["version"])
            self.records._revision(connection, user, record, "revenue_" + ("reversed_" if remove else "") + entry_type)
            records[record_id] = record

    def _material(self, connection, user, entry):
        if self.materials is None:
            raise ValueError("需要业务实文件材料服务才能核实验收成果。")
        material = self.materials.get_locked(connection, user, entry["material_id"])
        if material["record_id"] != entry["deliverable_id"]:
            raise ConflictError("验收材料不属于该交付。")
        if "material_sha256" in entry and any(material.get(field) != entry.get("material_" + field)
                                              for field in ("sha256", "bytes", "version")):
            raise ConflictError("验收固定材料已变化。")
        return material

    def _visible(self, connection, user, entry, cache):
        for field in (*CHAIN, "payer_customer_id"):
            record_id = entry.get(field)
            if not record_id:
                continue
            if record_id not in cache:
                try:
                    record = self.store._get(connection, RECORDS, record_id, user)
                    self.records.policy.require(connection, user, record, "read", full=True)
                    cache[record_id] = record
                except (AccessError, NotFoundError):
                    cache[record_id] = None
            if cache[record_id] is None:
                return False
        if entry.get("material_id"):
            try:
                self._material(connection, user, entry)
            except (AccessError, NotFoundError, ConflictError, ValueError):
                return False
        related = []
        if entry.get("replaces_receipt_id"):
            related.append((RECEIPTS, entry["replaces_receipt_id"]))
        if entry.get("receipt_id"):
            related.append((RECEIPTS, entry["receipt_id"]))
        if entry.get("entry_id") and entry.get("entry_type") in KINDS:
            related.append((KINDS[entry["entry_type"]], entry["entry_id"]))
        for kind, identifier in related:
            try:
                if not self._visible(connection, user, self._ledger(connection, user, kind, identifier), cache):
                    return False
            except (AccessError, NotFoundError):
                return False
        return True

    def _can_aggregate(self, connection, user, root):
        """Authorize the possible audience before inspecting any ledger existence.

        Team chains may have different record owners, so owner-only policies cannot
        grant complete totals. Include historical schema fields in this upper bound.
        """
        keys = {"contract", "contract_obligation", "project", "deliverable", "receivable", "customer"}
        definitions = {key: {} for key in keys}
        for kind in ("enterprise_schemas", "enterprise_schema_versions"):
            for schema in self._rows(connection, kind, user):
                key = schema.get("key") or schema.get("schema_key")
                if key in definitions:
                    definitions[key].update({f["key"]: f for f in schema.get("fields", [])})
        owners = [root["owner_id"]]
        if root["scope"] == "team":
            owners.extend((user.user_id, "revenue-audience-other-owner"))
        for key, fields in definitions.items():
            for owner in owners:
                probe = {"id": "revenue-audience-probe", "tenant_id": user.tenant_id, "owner_id": owner,
                         "scope": root["scope"], "object_key": key, "schema_snapshot": list(fields.values()),
                         "values": {}}
                try:
                    self.records.policy.require(connection, user, probe, "read", full=True)
                except AccessError:
                    return False
        return True

    def _view(self, connection, user, entry_type, entry):
        connection = ReadProjection(connection)
        # All responses, including command recovery and write replays, must
        # authorize the historical source chain carried by immutable pointers.
        # Checking only the current business records can expose revoked facts.
        if not self._visible(connection, user, entry, {}):
            raise AccessError("当前无权完整读取此收入账项及其历史来源。")
        hidden = {"kind", "tenant_id", "owner_id", "scope", "task_id", "version", "created_at", "updated_at"}
        view = {k: v for k, v in entry.items() if k not in hidden}
        if entry_type != "reversal":
            active = self._active(connection, user, entry_type, entry)
            view["active"] = active
            view["status"] = ({"acceptance": "accepted", "recognition": "recognized", "receipt": "recorded_local",
                               "match": "matched_local"}[entry_type] if active
                              else "voided" if entry_type == "receipt" else "reversed")
            if entry_type == "receipt":
                matched = self._active_rows(connection, user, MATCHES, "receipt_id", entry["id"])
                recognition = self._ledger(connection, user, RECOGNITIONS, entry["recognition_id"])
                view["current_differences"] = (self._differences(connection, user, entry, recognition)
                                               if active and not matched else [])
        main_id = entry.get("receivable_id") or entry["deliverable_id"]
        record = self.store._get(connection, RECORDS, main_id, user)
        view.update(main_record_id=main_id, main_record_version=record["version"])
        return view

    def _active_rows(self, connection, user, kind, field, value):
        entry_type = next(t for t, k in KINDS.items() if k == kind)
        return [r for r in self._rows(connection, kind, user, field, value)
                if self._active(connection, user, entry_type, r)]

    def _remaining(self, connection, user, recognition):
        matched = exact_sum(Decimal(r["amount"]) for r in self._active_rows(
            connection, user, MATCHES, "recognition_id", recognition["id"]))
        return exact_sum([Decimal(recognition["amount"]), matched.copy_negate()])

    def _differences(self, connection, user, receipt, recognition):
        result = []
        if receipt["payer_customer_id"] != recognition["customer_id"]:
            result.append("customer")
        if receipt["currency"] != recognition["currency"]:
            result.append("currency")
        if "currency" not in result and Decimal(receipt["amount"]) > self._remaining(connection, user, recognition):
            result.append("overpayment")
        return result

    def _result(self, connection, user, entry_type, entry, records, replayed):
        main_id = entry.get("receivable_id") or entry["deliverable_id"]
        main = records[main_id]
        return {entry_type: self._view(connection, user, entry_type, entry),
                "record": self.records._present(self.records.policy.present(connection, user, main)),
                "summary": self._summary(connection, user, main), "replayed": replayed}
