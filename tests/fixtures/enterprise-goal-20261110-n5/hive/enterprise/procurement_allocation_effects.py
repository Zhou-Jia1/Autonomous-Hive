"""Shared projections and authority closure for origin-preserving procurement.

All ordinary reads use explicit projections: PostgreSQL must not accidentally
lock records while discovering the globally sorted multi-project lock set.
"""
import json
from decimal import Decimal

from hive.enterprise.materials import RecordMaterials
from hive.enterprise.procurement import COLUMNS, POSTINGS, RESERVATIONS, exact_sum, number, rendered
from hive.enterprise.procurement_effects import ProcurementEffects, RETURNS
from hive.enterprise.records import HISTORY, RECORDS, SCHEMA_HISTORY, RecordService, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.store import AccessError, ConflictError, NotFoundError

PLANS = "enterprise_procurement_allocation_plans"
LOTS = "enterprise_procurement_lots"
ALLOCATIONS = "enterprise_procurement_allocations"
RELEASES = "enterprise_procurement_allocation_releases"
ORIGIN_HEADS = "enterprise_procurement_allocation_heads"
ADOPTIONS = "enterprise_procurement_coverage_adoptions"
COMMANDS = "enterprise_procurement_planning_commands"
ORDER_ISSUES = "enterprise_procurement_lot_order_issues"
ORDER_HEADS = "enterprise_procurement_lot_order_heads"
ORDER_CLOSES = "enterprise_procurement_lot_order_closures"
RECEIPT_BATCHES = "enterprise_procurement_receipt_batches"
PREPARATIONS = "enterprise_procurement_receipt_preparations"
RECEIPT_BINDINGS = "enterprise_procurement_receipt_bindings"
RECEIPT_POSTS = "enterprise_procurement_receipt_posts"
SOURCE_KEYS = {"procurement_allocation_plan", "procurement_lot_order_source"}
GUARDED_SOURCE_KEYS = SOURCE_KEYS | {"purchase_receipt"}
FACT_KINDS = {PLANS, LOTS, ALLOCATIONS, RELEASES, ORIGIN_HEADS, ADOPTIONS, COMMANDS,
              ORDER_ISSUES, ORDER_HEADS, ORDER_CLOSES, RECEIPT_BATCHES, PREPARATIONS,
              RECEIPT_BINDINGS, RECEIPT_POSTS}


