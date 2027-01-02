"""Actual quotation comparison, approved local order versions and external identity.

Orders reference existing funded demand. They neither create another commitment
nor assert that a supplier, bank or external purchasing system accepted anything.
"""
import json
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import Depends, Query

from hive.enterprise.materials import RecordMaterials
from hive.enterprise.procurement import RESERVATIONS, ProcurementService, exact_sum, number, rendered
from hive.enterprise.procurement_effects import ProcurementEffects
from hive.enterprise.procurement_operations import ProcurementOperationsService
from hive.enterprise.procurement_sourcing_models import (
    CompareQuotes,
    CreateOrder,
    IssueOrder,
    MapExternalOrder,
)
from hive.enterprise.records import (
    HISTORY,
    RECORDS,
    SCHEMA_HISTORY,
    RecordService,
    current_user,
    lock_key,
    stable_id,
)
from hive.enterprise.revenue_base import ReadProjection
from hive.identity import membership_guard
from hive.store import AccessError, ConflictError, NotFoundError, utc_now

ISSUES = "enterprise_purchase_order_issues"
HEADS = "enterprise_purchase_order_heads"
MAPPINGS = "enterprise_purchase_order_mappings"
COMMANDS = "enterprise_procurement_sourcing_commands"
SOURCE_KEYS = {"supplier_quote", "purchase_order_source"}
ACTIONS = {"order_create", "order_issue", "order_map"}
BOUNDARY = "本地真实报价、批准订单版本和凭据核对的外部号映射；不代表供应商收单、外部系统发送、付款或库存登记。"
QUOTE_FIELDS = ("quantity", "unit", "currency", "net_amount", "tax_amount", "freight_amount", "total_amount",
                "tax_terms", "valid_from", "valid_until", "delivery_date", "delivery_terms", "payment_terms")
ORDER_FIELDS = ("quantity", "unit", "currency", "net_amount", "tax_amount", "freight_amount", "total_amount",
                "tax_terms", "delivery_date", "delivery_terms", "payment_terms")


