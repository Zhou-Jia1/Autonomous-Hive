"""Durable, owner-fenced manual-review waits, never an approval authority.

The process transaction registers an exact original intent. Runtime consumption
and wake-up are separate transactions: no model reservation or execution lease
is held while a human reviews. Events are a hint; a cyclic keyset scan repairs
missed/reordered notifications without a fixed total-watch ceiling.
"""
from copy import deepcopy
import time

from hive.enterprise.records import stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.tool_invocation import current_invocation, require_minted, input_digest
from hive.enterprise.tool_read_access import authority_mutation_guard, require_task_read
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, NotFoundError, utc_now

WATCHES = "enterprise_tool_review_watches"
PROTOCOL = "enterprise_tool_review_watch_v1"
OUTCOMES = {"completed": "committed", "rejected": "rejected", "cancelled": "needs_revision"}
STOPPED = {"paused", "cancelled", "completed", "failed"}


def _raw(store, c, kind, identifier, tenant_id):
    row = ReadProjection(c).execute(
        "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
        (kind, identifier, tenant_id)).fetchone()
    if row is None:
        raise NotFoundError("原人工审核依据不可用。")
    return store._document(row)


def register_review_wait(connection, store, user, process, source):
    """Called only after actual domain+intent commit, in that same transaction."""
    origin = process.get("execution_origin")
    if origin is None:
        return None
    invocation = require_minted(current_invocation(), store)
    from hive.enterprise.tool_intents import tool_execution_origin
    if (invocation.tool_name != "enterprise.review.submit" or origin.get("intent_action") != "review.submit"
            or tool_execution_origin(connection, store) != origin
            or any(origin.get(key) != getattr(invocation, field) for key, field in {
                "tenant_id": "tenant_id", "effective_user_id": "effective_user_id",
                "identity_version": "identity_version", "root_task_id": "root_task_id",
                "delegation_id": "delegation_id"}.items())):
        raise AccessError("人工审核等待缺少原始可信提交来源。")
    from hive.enterprise.tool_intents import EnterpriseToolIntents
    intent = EnterpriseToolIntents(store).get(connection, user, origin["intent_id"])
    if (not intent.get("committed") or intent.get("action") != "review.submit"
            or intent.get("origin") != origin or intent["outcome"].get("result_id") != process["id"]
            or intent["outcome"].get("source_id") != source["id"] or process.get("record_id") != source["id"]):
        raise ConflictError("等待不能先于实际人工流程及原意图提交。")
    identifier = stable_id(PROTOCOL, user.tenant_id, intent["id"], process["id"])
    previous = ReadProjection(connection).execute("SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
        (WATCHES, identifier, user.tenant_id)).fetchone()
    if previous:
        watch = store._get(ReadProjection(connection), WATCHES, identifier, user)
        if watch.get("origin") != origin or watch.get("process_id") != process["id"]:
            raise ConflictError("原人工审核等待不能更换首次提交来源。")
        return watch
    task = store._get(ReadProjection(connection), "tasks", invocation.task_id, user)
    root = store._get(ReadProjection(connection), "tasks", invocation.root_task_id, user)
    decision_kind = "contributions" if invocation.decision_kind == "contribution" else "decisions"
    decision = store._get(ReadProjection(connection), decision_kind, invocation.decision_id, user)
    operation = store._get(ReadProjection(connection), "operations", invocation.operation_id, user)
    from hive.enterprise.records import lock_key
    work, focus_id = (decision.get("work"), decision.get("focus_id")) if invocation.decision_kind == "contribution" else (None, None)
    lock_key(store, connection, stable_id(PROTOCOL, task["id"], task.get("lease_epoch", 0), work, focus_id))
    for row in ReadProjection(connection).execute("SELECT * FROM documents WHERE kind=? AND tenant_id=? AND task_id=?",
            (WATCHES, user.tenant_id, task["id"])):
        other = store._document(row)
        if (other.get("status") == "waiting_review" and other.get("wait_lease_epoch") == task.get("lease_epoch", 0)
                and other.get("delegation_id") == invocation.delegation_id
                and other.get("work") == work and other.get("focus_id") == focus_id):
            actual = _raw(store, connection, "enterprise_processes", other["process_id"], user.tenant_id)
            if actual["status"] not in OUTCOMES:
                raise ConflictError("此实际工作已提交人工审核，请等待原流程。")
    return store._create(connection, WATCHES, {
        "protocol": PROTOCOL, "root_task_id": invocation.root_task_id, "delegation_id": invocation.delegation_id,
        "owner_identity_version": invocation.identity_version, "delegation_epoch": invocation.delegation_epoch,
        "origin": deepcopy(origin), "intent_id": intent["id"], "process_id": process["id"],
        "source_id": source["id"], "operation_id": invocation.operation_id, "operation_key": invocation.operation_key,
        "mode": task["mode"], "work": work, "focus_id": focus_id,
        "root_goal_version": root.get("goal_version", 1), "wait_lease_epoch": task.get("lease_epoch", 0),
        "root_wait_lease_epoch": root.get("lease_epoch", 0), "step": operation.get("step", 0),
        "status": "waiting_review", "runtime_applied": False, "delivered": False,
        "registered_at": utc_now(), "last_process_status": process["status"],
    }, user, "private", task["id"], identifier)


