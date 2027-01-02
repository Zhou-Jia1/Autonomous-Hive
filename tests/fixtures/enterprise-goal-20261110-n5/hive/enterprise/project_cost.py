"""Approved project funding, actual-source costs and immutable corrections.

Funding shares the existing budget reservation ledger. A purchase commitment
classified beneath a project is covered by its project allocation, not counted
twice as an independent departmental reservation. Actuals always come from an
approved expense or time record and a physically verified source document.
"""
from decimal import Decimal, localcontext

from fastapi import Depends, Query

from hive.enterprise.materials import RecordMaterials
from hive.enterprise.procurement import (
    POSTINGS,
    RESERVATIONS,
    ProcurementService,
    exact_sum,
    number,
    rendered,
)
from hive.enterprise.project_cost_models import ActivateBaseline, PostCost, ReverseCost
from hive.enterprise.records import RECORDS, RecordService, current_user, lock_key, stable_id
from hive.enterprise.revenue import RevenueService
from hive.enterprise.revenue_base import COLUMNS, ReadProjection
from hive.identity import active_principal, membership_guard
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

BASELINES = "enterprise_project_baselines"
HEADS = "enterprise_project_cost_heads"
COSTS = "enterprise_project_cost_entries"
REVERSALS = "enterprise_project_cost_reversals"
COMMANDS = "enterprise_project_cost_commands"
SOURCES = "enterprise_project_cost_sources"
ASSIGNMENTS = "enterprise_project_purchase_assignments"
BOUNDARY = "本地项目批准额度、采购承诺及成本核对；不代表银行支付、税务处理或专业财务最终入账。"