class ProcurementSourcingService:
    def __init__(self, store, materials=None):
        from hive.enterprise.supplier_eligibility import SupplierEligibilityService

        self.store = store
        self.materials = materials or RecordMaterials(store)
        self.records = RecordService(store)
        self.procurement = ProcurementService(store)
        self.effects = ProcurementEffects(store, self.materials)
        self.operations = ProcurementOperationsService(store, self.materials)
        self.supplier_governance = SupplierEligibilityService(store, self.materials)

    def _quoted_supplier(self, connection, user, quote_id):
        """Read only the proposed lock identity; validate it again under business locks."""
        quote = self._record(ReadProjection(connection), user, quote_id)
        if quote.get("object_key") != "supplier_quote" or not quote["values"].get("supplier_id"):
            raise ValueError("请选择实际供应商报价。")
        return quote["values"]["supplier_id"]

    @staticmethod
    def _order_increased(previous, commitments):
        if previous is None:
            return False
        prior = previous.get("lines") or [previous]
        for purchase_id in {row["purchase_id"] for row in commitments}:
            old = [row for row in prior if row["purchase_id"] == purchase_id]
            new = [row for row in commitments if row["purchase_id"] == purchase_id]
            if not old or {(row["currency"], row["unit"]) for row in old} != {(row["currency"], row["unit"]) for row in new}:
                return True
            if (exact_sum(Decimal(row["amount"]) for row in new) > exact_sum(Decimal(row["total_amount"]) for row in old)
                    or exact_sum(Decimal(row["quantity"]) for row in new) > exact_sum(Decimal(row["quantity"]) for row in old)):
                return True
        return False

    def _supplier_gate(self, connection, user, supplier_id, purchase_ids, operation, commitments, previous=None):
        gate = self.supplier_governance.require_new_business(connection, user, supplier_id, purchase_ids, operation, commitments)
        self.supplier_governance.state.require_revision_scope(connection, user, previous, gate["issue_basis"])
        if previous and previous["supplier_id"] != supplier_id:
            self.supplier_governance.require_new_business(connection, user, supplier_id, purchase_ids, "supplier_change", commitments)
        if self._order_increased(previous, commitments):
            self.supplier_governance.require_new_business(connection, user, supplier_id, purchase_ids, "order_increase", commitments)
        return gate

    @staticmethod
    def _quote_commitment(purchase_id, quote):
        return {"purchase_id": purchase_id, "amount": quote["total_amount"],
                **{key: quote[key] for key in ("currency", "quantity", "unit")}}

    def _admit(self, connection, user):
        membership_guard(self.store, connection, user.tenant_id)
        return current_user(self.store, connection, user)

    def _raw(self, connection, user, kind, identifier):
        return self.effects.raw(ReadProjection(connection), user, kind, identifier)

    def _rows(self, connection, user, kind, field=None, value=None):
        return self.effects.rows(ReadProjection(connection), user, kind, field, value)

    def _record(self, connection, user, identifier, *, write=False):
        record = self.store._get(connection, RECORDS, identifier, user)
        self.records.policy.require(connection, user, record, "domain" if write else "read", full=True)
        return record

    def _present(self, connection, user, record):
        return self.records._present(self.records.policy.present(ReadProjection(connection), user, record))

    @staticmethod
    def _today():
        return datetime.now(ZoneInfo("Asia/Shanghai")).date()

    @staticmethod
    def _mask(record):
        keys = set(record.get("values", {})) | {field["key"] for field in record.get("schema_snapshot", [])}
        return {**{key: record[key] for key in ("id", "tenant_id", "owner_id", "scope", "object_key")},
                "schema_snapshot": [{"key": key} for key in sorted(keys)], "values": {}}

    def _frozen_access(self, connection, user, frozen):
        if not isinstance(frozen, dict) or not frozen.get("id") or frozen.get("tenant_id") != user.tenant_id:
            raise ConflictError("固定比选来源的权限范围不完整。")
        if not self.store._readable(frozen, user):
            raise AccessError("当前不能读取原比选资料范围。")
        self.records.policy.require(ReadProjection(connection), user, frozen, "read", full=True)
        return self._record(ReadProjection(connection), user, frozen["id"])

    @staticmethod
    def _decode(value):
        try:
            result = json.loads(value)
        except (TypeError, ValueError) as error:
            raise ConflictError("固定比选依据不是有效结构化资料。") from error
        if (not isinstance(result, dict) or result.get("format_version") != 1
                or not isinstance(result.get("quotes"), list) or not result["quotes"]
                or not isinstance(result.get("effective_purchase"), dict)
                or not isinstance(result.get("funding_snapshot"), dict)):
            raise ConflictError("固定比选依据结构不完整。")
        return result

    def _snapshot_refs(self, connection, user, snapshot, visited=None):
        visited = set() if visited is None else visited
        ids = set()
        for key in ("purchase_access",):
            frozen = snapshot.get(key)
            current = self._frozen_access(connection, user, frozen)
            ids.add(current["id"])
        for entry in snapshot["quotes"]:
            if not isinstance(entry, dict):
                raise ConflictError("固定报价资料不完整。")
            for key in ("quote_access", "supplier_access"):
                current = self._frozen_access(connection, user, entry.get(key))
                ids.add(current["id"])
                ids.update(self._record_refs(connection, user, current, current.get("values", {}), visited))
            material = entry.get("material")
            if not isinstance(material, dict) or not material.get("id"):
                raise ConflictError("固定报价缺少实际文件引用。")
            actual = self.materials.get_locked(ReadProjection(connection), user, material["id"])
            ids.add(actual["record_id"])
        funding = snapshot["funding_snapshot"]
        for key in ("budget_id", "parent_project_id", "baseline_source_id"):
            if funding.get(key):
                self._record(ReadProjection(connection), user, funding[key])
                ids.add(funding[key])
        return ids

    def _record_refs(self, connection, user, record, values, visited=None):
        """Authorize refs without recursively entering the generic record hooks."""
        visited = set() if visited is None else visited
        ids = {record["id"]} if record.get("id") else set()
        if record.get("id") in visited:
            return ids
        if record.get("id"):
            visited.add(record["id"])
        targets = {values.get(key) for key in ("purchase_id", "supplier_id", "selected_quote_id") if values.get(key)}
        targets.update(values.get(field["key"]) for field in record.get("schema_snapshot", [])
                       if field.get("reference_key") and values.get(field["key"]))
        for identifier in sorted(targets):
            target = self._record(ReadProjection(connection), user, identifier)
            ids.add(identifier)
            if target.get("object_key") == "supplier_quote":
                ids.update(self._record_refs(connection, user, target, target.get("values", {}), visited))
        for identifier in set(record.get("material_ids", [])) | ({values["material_id"]} if values.get("material_id") else set()):
            material = self.materials.get_locked(ReadProjection(connection), user, identifier)
            self._record(ReadProjection(connection), user, material["record_id"])
            ids.add(material["record_id"])
        if values.get("comparison_snapshot"):
            ids.update(self._snapshot_refs(connection, user, self._decode(values["comparison_snapshot"]), visited))
        if values.get("previous_issue_id"):
            previous = self._raw(connection, user, ISSUES, values["previous_issue_id"])
            ids.update(self._snapshot_refs(connection, user, previous["comparison_snapshot"], visited))
            self._record(ReadProjection(connection), user, previous["source_id"])
            ids.add(previous["source_id"])
        if values.get("purchase_id"):
            ids.update(self.effects.require_all(connection, user, values["purchase_id"]))
        return ids

    def require_record_refs(self, connection, user, record, values_override=None):
        if record.get("object_key") not in SOURCE_KEYS:
            return set()
        ids = self._record_refs(ReadProjection(connection), user, record,
                                record.get("values", {}) if values_override is None else values_override)
        if record.get("object_key") == "purchase_order_source" and record.get("id"):
            ids.update(self._original_source_refs(connection, user, record))
        return ids

    def _original_source_refs(self, connection, user, record):
        """Read the original generated revision through a constant-size pointer.

        Drafts can be edited through generic APIs; changing current references
        cannot remove the original command's authority intersection.
        """
        created = [command for command in self._rows(connection, user, COMMANDS, "source_id", record["id"])
                   if command.get("action") == "order_create"]
        if not created:
            return set()
        if len(created) != 1 or not created[0].get("source_revision_id"):
            raise ConflictError("生成订单命令缺少唯一的原始版本指针。")
        command = created[0]
        original = self._raw(connection, user, HISTORY, command["source_revision_id"])
        if original.get("record_id") != record["id"] or original.get("record_version") != 1:
            raise ConflictError("生成订单原始版本指针不一致。")
        schema_id = stable_id(user.tenant_id, "schema-revision", "purchase_order_source", original.get("schema_revision"))
        schema = self._raw(connection, user, SCHEMA_HISTORY, schema_id)
        frozen = {**record, "schema_snapshot": schema["fields"], "values": original["values"]}
        self.records.policy.require(ReadProjection(connection), user, frozen, "read", full=True)
        ids = self._record_refs(ReadProjection(connection), user, frozen, original["values"])
        if stable_id(original["values"]) != command.get("source_digest"):
            raise ConflictError("生成订单原始版本内容摘要不一致。")
        return ids

    def _context(self, connection, user, purchase_id, extra_ids=()):
        ids = self.effects.require_all(connection, user, purchase_id) | set(extra_ids)
        for identifier in sorted(set(extra_ids)):
            record = self._record(ReadProjection(connection), user, identifier)
            ids.update(self.require_record_refs(connection, user, record))
        for issue in self._rows(connection, user, ISSUES, "purchase_id", purchase_id):
            source = self._record(ReadProjection(connection), user, issue["source_id"])
            ids.update(self.require_record_refs(connection, user, source))
            ids.update(self._snapshot_refs(connection, user, issue["comparison_snapshot"]))
            self.materials.get_locked(ReadProjection(connection), user, issue["material_id"])
            self._frozen_access(connection, user, issue["source_access"])
            ids.add(source["id"])
        for mapping in self._rows(connection, user, MAPPINGS, "purchase_id", purchase_id):
            material = self.materials.get_locked(ReadProjection(connection), user, mapping["material_id"])
            self._record(ReadProjection(connection), user, material["record_id"])
            ids.add(material["record_id"])
        return ids

    def _approved(self, connection, user, record, kind):
        return self.operations._source(connection, user, record["id"], kind)

    def _material(self, connection, user, source, identifier):
        actual = self.operations._material(connection, user, source, identifier)
        return {"id": actual["material_id"], **{key: actual["material_" + key] for key in ("sha256", "bytes", "version")}}

    def _quote(self, connection, user, purchase, quote_id):
        quote = self._record(ReadProjection(connection), user, quote_id)
        self.require_record_refs(connection, user, quote)
        quote = self._approved(connection, user, quote, "supplier_quote")
        values = quote["values"]
        if values.get("purchase_id") != purchase["id"]:
            raise ConflictError("报价必须属于本采购申请。")
        supplier = self._record(ReadProjection(connection), user, values.get("supplier_id", ""))
        self._approved(connection, user, supplier, "supplier")
        self.procurement._reference(purchase, quote, same_scope=True)
        self.procurement._reference(quote, supplier)
        currency = self.procurement._currency(quote)
        quantity = number(values.get("quantity"), "报价数量", positive=True)
        if not isinstance(values.get("quantity"), str):
            raise ValueError("新报价数量须使用精确十进制字符串。")
        money = {}
        for key in ("net_amount", "tax_amount", "freight_amount", "total_amount"):
            if not isinstance(values.get(key), str):
                raise ValueError("新报价金额须使用精确十进制字符串。")
            money[key] = number(values[key], key, currency=currency)
        if exact_sum(money[key] for key in ("net_amount", "tax_amount", "freight_amount")) != money["total_amount"]:
            raise ConflictError("报价货值、税额和运杂费之和须与总额精确一致。")
        for key in ("unit", "tax_terms", "delivery_terms", "payment_terms"):
            if not isinstance(values.get(key), str) or not values[key].strip():
                raise ValueError("报价须明确单位、税费口径、交付与付款条件。")
        try:
            start, end, delivery = (date.fromisoformat(values[key]) for key in ("valid_from", "valid_until", "delivery_date"))
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("报价须具有明确有效期和交期。") from error
        if end < start:
            raise ConflictError("报价有效期结束不得早于生效日期。")
        material = self._material(connection, user, quote, values.get("material_id", ""))
        today = self._today()
        issues = []
        if not start <= today <= end:
            issues.append("报价尚未生效或已经过期。")
        effective = self.effects.effective_purchase(connection, user, purchase)
        if (rendered(quantity) != effective.get("quantity") or values["unit"] != effective.get("unit")
                or currency != effective.get("currency")):
            issues.append("报价数量、单位或币种与有效采购不同，不能直接选为本订单。")
        if effective.get("budget") is None or money["total_amount"] > Decimal(effective["budget"]):
            issues.append("报价总额超过明确的有效采购预算。")
        if effective.get("state") != "active":
            issues.append("采购已终止。")
        row = {"id": quote["id"], "title": quote["title"], "version": quote["version"],
               "supplier": {"id": supplier["id"], "title": supplier["title"], "company_name": supplier["values"].get("company_name", "")},
               **{key: values[key] for key in QUOTE_FIELDS}, "quantity": rendered(quantity),
               **{key: rendered(value) for key, value in money.items()}, "material": material,
               "eligible": not issues, "issues": issues}
        snapshot = {"id": quote["id"], "quote_access": self._mask(quote), "supplier_access": self._mask(supplier),
                    "quote_content": self.effects.content(quote), "supplier_content": self.effects.content(supplier),
                    "values": {key: row[key] for key in QUOTE_FIELDS}, "material": material}
        return row, snapshot

    def _basis(self, connection, user, purchase, *, funded=False):
        self.operations._approved_purchase(purchase)
        self._approved(connection, user, purchase, "purchase_request")
        effective = self.effects.effective_purchase(connection, user, purchase)
        reservations = [entry for entry in self._rows(connection, user, RESERVATIONS, "purchase_id", purchase["id"])
                        if entry.get("status") == "active"]
        if len(reservations) > 1:
            raise ConflictError("采购有效预算占用不唯一。")
        if not reservations:
            if funded:
                raise ConflictError("正式订单须具有已核验的有效预算占用。")
            return effective, None
        reservation = reservations[0]
        if purchase.get("domain_locks", {}).get("budget_reservation") != reservation["id"]:
            raise ConflictError("采购当前预算指针与有效占用不一致，须先核对资金归属。")
        budget = self._record(ReadProjection(connection), user, reservation["budget_record_id"])
        self._approved(connection, user, budget, "budget_plan")
        # Department reservations later absorbed by a project retain this map.
        # Cost posting can create project_purchase children without a child map;
        # those must instead have a valid project allocation below.
        if (reservation.get("source_kind") != "project_purchase"
                and budget.get("domain_locks", {}).get("budget_reservations", {}).get(reservation["id"]) is not True):
            raise ConflictError("部门预算登记与采购有效占用不一致，须先核对资金归属。")
        if reservation.get("currency") != effective.get("currency") or reservation.get("amount") != effective.get("budget"):
            raise ConflictError("当前采购承诺与有效预算占用不一致。")
        project_id, baseline, _ = self.operations._project_context(connection, user, purchase["id"])
        self.operations._financial_valid(connection, user, project_id, baseline)
        if project_id and (not baseline or reservation.get("parent_project_id") != project_id):
            raise ConflictError("采购项目资金归属与当前有效基线不一致。")
        if project_id:
            parents = [item for item in self._rows(connection, user, RESERVATIONS, "purchase_id", project_id)
                       if item.get("source_kind") == "project_allocation" and item.get("status") == "active"]
            if (len(parents) != 1 or any(parents[0].get(key) != expected for key, expected in (
                    ("budget_record_id", budget["id"]), ("baseline_record_id", baseline["baseline_record_id"]),
                    ("amount", baseline["amount"]), ("currency", baseline["currency"])))):
                raise ConflictError("项目当前资金占用与批准基线不一致，须先核对项目资金。")
        funding = {"reservation_id": reservation["id"], "budget_id": reservation["budget_record_id"],
                   "amount": reservation["amount"], "currency": reservation["currency"],
                   "parent_project_id": reservation.get("parent_project_id"),
                   "baseline_id": baseline["id"] if baseline else None,
                   "baseline_source_id": baseline.get("baseline_record_id") if baseline else None}
        return effective, funding

    def _head(self, connection, user, purchase_id):
        rows = self._rows(connection, user, HEADS, "purchase_id", purchase_id)
        if len(rows) > 1:
            raise ConflictError("采购订单当前版本不唯一。")
        if not rows:
            return None
        issue = self._raw(connection, user, ISSUES, rows[0]["issue_id"])
        if issue["order_id"] != rows[0]["order_id"] or issue["purchase_id"] != purchase_id:
            raise ConflictError("采购订单头和不可变版本不一致。")
        return issue

    @staticmethod
    def _select(effective, quotes, selected_id, single_source_reason):
        selected = next((quote for quote in quotes if quote["id"] == selected_id), None)
        if not selected:
            raise ConflictError("选定报价不在本次比较依据中。")
        if len({quote["supplier"]["id"] for quote in quotes}) == 1 and not single_source_reason.strip():
            raise ConflictError("仅有一家供应商时须填写单一来源理由。")
        if effective.get("state") != "active":
            raise ConflictError("采购已经终止，不能发行订单。")
        if not selected["eligible"]:
            raise ConflictError("选定报价不能用于本订单：" + "；".join(selected["issues"]))
        if (selected["quantity"] != effective.get("quantity") or selected["unit"] != effective.get("unit")
                or selected["currency"] != effective.get("currency")):
            raise ConflictError("选定报价数量、单位和币种须与有效采购一致，不能隐式换算。")
        if effective.get("budget") is None or Decimal(selected["total_amount"]) > Decimal(effective["budget"]):
            raise ConflictError("选定报价超过明确的有效采购预算。")
        return selected

    def _compare(self, connection, user, purchase, identifiers):
        effective, _ = self._basis(connection, user, purchase)
        quotes, snapshots = [], []
        for identifier in identifiers:
            quote, snapshot = self._quote(connection, user, purchase, identifier)
            quotes.append(quote)
            snapshots.append(snapshot)
        dimensions = {"quantity": "数量", "unit": "计量单位", "currency": "币种", "tax_terms": "税费口径",
                      "delivery_date": "承诺交期", "delivery_terms": "交付条件", "payment_terms": "付款条件"}
        differs = [label for key, label in dimensions.items() if len({quote[key] for quote in quotes}) > 1]
        return {"purchase": self._present(connection, user, purchase), "effective_purchase": effective, "quotes": quotes,
                "comparable": not differs, "comparison_notes": (["报价存在不同的" + "、".join(differs) + "，须明确核对条件，不自动折算或排名。"] if differs else []),
                "boundary": BOUNDARY}, snapshots

    def compare(self, user, request):
        body = request if isinstance(request, CompareQuotes) else CompareQuotes.model_validate(request)
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            self._context(connection, user, body.purchase_id, body.quote_ids)
            purchase = self._record(ReadProjection(connection), user, body.purchase_id)
            return self._compare(connection, user, purchase, body.quote_ids)[0]

    def _create(self, connection, user, record, kind, identifier, values):
        return self.store._create(connection, kind, {**values, "actor_id": user.user_id, "recorded_at": utc_now()},
                                  user, record["scope"], None, identifier)

    def _command(self, connection, user, action, key):
        identifier = stable_id(user.tenant_id, "procurement-sourcing-command", action, key)
        lock_key(self.store, connection, identifier)
        rows = self._rows(connection, user, COMMANDS, "command_id", identifier)
        return identifier, rows[0] if rows else None

    def _save(self, connection, user, source, purchase, identifier, fingerprint, action, result_id, *, source_digest=None):
        revisions = [revision for revision in self._rows(connection, user, HISTORY, "record_id", source["id"])
                     if revision.get("record_version") == 1] if action == "order_create" else []
        if action == "order_create" and len(revisions) != 1:
            raise ConflictError("生成订单缺少唯一原始版本。")
        return self._create(connection, user, source, COMMANDS, identifier, {
            "command_id": identifier, "fingerprint": fingerprint, "action": action, "source_id": source["id"],
            "purchase_id": purchase["id"], "result_id": result_id, "source_digest": source_digest,
            "source_revision_id": revisions[0]["id"] if revisions else None,
            "frozen_access": [self._mask(source), self._mask(purchase)]})

    def _replay(self, connection, user, command, fingerprint=None, anchor=None):
        if not command:
            return None
        self._context(connection, user, command["purchase_id"], {command["source_id"]})
        for frozen in command.get("frozen_access", []):
            self._frozen_access(connection, user, frozen)
        source = self._record(ReadProjection(connection), user, command["source_id"], write=True)
        purchase = self._record(ReadProjection(connection), user, command["purchase_id"], write=True)
        if anchor is not None and anchor not in {source["id"], purchase["id"]}:
            raise ConflictError("原订单命令属于其他采购来源。")
        if fingerprint is not None and command["fingerprint"] != fingerprint:
            raise ConflictError("原请求标识已用于不同订单完整请求。")
        result = {"record": self._present(connection, user, source), "replayed": True}
        if command["action"] == "order_create":
            if command["result_id"] != source["id"]:
                raise ConflictError("原命令来源指针不一致。")
            return result
        label, kind = ("order", ISSUES) if command["action"] == "order_issue" else ("mapping", MAPPINGS)
        fact = self._raw(connection, user, kind, command["result_id"])
        if fact.get("source_id") != source["id"] or fact.get("purchase_id") != purchase["id"]:
            raise ConflictError("原命令结果来源不一致。")
        self._check_fact(connection, user, fact, kind)
        return {**result, label: self._view(fact), "summary": self._summary(connection, user, source, purchase)}

    def _lock_context(self, connection, user, purchase_id, ids, writable):
        project_id, _, project_ids = self.operations._project_context(connection, user, purchase_id)
        return self.operations._lock(connection, user, ids | project_ids, writable, project_id)

    def _touch(self, connection, user, records, identifiers, action, governance_issue=None):
        from hive.enterprise.supplier_governance_contract import ORDER_BASIS_FIELD, ORDER_BASIS_LOCK

        for identifier in sorted(set(identifiers)):
            record = records[identifier]
            locks = {**record.get("domain_locks", {}), "procurement_sourcing": True}
            if governance_issue and identifier == governance_issue["source_id"]:
                locks[ORDER_BASIS_LOCK] = {"issue_id": governance_issue["id"],
                    "basis_digest": stable_id(governance_issue[ORDER_BASIS_FIELD]), "required": True}
            record = self.store._update(connection, record, user, {"domain_locks": locks}, record["version"])
            self.records._revision(connection, user, record, "procurement_sourcing_" + action)
            records[identifier] = record

    def _new_source(self, connection, user, purchase, values, command_id):
        schema = self.records._schema(ReadProjection(connection), user, "purchase_order_source")
        candidate = {"tenant_id": user.tenant_id, "owner_id": user.user_id, "scope": purchase["scope"],
                     "object_key": "purchase_order_source", "_creating": True, "schema_snapshot": schema["fields"], "values": {}}
        self.records.policy.values(ReadProjection(connection), user, candidate, values, creating=True)
        self.records._validate(ReadProjection(connection), user, schema, values)
        source = self.store._create(connection, RECORDS, {
            "object_key": "purchase_order_source", "title": "采购订单 · " + purchase["title"], "values": values,
            "schema_revision": schema["revision"], "schema_snapshot": schema["fields"], "status": "draft", "active_process_id": None,
        }, user, purchase["scope"], None, stable_id(user.tenant_id, "procurement-order-source", command_id))
        self.operations._same_scope([source, purchase])
        self.records._revision(connection, user, source, "procurement_sourcing_created")
        return source

    def create_order(self, user, request):
        body = request if isinstance(request, CreateOrder) else CreateOrder.model_validate(request)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, command = self._command(connection, user, "order_create", body.idempotency_key)
            ids = self._context(connection, user, body.purchase_id, body.quote_ids)
            replay = self._replay(connection, user, command, fingerprint)
            if replay:
                return replay
            supplier_id = self._quoted_supplier(connection, user, body.selected_quote_id)
            self.supplier_governance.lock_new_business(connection, user, [supplier_id])
            records = self._lock_context(connection, user, body.purchase_id, ids, {body.purchase_id})
            purchase = records[body.purchase_id]
            from hive.enterprise.procurement_allocation_effects import AllocationEffects
            AllocationEffects(self.store, self.materials).require_unmanaged(connection, user, purchase["id"])
            self.procurement._version(purchase, body.version)
            effective, funding = self._basis(connection, user, purchase, funded=True)
            compared, snapshots = self._compare(connection, user, purchase, body.quote_ids)
            selected = self._select(effective, compared["quotes"], body.selected_quote_id, body.single_source_reason)
            head = self._head(connection, user, purchase["id"])
            if (head["id"] if head else None) != body.previous_issue_id:
                raise ConflictError("订单当前版本已变化，须明确选择原版本后新建修订。")
            if selected["supplier"]["id"] != supplier_id:
                raise ConflictError("选定报价的实际供应商已变化，请重新核验后办理。")
            self._supplier_gate(connection, user, supplier_id, [purchase["id"]], "order_create",
                                [self._quote_commitment(purchase["id"], selected)], head)
            snapshot = {"format_version": 1, "purchase_access": self._mask(purchase), "effective_purchase": effective,
                        "funding_snapshot": funding, "quotes": snapshots, "selected_quote_id": selected["id"],
                        "comparable": compared["comparable"], "comparison_notes": compared["comparison_notes"]}
            encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if len(encoded) > 100000:
                raise ValueError("本次固定比选依据超过单记录容量，请按实际比选批次缩小报价集合。")
            values = {"purchase_id": purchase["id"], "supplier_id": selected["supplier"]["id"],
                      "selected_quote_id": selected["id"], **{key: selected[key] for key in ORDER_FIELDS},
                      "selection_reason": body.selection_reason, "single_source_reason": body.single_source_reason,
                      "comparison_snapshot": encoded, "request_digest": fingerprint}
            if body.previous_issue_id:
                values["previous_issue_id"] = body.previous_issue_id
            source = self._new_source(connection, user, purchase, values, command_id)
            self._save(connection, user, source, purchase, command_id, fingerprint, "order_create", source["id"],
                       source_digest=stable_id(values))
            return {"record": self._present(connection, user, source), "replayed": False}

    def _generated(self, connection, user, source):
        commands = self._rows(connection, user, COMMANDS, "source_id", source["id"])
        created = [command for command in commands if command.get("action") == "order_create"]
        if (len(created) != 1 or created[0].get("source_digest") != stable_id(source["values"])
                or created[0].get("fingerprint") != source["values"].get("request_digest")):
            raise ConflictError("订单来源须由比选生成，且全部固定字段不得在审批前后另行改写。")
        snapshot = self._decode(source["values"].get("comparison_snapshot"))
        self._snapshot_refs(connection, user, snapshot)
        return snapshot

    def _validate_snapshot(self, connection, user, purchase, snapshot):
        effective, funding = self._basis(connection, user, purchase, funded=True)
        if effective != snapshot["effective_purchase"] or funding != snapshot["funding_snapshot"]:
            raise ConflictError("批准采购口径或资金归属已经变化，请生成并审批新的订单来源。")
        quotes = []
        for original in snapshot["quotes"]:
            quote, current = self._quote(connection, user, purchase, original["id"])
            if current != original:
                raise ConflictError("比选中的报价、供应商或实际原件已变化，须重新比选审批。")
            quotes.append(quote)
        return effective, funding, quotes

    def issue_order(self, user, source_id, request):
        body = request if isinstance(request, IssueOrder) else IssueOrder.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, command = self._command(connection, user, "order_issue", body.idempotency_key)
            initial = self._record(ReadProjection(connection), user, source_id)
            purchase_id = initial["values"].get("purchase_id")
            ids = self._context(connection, user, purchase_id, {source_id})
            self.materials.get_locked(ReadProjection(connection), user, body.material_id)
            replay = self._replay(connection, user, command, fingerprint)
            if replay:
                return replay
            supplier_id = initial["values"].get("supplier_id")
            self.supplier_governance.lock_new_business(connection, user, [supplier_id])
            lock_key(self.store, connection, stable_id(user.tenant_id, "purchase-order-number", body.order_number))
            records = self._lock_context(connection, user, purchase_id, ids, {purchase_id, source_id})
            source, purchase = records[source_id], records[purchase_id]
            from hive.enterprise.procurement_allocation_effects import AllocationEffects
            AllocationEffects(self.store, self.materials).require_unmanaged(connection, user, purchase_id)
            self.procurement._version(source, body.version)
            self.procurement._version(purchase, body.purchase_version)
            self._approved(connection, user, source, "purchase_order_source")
            snapshot = self._generated(connection, user, source)
            effective, funding, quotes = self._validate_snapshot(connection, user, purchase, snapshot)
            selected = self._select(effective, quotes, source["values"]["selected_quote_id"], source["values"].get("single_source_reason", ""))
            issued_date = date.fromisoformat(body.issue_date)
            if issued_date > self._today() or not date.fromisoformat(selected["valid_from"]) <= issued_date <= date.fromisoformat(selected["valid_until"]):
                raise ConflictError("实际发行日期须有效且处于报价有效期，不能回填绕过已过期报价。")
            head = self._head(connection, user, purchase_id)
            if (head["id"] if head else None) != source["values"].get("previous_issue_id"):
                raise ConflictError("订单版本已变化，请重新生成修订来源。")
            if self._rows(connection, user, ISSUES, "source_id", source_id):
                raise ConflictError("此批准来源已经发行订单。")
            if head and head["order_number"] != body.order_number:
                raise ConflictError("同一订单的修订须保留原正式编号。")
            same_numbers = self._rows(connection, user, ISSUES, "order_number", body.order_number)
            if any(issue["purchase_id"] != purchase_id for issue in same_numbers):
                raise ConflictError("正式订单编号已属于其他采购。")
            if selected["supplier"]["id"] != supplier_id:
                raise ConflictError("选定报价的实际供应商已变化，请重新核验后办理。")
            gate = self._supplier_gate(connection, user, supplier_id, [purchase_id], "order_issue",
                                       [self._quote_commitment(purchase_id, selected)], head)
            material = self._material(connection, user, source, body.material_id)
            identifier = stable_id(user.tenant_id, "purchase-order-issue", source_id)
            order_id = stable_id(user.tenant_id, "purchase-order", purchase_id)
            entry = self._create(connection, user, source, ISSUES, identifier, {
                "order_id": order_id, "order_number": body.order_number, "revision": head["revision"] + 1 if head else 1,
                "source_id": source_id, "purchase_id": purchase_id, "previous_issue_id": head["id"] if head else None,
                "supplier_id": source["values"]["supplier_id"], "selected_quote_id": selected["id"],
                "supplier_name": selected["supplier"].get("company_name") or selected["supplier"]["title"],
                "selection_reason": source["values"]["selection_reason"],
                "single_source_reason": source["values"].get("single_source_reason", ""),
                **{key: source["values"][key] for key in ORDER_FIELDS}, "issue_date": body.issue_date,
                "effective_purchase": effective, "funding_snapshot": funding, "comparison_snapshot": snapshot,
                "source_access": self._mask(source), "source_content": self.effects.content(source),
                "material_id": material["id"], "material_sha256": material["sha256"], "material_bytes": material["bytes"],
                "material_version": material["version"], "status": "issued_local", "supplier_sent": False,
                "supplier_governance_basis": gate["issue_basis"]})
            head_id = stable_id(user.tenant_id, "purchase-order-head", purchase_id)
            current = self._rows(connection, user, HEADS, "purchase_id", purchase_id)
            data = {"purchase_id": purchase_id, "order_id": order_id, "issue_id": identifier}
            if current:
                self.store._update(connection, current[0], user, data, current[0]["version"])
            else:
                self._create(connection, user, source, HEADS, head_id, data)
            fixed_sources = {source_id, purchase_id}
            for candidate in snapshot["quotes"]:
                fixed_sources.update((candidate["quote_access"]["id"], candidate["supplier_access"]["id"]))
            # Only an internal immutable-fact lock changes on read-only quote and
            # supplier bases; their business fields and domain grants stay intact.
            self._touch(connection, user, records, fixed_sources, "order_issued", entry)
            self._save(connection, user, records[source_id], records[purchase_id], command_id, fingerprint, "order_issue", identifier)
            return {"order": self._view(entry), "record": self._present(connection, user, records[source_id]),
                    "summary": self._summary(connection, user, records[source_id], records[purchase_id]), "replayed": False}

    def _check_fact(self, connection, user, fact, kind):
        material = self.materials.get_locked(ReadProjection(connection), user, fact["material_id"])
        if any(material.get(key) != fact.get("material_" + key) for key in ("sha256", "bytes", "version")):
            raise ConflictError("采购订单或外部号映射的固定原件已变化。")
        self.materials._verify_bytes(material, self.materials._path(material))
        if kind == ISSUES:
            self.supplier_governance.state.authorize_issue_basis(connection, user, fact)
            source = self._record(ReadProjection(connection), user, fact["source_id"])
            if self.effects.content(source) != fact.get("source_content"):
                raise ConflictError("订单原批准来源已经变化。")
            self._snapshot_refs(connection, user, fact["comparison_snapshot"])
            # Historical purchase changes remain readable; quotation originals
            # must retain their exact content even after a later order revision.
            for entry in fact["comparison_snapshot"]["quotes"]:
                quote = self._record(ReadProjection(connection), user, entry["id"])
                supplier = self._record(ReadProjection(connection), user, entry["supplier_access"]["id"])
                if self.effects.content(quote) != entry["quote_content"] or self.effects.content(supplier) != entry["supplier_content"]:
                    raise ConflictError("历史订单固定的报价或供应商资料已经变化。")
                actual = self.materials.get_locked(ReadProjection(connection), user, entry["material"]["id"])
                if any(actual[key] != entry["material"][key] for key in ("sha256", "bytes", "version")):
                    raise ConflictError("历史报价实际原件已经变化。")
                self.materials._verify_bytes(actual, self.materials._path(actual))

    def map_external(self, user, source_id, request):
        body = request if isinstance(request, MapExternalOrder) else MapExternalOrder.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, command = self._command(connection, user, "order_map", body.idempotency_key)
            initial = self._record(ReadProjection(connection), user, source_id)
            purchase_id = initial["values"].get("purchase_id")
            ids = self._context(connection, user, purchase_id, {source_id})
            self.materials.get_locked(ReadProjection(connection), user, body.material_id)
            replay = self._replay(connection, user, command, fingerprint)
            if replay:
                return replay
            lock_key(self.store, connection, stable_id(user.tenant_id, "external-purchase-order", body.source_system, body.external_order_number))
            records = self._lock_context(connection, user, purchase_id, ids, {purchase_id, source_id})
            source, purchase = records[source_id], records[purchase_id]
            from hive.enterprise.procurement_allocation_effects import AllocationEffects
            AllocationEffects(self.store, self.materials).require_unmanaged(connection, user, purchase_id)
            self.procurement._version(source, body.version)
            self.procurement._version(purchase, body.purchase_version)
            self._approved(connection, user, source, "purchase_order_source")
            snapshot = self._generated(connection, user, source)
            head = self._head(connection, user, purchase_id)
            if not head or head["source_id"] != source_id:
                raise ConflictError("外部号映射须使用当前已发行订单版本。")
            self._check_fact(connection, user, head, ISSUES)
            effective, funding = self._basis(connection, user, purchase, funded=True)
            if head["effective_purchase"] != effective or head["funding_snapshot"] != funding:
                raise ConflictError("采购口径已变化，须先批准并发行新版本。")
            if self._rows(connection, user, MAPPINGS, "order_id", head["order_id"]):
                raise ConflictError("该平台订单已有不可变外部号映射，不能静默改绑。")
            for entry in self._rows(connection, user, MAPPINGS, "source_system", body.source_system):
                if entry["external_order_number"] == body.external_order_number:
                    raise ConflictError("该外部系统订单号已经映射其他平台订单。")
            material = self._material(connection, user, source, body.material_id)
            identifier = stable_id(user.tenant_id, "purchase-order-mapping", head["order_id"])
            entry = self._create(connection, user, source, MAPPINGS, identifier, {
                "order_id": head["order_id"], "issue_id": head["id"], "source_id": source_id, "purchase_id": purchase_id,
                "source_system": body.source_system, "external_order_number": body.external_order_number,
                "evidence": body.evidence, "mode": "manual_evidence_verified", "external_sent": False,
                "material_id": material["id"], "material_sha256": material["sha256"],
                "material_bytes": material["bytes"], "material_version": material["version"]})
            self._touch(connection, user, records, {source_id, purchase_id}, "external_order_mapped")
            self._save(connection, user, records[source_id], records[purchase_id], command_id, fingerprint, "order_map", identifier)
            return {"mapping": self._view(entry), "record": self._present(connection, user, records[source_id]),
                    "summary": self._summary(connection, user, records[source_id], records[purchase_id]), "replayed": False}

    @staticmethod
    def _view(entry):
        return {key: value for key, value in entry.items() if key not in {"source_access", "source_content", "owner_id", "tenant_id", "task_id"}}

    def _candidates(self, connection, user, purchase):
        # Unselected drafts/private quotations are not part of an issued order's
        # authority closure and must not contaminate its readability or recovery.
        query = "SELECT kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at FROM documents WHERE kind=? AND tenant_id=? AND "
        query += "data::jsonb->'values'->>'purchase_id'=?" if hasattr(self.store, "pool") else "json_extract(data,'$.values.purchase_id')=?"
        result = []
        for row in connection.execute(query + " ORDER BY created_at,id", (RECORDS, user.tenant_id, purchase["id"])):
            record = self.store._document(row)
            if record.get("object_key") != "supplier_quote" or record.get("status") != "approved":
                continue
            try:
                result.append(self._quote(connection, user, purchase, record["id"])[0])
            except (AccessError, NotFoundError, ConflictError, ValueError):
                continue
        return result

    def _summary(self, connection, user, record, purchase):
        self._context(connection, user, purchase["id"], {record["id"]})
        effective, funding = self._basis(connection, user, purchase)
        orders = self._rows(connection, user, ISSUES, "purchase_id", purchase["id"])
        mappings = self._rows(connection, user, MAPPINGS, "purchase_id", purchase["id"])
        for issue in orders:
            self._check_fact(connection, user, issue, ISSUES)
        for mapping in mappings:
            self._check_fact(connection, user, mapping, MAPPINGS)
        head = self._head(connection, user, purchase["id"])
        needs_revision = bool(head and (head["effective_purchase"] != effective or head["funding_snapshot"] != funding))
        writable = True
        try:
            for item in (record, purchase):
                self.records.policy.require(ReadProjection(connection), user, item, "domain", full=True)
                if item["scope"] == "private" and item["owner_id"] != user.user_id and user.role != "admin":
                    writable = False
        except AccessError:
            writable = False
        source_ready = record.get("object_key") == "purchase_order_source" and record.get("status") == "approved" and not record.get("active_process_id")
        can_issue = source_ready and not any(issue["source_id"] == record["id"] for issue in orders)
        action_reasons = {}
        from hive.enterprise.procurement_allocation_effects import AllocationEffects
        managed = AllocationEffects(self.store, self.materials).head(connection, user, purchase["id"]) is not None
        if managed:
            can_issue = False
            action_reasons.update({key: "采购已纳入需求分配，请从对应执行批次继续办理。"
                                   for key in ("create_order", "issue", "map_external")})
        if can_issue:
            try:
                self._approved(connection, user, record, "purchase_order_source")
                snapshot = self._generated(connection, user, record)
                _, _, quoted = self._validate_snapshot(connection, user, purchase, snapshot)
                self._select(effective, quoted, record["values"]["selected_quote_id"], record["values"].get("single_source_reason", ""))
                if (head["id"] if head else None) != record["values"].get("previous_issue_id"):
                    raise ConflictError("订单当前版本已变化，请重新生成修订来源。")
                if not any(self.materials.get_locked(ReadProjection(connection), user, identifier).get("bytes", 0) > 0
                           for identifier in record.get("material_ids", [])):
                    raise ConflictError("批准来源缺少非空实际订单原件，须新建含原件的批准来源。")
            except (AccessError, NotFoundError):
                raise
            except ValueError as error:
                can_issue = False
                action_reasons["issue"] = str(error)
        return {"record": self._present(connection, user, record), "purchase": self._present(connection, user, purchase),
                "effective_purchase": effective, "funding_snapshot": funding, "quotes": self._candidates(connection, user, purchase),
                "current_order": self._view(head) if head else None,
                "orders": [self._view(issue) for issue in sorted(orders, key=lambda entry: entry["revision"])],
                "mapping": self._view(mappings[0]) if mappings else None, "needs_revision": needs_revision,
                "action_reasons": action_reasons,
                "actions": {"create_order": writable and not managed and effective.get("state") == "active" and funding is not None,
                            "issue": writable and can_issue, "map_external": writable and source_ready and head is not None
                            and head["source_id"] == record["id"] and not managed and not needs_revision and not mappings}, "boundary": BOUNDARY}

    def summary(self, user, record_id):
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            record = self._record(ReadProjection(connection), user, record_id)
            if record.get("object_key") not in {"purchase_request", *SOURCE_KEYS}:
                raise ValueError("此记录不属于采购询比价或订单。")
            purchase_id = record["id"] if record["object_key"] == "purchase_request" else record["values"].get("purchase_id")
            self._context(connection, user, purchase_id, {record_id})
            purchase = self._record(ReadProjection(connection), user, purchase_id)
            return self._summary(connection, user, record, purchase)

    def command_status(self, user, record_id, action, key):
        if action not in ACTIONS:
            raise ValueError("未知订单命令。")
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            record = self._record(ReadProjection(connection), user, record_id)
            self.require_record_refs(connection, user, record)
            identifier, command = self._command(connection, user, action, key)
            if not command:
                return {"found": False, "status": "not_found", "result": None}
            result = self._replay(connection, user, command, anchor=record_id)
            return {**result, "found": True, "status": "completed", "result": result}


def install_procurement_sourcing_routes(app, store, principal, materials=None):
    service = ProcurementSourcingService(store, materials)
    prefix = "/api/enterprise/procurement-sourcing"

    @app.get(prefix + "/summary")
    def summary(record_id: str = Query(min_length=1, max_length=100), user=Depends(principal)):
        return service.summary(user, record_id)

    @app.post(prefix + "/compare")
    def compare(body: CompareQuotes, user=Depends(principal)):
        return service.compare(user, body)

    @app.post(prefix + "/orders")
    def create_order(body: CreateOrder, user=Depends(principal)):
        return service.create_order(user, body)

    @app.post(prefix + "/orders/{source_id}/issue")
    def issue_order(source_id: str, body: IssueOrder, user=Depends(principal)):
        return service.issue_order(user, source_id, body)

    @app.post(prefix + "/orders/{source_id}/external-mapping")
    def map_external(source_id: str, body: MapExternalOrder, user=Depends(principal)):
        return service.map_external(user, source_id, body)

    @app.get(prefix + "/command-status")
    def command_status(record_id: str, action: str, idempotency_key: str = Query(min_length=1, max_length=160), user=Depends(principal)):
        return service.command_status(user, record_id, action, idempotency_key)

    return service