def review_process_changed(connection, store, user, process):
    """A same-transaction signal, not a reverse call into task/lease mutation."""
    if process.get("execution_origin", {}).get("intent_action") != "review.submit":
        return
    store._event(connection, user, None, "enterprise.review.changed", {
        "process_id": process["id"], "status": process["status"], "version": process["version"]},
        scope="private", owner_id=process["owner_id"], source_kind="enterprise_processes", source_id=process["id"])


class EnterpriseReviewWaits:
    def __init__(self, store):
        self.store = store
        self._watch_cursor = ""
        self._event_cursor = 0

    def _task_watches(self, c, user, task_id):
        rows = list(ReadProjection(c).execute(
            "SELECT id FROM documents WHERE kind=? AND tenant_id=? AND task_id=? ORDER BY id",
            (WATCHES, user.tenant_id, task_id)))
        return [self.store._get(ReadProjection(c), WATCHES, row["id"], user) for row in rows]

    def _validate(self, c, user, watch, *, rebind=False):
        user = active_principal(self.store, c, user)
        access = require_task_read(self.store, c, user, watch["task_id"])
        if access is None:
            raise AccessError("人工审核等待的任务保护已变化。")
        task = self.store._get(ReadProjection(c), "tasks", watch["task_id"], user)
        root, delegation, origin = access["root"], access["delegation"], watch["origin"]
        if (watch.get("protocol") != PROTOCOL or watch["owner_id"] != user.user_id
                or watch.get("owner_identity_version") != user.identity_version
                or watch["delegation_id"] != delegation["id"] or watch["delegation_epoch"] != delegation["authority_epoch"]
                or watch["root_task_id"] != root["id"] or watch["mode"] != task["mode"]
                or watch["root_goal_version"] != root.get("goal_version", 1)
                or origin["task_goal_version"] != task.get("goal_version", 1)
                or origin["task_policy_version"] != task.get("policy_version", 1)
                or origin["root_policy_version"] != root.get("policy_version", 1)
                or (not rebind and (watch["wait_lease_epoch"] != task.get("lease_epoch", 0)
                    or watch["root_wait_lease_epoch"] != root.get("lease_epoch", 0)))):
            raise AccessError("人工审核等待的目标、身份或执行代际已变化。")
        from hive.enterprise.tool_intents import EnterpriseToolIntents
        intent = EnterpriseToolIntents(self.store).get(c, user, watch["intent_id"])
        process = self.store._get(ReadProjection(c), "enterprise_processes", watch["process_id"], user)
        from hive.enterprise.processes import ProcessService
        ProcessService(self.store, None)._access(ReadProjection(c), process, user)
        if (intent.get("action") != "review.submit" or not intent.get("committed")
                or intent.get("origin") != origin or process.get("execution_origin") != origin
                or intent["outcome"].get("source_id") != watch["source_id"]
                or intent["outcome"].get("result_id") != process["id"]
                or process.get("record_id") != watch["source_id"]):
            raise AccessError("人工审核等待的正式来源或原意图不一致。")
        return user, task, root, intent, process

    def _recover_operation(self, c, user, watch, intent, process):
        """Confirm the original key from a real committed process; never redispatch."""
        operation = self.store._get(ReadProjection(c), "operations", watch["operation_id"], user)
        origin = watch["origin"]
        if (operation.get("name") != "enterprise.review.submit" or operation["task_id"] != watch["task_id"]
                or operation.get("operation_key") != watch["operation_key"]
                or operation.get("input_digest") != origin["input_digest"]
                or input_digest(operation["name"], operation.get("arguments")) != origin["input_digest"]
                or operation.get("decision_id") != origin["decision_id"]
                or operation.get("lease_epoch") != origin["lease_epoch"]
                or operation.get("task_goal_version") != origin["task_goal_version"]
                or operation.get("policy_version") != origin["task_policy_version"]
                or operation.get("grant_id") != origin["grant_id"]
                or operation.get("step") != watch["step"]
                or operation.get("owner_identity_version") != user.identity_version):
            raise AccessError("原工具操作的同键来源已变化。")
        decision_kind = "contributions" if origin["decision_kind"] == "contribution" else "decisions"
        decision = self.store._get(ReadProjection(c), decision_kind, origin["decision_id"], user)
        value = decision.get("contribution" if decision_kind == "contributions" else "decision", {})
        if (decision["task_id"] != watch["task_id"] or decision["owner_id"] != user.user_id
                or decision.get("goal_version", 1) != origin["task_goal_version"]
                or decision.get("policy_version", 1) != origin["task_policy_version"]
                or value.get("action") != "tool" or value.get("tool") != operation["name"]
                or value.get("arguments") != operation.get("arguments")
                or (decision_kind == "contributions" and (decision.get("agent_id") != origin.get("agent_id")
                    or decision.get("work") != watch.get("work") or decision.get("focus_id") != watch.get("focus_id")))):
            raise AccessError("原审核操作的实际决策或贡献依据已变化。")
        if operation["status"] == "completed":
            return
        if operation["status"] not in {"started", "unknown", "failed"}:
            raise ConflictError("原工具操作不能由审核等待恢复。")
        from hive.enterprise.tool_adapters import RESULT_REFS
        ref_id = stable_id(user.tenant_id, watch["root_task_id"], watch["delegation_id"],
            operation["id"], "enterprise-result-ref-v1")
        selector = {"intent_id": intent["id"]}
        stored = ReadProjection(c).execute("SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (RESULT_REFS, ref_id, user.tenant_id)).fetchone()
        if stored:
            ref = self.store._get(ReadProjection(c), RESULT_REFS, ref_id, user)
            if ref.get("selector") != selector or ref.get("intent_id") != intent["id"]:
                raise ConflictError("原操作的结果引用不一致。")
        else:
            self.store._create(c, RESULT_REFS, {
                "protocol": "enterprise_tool_result_ref_v1", "tool_name": operation["name"],
                "root_task_id": watch["root_task_id"], "delegation_id": watch["delegation_id"],
                "owner_identity_version": user.identity_version, "selector": selector,
                "resources": deepcopy(intent["resources"]), "supplier_operation": intent["supplier_operation"],
                "intent_id": intent["id"], "status": OUTCOMES.get(process["status"], "waiting_review"),
                "origin": {key: value for key, value in origin.items() if key not in {"intent_id", "intent_action"}},
            }, user, "private", watch["root_task_id"], ref_id)
        reference = {"protocol": "enterprise_receipt_v1", "adapter": "supplier_governance_v1",
            "reference_id": ref_id, "status": OUTCOMES.get(process["status"], "waiting_review"), "protected": True}
        self.store._update(c, operation, user, {"status": "completed", "error": None,
            "execution_outcome": "confirmed_original_review_process", "receipt": {
                "enterprise_reference": reference, "operation_id": operation["id"],
                "summary": "原键人工审核提交已通过正式流程及原意图确认。"}}, operation["version"])

    def _settle(self, c, user, watch, *, update=None):
        user, task, root, intent, process = self._validate(c, user, watch)
        if task["status"] in STOPPED or root["status"] in STOPPED:
            return False
        recoverable_block = (not watch.get("runtime_applied") and task["status"] == "blocked"
            and task.get("blocked_reason") == "external_write")
        if task["status"] not in {"running", "waiting_review"} and not recoverable_block:
            return False
        if not watch.get("runtime_applied") and update is None:
            operation = self.store._get(ReadProjection(c), "operations", watch["operation_id"], user)
            if operation["status"] == "started":
                # Do not steal an admitted in-flight caller's task before its
                # adapter has returned/reconciled its protected result pointer.
                until = task.get("lease_until", 0)
                if watch["mode"] == "colony" and watch["origin"].get("agent_id"):
                    agent = _raw(self.store, c, "agents", watch["origin"]["agent_id"], user.tenant_id)
                    until = agent.get("lease_until", 0)
                if until > time.time():
                    return False
        self._recover_operation(c, user, watch, intent, process)
        outcome = OUTCOMES.get(process["status"], "waiting_review")
        changes = {"status": outcome, "last_process_status": process["status"]}
        if not watch.get("runtime_applied"):
            if watch["origin"]["decision_kind"] != "contribution":
                if task.get("step", 0) != watch["step"]:
                    raise ConflictError("原审核提交轮次已经变化。")
                task_changes = dict(update or {})
                task_changes.update(status="waiting_review" if outcome == "waiting_review" else "queued",
                    lease_until=0, step=watch["step"] + 1, next_run_at=time.time(),
                    error=None, blocked_reason=None, faults=0, review_wait_id=watch["id"])
                self.store._update(c, task, user, task_changes, task["version"])
            elif recoverable_block:
                self.store._update(c, task, user, {"status": "running", "error": None,
                    "blocked_reason": None, "lease_until": 0}, task["version"])
            changes.update(runtime_applied=True, applied_at=utc_now())
        elif outcome != "waiting_review" and not watch.get("delivered"):
            if task["status"] == "waiting_review":
                self.store._update(c, task, user, {"status": "running" if watch["origin"]["decision_kind"] == "contribution" else "queued",
                    "lease_until": 0, "next_run_at": time.time(), "error": None, "blocked_reason": None}, task["version"])
        if outcome != "waiting_review" and not watch.get("delivered"):
            changes.update(delivered=True, delivered_at=utc_now())
            self.store._event(c, user, task["id"], "task.review.ready", {
                "watch_id": watch["id"], "process_id": process["id"], "outcome": outcome,
                "work": watch.get("work"), "focus_id": watch.get("focus_id")})
        if any(watch.get(key) != value for key, value in changes.items()):
            self.store._update(c, watch, user, changes, watch["version"])
        return True

    def after_operation(self, user, task, operation_key, *, update=None):
        """Consume one trusted same-TX watch, preserving an uncertain original key."""
        with self.store._transaction() as c:
            authority_mutation_guard(self.store, c, user)
            user = active_principal(self.store, c, user)
            candidates = self._task_watches(c, user, task["id"])
            watch = next((row for row in candidates if row["operation_key"] == operation_key), None)
            if watch is None:
                return False
            if task.get("lease_epoch", 0) != watch["wait_lease_epoch"]:
                raise ConflictError("旧工蜂不能处理新代际审核等待。")
            return self._settle(c, user, watch, update=update)

    def recover_task(self, user, task_id):
        """Repair a durable submitted turn before a new claim changes its lease."""
        with self.store._transaction() as c:
            authority_mutation_guard(self.store, c, user)
            task = self.store._get(ReadProjection(c), "tasks", task_id, user)
            if not task.get("enterprise_delegation_id") or task["status"] != "running":
                return
            for watch in self._task_watches(c, user, task_id):
                if not watch.get("runtime_applied"):
                    self._settle(c, user, watch)

    def pending_focuses(self, user, task_id):
        with self.store._read_snapshot() as c:
            result = set()
            for watch in self._task_watches(c, user, task_id):
                if watch["status"] == "waiting_review":
                    self._validate(c, user, watch)
                    result.add((watch.get("work"), watch.get("focus_id")))
            return result

    def park_colony(self, user, task):
        with self.store._transaction() as c:
            authority_mutation_guard(self.store, c, user)
            current = self.store._get(c, "tasks", task["id"], user, write=True)
            pending = [row for row in self._task_watches(c, user, task["id"]) if row["status"] == "waiting_review"]
            if any(self._validate(c, user, watch)[4]["status"] in OUTCOMES for watch in pending):
                return
            # Local focus_load alone cannot see work leased by another Worker.
            for row in ReadProjection(c).execute("SELECT * FROM documents WHERE kind=? AND tenant_id=? AND "
                + self.store._json_text_field("mission_id") + "=?", ("agents", user.tenant_id, task["id"])):
                if self.store._document(row).get("lease_until", 0) > time.time():
                    return
            if (current["mode"] == "colony" and current["status"] == "running"
                    and current.get("lease_epoch", 0) == task.get("lease_epoch", 0) and pending):
                self.store._update(c, current, user, {"status": "waiting_review", "lease_until": 0}, current["version"])

    def prepare_resume(self, c, user, task_id):
        for watch in self._task_watches(c, user, task_id):
            if watch["status"] == "waiting_review":
                self._validate(c, user, watch, rebind=True)

    def resume_in_transaction(self, c, user, task_id):
        from hive.enterprise.tool_invocation import require_user_control
        require_user_control()
        for watch in self._task_watches(c, user, task_id):
            if watch["status"] != "waiting_review":
                continue
            _, task, root, _, _ = self._validate(c, user, watch, rebind=True)
            self.store._update(c, watch, user, {"wait_lease_epoch": task.get("lease_epoch", 0),
                "root_wait_lease_epoch": root.get("lease_epoch", 0)}, watch["version"])

    def resume(self, user, task_id):
        """An explicit authenticated resume may bind the new control lease only."""
        with self.store._transaction() as c:
            authority_mutation_guard(self.store, c, user)
            self.resume_in_transaction(c, user, task_id)

    def _one(self, tenant_id, owner_id, identifier):
        user = self.store.principal(owner_id)
        if user.tenant_id != tenant_id:
            raise AccessError("原审核等待的本人身份已变化。")
        with self.store._transaction() as c:
            authority_mutation_guard(self.store, c, user)
            watch = self.store._get(c, WATCHES, identifier, user, write=True)
            if watch.get("delivered"):
                return False
            return self._settle(c, user, watch)

    def tick(self, limit=100):
        if type(limit) is not int or not 1 <= limit <= 5000:
            raise ValueError("审核等待维护批次须为1至5000。")
        result = {"events": 0, "checked": 0, "settled": 0, "errors": 0}
        with self.store._read_snapshot() as c:
            events = list(c.execute("SELECT id,tenant_id,source_id,payload FROM events WHERE id>? AND "
                "source_kind=? ORDER BY id LIMIT ?", (self._event_cursor, "enterprise_processes", limit)))
            selected = {}
            for event in events:
                self._event_cursor = max(self._event_cursor, event["id"])
                result["events"] += 1
                for row in c.execute("SELECT tenant_id,owner_id,id FROM documents WHERE kind=? AND tenant_id=? AND "
                    + self.store._json_text_field("process_id") + "=?", (WATCHES, event["tenant_id"], event["source_id"])):
                    selected[(row["tenant_id"], row["id"])] = row
            rows = list(c.execute("SELECT tenant_id,owner_id,id FROM documents WHERE kind=? AND id>? ORDER BY id LIMIT ?",
                (WATCHES, self._watch_cursor, limit)))
            self._watch_cursor = rows[-1]["id"] if len(rows) == limit else ""
            for row in rows:
                selected[(row["tenant_id"], row["id"])] = row
        for row in selected.values():
            result["checked"] += 1
            try:
                result["settled"] += int(self._one(row["tenant_id"], row["owner_id"], row["id"]))
            except (AccessError, ConflictError, NotFoundError):
                result["errors"] += 1
        return result