class ProjectCostService:
    def __init__(self, store, materials=None):
        self.store = store
        self.records = RecordService(store)
        self.materials = materials or RecordMaterials(store)
        self.procurement = ProcurementService(store)
        self.revenue = RevenueService(store, self.materials)

    def _admit(self, connection, user):
        membership_guard(self.store, connection, user.tenant_id)
        return current_user(self.store, connection, user)

    def _rows(self, connection, user, kind, field=None, value=None):
        query, args = f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=?", [kind, user.tenant_id]
        if field:
            query += " AND " + self.store._json_field(field) + "=?"
            args.append(self.store._query_argument(value, True))
        return [self.store._document(row) for row in connection.execute(query + " ORDER BY created_at,id", args)]

    def _raw(self, connection, user, kind, identifier):
        row = connection.execute(f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=? AND id=?",
                                 (kind, user.tenant_id, identifier)).fetchone()
        if row is None:
            raise NotFoundError("项目基线或成本来源不存在。")
        return self.store._document(row)

    def _record(self, connection, user, identifier, *, write=False):
        record = self.store._get(connection, RECORDS, identifier, user)
        self.records.policy.require(connection, user, record, "domain" if write else "read", full=True)
        if record.get("object_key") == "purchase_receipt":
            self.records._require_procurement_operation_refs(connection, user, record)
        return record

    def _locked(self, connection, user, identifiers, *, write_ids=None):
        return {identifier: self._record(connection, user, identifier, write=write_ids is None or identifier in write_ids)
                for identifier in sorted(set(identifiers))}

    def _effective_cost(self, connection, user, entry):
        from hive.enterprise.procurement_effects import ProcurementEffects
        return ProcurementEffects(self.store, self.materials).adjusted_cost(ReadProjection(connection), user, entry)

    def _guard_project(self, connection, user, project_id):
        from hive.enterprise.project_execution import ProjectExecutionService
        ProjectExecutionService(self.store, self.materials).guard_project(connection, user, project_id)

    def _finance_context(self, connection, user, purchase_id, identifiers):
        if not purchase_id:
            return set()
        from hive.enterprise.procurement_financial_floor import FinancialFloor
        from hive.enterprise.procurement_settlement_base import SettlementBase

        base = SettlementBase(self.store, self.materials)
        if not FinancialFloor(base).has_finance(connection, user, [purchase_id]):
            return set()
        ids = base.context(connection, user, record_ids=identifiers, origin_ids=[purchase_id])
        base.lock_projects(connection, user, ids, [purchase_id])
        return ids

    def _validate_finance(self, connection, user, purchase_id):
        if purchase_id:
            from hive.enterprise.procurement_financial_floor import FinancialFloor
            from hive.enterprise.procurement_settlement_base import SettlementBase

            FinancialFloor(SettlementBase(self.store, self.materials)).validate_existing_transition(connection, user, [purchase_id])

    @staticmethod
    def _content(record):
        return stable_id({key: record.get(key) for key in ("values", "schema_snapshot", "schema_revision", "object_key", "status", "scope", "owner_id", "material_ids")})

    @staticmethod
    def _valid(records):
        records = list(records)
        if len({r["scope"] for r in records}) != 1 or (records[0]["scope"] == "private" and len({r["owner_id"] for r in records}) != 1):
            raise AccessError("项目成本全链须具有相同范围，私有来源须属于同一所有者。")
        if any(r.get("status") != "approved" or r.get("active_process_id") for r in records):
            raise ConflictError("项目、基线、预算和成本来源均须完成审批且无活动流程。")
        for record in records:
            for key, value in record.get("domain_locks", {}).items():
                compatible = key.startswith("revenue_") or (key in {"project_controls", "fulfillment", "procurement_operations",
                                                                         "procurement_sourcing", "procurement_planning"} and value is True)
                compatible = compatible or key == {"budget_plan": "budget_reservations", "purchase_request": "budget_reservation", "purchase_receipt": "receipt_posting"}.get(record["object_key"])
                if not compatible:
                    raise ConflictError("关联业务存在不兼容领域占用，不能绕过原业务约束。")

    @staticmethod
    def _version(record, expected):
        if record["version"] != expected:
            raise ConflictError("业务版本已变化，请刷新后再处理。")

    def _head(self, connection, user, project_id):
        rows = self._rows(connection, user, HEADS, "project_id", project_id)
        return rows[0] if rows else None

    def _baseline(self, connection, user, project_id):
        head = self._head(connection, user, project_id)
        return self._raw(connection, user, BASELINES, head["baseline_id"]) if head else None

    def _command(self, connection, user, action, key, fingerprint):
        identifier = stable_id(user.tenant_id, "project-cost-command", action, key)
        lock_key(self.store, connection, identifier)
        rows = self._rows(connection, user, COMMANDS, "command_id", identifier)
        if rows and rows[0]["fingerprint"] != fingerprint:
            raise ConflictError("原命令标识已用于不同项目成本请求。")
        return identifier, rows[0] if rows else None

    def _create(self, connection, user, main, kind, identifier, values):
        return self.store._create(connection, kind, {**values, "actor_id": user.user_id, "recorded_at": utc_now()}, user, main["scope"], None, identifier)

    def _save_command(self, connection, user, main, identifier, fingerprint, action, kind, entry):
        self._create(connection, user, main, COMMANDS, identifier, {"command_id": identifier, "fingerprint": fingerprint,
            "action": action, "entry_kind": kind, "result_id": entry["id"], "project_id": entry["project_id"]})

    def _touch(self, connection, user, records, action):
        for identifier in sorted(records):
            record = records[identifier]
            record = self.store._update(connection, record, user, {"domain_locks": {**record.get("domain_locks", {}), "project_controls": True}}, record["version"])
            self.records._revision(connection, user, record, "project_cost_" + action)
            records[identifier] = record

    def _check_fact(self, connection, user, entry, records=None, *, write=False):
        connection = ReadProjection(connection) if records is None else connection
        for identifier, fingerprint in entry["snapshots"].items():
            record = records[identifier] if records is not None else self._record(connection, user, identifier, write=write)
            if self._content(record) != fingerprint:
                raise ConflictError("固定项目成本来源的字段、审批状态或材料已变化。")
        if entry.get("material_id"):
            material = self.materials.get_locked(ReadProjection(connection), user, entry["material_id"])
            if material["record_id"] != entry["source_id"] or any(material.get(key) != entry["material_" + key] for key in ("sha256", "bytes", "version")):
                raise ConflictError("成本固定实文件已变化。")
            self.materials._verify_bytes(material, self.materials._path(material))

    def _visible(self, connection, user, entry):
        try:
            if entry.get("purchase_id"):
                self._effective_cost(connection, user, entry)
            self._check_fact(connection, user, entry)
            return True
        except (AccessError, NotFoundError, ConflictError):
            return False

    def _active(self, connection, user, entry):
        return not self._rows(connection, user, REVERSALS, "entry_id", entry["id"])

    def _entries(self, connection, user, project_id):
        return [entry for entry in self._rows(connection, user, COSTS, "project_id", project_id) if self._active(connection, user, entry)]

    def _funding(self, connection, user, project_id, budget_id):
        return next((entry for entry in self._rows(connection, user, RESERVATIONS, "budget_record_id", budget_id)
                     if entry.get("source_kind") == "project_allocation" and entry["purchase_id"] == project_id and entry["status"] == "active"), None)

    def _children(self, connection, user, project_id, budget_id):
        entries = [entry for entry in self._rows(connection, user, RESERVATIONS, "budget_record_id", budget_id)
                   if entry["status"] == "active" and entry.get("parent_project_id") == project_id]
        for entry in entries:
            purchase = self._record(ReadProjection(connection), user, entry["purchase_id"])
            effects = self.procurement._effects()
            effects.effective_purchase(ReadProjection(connection), user, purchase)
            for facts in effects.facts(ReadProjection(connection), user, purchase["id"]).values():
                for fact in facts:
                    effects.check_fact(ReadProjection(connection), user, fact)
        return entries

    def _usage(self, connection, user, project_id, budget_id, entries=None, additions=()):
        entries = self._entries(connection, user, project_id) if entries is None else entries
        amounts = [(entry, self._effective_cost(connection, user, entry)) for entry in entries]
        costs = exact_sum(amount for _, amount in amounts)
        by_purchase = {}
        for entry, amount in amounts:
            if entry.get("purchase_id"):
                by_purchase.setdefault(entry["purchase_id"], []).append(amount)
        commitments = {r["purchase_id"]: Decimal(r["amount"]) for r in self._children(connection, user, project_id, budget_id)}
        commitments.update(additions)
        pending = exact_sum(max(Decimal(0), exact_sum([amount, exact_sum(by_purchase.get(purchase, [])).copy_negate()])) for purchase, amount in commitments.items())
        return costs, pending

    def _absorb(self, connection, user, project, budget, purchase, reservation, main):
        if reservation.get("parent_project_id") not in {None, project["id"]}:
            raise ConflictError("此采购已归入其他项目，不允许重复占用或更换归属。")
        if reservation["budget_record_id"] != budget["id"] or reservation["status"] != "active":
            raise ConflictError("采购承诺与项目资金预算不一致或已释放。")
        if reservation.get("parent_project_id") == project["id"]:
            return
        self.store._update(connection, reservation, user, {"parent_project_id": project["id"], "project_assigned_at": utc_now()}, reservation["version"])
        self._create(connection, user, main, ASSIGNMENTS, stable_id(user.tenant_id, "project-purchase", purchase["id"]), {
            "project_id": project["id"], "purchase_id": purchase["id"], "reservation_id": reservation["id"],
            "budget_id": budget["id"], "amount": reservation["amount"], "currency": reservation["currency"],
        })

    def activate_baseline(self, user, baseline_id, request):
        body = request if isinstance(request, ActivateBaseline) else ActivateBaseline.model_validate(request)
        fingerprint = stable_id(baseline_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, replay = self._command(connection, user, "activate", body.idempotency_key, fingerprint)
            source = self._raw(connection, user, RECORDS, baseline_id)
            if source.get("object_key") != "project_baseline":
                raise ValueError("请选择已批准项目基线。")
            values = source["values"]
            project_id, budget_id = values["project_id"], values["budget_id"]
            self._guard_project(connection, user, project_id)
            previous = self._baseline(connection, user, project_id)
            ids = {baseline_id, project_id, budget_id, *body.absorb_purchase_ids}
            if previous:
                ids.update(previous["snapshots"])
            extra = set()
            for purchase_id in body.absorb_purchase_ids:
                extra.update(self.procurement._effects().operation_reference_ids(ReadProjection(connection), user, purchase_id))
            locked = self._locked(connection, user, {*ids, *extra}, write_ids=ids)
            records = {identifier: locked[identifier] for identifier in ids}
            for purchase_id in body.absorb_purchase_ids:
                effects = self.procurement._effects()
                if not effects.operation_reference_ids(ReadProjection(connection), user, purchase_id) <= set(locked):
                    raise ConflictError("待归属采购的有效来源发生并发变化，请先核对原命令。")
                effects.effective_purchase(ReadProjection(connection), user, records[purchase_id])
                for facts in effects.facts(ReadProjection(connection), user, purchase_id).values():
                    for fact in facts:
                        effects.check_fact(ReadProjection(connection), user, fact)
            source, project, budget = records[baseline_id], records[project_id], records[budget_id]
            if replay:
                entry = self._raw(connection, user, BASELINES, replay["result_id"])
                self._check_fact(connection, user, entry, records)
                return self._result(connection, user, "baseline", entry, project_id, True)
            self._valid(records.values())
            self._version(source, body.version)
            self._version(project, body.project_version)
            self._version(budget, body.budget_version)
            if project["object_key"] != "project" or budget["object_key"] != "budget_plan":
                raise ValueError("批准基线须关联真实项目和预算计划。")
            if (previous["id"] if previous else None) != body.previous_baseline_id:
                raise ConflictError("请明确指定当前被替代基线，不能隐式覆盖批准额度。")
            if any(e["baseline_record_id"] == baseline_id for e in self._rows(connection, user, BASELINES, "project_id", project_id)):
                raise ConflictError("该批准基线已启用，变更须新建并批准新的基线记录。")
            currency = self.procurement._currency(source)
            if currency != self.procurement._currency(budget):
                raise ValueError("项目基线与资金预算币种须一致，不允许隐式换汇。")
            amount = number(values.get("amount"), "项目批准额度", currency=currency)
            responsible = active_principal(self.store, connection, Principal(values["responsible_user_id"], user.tenant_id, "", ""))
            for record in records.values():
                self.records.policy.require(ReadProjection(connection), responsible, record, "read", full=True)
            if (previous and (previous["currency"] != currency or previous["budget_id"] != budget_id)
                    and (self._entries(connection, user, project_id) or self._children(connection, user, project_id, previous["budget_id"]))):
                raise ConflictError("已有项目成本或采购承诺时，不能更换资金预算或币种。")
            old_funding = self._funding(connection, user, project_id, previous["budget_id"]) if previous else None
            absorptions, additions = [], []
            for purchase_id in body.absorb_purchase_ids:
                purchase = records[purchase_id]
                if purchase["object_key"] != "purchase_request":
                    raise ValueError("只能将真实采购承诺归入项目。")
                reservation_id = purchase.get("domain_locks", {}).get("budget_reservation")
                if not reservation_id:
                    raise ConflictError("此采购没有可归入的现有预算占用。")
                reservation = self._raw(connection, user, RESERVATIONS, reservation_id)
                if reservation["budget_record_id"] != budget_id or reservation["status"] != "active" or reservation.get("parent_project_id") not in {None, project_id}:
                    raise ConflictError("采购资金来源、占用状态或项目归属不符合本基线。")
                absorptions.append((purchase, reservation))
                additions.append((purchase_id, Decimal(reservation["amount"])))
            actual, pending = self._usage(connection, user, project_id, budget_id, additions=additions)
            if exact_sum([actual, pending]) > amount:
                raise ConflictError("新基线不能低于已记录实际成本与未消耗采购承诺。")
            state = self.procurement._budget_state(connection, user, budget)
            freed = exact_sum(Decimal(r["amount"]) for _, r in absorptions if not r.get("parent_project_id"))
            old_amount = Decimal(old_funding["amount"]) if old_funding and old_funding["budget_record_id"] == budget_id else Decimal(0)
            available = exact_sum([state["available"], freed, old_amount])
            if amount > available:
                raise ConflictError("资金预算可用额度不足，不能重复向项目分配已占用资金。")
            entry_id = stable_id(user.tenant_id, "project-baseline", baseline_id)
            entry = self._create(connection, user, source, BASELINES, entry_id, {
                "project_id": project_id, "budget_id": budget_id, "baseline_record_id": baseline_id,
                "amount": rendered(amount), "currency": currency, "previous_baseline_id": body.previous_baseline_id,
                "responsible_user_id": responsible.user_id, "scope_statement": values["scope_statement"],
                "deliverables": values["deliverables"], "change_reason": values["change_reason"],
                "snapshots": {key: self._content(records[key]) for key in (project_id, budget_id, baseline_id)},
            })
            if old_funding:
                self.store._update(connection, old_funding, user, {"status": "superseded", "superseded_by": entry_id}, old_funding["version"])
            funding_id = stable_id(user.tenant_id, "project-funding", entry_id)
            self._create(connection, user, budget, RESERVATIONS, funding_id, {
                "purchase_id": project_id, "project_id": project_id, "source_kind": "project_allocation", "baseline_record_id": baseline_id,
                "budget_record_id": budget_id, "amount": rendered(amount), "currency": currency, "status": "active", "reserved_at": utc_now(),
            })
            for purchase, reservation in absorptions:
                self._absorb(connection, user, project, budget, purchase, reservation, source)
            head = self._head(connection, user, project_id)
            if head:
                self.store._update(connection, head, user, {"baseline_id": entry_id}, head["version"])
            else:
                self._create(connection, user, project, HEADS, stable_id(user.tenant_id, "project-cost-head", project_id), {"project_id": project_id, "baseline_id": entry_id})
            self._touch(connection, user, records, "baseline_activated")
            self._save_command(connection, user, source, command_id, fingerprint, "activate", BASELINES, entry)
            return self._result(connection, user, "baseline", entry, project_id, False)

    def _cost_refs(self, connection, user, project_id, source_id, baseline_id, purchase_receipt_id=None):
        baseline = self._raw(connection, user, BASELINES, baseline_id)
        if baseline["project_id"] != project_id:
            raise ValueError("成本基线不属于当前项目。")
        ids = {project_id, source_id, *baseline["snapshots"]}
        purchase = receipt = posting = None
        if purchase_receipt_id:
            receipt = self._raw(connection, user, RECORDS, purchase_receipt_id)
            if receipt.get("object_key") != "purchase_receipt":
                raise ValueError("请选择真实采购验收记录。")
            purchase = self._raw(connection, user, RECORDS, receipt["values"]["request_id"])
            ids.update((receipt["id"], purchase["id"]))
            rows = self._rows(connection, user, POSTINGS, "receipt_id", receipt["id"])
            if len(rows) != 1:
                raise ConflictError("采购实物验收须先正式登记，预算与数量不能冒充实际成本。")
            posting = rows[0]
        return baseline, ids, purchase, receipt, posting

    def post_cost(self, user, project_id, source_id, request, *, time_entry=False):
        body = request if isinstance(request, PostCost) else PostCost.model_validate(request)
        if time_entry and body.purchase_receipt_id:
            raise ValueError("工时不能指定采购验收。")
        action = "time" if time_entry else "expense"
        fingerprint = stable_id(project_id, source_id, body.model_dump(), action)
        verified = self.materials.verify(user, body.material_id)
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, replay = self._command(connection, user, action, body.idempotency_key, fingerprint)
            source_key = stable_id(user.tenant_id, "project-cost-source", source_id)
            origin_key = stable_id(user.tenant_id, "project-cost-origin", body.source_system, body.source_reference)
            for identifier in sorted((source_key, origin_key)):
                lock_key(self.store, connection, identifier)
            baseline, ids, purchase, receipt, posting = self._cost_refs(connection, user, project_id, source_id, body.baseline_id, body.purchase_receipt_id)
            from hive.enterprise.procurement_allocation_effects import AllocationEffects

            allocation = AllocationEffects(self.store, self.materials)
            allocation_ids = (self._finance_context(connection, user, purchase['id'], ids)
                              if purchase and not replay else set())
            bound = receipt is not None and allocation.is_bound_receipt(connection, user, receipt["id"])
            if purchase and (bound or (not replay and allocation.head(connection, user, purchase["id"]))):
                allocation_ids |= allocation.context(connection, user, origin_ids=[purchase["id"]],
                    source_ids=[receipt["id"]] if receipt else [])
                allocation.lock_projects(connection, user, ids | allocation_ids, [purchase["id"]])
            self._guard_project(connection, user, project_id)
            extra = self.procurement._effects().operation_reference_ids(ReadProjection(connection), user, purchase["id"]) if purchase else set()
            locked = self._locked(connection, user, {*ids, *extra, *allocation_ids}, write_ids=ids)
            records = {identifier: locked[identifier] for identifier in ids}
            project, source, budget = records[project_id], records[source_id], records[baseline["budget_id"]]
            if replay:
                entry = self._raw(connection, user, COSTS, replay["result_id"])
                self._check_fact(connection, user, entry, records)
                return self._result(connection, user, "entry", entry, project_id, True)
            self._valid(records.values())
            self._check_fact(connection, user, baseline, records)
            self._version(project, body.version)
            self._version(source, body.source_version)
            current = self._baseline(connection, user, project_id)
            if current is None or current["id"] != body.baseline_id:
                raise ConflictError("成本须使用当前生效批准基线。")
            if source["object_key"] != ("project_time_entry" if time_entry else "expense"):
                raise ValueError("成本须来自对应的真实批准费用或工时记录。")
            if self._rows(connection, user, SOURCES, "source_key", source_key) or self._rows(connection, user, SOURCES, "origin_key", origin_key):
                raise ConflictError("该来源或来源凭证已计入项目，冲销不允许换项目重复计费。")
            currency = self.procurement._currency(source)
            if currency != baseline["currency"]:
                raise ValueError("成本来源与项目基线币种须一致，不允许隐式换汇。")
            values = source["values"]
            hours = rate = None
            if time_entry:
                if values["project_id"] != project_id:
                    raise ValueError("批准工时不属于当前项目。")
                # This is an approved historical contributor, not a new execution
                # principal. Disabling their account does not erase past work.
                if connection.execute("SELECT id FROM users WHERE id=? AND tenant_id=?", (values["member_id"], user.tenant_id)).fetchone() is None:
                    raise ValueError("工时投入成员须为本团队可核对的历史成员。")
                hours, rate = number(values.get("hours"), "小时", positive=True), number(values.get("hourly_rate"), "小时费率")
                with localcontext() as context:
                    context.prec = max(200, len(hours.as_tuple().digits) + len(rate.as_tuple().digits) + 8)
                    amount = hours * rate
                    unit = Decimal(1) if currency == "JPY" else Decimal("0.01")
                    if amount != amount.quantize(unit):
                        raise ValueError("工时与费率乘积超出币种分位，请先审批明确的费率或工时，不静默舍入。")
            else:
                amount = number(values.get("amount"), "实际费用", currency=currency)
            if receipt:
                allocation.check_cost(connection, user, receipt["id"], amount)
            material = self.materials.get_locked(ReadProjection(connection), user, body.material_id)
            if material["record_id"] != source_id or material["bytes"] <= 0 or any(material.get(key) != verified.get(key) for key in ("id", "version", "sha256", "bytes", "scope", "owner_id")):
                raise ConflictError("成本须固定本来源审批前上传的非空实文件。")
            additions = []
            if purchase:
                purchase = records[purchase["id"]]
                if self.procurement._currency(purchase) != currency:
                    raise ValueError("采购与实际费用币种须一致。")
                reservation_id = purchase.get("domain_locks", {}).get("budget_reservation")
                reservation = self._raw(connection, user, RESERVATIONS, reservation_id) if reservation_id else None
                if reservation:
                    self._absorb(connection, user, project, budget, purchase, reservation, source)
                    additions.append((purchase["id"], Decimal(reservation["amount"])))
                else:
                    effective = self.procurement._effects().effective_purchase(ReadProjection(connection), user, purchase)
                    commitment = number(effective["budget"], "采购生效承诺", currency=currency)
                    reservation_id = stable_id(user.tenant_id, "project-purchase-reservation", purchase["id"])
                    reservation = self._create(connection, user, purchase, RESERVATIONS, reservation_id, {
                        "purchase_id": purchase["id"], "budget_record_id": budget["id"], "amount": rendered(commitment),
                        "currency": currency, "status": "active", "reserved_at": utc_now(), "source_kind": "project_purchase",
                        "parent_project_id": project_id,
                    })
                    records[purchase["id"]] = self.store._update(connection, purchase, user,
                        {"domain_locks": {**purchase.get("domain_locks", {}), "budget_reservation": reservation_id}}, purchase["version"])
                    self._create(connection, user, source, ASSIGNMENTS, stable_id(user.tenant_id, "project-purchase", purchase["id"]), {
                        "project_id": project_id, "purchase_id": purchase["id"], "reservation_id": reservation_id,
                        "budget_id": budget["id"], "amount": rendered(commitment), "currency": currency,
                    })
                    additions.append((purchase["id"], commitment))
            data = {"project_id": project_id, "budget_id": budget["id"], "baseline_id": baseline["id"],
                "source_id": source_id, "source_type": "time" if time_entry else "purchase" if purchase else "expense",
                "amount": rendered(amount), "currency": currency, "hours": rendered(hours) if hours is not None else None,
                "hourly_rate": rendered(rate) if rate is not None else None, "work_date": values.get("work_date", values.get("expense_date")),
                "purchase_id": purchase["id"] if purchase else None, "purchase_receipt_id": receipt["id"] if receipt else None,
                "receipt_posting_id": posting["id"] if posting else None,
                "material_id": material["id"], "material_sha256": material["sha256"], "material_bytes": material["bytes"], "material_version": material["version"],
                "source_system": body.source_system, "source_reference": body.source_reference, "evidence": body.evidence,
                "snapshots": {key: self._content(record) for key, record in records.items()},
            }
            candidate = {"id": "candidate", **data}
            active = self._entries(connection, user, project_id)
            cost, pending = self._usage(connection, user, project_id, budget["id"], [*active, candidate], additions)
            if exact_sum([cost, pending]) > Decimal(baseline["amount"]):
                raise ConflictError("实际成本及未消耗采购承诺超过项目批准额度，请先批准新的项目基线。")
            entry = self._create(connection, user, project, COSTS, stable_id(user.tenant_id, "project-cost", source_id), data)
            self._create(connection, user, source, SOURCES, source_key, {"source_key": source_key, "origin_key": origin_key,
                "source_id": source_id, "project_id": project_id, "entry_id": entry["id"]})
            self._validate_finance(connection, user, entry.get('purchase_id'))
            self._touch(connection, user, records, "posted")
            self._save_command(connection, user, source, command_id, fingerprint, action, COSTS, entry)
            return self._result(connection, user, "entry", entry, project_id, False)

    def reverse(self, user, entry_id, request):
        with self.store._transaction() as connection:
            return self.reverse_locked(connection, user, entry_id, request)

    def reverse_locked(self, connection, user, entry_id, request):
        body = request if isinstance(request, ReverseCost) else ReverseCost.model_validate(request)
        fingerprint = stable_id(entry_id, body.model_dump())
        user = self._admit(connection, user)
        command_id, replay = self._command(connection, user, "reverse", body.idempotency_key, fingerprint)
        entry = self._raw(connection, user, COSTS, entry_id)
        financial_ids = (self._finance_context(connection, user, entry.get('purchase_id'), set(entry['snapshots']))
                         if not replay else set())
        self._guard_project(connection, user, entry["project_id"])
        extra = self.procurement._effects().operation_reference_ids(ReadProjection(connection), user, entry["purchase_id"]) if entry.get("purchase_id") else set()
        locked = self._locked(connection, user, {*entry["snapshots"], *extra, *financial_ids}, write_ids=set(entry["snapshots"]))
        records = {identifier: locked[identifier] for identifier in entry["snapshots"]}
        self._effective_cost(connection, user, entry)
        self._check_fact(connection, user, entry, records)
        if replay:
            return self._result(connection, user, "reversal", self._raw(connection, user, REVERSALS, replay["result_id"]), entry["project_id"], True)
        self._valid(records.values())
        self._version(records[entry["project_id"]], body.version)
        if not self._active(connection, user, entry):
            raise ConflictError("成本已冲销，不能重复操作。")
        original = {key: value for key, value in entry.items() if key not in {
            "id", "kind", "tenant_id", "owner_id", "scope", "task_id", "version", "created_at", "updated_at"}}
        reversal = self._create(connection, user, records[entry["project_id"]], REVERSALS,
            stable_id(user.tenant_id, "project-cost-reversal", entry_id), {**original, "entry_id": entry_id, "reason": body.reason})
        self._validate_finance(connection, user, entry.get('purchase_id'))
        self._touch(connection, user, records, "reversed")
        self._save_command(connection, user, records[entry["project_id"]], command_id, fingerprint, "reverse", REVERSALS, reversal)
        return self._result(connection, user, "reversal", reversal, entry["project_id"], False)

    def _view(self, connection, user, entry, kind):
        if not self._visible(connection, user, entry):
            raise AccessError("当前无权完整读取此项目成本及历史来源。")
        hidden = {"kind", "tenant_id", "owner_id", "scope", "task_id", "snapshots", "version", "created_at", "updated_at"}
        result = {key: value for key, value in entry.items() if key not in hidden}
        result["active"] = self._active(connection, user, entry) if kind == COSTS else True
        if kind == COSTS:
            amount = self._effective_cost(connection, user, entry) if result["active"] else Decimal(0)
            result.update(effective_amount=rendered(amount), adjusted_amount=rendered(exact_sum([Decimal(entry["amount"]), amount.copy_negate()])) if result["active"] else None)
        return result

    def _can_total(self, connection, user, project):
        keys = {"project", "project_baseline", "project_time_entry", "expense", "purchase_request", "purchase_receipt", "budget_plan",
                "purchase_return", "purchase_change", "purchase_cost_adjustment"}
        fields = {key: {} for key in keys}
        for kind in ("enterprise_schemas", "enterprise_schema_versions"):
            for schema in self._rows(connection, user, kind):
                key = schema.get("key", schema.get("schema_key"))
                if key in fields:
                    fields[key].update({field["key"]: field for field in schema.get("fields", [])})
        owners = [project["owner_id"]] + ([user.user_id, "project-cost-other-owner"] if project["scope"] == "team" else [])
        for key, definitions in fields.items():
            for owner in owners:
                try:
                    self.records.policy.require(ReadProjection(connection), user, {"id": "project-cost-audience", "tenant_id": user.tenant_id,
                        "owner_id": owner, "scope": project["scope"], "object_key": key, "schema_snapshot": list(definitions.values()), "values": {}}, "read", full=True)
                except AccessError:
                    return False
        return True

    def _summary(self, connection, user, project):
        connection = ReadProjection(connection)
        baseline = self._baseline(connection, user, project["id"])
        visible_baseline = baseline if baseline and self._visible(connection, user, baseline) else None
        full = self._can_total(connection, user, project)
        entries = self._rows(connection, user, COSTS, "project_id", project["id"])
        visible = [entry for entry in entries if self._visible(connection, user, entry)]
        baselines = self._rows(connection, user, BASELINES, "project_id", project["id"])
        visible_baselines = [entry for entry in baselines if self._visible(connection, user, entry)]
        reversals = self._rows(connection, user, REVERSALS, "project_id", project["id"])
        visible_reversals = [entry for entry in reversals if self._visible(connection, user, entry)]
        # Historical facts remain part of the aggregate boundary after reversal or
        # replacement. Restore/share changes must fail closed as current rules do.
        full = (full and (baseline is None or visible_baseline is not None)
                and len(visible) == len(entries) and len(visible_baselines) == len(baselines)
                and len(visible_reversals) == len(reversals))
        if baseline:
            try:
                self._children(connection, user, project["id"], baseline["budget_id"])
            except (AccessError, NotFoundError, ConflictError):
                full = False
        active = [entry for entry in entries if self._active(connection, user, entry)]
        income = self.revenue._summary(connection, user, project)
        full = full and income["totals_visibility"] == "full"
        totals = {key: None for key in ("allocated_amount", "actual_cost", "expense_cost", "purchase_cost", "time_cost", "committed_unspent", "available_amount", "recognized_revenue", "matched_revenue", "receivable_balance")}
        if baseline and full:
            cost, pending = self._usage(connection, user, project["id"], baseline["budget_id"], active)
            amount = Decimal(baseline["amount"])
            totals.update(allocated_amount=rendered(amount), actual_cost=rendered(cost), committed_unspent=rendered(pending),
                          available_amount=rendered(exact_sum([amount, cost.copy_negate(), pending.copy_negate()])))
            for kind in ("expense", "purchase", "time"):
                totals[kind + "_cost"] = rendered(exact_sum(self._effective_cost(connection, user, entry) for entry in active if entry["source_type"] == kind))
            if income["currency"] in {None, baseline["currency"]}:
                totals.update(recognized_revenue=income["totals"]["recognized_amount"], matched_revenue=income["totals"]["matched_amount"], receivable_balance=income["totals"]["balance_amount"])
        return {"record_id": project["id"], "project_id": project["id"], "record_version": project["version"],
            "baseline": self._view(connection, user, visible_baseline, BASELINES) if visible_baseline else None,
            "totals_visibility": "full" if full else "restricted", "currency": visible_baseline["currency"] if visible_baseline else None, "totals": totals,
            "entries": [self._view(connection, user, entry, COSTS) for entry in visible],
            "reversals": [self._view(connection, user, entry, REVERSALS) for entry in visible_reversals],
            "baselines": [self._view(connection, user, entry, BASELINES) for entry in visible_baselines],
            "income": income, "boundary": BOUNDARY}

    def _project_for_record(self, connection, user, record):
        if record["object_key"] == "project":
            return record["id"]
        if record["object_key"] in {"project_baseline", "project_time_entry"}:
            return record["values"]["project_id"]
        entries = self._rows(connection, user, COSTS, "source_id", record["id"])
        return entries[0]["project_id"] if entries else None

    def summary(self, user, record_id):
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            record = self._record(connection, user, record_id)
            project_id = self._project_for_record(connection, user, record)
            if project_id is None:
                return {"record_id": record_id, "project_id": None, "record_version": record["version"], "baseline": None, "entries": [], "baselines": [], "reversals": [], "totals": {}, "totals_visibility": "full", "currency": None, "boundary": BOUNDARY}
            return self._summary(connection, user, self._record(connection, user, project_id))

    def _result(self, connection, user, label, entry, project_id, replayed):
        kind = {"baseline": BASELINES, "entry": COSTS, "reversal": REVERSALS}[label]
        project = self._record(ReadProjection(connection), user, project_id)
        return {label: self._view(connection, user, entry, kind), "record": self.records._present(self.records.policy.present(connection, user, project)),
                "summary": self._summary(connection, user, project), "replayed": replayed}

    def command_status(self, user, record_id, action, key):
        if action not in {"activate", "expense", "time", "reverse"} or not key.strip() or len(key) > 160:
            raise ValueError("无效项目成本命令查询。")
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            record = self._record(connection, user, record_id)
            identifier = stable_id(user.tenant_id, "project-cost-command", action, key)
            rows = self._rows(connection, user, COMMANDS, "command_id", identifier)
            if not rows:
                return {"found": False}
            command = rows[0]
            entry = self._raw(connection, user, command["entry_kind"], command["result_id"])
            if record_id not in entry["snapshots"]:
                raise ConflictError("命令属于其他业务来源。")
            self._record(connection, user, command["project_id"])
            return {"found": True, {BASELINES: "baseline", COSTS: "entry", REVERSALS: "reversal"}[command["entry_kind"]]: self._view(connection, user, entry, command["entry_kind"]), "record_version": record["version"]}


def install_project_cost_routes(app, store, principal, materials=None):
    service = ProjectCostService(store, materials)

    @app.get("/api/enterprise/project-costs/summary")
    def summary(record_id: str, user=Depends(principal)):
        return service.summary(user, record_id)

    @app.post("/api/enterprise/project-costs/baselines/{record_id}/activate")
    def activate(record_id: str, body: ActivateBaseline, user=Depends(principal)):
        return service.activate_baseline(user, record_id, body)

    @app.post("/api/enterprise/project-costs/projects/{project_id}/expenses/{source_id}/post")
    def expense(project_id: str, source_id: str, body: PostCost, user=Depends(principal)):
        return service.post_cost(user, project_id, source_id, body)

    @app.post("/api/enterprise/project-costs/projects/{project_id}/times/{source_id}/post")
    def time(project_id: str, source_id: str, body: PostCost, user=Depends(principal)):
        return service.post_cost(user, project_id, source_id, body, time_entry=True)

    @app.post("/api/enterprise/project-costs/entries/{entry_id}/reverse")
    def reverse(entry_id: str, body: ReverseCost, user=Depends(principal)):
        return service.reverse(user, entry_id, body)

    @app.get("/api/enterprise/project-costs/command-status")
    def command_status(record_id: str, action: str, idempotency_key: str = Query(min_length=1, max_length=160), user=Depends(principal)):
        return service.command_status(user, record_id, action, idempotency_key)

    return service
