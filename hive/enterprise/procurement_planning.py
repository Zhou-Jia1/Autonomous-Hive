"""Approved origin-preserving allocations, releases and local coverage transfer."""
import json
from decimal import Decimal

from fastapi import Depends, Query

from hive.enterprise.materials import RecordMaterials
from hive.enterprise.procurement import exact_sum, number, rendered
from hive.enterprise.procurement_allocation_effects import (
    ADOPTIONS, ALLOCATIONS, COMMANDS, FACT_KINDS, LOTS, ORDER_CLOSES, ORDER_HEADS, ORDER_ISSUES,
    ORIGIN_HEADS, PLANS, PREPARATIONS, RECEIPT_BATCHES, RECEIPT_BINDINGS, RECEIPT_POSTS, RELEASES,
    AllocationEffects,
)
from hive.enterprise.procurement_planning_models import ApplyPlan, CreatePlan
from hive.enterprise.procurement_sourcing import ProcurementSourcingService
from hive.enterprise.records import HISTORY, RECORDS, RecordService, current_user, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.identity import membership_guard
from hive.store import AccessError, ConflictError, NotFoundError, utc_now

BOUNDARY = "原需求责任及资金保留的本地份额/采购/验收；旧订单接管与关闭只代表平台执行责任变更，不代表外部退订、付款或库存。"
ACTIONS = {"plan_create", "plan_apply", "lot_order_create", "lot_order_issue", "receipt_prepare", "receipt_post"}