class AllocationEffects:
    def __init__(self, store, materials=None):
        self.store = store
        self.materials = materials or RecordMaterials(store)
        self.records = RecordService(store)
        self.procurement = ProcurementEffects(store, self.materials)

    def rows(self, connection, user, kind, field=None, value=None):
        return self.procurement.rows(ReadProjection(connection), user, kind, field, value)

    def raw(self, connection, user, kind, identifier):
        return self.procurement.raw(ReadProjection(connection), user, kind, identifier)

    def record(self, connection, user, identifier, *, write=False):
        from hive.enterprise.read_scope import actor_key, scoped_value

        if not write:
            return scoped_value(connection, ('procurement-read-record', actor_key(self.store, user), identifier),
                lambda: self._record(connection, user, identifier))
        return self._record(connection, user, identifier, write=True)

    def _record(self, connection, user, identifier, *, write=False):
        record = self.store._get(connection, RECORDS, identifier, user)
        self.records.policy.require(connection, user, record, "domain" if write else "read", full=True)
        return record

    @staticmethod
    def mask(record):
        fields = set(record.get("values", {})) | {field["key"] for field in record.get("schema_snapshot", [])}
        return {**{key: record[key] for key in ("id", "tenant_id", "owner_id", "scope", "object_key")},
                "schema_snapshot": [{"key": key} for key in sorted(fields)], "values": {}}

    @staticmethod
    def content(record):
        # Responsibility is captured separately. A legitimate team handover
        # changes owner, but does not itself change approved business content.
        return stable_id({key: record.get(key) for key in (
            "values", "schema_snapshot", "schema_revision", "object_key", "status", "scope", "material_ids")})

    @staticmethod
    def decode(value):
        try:
            result = json.loads(value) if isinstance(value, str) else value
        except (ValueError, TypeError) as error:
            raise ConflictError("固定需求分配资料不是有效结构化数据。") from error
        if not isinstance(result, dict) or type(result.get("format_version")) is not int or result["format_version"] != 1:
            raise ConflictError("固定需求分配协议不受支持。")
        return result

    def frozen_access(self, connection, user, mask):
        from hive.enterprise.read_scope import actor_key, scoped_value

        return scoped_value(connection, ('procurement-frozen-mask', actor_key(self.store, user), stable_id(mask)),
            lambda: self._frozen_access(connection, user, mask))

    def _frozen_access(self, connection, user, mask):
        if not isinstance(mask, dict) or mask.get("tenant_id") != user.tenant_id or not mask.get("id"):
            raise ConflictError("固定分配资料缺少有效权限掩码。")
        if not self.store._readable(mask, user):
            raise AccessError("当前无权读取原分配资料范围。")
        self.records.policy.require(ReadProjection(connection), user, mask, "read", full=True)
        return self.record(ReadProjection(connection), user, mask["id"])

    def _payload_refs(self, connection, user, payload):
        """Return explicit typed references, checking every frozen access mask."""
        record_ids, facts = set(), []
        record_keys = {"purchase_id", "origin_purchase_id", "source_id", "receipt_id", "quote_id", "supplier_id",
                       "plan_source_id", "budget_id", "budget_record_id", "project_id", "baseline_source_id"}
        fact_keys = {"allocation_id": ALLOCATIONS, "lot_id": LOTS, "posting_id": POSTINGS, "issue_id": ORDER_ISSUES,
                     "adopt_issue_id": "enterprise_purchase_order_issues"}
        def visit(value, key=""):
            if isinstance(value, dict):
                if key.endswith("_access") or (key in {"access", "mask"} and value.get("tenant_id")):
                    record_ids.add(self.frozen_access(connection, user, value)["id"])
                for name, item in value.items():
                    visit(item, name)
            elif isinstance(value, list):
                if key in {"access_masks", "frozen_access"}:
                    for item in value:
                        record_ids.add(self.frozen_access(connection, user, item)["id"])
                elif key in {"origin_ids", "reference_ids", "receipt_ids"}:
                    record_ids.update(item for item in value if isinstance(item, str) and item)
                else:
                    for item in value:
                        visit(item, key)
            elif isinstance(value, str) and value:
                if key in record_keys:
                    record_ids.add(value)
                elif key in fact_keys:
                    facts.append((fact_keys[key], value))
                elif key in {"order_id", "close_order_id"}:
                    for issue in self.rows(connection, user, ORDER_ISSUES, "order_id", value):
                        facts.append((ORDER_ISSUES, issue["id"]))
                elif key == "previous_issue_id":
                    try:
                        self.raw(connection, user, ORDER_ISSUES, value)
                    except NotFoundError:
                        self.raw(connection, user, "enterprise_purchase_order_issues", value)
                        facts.append(("enterprise_purchase_order_issues", value))
                    else:
                        facts.append((ORDER_ISSUES, value))
        visit(payload)
        return record_ids, facts

    def _source_refs(self, connection, user, record, values):
        ids, facts = set(), []
        for field in record.get("schema_snapshot", []):
            if field.get("reference_key") and values.get(field["key"]):
                ids.add(values[field["key"]])
        for field in ("proposal", "order_data"):
            if values.get(field):
                new_ids, new_facts = self._payload_refs(connection, user, self.decode(values[field]))
                ids.update(new_ids); facts.extend(new_facts)
        if values.get("lot_id"):
            facts.append((LOTS, values["lot_id"]))
        return ids, facts

    def _preparation_refs(self, connection, user, preparation):
        """Restore the real original receipt contract, even after draft migration.

        The preparation stores only its first revision pointer and digest. The
        immutable revision and Schema history remain the source of its values
        and typed references; a current Schema cannot erase their authority.
        """
        receipt = self.frozen_access(connection, user, preparation.get("receipt_access"))
        revision_id = preparation.get("receipt_revision_id")
        if (receipt.get("object_key") != "purchase_receipt"
                or receipt["id"] != preparation.get("receipt_id")
                or preparation.get("source_id") != receipt["id"] or not revision_id):
            raise ConflictError("原验收准备关联缺少有效首次版本指针。")
        original = self.raw(connection, user, HISTORY, revision_id)
        if (original.get("record_id") != receipt["id"] or original.get("record_version") != 1
                or original.get("action") != "procurement_batch_receipt_prepared"
                or original.get("schema_revision") != preparation.get("schema_revision")
                or stable_id(original.get("values")) != preparation.get("receipt_values_digest")):
            raise ConflictError("原验收首次版本与准备时的定义或内容摘要不一致。")
        schema = self.raw(connection, user, SCHEMA_HISTORY, stable_id(
            user.tenant_id, "schema-revision", "purchase_receipt", original["schema_revision"]))
        if (schema.get("schema_key") != "purchase_receipt"
                or schema.get("revision") != original["schema_revision"]):
            raise ConflictError("原验收首次版本的真实定义不一致。")
        frozen = {**preparation["receipt_access"], "values": original["values"],
                  "schema_snapshot": schema["fields"]}
        self.records.policy.require(ReadProjection(connection), user, frozen, "read", full=True)
        return ({original["values"][field["key"]] for field in schema["fields"]
                 if field.get("reference_key") and original["values"].get(field["key"])}, [])

    def require_record_refs(self, connection, user, record, values_override=None):
        if record.get("object_key") == "purchase_receipt":
            links = [(kind, row["id"]) for kind in (PREPARATIONS, RECEIPT_BINDINGS)
                     for row in self.rows(connection, user, kind, "receipt_id", record.get("id"))]
            if not links:
                return set()
            values = record.get("values", {}) if values_override is None else values_override
            ids = {values[field["key"]] for field in record.get("schema_snapshot", [])
                   if field.get("reference_key") and values.get(field["key"])}
            if values.get("request_id"):
                ids.add(values["request_id"])
            return self.context(connection, user, source_ids=ids | {record["id"]}, fact_refs=links)
        if record.get("object_key") not in SOURCE_KEYS:
            return set()
        values = record.get("values", {}) if values_override is None else values_override
        ids, facts = self._source_refs(connection, user, record, values)
        if record.get("id"):
            commands = [item for item in self.rows(connection, user, COMMANDS, "source_id", record["id"])
                        if item.get("action") in {"plan_create", "lot_order_create"}]
            for command in commands:
                for mask in command.get("frozen_access", []):
                    self.frozen_access(connection, user, mask)
                original = self.raw(connection, user, HISTORY, command["source_revision_id"])
                if original.get("record_id") != record["id"] or stable_id(original["values"]) != command["source_digest"]:
                    raise ConflictError("分配来源首次版本指针与固定摘要不一致。")
                schema = self.raw(connection, user, SCHEMA_HISTORY, stable_id(user.tenant_id, "schema-revision",
                    record["object_key"], original["schema_revision"]))
                frozen = {**record, "values": original["values"], "schema_snapshot": schema["fields"]}
                self.records.policy.require(ReadProjection(connection), user, frozen, "read", full=True)
                old_ids, old_facts = self._source_refs(connection, user, frozen, original["values"])
                ids.update(old_ids); facts.extend(old_facts)
        return self.context(connection, user, source_ids=ids, fact_refs=facts)

    def is_bound_receipt(self, connection, user, receipt_id):
        return any(self.rows(connection, user, kind, "receipt_id", receipt_id) for kind in (PREPARATIONS, RECEIPT_BINDINGS))

    def context(self, connection, user, origin_ids=(), source_ids=(), lot_ids=(), order_ids=(),
                receipt_batch_ids=(), fact_refs=()):
        from hive.enterprise.read_scope import actor_key, scoped_value

        roots = tuple(tuple(sorted(set(values))) for values in (
            origin_ids, source_ids, lot_ids, order_ids, receipt_batch_ids))
        roots += (tuple(sorted({tuple(value) for value in fact_refs})),)
        return scoped_value(connection, ('procurement-allocation-context', actor_key(self.store, user), *roots),
            lambda: self._context(connection, user, *roots))

    def _context(self, connection, user, origin_ids, source_ids, lot_ids, order_ids, receipt_batch_ids, fact_refs):
        connection = ReadProjection(connection)
        records, seen_facts, expanded_origins = {}, set(), set()
        pending_records = set(source_ids) | set(origin_ids)
        pending_facts = list(fact_refs) + [(LOTS, value) for value in lot_ids] + [(RECEIPT_BATCHES, value) for value in receipt_batch_ids]
        for value in order_ids:
            rows = self.rows(connection, user, ORDER_ISSUES, "order_id", value)
            pending_facts.extend((ORDER_ISSUES, row["id"]) for row in rows)
            if not rows:
                pending_facts.append((ORDER_ISSUES, value))
        def absorb(payload):
            ids, facts = self._payload_refs(connection, user, payload)
            pending_records.update(ids - set(records)); pending_facts.extend(facts)
        while pending_records or pending_facts:
            if pending_records:
                identifier = min(pending_records); pending_records.remove(identifier)
                if identifier in records:
                    continue
                record = self.record(connection, user, identifier)
                records[identifier] = record
                for material_id in record.get("material_ids", []):
                    material = self.materials.get_locked(connection, user, material_id)
                    pending_records.add(material["record_id"])
                for field in record.get("schema_snapshot", []):
                    target = record.get("values", {}).get(field["key"]) if field.get("reference_key") else None
                    if target and target not in records:
                        pending_records.add(target)
                if record.get("object_key") == "purchase_receipt":
                    for kind in (PREPARATIONS, RECEIPT_BINDINGS):
                        pending_facts.extend((kind, row["id"]) for row in self.rows(
                            connection, user, kind, "receipt_id", identifier))
                if record.get("object_key") in SOURCE_KEYS:
                    ids, facts = self._source_refs(connection, user, record, record.get("values", {}))
                    pending_records.update(ids - set(records)); pending_facts.extend(facts)
                    for command in self.rows(connection, user, COMMANDS, "source_id", identifier):
                        if command.get("source_revision_id"):
                            original = self.raw(connection, user, HISTORY, command["source_revision_id"])
                            ids, facts = self._source_refs(connection, user, record, original["values"])
                            pending_records.update(ids - set(records)); pending_facts.extend(facts)
                        for mask in command.get("frozen_access", []):
                            self.frozen_access(connection, user, mask)
                if record.get("object_key") == "purchase_request" and identifier not in expanded_origins:
                    expanded_origins.add(identifier)
                    pending_records.update(self.procurement.require_all(connection, user, identifier) - set(records))
                    # L's public authority closure also covers old issue quotes.
                    from hive.enterprise.procurement_sourcing import ProcurementSourcingService
                    pending_records.update(ProcurementSourcingService(self.store, self.materials)._context(connection, user, identifier) - set(records))
                    for kind in (ALLOCATIONS, RELEASES, ORIGIN_HEADS, ADOPTIONS):
                        pending_facts.extend((kind, row["id"]) for row in self.rows(connection, user, kind, "purchase_id", identifier))
            else:
                kind, identifier = pending_facts.pop()
                if (kind, identifier) in seen_facts:
                    continue
                seen_facts.add((kind, identifier))
                fact = self.raw(connection, user, kind, identifier)
                absorb(fact)
                if kind == PREPARATIONS:
                    ids, facts = self._preparation_refs(connection, user, fact)
                    pending_records.update(ids - set(records)); pending_facts.extend(facts)
                for field in ("material_id", "adoption_material_id"):
                    if fact.get(field):
                        material = self.materials.get_locked(connection, user, fact[field])
                        pending_records.add(material["record_id"])
                if kind == LOTS:
                    pending_facts.extend((ALLOCATIONS, row["id"]) for row in self.rows(connection, user, ALLOCATIONS, "lot_id", identifier))
                    pending_facts.extend((ORDER_ISSUES, row["id"]) for row in self.rows(connection, user, ORDER_ISSUES, "lot_id", identifier))
                if kind == ALLOCATIONS:
                    for related in (RELEASES, PREPARATIONS, RECEIPT_BINDINGS):
                        pending_facts.extend((related, row["id"]) for row in self.rows(connection, user, related, "allocation_id", identifier))
        return set(records)

    def lock_projects(self, connection, user, ids, origin_ids=()):
        projects = set()
        purchases = set(origin_ids)
        for identifier in sorted(set(ids)):
            record = self.record(ReadProjection(connection), user, identifier)
            if record.get("object_key") == "project":
                projects.add(identifier)
            elif record.get("object_key") == "purchase_request":
                purchases.add(identifier)
        for identifier in purchases:
            for item in self.rows(connection, user, RESERVATIONS, "purchase_id", identifier):
                if item.get("parent_project_id"):
                    projects.add(item["parent_project_id"])
        for project_id in sorted(projects):
            lock_key(self.store, connection, stable_id(user.tenant_id, "project-execution-project", project_id))
        return projects

    def lock(self, connection, user, ids, writable, origin_ids):
        from hive.enterprise.procurement_settlement_base import SettlementBase
        from hive.enterprise.procurement_financial_floor import FinancialFloor

        finance = SettlementBase(self.store, self.materials)
        if FinancialFloor(finance).has_finance(connection, user, origin_ids):
            extra = finance.context(connection, user, record_ids=ids, origin_ids=origin_ids)
            return finance.lock(connection, user, set(ids) | extra, writable, origin_ids)
        self.lock_projects(connection, user, ids, origin_ids)
        return {identifier: self.record(connection, user, identifier, write=identifier in set(writable)) for identifier in sorted(set(ids))}

    def head(self, connection, user, purchase_id):
        rows = self.rows(connection, user, ORIGIN_HEADS, "purchase_id", purchase_id)
        if len(rows) > 1:
            raise ConflictError("原需求分配头不唯一。")
        return rows[0] if rows else None

    def _costs(self, connection, user, purchase_id, receipt_ids=None):
        from hive.enterprise.project_cost import COSTS, REVERSALS
        result = []
        for cost in self.rows(connection, user, COSTS, "purchase_id", purchase_id):
            receipt_id = cost.get("purchase_receipt_id", cost.get("receipt_id"))
            if receipt_ids is not None and receipt_id not in receipt_ids:
                continue
            if self.rows(connection, user, REVERSALS, "entry_id", cost["id"]):
                continue
            result.append(self.procurement.adjusted_cost(connection, user, cost))
        return exact_sum(result)

    def check_plan(self, connection, user, plan_id):
        plan = self.raw(connection, user, PLANS, plan_id)
        self.context(connection, user, origin_ids=plan["origin_ids"], source_ids=[plan["source_id"]])
        source = self.record(ReadProjection(connection), user, plan["source_id"])
        from hive.enterprise.procurement_sourcing import ProcurementSourcingService
        ProcurementSourcingService(self.store, self.materials)._approved(connection, user, source, "procurement_allocation_plan")
        self.frozen_access(connection, user, plan["source_access"])
        if self.content(source) != plan.get("source_content"):
            raise ConflictError("批准分配来源的内容或实际材料已变化。")
        proposal = self.decode(source["values"].get("proposal"))
        if set(proposal["origin_ids"]) != set(plan["origin_ids"]):
            raise ConflictError("分配应用的原需求与固定批准方案不一致。")
        for material_id in source.get("material_ids", []):
            material = self.materials.get_locked(ReadProjection(connection), user, material_id)
            self.materials._verify_bytes(material, self.materials._path(material))
        for kind in (ADOPTIONS, ORDER_CLOSES):
            for entry in self.rows(connection, user, kind, "source_id", source["id"]):
                material = self.materials.get_locked(ReadProjection(connection), user, entry["material_id"])
                if any(material.get(key) != entry.get("material_" + key) for key in ("sha256", "bytes", "version")):
                    raise ConflictError("旧订单覆盖处置的固定实际原件已变化。")
                self.materials._verify_bytes(material, self.materials._path(material))
        return plan, proposal

    def allocation_state(self, connection, user, allocation_id):
        allocation = self.raw(connection, user, ALLOCATIONS, allocation_id)
        plan, proposal = self.check_plan(connection, user, allocation["plan_id"])
        original = next((line for line in proposal["request"]["lines"] if line["key"] == allocation["line_key"]), None)
        if (not original or allocation_id not in plan["allocation_ids"]
                or any(allocation.get(key) != original.get(source_key) for key, source_key in (
                    ("purchase_id", "purchase_id"), ("quantity", "quantity"), ("amount_cap", "amount_cap")))):
            # Stored decimal rendering may remove insignificant trailing zeroes.
            if (not original or allocation_id not in plan["allocation_ids"]
                    or allocation.get("purchase_id") != original.get("purchase_id")
                    or Decimal(allocation["quantity"]) != Decimal(original["quantity"])
                    or Decimal(allocation["amount_cap"]) != Decimal(original["amount_cap"])):
                raise ConflictError("分配份额与其真实批准方案不一致。")
        releases = self.rows(connection, user, RELEASES, "allocation_id", allocation_id)
        for release in releases:
            release_plan, release_proposal = self.check_plan(connection, user, release["plan_id"])
            approved = next((line for line in release_proposal["request"]["releases"]
                             if line["allocation_id"] == allocation_id), None)
            if (not approved or release["source_id"] != release_plan["source_id"]
                    or release["purchase_id"] != allocation["purchase_id"]
                    or Decimal(release["quantity"]) != Decimal(approved["quantity"])
                    or Decimal(release["amount"]) != Decimal(approved["amount"])
                    or release.get("close_order_id") != approved.get("close_order_id")):
                raise ConflictError("分配释放事实与真实批准处置方案不一致。")
        released = exact_sum(Decimal(row["quantity"]) for row in releases)
        released_amount = exact_sum(Decimal(row["amount"]) for row in releases)
        bindings = self.rows(connection, user, RECEIPT_BINDINGS, "allocation_id", allocation_id)
        net, returned = [], []
        from hive.enterprise.procurement_batch_receipts import ProcurementBatchReceiptService
        receipts = ProcurementBatchReceiptService(self.store, self.materials)
        for binding in bindings:
            posting = receipts.check_binding(connection, user, binding)
            if posting["purchase_id"] != allocation["purchase_id"] or posting["receipt_id"] != binding["receipt_id"]:
                raise ConflictError("分配验收绑定与原采购来源不一致。")
            gross = Decimal(posting["accepted_quantity"])
            back = self.procurement.returned_quantity(connection, user, allocation["purchase_id"], posting["id"])
            net.append(exact_sum([gross, back.copy_negate()])); returned.append(back)
        active_q = exact_sum([Decimal(allocation["quantity"]), released.copy_negate()])
        active_cap = exact_sum([Decimal(allocation["amount_cap"]), released_amount.copy_negate()])
        received = exact_sum(net)
        if received > active_q or min(active_q, active_cap) < 0:
            raise ConflictError("分配账数量/金额守恒失配。")
        ordered = []
        for head in self.rows(connection, user, ORDER_HEADS):
            order = self.raw(connection, user, ORDER_ISSUES, head.get("issue_id", head.get("order_id")))
            if any(row.get("issue_id") == order["id"] for row in self.rows(connection, user, ORDER_CLOSES, "order_id", order["order_id"])):
                continue
            for line in order.get("lines", []):
                if line.get("allocation_id") == allocation_id:
                    line_bindings = [b for b in bindings if b.get("order_id") == order["order_id"]]
                    line_net = exact_sum(exact_sum([Decimal(self.raw(connection, user, POSTINGS, b["posting_id"])["accepted_quantity"]),
                        self.procurement.returned_quantity(connection, user, allocation["purchase_id"], b["posting_id"]).copy_negate()]) for b in line_bindings)
                    ordered.append(max(Decimal(0), exact_sum([Decimal(line["quantity"]), line_net.copy_negate()])))
        remaining = exact_sum([active_q, received.copy_negate()])
        ordered_open = exact_sum(ordered)
        if ordered_open > remaining:
            raise ConflictError("同一分配存在重复订单覆盖。")
        current_cost = self._costs(connection, user, allocation["purchase_id"], {b["receipt_id"] for b in bindings})
        if current_cost > active_cap:
            raise ConflictError("分配实际净成本超过批准份额。")
        return {**allocation, "released_quantity": rendered(released), "released_amount": rendered(released_amount),
                "active_quantity": rendered(active_q), "active_amount_cap": rendered(active_cap),
                "net_received": rendered(received), "returned": rendered(exact_sum(returned)),
                "current_cost": rendered(current_cost), "remaining": rendered(remaining),
                "ordered_open": rendered(ordered_open),
                "available_to_order": rendered(exact_sum([remaining, ordered_open.copy_negate()])), "bindings": bindings}

    def origin_state(self, connection, user, purchase):
        from hive.enterprise.procurement_sourcing import ProcurementSourcingService
        source = ProcurementSourcingService(self.store, self.materials)
        effective, funding = source._basis(connection, user, purchase, funded=True)
        head = self.head(connection, user, purchase["id"])
        if head:
            plan, proposal = self.check_plan(connection, user, head["plan_id"])
            approved = next((item for item in proposal["request"]["origins"] if item["purchase_id"] == purchase["id"]), None)
            if (not approved or head["source_id"] != plan["source_id"]
                    or Decimal(head["retained_amount"]) != Decimal(approved["retained_amount"])
                    or head["epoch"] != approved["expected_epoch"] + 1):
                raise ConflictError("原需求分配头与真实批准保留金额或代际不一致。")
        allocations = [self.allocation_state(connection, user, row["id"]) for row in self.rows(connection, user, ALLOCATIONS, "purchase_id", purchase["id"])]
        postings = self.rows(connection, user, POSTINGS, "purchase_id", purchase["id"])
        bound = {binding["posting_id"] for row in allocations for binding in row["bindings"]}
        legacy_posts = [row for row in postings if row["id"] not in bound]
        legacy_net = exact_sum(exact_sum([Decimal(row["accepted_quantity"]), self.procurement.returned_quantity(connection, user, purchase["id"], row["id"]).copy_negate()]) for row in legacy_posts)
        allocated = exact_sum(Decimal(row["active_quantity"]) for row in allocations)
        caps = exact_sum(Decimal(row["active_amount_cap"]) for row in allocations)
        net = exact_sum([legacy_net, *[Decimal(row["net_received"]) for row in allocations]])
        unallocated = exact_sum([Decimal(effective["quantity"]), legacy_net.copy_negate(), allocated.copy_negate()])
        retained = Decimal(head.get("retained_amount", "0")) if head else Decimal(0)
        free_cap = exact_sum([Decimal(effective["budget"]), retained.copy_negate(), caps.copy_negate()])
        if min(unallocated, free_cap) < 0:
            raise ConflictError("原需求当前批准口径低于有效分配份额。")
        legacy_order = source._head(connection, user, purchase["id"])
        adoptions = self.rows(connection, user, ADOPTIONS, "purchase_id", purchase["id"])
        if len(adoptions) > 1 or head and legacy_order and not adoptions:
            raise ConflictError("已分配原需求的旧订单覆盖接管事实缺失或不唯一。")
        for adoption in adoptions:
            adoption_plan, adopted_proposal = self.check_plan(connection, user, adoption["plan_id"])
            approved = next((item for item in adopted_proposal["request"]["origins"]
                             if item["purchase_id"] == purchase["id"]), None)
            opening = next((item for item in adopted_proposal["origins"] if item["id"] == purchase["id"]), None)
            if (not approved or not opening or adoption["source_id"] != adoption_plan["source_id"]
                    or adoption["adopt_issue_id"] != approved.get("adopt_issue_id")
                    or adoption["opening_posting_ids"] != opening["legacy_posting_ids"]
                    or adoption["opening_net_received"] != opening["legacy_net_received"]):
                raise ConflictError("旧订单接管事实与批准时原履约覆盖不一致。")
        legacy_open = max(Decimal(0), exact_sum([Decimal(effective["quantity"]), legacy_net.copy_negate()])) if legacy_order and not adoptions else Decimal(0)
        budget = self.record(ReadProjection(connection), user, funding["budget_id"])
        project = self.record(ReadProjection(connection), user, funding["parent_project_id"]) if funding.get("parent_project_id") else None
        legacy_cost = self._costs(connection, user, purchase["id"], {row["receipt_id"] for row in legacy_posts})
        return {"id": purchase["id"], "purchase_id": purchase["id"], "title": purchase["title"], "version": purchase["version"],
                "epoch": head.get("epoch", 0) if head else 0, "effective": effective,
                "funding": {**funding, "budget_title": budget["title"], "department": budget["values"].get("department", ""),
                            "project_id": funding.get("parent_project_id"), "project_title": project["title"] if project else None},
                "responsibility_at_apply": {"user_id": head.get("original_owner_id", purchase["owner_id"]) if head else purchase["owner_id"],
                                            "captured_at": head.get("recorded_at") if head else None},
                "responsibility_current": {"user_id": purchase["owner_id"]}, "legacy_posting_ids": [row["id"] for row in legacy_posts],
                "legacy_cost": rendered(legacy_cost), "allocation_ids": [row["id"] for row in allocations],
                "legacy_order": {**source._view(legacy_order), "adoption_state": "adopted" if adoptions else "not_adopted"} if legacy_order else None,
                "balance": {"net_fulfilled": rendered(net), "legacy_net_received": rendered(legacy_net),
                    "open_allocated": rendered(exact_sum([allocated, exact_sum(Decimal(row["net_received"]) for row in allocations).copy_negate()])),
                    "unallocated": rendered(unallocated), "allocatable": rendered(Decimal(0) if legacy_open else unallocated),
                    "open_legacy_coverage": rendered(legacy_open), "allocated_amount_cap": rendered(caps),
                    "retained_amount": rendered(retained), "retained_reason": head.get("retained_reason", "") if head else "",
                    "unallocated_amount_cap": rendered(free_cap)}}

    def require_unmanaged(self, connection, user, purchase_id):
        if self.head(connection, user, purchase_id):
            self.context(connection, user, origin_ids=[purchase_id])
            raise ConflictError("原需求已由批准份额管理，请从执行批次继续，不能再次按整单覆盖。")

    def check_change(self, connection, user, purchase_id, new_quantity, new_budget):
        head = self.head(connection, user, purchase_id)
        if not head:
            return
        self.context(connection, user, origin_ids=[purchase_id])
        purchase = self.record(ReadProjection(connection), user, purchase_id)
        state = self.origin_state(connection, user, purchase)
        allocation_rows = [self.allocation_state(connection, user, identifier) for identifier in state["allocation_ids"]]
        floor_q = exact_sum([Decimal(state["balance"]["legacy_net_received"]), *[Decimal(row["active_quantity"]) for row in allocation_rows]])
        floor_b = exact_sum([Decimal(state["balance"]["retained_amount"]), *[Decimal(row["active_amount_cap"]) for row in allocation_rows]])
        if Decimal(new_quantity) < floor_q or Decimal(new_budget) < floor_b:
            raise ConflictError("新批准数量或预算低于实际履约和有效分配，须先批准处置未履约份额。")

    def check_cost(self, connection, user, receipt_id, amount):
        matches = self.rows(connection, user, RECEIPT_BINDINGS, "receipt_id", receipt_id)
        if not matches:
            receipt = self.record(ReadProjection(connection), user, receipt_id)
            purchase_id = receipt.get("values", {}).get("request_id")
            if not purchase_id or not self.head(connection, user, purchase_id):
                return
            self.context(connection, user, origin_ids=[purchase_id], source_ids=[receipt_id])
            state = self.origin_state(connection, user, self.record(ReadProjection(connection), user, purchase_id))
            if exact_sum([Decimal(state["legacy_cost"]), Decimal(amount)]) > Decimal(state["balance"]["retained_amount"]):
                raise ConflictError("旧未绑定履约新增成本超过批准保留金额，请先按实际依据调整分配。")
            return
        if len(matches) != 1:
            raise ConflictError("原验收分配绑定不唯一。")
        binding = matches[0]
        self.context(connection, user, source_ids=[receipt_id], fact_refs=[(ALLOCATIONS, binding["allocation_id"])])
        state = self.allocation_state(connection, user, binding["allocation_id"])
        if exact_sum([Decimal(state["current_cost"]), Decimal(amount)]) > Decimal(state["active_amount_cap"]):
            raise ConflictError("实际成本超过该原需求批准份额上限。")