class ProcurementPlanningService:
    def __init__(self, store, materials=None):
        self.store = store
        self.materials = materials or RecordMaterials(store)
        self.effects = AllocationEffects(store, self.materials)
        self.records = RecordService(store)
        self.sourcing = ProcurementSourcingService(store, self.materials)

    def _admit(self, connection, user):
        membership_guard(self.store, connection, user.tenant_id)
        return current_user(self.store, connection, user)

    def _present(self, connection, user, record):
        return self.records._present(self.records.policy.present(ReadProjection(connection), user, record))

    @staticmethod
    def _view(fact):
        return {key: value for key, value in fact.items() if key not in {
            "kind", "tenant_id", "owner_id", "scope", "task_id", "access_masks", "frozen_access", "source_access", "source_content"}}

    def _create(self, connection, user, source, kind, identifier, values):
        return self.store._create(connection, kind, {**values, "actor_id": user.user_id, "recorded_at": utc_now()},
                                  user, source["scope"], None, identifier)

    def _command(self, connection, user, action, key):
        identifier = stable_id(user.tenant_id, "procurement-planning-command", action, key)
        lock_key(self.store, connection, identifier)
        rows = self.effects.rows(connection, user, COMMANDS, "command_id", identifier)
        return identifier, rows[0] if rows else None

    def _new_source(self, connection, user, anchor, kind, values, command_id):
        schema = self.records._schema(ReadProjection(connection), user, kind)
        candidate = {"tenant_id": user.tenant_id, "owner_id": user.user_id, "scope": anchor["scope"],
                     "object_key": kind, "_creating": True, "schema_snapshot": schema["fields"], "values": {}}
        self.records.policy.values(ReadProjection(connection), user, candidate, values, creating=True)
        self.records._validate(ReadProjection(connection), user, schema, values)
        source = self.store._create(connection, RECORDS, {
            "object_key": kind, "title": (("采购需求分配" if kind == "procurement_allocation_plan" else "采购批次订单") + " · " + anchor["title"])[:200],
            "values": values, "schema_revision": schema["revision"], "schema_snapshot": schema["fields"],
            "status": "draft", "active_process_id": None,
        }, user, anchor["scope"], None, stable_id(user.tenant_id, "procurement-planning-source", command_id))
        self.sourcing.operations._same_scope([anchor, source])
        self.records._revision(connection, user, source, "procurement_planning_created")
        return source

    def _save_command(self, connection, user, source, command_id, fingerprint, action, result_kind,
                      result_id, origin_ids, anchor_ids=()):
        create = action in {"plan_create", "lot_order_create"}
        revisions = [row for row in self.effects.rows(connection, user, HISTORY, "record_id", source["id"])
                     if row.get("record_version") == 1] if create else []
        if create and len(revisions) != 1:
            raise ConflictError("生成分配来源缺少唯一首次版本。")
        return self._create(connection, user, source, COMMANDS, command_id, {
            "command_id": command_id, "fingerprint": fingerprint, "action": action, "source_id": source["id"],
            "result_kind": result_kind, "result_id": result_id, "origin_ids": sorted(set(origin_ids)),
            "anchor_ids": sorted(set(anchor_ids) | {source["id"], *origin_ids}),
            "source_revision_id": revisions[0]["id"] if revisions else None,
            "source_digest": stable_id(source["values"]) if create else None,
            "frozen_access": [self.effects.mask(source)],
        })

    def _generated(self, connection, user, source):
        created = [row for row in self.effects.rows(connection, user, COMMANDS, "source_id", source["id"])
                   if row.get("action") in {"plan_create", "lot_order_create"}]
        self.effects.require_record_refs(connection, user, source)
        if (len(created) != 1 or created[0].get("source_digest") != stable_id(source["values"])
                or created[0].get("fingerprint") != source["values"].get("request_digest")):
            raise ConflictError("本来源须由服务生成，全部固定内容不得另行改写后沿用原审批。")

    def _replay_command(self, connection, user, command, fingerprint=None, anchor=None):
        if not command:
            return None
        self.effects.context(connection, user, origin_ids=command["origin_ids"], source_ids=[command["source_id"]])
        # Receipt preparation/posting reads the issued order as authority; its
        # callers never need business write permission on that approved source.
        source = self.effects.record(ReadProjection(connection), user, command["source_id"],
                                     write=command["action"] not in {"receipt_prepare", "receipt_post"})
        self.effects.require_record_refs(connection, user, source)
        for mask in command.get("frozen_access", []):
            self.effects.frozen_access(connection, user, mask)
        for identifier in command["origin_ids"]:
            self.effects.record(ReadProjection(connection), user, identifier, write=True)
        if anchor is not None and anchor not in command.get("anchor_ids", []):
            # Earlier preparations captured the stable chain but omitted the
            # exact issue ID accepted by the same preparation endpoint. Recover
            # only that batch's immutable issue, never a different chain edition.
            batch = (self.effects.raw(connection, user, RECEIPT_BATCHES, command["result_id"])
                     if command["action"] == "receipt_prepare" and command["result_kind"] == RECEIPT_BATCHES else None)
            if (batch is None or anchor != batch.get("issue_id")
                    or batch.get("order_id") not in command.get("anchor_ids", [])
                    or batch.get("source_id") != command["source_id"]
                    or set(batch.get("origin_ids", [])) != set(command["origin_ids"])):
                raise ConflictError("原命令属于其他执行批次或原需求。")
        if fingerprint is not None and command["fingerprint"] != fingerprint:
            raise ConflictError("原请求标识已用于不同完整分配请求。")
        result = {"record": self._present(connection, user, source), "replayed": True}
        if command["result_kind"] == RECORDS:
            if command["result_id"] != source["id"]:
                raise ConflictError("原来源指针不一致。")
            return result
        fact = self.effects.raw(connection, user, command["result_kind"], command["result_id"])
        label = {"plan_apply": "plan", "lot_order_issue": "order", "receipt_prepare": "batch", "receipt_post": "posting_batch"}.get(command["action"])
        if not label:
            raise ConflictError("不受支持的分配命令结果类型。")
        if command["action"] == "receipt_prepare":
            result["receipts"] = [self._present(connection, user,
                self.effects.record(ReadProjection(connection), user, line["receipt_id"])) for line in fact["lines"]]
        if command["action"] == "receipt_post":
            from hive.enterprise.procurement import POSTINGS
            result["postings"] = [self._view(self.effects.raw(connection, user, POSTINGS, identifier)) for identifier in fact["posting_ids"]]
            result["bindings"] = [self._view(self.effects.raw(connection, user, RECEIPT_BINDINGS, identifier)) for identifier in fact["binding_ids"]]
            result["receipts"] = [self._present(connection, user,
                self.effects.record(ReadProjection(connection), user, identifier)) for identifier in fact["receipt_ids"]]
        return {**result, label: self._view(fact), "summary": self._summary(connection, user, anchor or source["id"])}

    def _origin_basis(self, state):
        return {**{key: state[key] for key in ("id", "epoch", "effective", "funding", "legacy_posting_ids", "legacy_cost")},
                "legacy_net_received": state["balance"]["legacy_net_received"],
                "net_fulfilled": state["balance"]["net_fulfilled"]}

    @staticmethod
    def _direct_origin_refs(state):
        funding = state["funding"]
        return {state["id"], *[funding[key] for key in ("budget_id", "parent_project_id", "baseline_source_id") if funding.get(key)]}

    @staticmethod
    def _release_basis(state):
        return {"allocation_id": state["id"], **{key: state[key] for key in (
            "purchase_id", "source_id", "active_quantity", "active_amount_cap", "net_received",
            "current_cost", "ordered_open", "released_quantity", "released_amount")}}

    def _validate(self, connection, user, body, *, enforce_versions=True):
        origins = {item.purchase_id: item for item in body.origins}
        states = {}
        purchases = []
        for identifier, request in origins.items():
            purchase = self.effects.record(ReadProjection(connection), user, identifier)
            purchases.append(purchase)
            if enforce_versions:
                self.sourcing.procurement._version(purchase, request.version)
            state = self.effects.origin_state(connection, user, purchase)
            if state["effective"]["state"] != "active":
                raise ConflictError("原需求已终止，不能建立新分配。")
            if state["epoch"] != request.expected_epoch:
                raise ConflictError("原需求分配代际已变化，请保留输入并重新核对。")
            currency = state["effective"]["currency"]
            retained = number(request.retained_amount, "旧履约保留预算", currency=currency)
            if retained < Decimal(state["legacy_cost"]):
                raise ConflictError("保留金额低于原未绑定履约的已认可净成本。")
            if (state["legacy_posting_ids"] or state["legacy_order"]) and not request.retained_reason.strip():
                raise ConflictError("已有旧履约或整单时须明确保留金额及处置依据，不能按数量推价格。")
            states[identifier] = state
        self.sourcing.operations._same_scope(purchases)
        if body.version != body.origins[0].version:
            raise ConflictError("首个原需求版本与请求锚点版本不一致。")
        release_states = {}
        closed_ids = {line.close_order_id for line in body.releases if line.close_order_id}
        for line in body.releases:
            state = self.effects.allocation_state(connection, user, line.allocation_id)
            if state["purchase_id"] not in origins:
                raise ConflictError("释放份额必须属于本方案明确的原需求。")
            amount = number(line.amount, "释放金额", currency=state["currency"])
            if Decimal(line.quantity) > Decimal(state["remaining"]) or amount > exact_sum([Decimal(state["active_amount_cap"]), Decimal(state["current_cost"]).copy_negate()]):
                raise ConflictError("只能释放尚未履约份额，不能抹除真实收货或已认可净成本。")
            if Decimal(state["ordered_open"]) > 0 and not line.close_order_id:
                raise ConflictError("已下单份额须在本方案显式关闭并处置整单待交覆盖。")
            release_states[line.allocation_id] = state
        for identifier in closed_ids:
            heads = self.effects.rows(connection, user, ORDER_HEADS, "order_id", identifier)
            if len(heads) != 1 or any(row.get("issue_id") == heads[0]["issue_id"] for row in self.effects.rows(connection, user, ORDER_CLOSES, "order_id", identifier)):
                raise ConflictError("待关闭的本地批次订单不存在或已经关闭。")
            order = self.effects.raw(connection, user, ORDER_ISSUES, heads[0]["issue_id"])
            for order_line in order["lines"]:
                allocation_id = order_line["allocation_id"]
                release = next((item for item in body.releases if item.allocation_id == allocation_id and item.close_order_id == identifier), None)
                state = self.effects.allocation_state(connection, user, allocation_id)
                if not release or Decimal(release.quantity) != Decimal(state["ordered_open"]):
                    raise ConflictError("关闭订单须逐行明确释放全部未履约覆盖，不能留下另一条下单通道。")
        balances = []
        for identifier, state in states.items():
            request = origins[identifier]
            lines = [line for line in body.lines if line.purchase_id == identifier]
            releases = [line for line in body.releases if release_states[line.allocation_id]["purchase_id"] == identifier]
            new_q = exact_sum(Decimal(line.quantity) for line in lines)
            release_q = exact_sum(Decimal(line.quantity) for line in releases)
            new_caps = exact_sum(number(line.amount_cap, "分配金额上限", currency=state["effective"]["currency"]) for line in lines)
            release_caps = exact_sum(number(line.amount, "释放金额", currency=state["effective"]["currency"]) for line in releases)
            q_remaining = exact_sum([Decimal(state["balance"]["unallocated"]), release_q, new_q.copy_negate()])
            cap_remaining = exact_sum([Decimal(state["effective"]["budget"]), Decimal(request.retained_amount).copy_negate(),
                Decimal(state["balance"]["allocated_amount_cap"]).copy_negate(), release_caps, new_caps.copy_negate()])
            if min(q_remaining, cap_remaining) < 0:
                raise ConflictError("提议数量或金额超过原需求可分配余额，不能重复占用其他原需求预算。")
            legacy = state["legacy_order"]
            if legacy and legacy["adoption_state"] == "not_adopted":
                if request.adopt_issue_id != legacy["id"] or q_remaining != 0:
                    raise ConflictError("须明确接管准确当前旧订单，并把全部待交覆盖放入新份额；不能从未收货量自动新增订单。")
            elif request.adopt_issue_id:
                raise ConflictError("没有尚待接管的对应旧整单，不能伪造接管。")
            balances.append({"purchase_id": identifier, "unallocated": rendered(q_remaining), "unallocated_amount_cap": rendered(cap_remaining)})
        from hive.enterprise.procurement_settlement_base import SettlementBase
        from hive.enterprise.procurement_financial_floor import FinancialFloor

        finance = FinancialFloor(SettlementBase(self.store, self.materials))
        if finance.has_finance(connection, user, origins):
            caps = {(identifier, None): request.retained_amount for identifier, request in origins.items()}
            caps.update({(release_states[line.allocation_id]['purchase_id'], line.allocation_id):
                         exact_sum([Decimal(release_states[line.allocation_id]['active_amount_cap']), Decimal(line.amount).copy_negate()])
                         for line in body.releases})
            finance.evaluate(connection, user, origins, cap_overrides=caps)
        return states, balances, release_states

    def preview(self, user, request):
        body = request if isinstance(request, CreatePlan) else CreatePlan.model_validate(request)
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            ids = self._request_context(connection, user, body)
            states, balances, _ = self._validate(connection, user, body)
            return {"origins": list(states.values()), "balances": balances, "valid": True, "boundary": BOUNDARY}

    def _request_context(self, connection, user, body):
        refs = [(ALLOCATIONS, item.allocation_id) for item in body.releases]
        return self.effects.context(connection, user, origin_ids=[item.purchase_id for item in body.origins], fact_refs=refs)

    def create_plan(self, user, request):
        body = request if isinstance(request, CreatePlan) else CreatePlan.model_validate(request)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, command = self._command(connection, user, "plan_create", body.idempotency_key)
            ids = self._request_context(connection, user, body)
            replay = self._replay_command(connection, user, command, fingerprint)
            if replay:
                return replay
            origin_ids = [item.purchase_id for item in body.origins]
            records = self.effects.lock(connection, user, ids, set(origin_ids), origin_ids)
            states, _, releases = self._validate(connection, user, body)
            direct_ids = set().union(*(self._direct_origin_refs(state) for state in states.values()))
            direct_ids.update(state["source_id"] for state in releases.values())
            order_closures = []
            for close_id in {line.close_order_id for line in body.releases if line.close_order_id}:
                head = self.effects.rows(connection, user, ORDER_HEADS, "order_id", close_id)[0]
                issue = self.effects.raw(connection, user, ORDER_ISSUES, head["issue_id"])
                direct_ids.add(issue["source_id"])
                order_closures.append({"order_id": close_id, "issue_id": head["issue_id"], "source_id": issue["source_id"]})
            proposal = {"format_version": 1, "request": body.model_dump(), "origin_ids": origin_ids,
                "origins": [self._origin_basis(state) for state in states.values()],
                "releases": [self._release_basis(state) for state in releases.values()], "order_closures": order_closures,
                "reference_ids": sorted(direct_ids), "access_masks": [self.effects.mask(records[identifier]) for identifier in sorted(direct_ids)]}
            encoded = json.dumps(proposal, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if len(encoded) > 100000:
                raise ValueError("本次方案超过单记录容量，请按实际执行批次减少原需求和行数。")
            source = self._new_source(connection, user, records[origin_ids[0]], "procurement_allocation_plan",
                {"proposal": encoded, "reason": body.reason, "request_digest": fingerprint}, command_id)
            self._save_command(connection, user, source, command_id, fingerprint, "plan_create", RECORDS,
                               source["id"], origin_ids)
            return {"record": self._present(connection, user, source), "replayed": False}

    def apply_plan(self, user, source_id, request):
        body = request if isinstance(request, ApplyPlan) else ApplyPlan.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, command = self._command(connection, user, "plan_apply", body.idempotency_key)
            source = self.effects.record(ReadProjection(connection), user, source_id)
            self.effects.require_record_refs(connection, user, source)
            proposal = self.effects.decode(source["values"].get("proposal"))
            original = CreatePlan.model_validate(proposal["request"])
            origin_ids = [item.purchase_id for item in original.origins]
            ids = self.effects.context(connection, user, origin_ids=origin_ids, source_ids=[source_id])
            if body.material_id:
                self.materials.get_locked(ReadProjection(connection), user, body.material_id)
            replay = self._replay_command(connection, user, command, fingerprint)
            if replay:
                return replay
            records = self.effects.lock(connection, user, ids, {source_id, *origin_ids}, origin_ids)
            source = records[source_id]
            self.sourcing.procurement._version(source, body.version)
            if set(body.origin_versions) != set(origin_ids):
                raise ConflictError("应用方案须指定全部原需求版本。")
            for identifier in origin_ids:
                self.sourcing.procurement._version(records[identifier], body.origin_versions[identifier])
            self.sourcing._approved(connection, user, source, "procurement_allocation_plan")
            self._generated(connection, user, source)
            states, _, release_states = self._validate(connection, user, original, enforce_versions=False)
            if [self._origin_basis(state) for state in states.values()] != proposal["origins"]:
                raise ConflictError("原需求批准口径、资金、履约或分配代际已经变化，请重新生成方案。")
            if [self._release_basis(state) for state in release_states.values()] != proposal["releases"]:
                raise ConflictError("待释放份额的履约、成本或订单覆盖已变化，请重新核对审批。")
            for closed in proposal.get("order_closures", []):
                heads = self.effects.rows(connection, user, ORDER_HEADS, "order_id", closed["order_id"])
                if len(heads) != 1 or heads[0]["issue_id"] != closed["issue_id"]:
                    raise ConflictError("待关闭订单已出现新批准版本，请重新核对处置。")
            if self.effects.rows(connection, user, PLANS, "source_id", source_id):
                raise ConflictError("此批准方案已应用。")
            needs_material = any(item.adopt_issue_id for item in original.origins) or any(item.close_order_id for item in original.releases)
            material = self.sourcing._material(connection, user, source, body.material_id) if needs_material else None
            plan_id = stable_id(user.tenant_id, "procurement-allocation-application", source_id)
            lots = {}
            for lot in original.lots:
                identifier = stable_id(user.tenant_id, "procurement-lot", plan_id, lot.key)
                lots[lot.key] = self._create(connection, user, source, LOTS, identifier,
                    {"source_id": source_id, "plan_id": plan_id, "key": lot.key, "title": lot.title,
                     "origin_ids": sorted({line.purchase_id for line in original.lines if line.lot_key == lot.key})})
            allocations = []
            for line in original.lines:
                purchase = records[line.purchase_id]; state = states[line.purchase_id]
                identifier = stable_id(user.tenant_id, "procurement-allocation", plan_id, line.key)
                allocation = self._create(connection, user, source, ALLOCATIONS, identifier, {
                    "source_id": source_id, "plan_id": plan_id, "lot_id": lots[line.lot_key]["id"],
                    "line_key": line.key, "purchase_id": line.purchase_id, "quantity": rendered(Decimal(line.quantity)),
                    "amount_cap": rendered(Decimal(line.amount_cap)), "unit": state["effective"]["unit"],
                    "currency": state["effective"]["currency"], "item_label": line.item_label,
                    "original_owner_id": purchase["owner_id"], "origin_basis": self._origin_basis(state),
                    "origin_access": self.effects.mask(purchase),
                    "reference_ids": sorted(self._direct_origin_refs(state)),
                }); allocations.append(allocation["id"])
            for line in original.releases:
                allocation = release_states[line.allocation_id]
                self._create(connection, user, source, RELEASES, stable_id(user.tenant_id, "allocation-release", plan_id, line.allocation_id), {
                    "source_id": source_id, "plan_id": plan_id, "allocation_id": line.allocation_id,
                    "purchase_id": allocation["purchase_id"], "quantity": line.quantity, "amount": line.amount,
                    "close_order_id": line.close_order_id, "reason": original.reason})
            for order_id in sorted({line.close_order_id for line in original.releases if line.close_order_id}):
                current_issue_id = self.effects.rows(connection, user, ORDER_HEADS, "order_id", order_id)[0]["issue_id"]
                self._create(connection, user, source, ORDER_CLOSES, stable_id(user.tenant_id, "lot-order-close", order_id, current_issue_id), {
                    "source_id": source_id, "order_id": order_id, "issue_id": current_issue_id, "origin_ids": origin_ids, "reason": original.reason,
                    "material_id": material["id"], "material_sha256": material["sha256"],
                    "material_bytes": material["bytes"], "material_version": material["version"], "external_cancelled": False})
            for item in original.origins:
                state = states[item.purchase_id]
                if item.adopt_issue_id:
                    self._create(connection, user, source, ADOPTIONS, stable_id(user.tenant_id, "allocation-adoption", item.purchase_id), {
                        "source_id": source_id, "plan_id": plan_id, "purchase_id": item.purchase_id,
                        "adopt_issue_id": item.adopt_issue_id, "opening_posting_ids": state["legacy_posting_ids"],
                        "opening_net_received": state["balance"]["legacy_net_received"], "new_allocation_ids": [row for row in allocations],
                        "retained_amount": item.retained_amount, "reason": item.retained_reason,
                        "material_id": material["id"], "material_sha256": material["sha256"],
                        "material_bytes": material["bytes"], "material_version": material["version"], "external_cancelled": False})
                head = self.effects.head(connection, user, item.purchase_id)
                data = {"purchase_id": item.purchase_id, "source_id": source_id, "plan_id": plan_id,
                    "epoch": state["epoch"] + 1, "retained_amount": rendered(Decimal(item.retained_amount)),
                    "retained_reason": item.retained_reason,
                    "original_owner_id": head.get("original_owner_id", records[item.purchase_id]["owner_id"]) if head else records[item.purchase_id]["owner_id"]}
                if head:
                    self.store._update(connection, head, user, data, head["version"])
                else:
                    self._create(connection, user, source, ORIGIN_HEADS, stable_id(user.tenant_id, "allocation-head", item.purchase_id), data)
            plan = self._create(connection, user, source, PLANS, plan_id, {
                "source_id": source_id, "origin_ids": origin_ids, "allocation_ids": allocations,
                "lot_ids": [row["id"] for row in lots.values()], "reason": original.reason, "state": "applied",
                "source_access": self.effects.mask(source), "source_content": self.effects.content(source),
                "reference_ids": proposal["reference_ids"], "access_masks": proposal["access_masks"]})
            for identifier in sorted({source_id, *origin_ids}):
                record = records[identifier]
                records[identifier] = self.store._update(connection, record, user,
                    {"domain_locks": {**record.get("domain_locks", {}), "procurement_planning": True}}, record["version"])
                self.records._revision(connection, user, records[identifier], "procurement_planning_applied")
            self._save_command(connection, user, records[source_id], command_id, fingerprint, "plan_apply", PLANS,
                               plan_id, origin_ids, [*plan["lot_ids"]])
            return {"plan": self._view(plan), "record": self._present(connection, user, records[source_id]),
                    "summary": self._summary(connection, user, source_id), "replayed": False}

    def _resolve(self, connection, user, anchor):
        try:
            record = self.effects.record(ReadProjection(connection), user, anchor)
        except NotFoundError:
            record = None
        if record:
            if record["object_key"] == "purchase_request":
                return record, [record["id"]], "record"
            if record["object_key"] == "purchase_receipt":
                return record, [record["values"]["request_id"]], "record"
            for key in ("proposal", "order_data"):
                if record["values"].get(key):
                    payload = self.effects.decode(record["values"][key])
                    return record, payload["origin_ids"], "record"
            raise ValueError("该记录不是采购份额或批次来源。")
        for kind in (LOTS, ORDER_ISSUES, RECEIPT_BATCHES, RECEIPT_POSTS, PLANS, ALLOCATIONS):
            try:
                fact = self.effects.raw(connection, user, kind, anchor)
            except NotFoundError:
                continue
            source_id = fact.get("source_id", fact.get("order_source_id"))
            record = self.effects.record(ReadProjection(connection), user, source_id)
            origins = fact.get("origin_ids") or ([fact["purchase_id"]] if fact.get("purchase_id") else [])
            if not origins:
                payload = self.effects.decode(record["values"].get("proposal", record["values"].get("order_data")))
                origins = payload["origin_ids"]
            return record, origins, kind
        # Stable order chain IDs resolve through their current head.
        heads = self.effects.rows(connection, user, ORDER_HEADS, "order_id", anchor)
        if len(heads) == 1:
            return self._resolve(connection, user, heads[0]["issue_id"])
        raise NotFoundError("采购分配来源或执行批次不存在。")

    def _summary(self, connection, user, anchor):
        record, origin_ids, anchor_kind = self._resolve(connection, user, anchor)
        ids = self.effects.context(connection, user, origin_ids=origin_ids, source_ids=[record["id"]])
        self.effects.require_record_refs(connection, user, record)
        # Applied plan closures may involve more origins than the first anchor.
        purchases = [self.effects.record(ReadProjection(connection), user, identifier) for identifier in sorted(ids)
                     if self.effects.record(ReadProjection(connection), user, identifier).get("object_key") == "purchase_request"]
        origins = [self.effects.origin_state(connection, user, purchase) for purchase in purchases]
        writable_origins = {}
        for purchase in purchases:
            try:
                self.effects.record(ReadProjection(connection), user, purchase["id"], write=True)
                writable_origins[purchase["id"]] = True
            except AccessError:
                writable_origins[purchase["id"]] = False
        def can_write_origins(identifiers):
            return bool(identifiers) and all(writable_origins.get(identifier, False) for identifier in identifiers)
        can_create_plan = any(writable_origins.values())
        all_origin_ids = {item["id"] for item in origins}
        allocations = [row for origin in origins for row in self.effects.rows(connection, user, ALLOCATIONS, "purchase_id", origin["id"])]
        lot_ids = {row["lot_id"] for row in allocations}
        lots = []
        for lot_id in sorted(lot_ids):
            lot = self.effects.raw(connection, user, LOTS, lot_id)
            states = [self.effects.allocation_state(connection, user, row["id"]) for row in allocations if row["lot_id"] == lot_id]
            orders = self.effects.rows(connection, user, ORDER_ISSUES, "lot_id", lot_id)
            from hive.enterprise.procurement_lot_orders import ProcurementLotService
            lot_service = ProcurementLotService(self.store, self.materials)
            for order in orders:
                lot_service.check_issue(connection, user, order)
            heads = self.effects.rows(connection, user, ORDER_HEADS, "lot_id", lot_id)
            current = [next((order for order in orders if order["id"] == head["issue_id"]), None) for head in heads]
            current = [order for order in current if order is not None]
            order_views = []
            for order in orders:
                closed = lot_service._closed(connection, user, order)
                is_current = any(item["id"] == order["id"] for item in current)
                has_remaining = any(Decimal(state["remaining"]) > 0 for state in states
                                    if any(line["allocation_id"] == state["id"] for line in order["lines"]))
                order_writable = can_write_origins(order["origin_ids"])
                order_views.append({**self._view(order), "closed": closed, "state": "closed_local" if closed else "issued_local",
                    "actions": {"prepare_receipt": order_writable and is_current and not closed and has_remaining,
                                "revise_order": order_writable and is_current and not closed},
                    "action_reasons": {} if order_writable else {"prepare_receipt": "当前无权办理本订单涉及的全部原需求。",
                                                                "revise_order": "当前无权办理本订单涉及的全部原需求。"}})
            current_views = [row for row in order_views if any(item["id"] == row["id"] for item in current)]
            batches = self.effects.rows(connection, user, RECEIPT_BATCHES, "lot_id", lot_id)
            receipt_rows = []
            for batch in batches:
                rows = []
                bindings = self.effects.rows(connection, user, RECEIPT_BINDINGS, "batch_id", batch["id"])
                for line in batch.get("lines", []):
                    child = self.effects.record(ReadProjection(connection), user, line["receipt_id"])
                    matching = [binding for binding in bindings if binding["receipt_id"] == line["receipt_id"]
                                and binding["allocation_id"] == line["allocation_id"]
                                and binding["order_line_id"] == line["order_line_id"]]
                    if len(matching) > 1:
                        raise ConflictError("原验收存在多个批次登记绑定。")
                    rows.append({**line, "record": self._present(connection, user, child),
                                 "posting_id": matching[0]["posting_id"] if matching else None,
                                 "binding_id": matching[0]["id"] if matching else None})
                posted = bool(self.effects.rows(connection, user, RECEIPT_POSTS, "receipt_batch_id", batch["id"]))
                batch_writable = can_write_origins(batch["origin_ids"])
                postable = batch_writable and not posted
                reason = "" if batch_writable else "当前无权办理本批次涉及的全部原需求。"
                if postable and not any(order["id"] == batch["issue_id"] and not order["closed"] for order in current_views):
                    postable = False; reason = "订单当前版本已变化或本地关闭，请重新准备原验收。"
                if postable:
                    try:
                        for child in rows:
                            self.effects.record(ReadProjection(connection), user, child["receipt_id"], write=True)
                        from hive.enterprise.procurement_batch_receipts import ProcurementBatchReceiptService

                        ProcurementBatchReceiptService(self.store, self.materials).validate_postable(
                            connection, user, batch, require_domain=False)
                    except AccessError:
                        postable = False; reason = "当前无权办理全部原验收。"
                    except ValueError as error:
                        postable = False; reason = str(error)
                receipt_rows.append({**self._view(batch), "lines": rows, "posted": posted,
                    "actions": {"post": postable}, "action_reasons": {"post": reason} if reason else {}})
            caps = {}
            for state in states:
                caps.setdefault(state["currency"], []).append(Decimal(state["active_amount_cap"]))
            can_create_order = any(writable_origins.get(state["purchase_id"], False)
                                   and Decimal(state["available_to_order"]) > 0 for state in states)
            can_revise_order = any(order["actions"]["revise_order"] for order in current_views)
            lots.append({**self._view(lot), "state": "active", "allocations": [self._view(state) for state in states],
                "current_order": current_views[-1] if current_views else None, "current_orders": current_views,
                "orders": order_views, "receipts": receipt_rows,
                "returns": [self._view(row) for origin in lot["origin_ids"]
                    for row in self.effects.rows(connection, user, "enterprise_procurement_returns", "purchase_id", origin)
                    if row["posting_id"] in {binding["posting_id"] for state in states for binding in state["bindings"]}],
                "totals_by_currency": {currency: rendered(exact_sum(values)) for currency, values in caps.items()},
                "actions": {"create_order": can_create_order, "revise_order": can_revise_order},
                "action_reasons": {} if can_create_order else {"create_order": "没有可办理且有订单余量的原需求份额。"}})
        applied = self.effects.rows(connection, user, PLANS, "source_id", record["id"])
        can_apply = record["object_key"] == "procurement_allocation_plan" and record["status"] == "approved" and not record.get("active_process_id") and not applied
        can_issue = record["object_key"] == "procurement_lot_order_source" and record["status"] == "approved" and not record.get("active_process_id")
        if can_issue and self.effects.rows(connection, user, ORDER_ISSUES, "source_id", record["id"]):
            can_issue = False
        action_reasons = {}
        if can_apply:
            try:
                self.effects.record(ReadProjection(connection), user, record["id"], write=True)
                self.sourcing._approved(connection, user, record, "procurement_allocation_plan")
                self._generated(connection, user, record)
                proposal = self.effects.decode(record["values"].get("proposal"))
                body = CreatePlan.model_validate(proposal["request"])
                if not can_write_origins([item.purchase_id for item in body.origins]):
                    raise AccessError("当前无权办理本方案涉及的全部原需求。")
                current_states, _, _ = self._validate(connection, user, body, enforce_versions=False)
                if [self._origin_basis(state) for state in current_states.values()] != proposal["origins"]:
                    raise ConflictError("原需求资金、履约或分配代际已变化，须重新生成来源。")
            except AccessError:
                can_apply = False
                action_reasons["plan_apply"] = "当前没有本方案及原需求的办理权限。"
            except ValueError as error:
                can_apply = False
                action_reasons["plan_apply"] = str(error)
        if can_issue:
            try:
                self.effects.record(ReadProjection(connection), user, record["id"], write=True)
                self.sourcing._approved(connection, user, record, "procurement_lot_order_source")
                self._generated(connection, user, record)
                from hive.enterprise.procurement_lot_models import CreateLotOrder
                from hive.enterprise.procurement_lot_orders import ProcurementLotService
                order_service = ProcurementLotService(self.store, self.materials)
                data = order_service._decode(record)
                if not can_write_origins(data["origin_ids"]):
                    raise AccessError("当前无权办理本订单涉及的全部原需求。")
                lot = self.effects.raw(connection, user, LOTS, data["lot_id"])
                request = CreateLotOrder.model_validate({"version": lot["version"], "lot_id": lot["id"],
                    "lines": [{"allocation_id": line["allocation_id"], "quote_id": line["quote_id"]} for line in data["lines"]],
                    "selection_reason": record["values"]["selection_reason"], "single_source_reason": record["values"].get("single_source_reason", ""),
                    "previous_issue_id": data["previous_issue_id"], "idempotency_key": "summary-read-only"})
                current_data = order_service._build_data(connection, user, request, lot,
                    self.effects.rows(connection, user, ALLOCATIONS, "lot_id", lot["id"]), data["origin_ids"])
                if current_data != data:
                    raise ConflictError("份额、资金或报价已变化，请重新生成并审批订单。")
                if not record.get("material_ids"):
                    raise ConflictError("须先上传实际订单原件，再完成标准审批。")
                for material_id in record["material_ids"]:
                    self.sourcing._material(connection, user, record, material_id)
            except AccessError:
                can_issue = False
                action_reasons["lot_order_issue"] = "当前无权办理本来源及原需求。"
            except ValueError as error:
                can_issue = False
                action_reasons["lot_order_issue"] = str(error)
        return {"record": self._present(connection, user, record), "anchor": {"kind": anchor_kind, "id": anchor, "record_id": record["id"]},
            "plan": self._view(applied[0]) if applied else None, "origins": origins, "lots": lots,
            "applications": [self._view(row) for row in self.effects.rows(connection, user, PLANS) if set(row["origin_ids"]) & all_origin_ids],
            "releases": [self._view(row) for origin in origins for row in self.effects.rows(connection, user, RELEASES, "purchase_id", origin["id"])],
            "adoptions": [self._view(row) for origin in origins for row in self.effects.rows(connection, user, ADOPTIONS, "purchase_id", origin["id"])],
            "actions": {"plan_create": can_create_plan, "plan_apply": can_apply, "lot_order_issue": can_issue},
            "action_reasons": action_reasons, "visibility": "full", "boundary": BOUNDARY}

    def summary(self, user, anchor):
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            return self._summary(connection, user, anchor)

    def command_status(self, user, record_id, action, key):
        if action not in ACTIONS:
            raise ValueError("未知的批次采购命令。")
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            self._summary(connection, user, record_id)
            _, command = self._command(connection, user, action, key)
            if not command:
                return {"found": False, "status": "not_found", "result": None}
            result = self._replay_command(connection, user, command, anchor=record_id)
            return {**result, "found": True, "status": "completed", "result": result}


def install_procurement_planning_routes(app, store, principal, materials=None):
    service = ProcurementPlanningService(store, materials)
    prefix = "/api/enterprise/procurement-planning"

    @app.get(prefix + "/summary")
    def summary(anchor: str | None = Query(default=None), record_id: str | None = Query(default=None), user=Depends(principal)):
        if not (anchor or record_id):
            raise ValueError("需要明确原需求、来源或批次锚点。")
        return service.summary(user, anchor or record_id)

    @app.post(prefix + "/preview")
    def preview(body: CreatePlan, user=Depends(principal)):
        return service.preview(user, body)

    @app.post(prefix + "/plans")
    def create(body: CreatePlan, user=Depends(principal)):
        return service.create_plan(user, body)

    @app.post(prefix + "/plans/{source_id}/apply")
    def apply(source_id: str, body: ApplyPlan, user=Depends(principal)):
        return service.apply_plan(user, source_id, body)

    @app.get(prefix + "/command-status")
    def status(record_id: str, action: str, idempotency_key: str = Query(min_length=1, max_length=160), user=Depends(principal)):
        return service.command_status(user, record_id, action, idempotency_key)

    return service
