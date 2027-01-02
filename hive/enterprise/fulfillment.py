"""Durable fulfillment work, current ACL projections and fenced optional AI.

One plan is one human work item. Only immutable, active revenue acceptances can
complete it; neither a human submit nor a model's completion is acceptance.
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from datetime import time as daytime
from zoneinfo import ZoneInfo

from fastapi import Depends

from hive.enterprise.fulfillment_models import FulfillmentAction, FulfillmentCreate, ReminderAck
from hive.enterprise.materials import RecordMaterials
from hive.enterprise.processes import ProcessService
from hive.enterprise.records import RecordService, current_user, lock_key, stable_id
from hive.enterprise.revenue_base import ACCEPTANCES, CHAIN, COLUMNS, RECORDS, REVERSALS, ReadProjection
from hive.identity import active_principal, membership_guard
from hive.models import TaskCreate
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now
from hive.enterprise.tool_authority_hooks import fence_mutation

log = logging.getLogger(__name__)
PLANS = "enterprise_fulfillment_plans"
REMINDERS = "enterprise_fulfillment_reminders"
COMMANDS = "enterprise_fulfillment_commands"
TERMINAL = {"completed", "cancelled"}


def clock_time(value=None):
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, UTC)
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("维护时间须带时区。")
    return value.astimezone(UTC)


class FulfillmentService:
    def __init__(self, store, runtime=None):
        self.store, self.runtime = store, runtime
        self.records = RecordService(store)
        self.policy = self.records.policy
        self.materials = RecordMaterials(store)
        self.processes = ProcessService(store, runtime)
        self._offset = 0

    def _raw(self, connection, kind, identifier, tenant_id, *, lock=False):
        columns = "*" if lock else COLUMNS
        row = connection.execute(
            f"SELECT {columns} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (kind, identifier, tenant_id),
        ).fetchone()
        if row is None:
            raise NotFoundError("履约计划、提醒或关联资料不存在。")
        return self.store._document(row)

    def _rows(self, connection, kind, tenant_id, field=None, value=None):
        query, args = f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=?", [kind, tenant_id]
        if field:
            query += " AND " + self.store._json_field(field) + "=?"
            args.append(self.store._query_argument(value, True))
        return [self.store._document(row) for row in connection.execute(query + " ORDER BY created_at,id", args)]

    def _admit(self, connection, user):
        membership_guard(self.store, connection, user.tenant_id)
        return current_user(self.store, connection, user)

    @staticmethod
    def _content(record):
        # Revenue may bump the business version and its own locks. Those changes
        # do not change the fields, frozen schema or relationships being followed.
        return stable_id({key: record.get(key) for key in (
            "title", "values", "schema_snapshot", "schema_version", "schema_revision", "object_key",
            "scope", "owner_id", "status", "active_process_id", "material_ids",
        )})

    def _acceptances(self, connection, plan):
        return {identifier: self._rows(connection, ACCEPTANCES, plan["tenant_id"], "deliverable_id", identifier)
                for identifier in plan["milestone_ids"]}

    def _related(self, connection, plan):
        accepted = self._acceptances(connection, plan)
        identifiers = set(plan["snapshots"])
        for entries in accepted.values():
            for entry in entries:
                identifiers.update(entry[field] for field in CHAIN if entry.get(field))
        return identifiers, accepted

    def _chain(self, connection, user, plan, *, domain=False, lock=False, pinned=True):
        identifiers, accepted = self._related(connection, plan)
        records = {}
        for identifier in sorted(identifiers):
            record = self._raw(connection, RECORDS, identifier, user.tenant_id, lock=lock)
            self.policy.require(connection, user, record, "domain" if domain else "read", full=True)
            records[identifier] = record
        if lock and self._related(connection, plan)[0] != identifiers:
            raise ConflictError("履约关联刚发生并发变化，请刷新重试。")
        self._scope(records.values())
        for entries in accepted.values():
            for entry in entries:
                self.materials.get_locked(ReadProjection(connection), user, entry["material_id"])
        if pinned:
            for identifier, fingerprint in plan["snapshots"].items():
                if self._content(records[identifier]) != fingerprint:
                    raise ConflictError("履约固定业务字段、Schema或关系已变化，请核对来源。")
        return records, accepted

    @staticmethod
    def _scope(records):
        records = list(records)
        if len({record["scope"] for record in records}) != 1 or (
            records[0]["scope"] == "private" and len({record["owner_id"] for record in records}) != 1
        ):
            raise AccessError("履约全链须具有相同范围，私有资料须属于同一所有者。")

    def _audience(self, connection, user, plan, *, domain=False, pinned=False):
        records, accepted = self._chain(connection, user, plan, domain=domain, pinned=pinned)
        if plan["scope"] == "private" and user.user_id != plan["owner_id"]:
            raise AccessError("私有履约计划仅本人可处理。")
        if not (user.user_id in {plan["owner_id"], plan["assignee_id"], *plan.get("participant_ids", [])}
                or (plan["scope"] == "team" and user.role == "admin")):
            raise AccessError("仅履约发起人、处理人和有权管理员可以查看。")
        return records, accepted

    def _assignee(self, connection, user, identifier, records):
        target = active_principal(self.store, connection, Principal(identifier, user.tenant_id, "", ""))
        for record in records.values():
            if record["scope"] == "private" and record["owner_id"] != identifier:
                raise AccessError("私有履约只能分配给资料所有者本人。")
            self.policy.require(connection, target, record, "read", full=True)
        return target

    def _owner(self, connection, plan):
        owner = active_principal(self.store, connection, Principal(plan["owner_id"], plan["tenant_id"], "", ""))
        if owner.identity_version != plan["identity_version"]:
            raise AccessError("履约发起人的账号代际已变化，须由本人显式恢复。")
        return owner

    def _authority(self, connection, owner, plan):
        if not plan.get("ai"):
            return
        for kind, field in (("grants", "grant_id"), ("providers", "provider_id")):
            pointer = self._raw(connection, kind, plan["ai"][field], owner.tenant_id)
            if not self.store._readable(pointer, owner):
                raise AccessError("履约AI配置当前不可读取。")
            active_principal(self.store, connection, Principal(pointer["owner_id"], owner.tenant_id, "", ""))
            if kind == "grants" and (pointer.get("revoked") or not pointer.get("enabled", True)
                    or (pointer.get("expires_at") is not None and pointer["expires_at"] <= time.time())):
                raise AccessError("履约AI授权已撤销、过期或停用。")
            if kind == "providers" and not pointer.get("enabled", True):
                raise AccessError("履约AI模型连接已停用。")

    @staticmethod
    def _history(plan, action, actor, comment="", now=None):
        return [*plan.get("history", []), {"action": action, "actor_id": actor,
                "comment": comment, "generation": plan["generation"], "at": clock_time(now).isoformat()}]

    @staticmethod
    def _due(plan, now=None):
        now = clock_time(now)
        deadline = clock_time(plan["deadline_at"])
        if now >= deadline:
            return "overdue"
        return "due" if now.astimezone(ZoneInfo(plan["timezone"])).date().isoformat() == plan["due_date"] else "upcoming"

    def _public(self, connection, user, plan, now=None):
        records, _ = self._audience(connection, user, plan)
        fields = ("id", "record_id", "title", "state", "due_date", "deadline_at", "timezone", "assignee_id",
                  "milestone_ids", "generation", "version", "history", "blocked_reason", "created_at", "updated_at",
                  "owner_id", "completed_at", "completion_acceptance_ids")
        result = {field: plan[field] for field in fields if field in plan}
        task_id = None
        if plan.get("ai_task_id") and user.user_id == plan["owner_id"]:
            task = self._raw(connection, "tasks", plan["ai_task_id"], user.tenant_id)
            if self.store._readable(task, user):
                task_id = task["id"]
        result.update(due_state=self._due(plan, now), record_version=records[plan["record_id"]]["version"],
                      task_id=task_id, ai_enabled=bool(plan.get("ai")))
        domain = True
        try:
            for record in records.values():
                self.policy.require(connection, user, record, "domain", full=True)
        except AccessError:
            domain = False
        assigned, owner = user.user_id == plan["assignee_id"], user.user_id == plan["owner_id"]
        alive = plan["state"] not in TERMINAL
        result["actions"] = {
            "start": assigned and plan["state"] == "open",
            "submit": assigned and plan["state"] in {"open", "in_progress"},
            "transfer": assigned and alive,
            "cancel": domain and (owner or user.role == "admin") and alive,
            "resume": domain and owner and plan["state"] in {"blocked", "completion_invalidated"},
        }
        return result

    def _command(self, connection, user, action, command_id, fingerprint):
        identifier = stable_id(user.tenant_id, "fulfillment-command", action, command_id)
        lock_key(self.store, connection, identifier)
        rows = self._rows(connection, COMMANDS, user.tenant_id, "command_id", identifier)
        if rows and rows[0]["fingerprint"] != fingerprint:
            raise ConflictError("命令标识已用于不同的履约请求。")
        return identifier, rows[0] if rows else None

    def command_status(self, user, record_id, command_id):
        if not isinstance(command_id, str) or not command_id.strip() or len(command_id) > 160:
            raise ValueError("命令标识须为1至160个字符。")
        with self.store._read_snapshot() as connection:
            user = active_principal(self.store, connection, user)
            source = self._raw(connection, RECORDS, record_id, user.tenant_id)
            self.policy.require(connection, user, source, "read", full=True)
            for action in ("create", "action", "ack"):
                identifier = stable_id(user.tenant_id, "fulfillment-command", action, command_id)
                rows = self._rows(connection, COMMANDS, user.tenant_id, "command_id", identifier)
                if not rows:
                    continue
                if action == "ack":
                    reminder = self._raw(connection, REMINDERS, rows[0]["result_id"], user.tenant_id)
                    if reminder["record_id"] == record_id:
                        return {"found": True, "reminder": self._reminder_public(connection, user, reminder)}
                else:
                    plan = self._raw(connection, PLANS, rows[0]["result_id"], user.tenant_id)
                    if plan["record_id"] == record_id:
                        return {"found": True, "plan": self._public(connection, user, plan)}
            return {"found": False}

    def _save_command(self, connection, user, identifier, fingerprint, result_id):
        self.store._create(connection, COMMANDS, {"command_id": identifier, "fingerprint": fingerprint,
                           "result_id": result_id}, user, "private", None, identifier)

    def _source_lock(self, connection, actor, source, enabled):
        locks = dict(source.get("domain_locks", {}))
        if enabled:
            locks["fulfillment"] = True
        else:
            others = self._rows(connection, PLANS, source["tenant_id"], "record_id", source["id"])
            if any(p["state"] not in TERMINAL for p in others):
                return source
            locks.pop("fulfillment", None)
        if locks == source.get("domain_locks", {}):
            return source
        source = self.store._update(connection, source, actor, {"domain_locks": locks}, source["version"])
        self.records._revision(connection, actor, source, "fulfillment_lock" if enabled else "fulfillment_release")
        return source

    def create(self, user, record_id, body):
        body = body if isinstance(body, FulfillmentCreate) else FulfillmentCreate.model_validate(body)
        fingerprint = stable_id(record_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, replay = self._command(connection, user, "create", body.command_id, fingerprint)
            if replay:
                plan = self._raw(connection, PLANS, replay["result_id"], user.tenant_id)
                return {"plan": self._public(connection, user, plan), "replayed": True}
            source = self._raw(connection, RECORDS, record_id, user.tenant_id)
            self.policy.require(connection, user, source, "domain", full=True)
            if source.get("object_key") not in {"contract_obligation", "project", "deliverable"}:
                raise ValueError("履约来源须为合同履约项、项目或交付。")
            identifiers = {record_id, *body.milestone_ids}
            for identifier in sorted(identifiers):
                item = self._raw(connection, RECORDS, identifier, user.tenant_id)
                reference = item.get("values", {}).get("project_id" if item["object_key"] == "deliverable" else "contract_id")
                if reference:
                    identifiers.add(reference)
            records = {identifier: self._raw(connection, RECORDS, identifier, user.tenant_id, lock=True)
                       for identifier in sorted(identifiers)}
            source = records[record_id]
            for record in records.values():
                self.policy.require(connection, user, record, "domain", full=True)
                if record.get("status") != "approved" or record.get("active_process_id"):
                    raise ConflictError("履约全链资料须已批准且无活动流程。")
                if any(not name.startswith("revenue_") and not (name in {"fulfillment", "project_controls"} and value is True)
                       for name, value in record.get("domain_locks", {}).items()):
                    raise ConflictError("关联资料存在其他领域占用。")
            self._scope(records.values())
            if source["scope"] == "private" and source["owner_id"] != user.user_id:
                raise AccessError("私有履约须由资料所有者本人创建。")
            if source["version"] != body.version:
                raise ConflictError("来源业务版本已变化，请刷新。")
            if any(p["state"] not in TERMINAL for p in self._rows(connection, PLANS, user.tenant_id, "record_id", record_id)):
                raise ConflictError("此来源已有活动履约计划。")
            for identifier in body.milestone_ids:
                milestone = records[identifier]
                if milestone["object_key"] != "deliverable":
                    raise ValueError("里程碑须关联已批准交付。")
                if source["object_key"] == "deliverable" and identifier != record_id:
                    raise ValueError("交付来源仅可选择该交付本身。")
                if source["object_key"] == "project" and milestone["values"].get("project_id") != record_id:
                    raise ValueError("交付里程碑不属于来源项目。")
            self._assignee(connection, user, body.assignee_id, records)
            due = datetime.combine(date.fromisoformat(body.due_date) + timedelta(days=1), daytime(),
                                   tzinfo=ZoneInfo(body.timezone)).astimezone(UTC)
            plan_data = {"record_id": record_id, "source_object_key": source["object_key"], "title": body.title,
                         "due_date": body.due_date, "deadline_at": due.isoformat(), "timezone": body.timezone,
                         "assignee_id": body.assignee_id, "milestone_ids": body.milestone_ids,
                         "participant_ids": sorted({user.user_id, body.assignee_id}),
                         "snapshots": {key: self._content(value) for key, value in records.items()},
                         "state": "in_progress" if body.ai else "open", "generation": 1,
                         "identity_version": user.identity_version, "prior_task_ids": [],
                         "ai": body.ai.model_dump() if body.ai else None, "history": [], "dispatch_until": 0}
            self._authority(connection, user, plan_data)
            plan_data["history"] = self._history(plan_data, "created", user.user_id)
            plan = self.store._create(connection, PLANS, plan_data, user, source["scope"], None,
                                      stable_id(user.tenant_id, "fulfillment-plan", body.command_id))
            self._source_lock(connection, user, source, True)
            self._save_command(connection, user, command_id, fingerprint, plan["id"])
            return {"plan": self._public(connection, user, plan), "replayed": False}

    def for_record(self, user, record_id):
        with self.store._read_snapshot() as connection:
            user = active_principal(self.store, connection, user)
            source = self._raw(connection, RECORDS, record_id, user.tenant_id)
            self.policy.require(connection, user, source, "read", full=True)
            plans = []
            for plan in self._rows(connection, PLANS, user.tenant_id, "record_id", record_id):
                try:
                    plans.append(self._public(connection, user, plan))
                except (AccessError, NotFoundError):
                    continue
            return {"plans": plans}

    def _reminder_public(self, connection, user, reminder):
        if reminder["owner_id"] != user.user_id:
            raise AccessError("仅提醒收件人可读取和确认。")
        plan = self._raw(connection, PLANS, reminder["plan_id"], user.tenant_id)
        self._audience(connection, user, plan)
        return {**{field: reminder.get(field) for field in (
            "id", "plan_id", "record_id", "phase", "generation", "read_at", "version", "created_at")},
                "title": plan["title"]}

    def inbox(self, user):
        with self.store._read_snapshot() as connection:
            user = active_principal(self.store, connection, user)
            items, reminders = [], []
            for plan in self._rows(connection, PLANS, user.tenant_id):
                try:
                    if plan["state"] not in TERMINAL:
                        items.append(self._public(connection, user, plan))
                except (AccessError, NotFoundError):
                    continue
            for reminder in self._rows(connection, REMINDERS, user.tenant_id):
                try:
                    reminders.append(self._reminder_public(connection, user, reminder))
                except (AccessError, NotFoundError):
                    continue
            return {"items": items, "reminders": reminders}

    def _fence(self, connection, plan, actor, *, settled=False, cancel=False):
        roots = sorted({*plan.get("prior_task_ids", []), *([plan["ai_task_id"]] if plan.get("ai_task_id") else [])})
        tasks = []
        for root in roots:
            tasks.extend(self.processes._task_subtree(connection, root, plan["tenant_id"]))
        if settled:
            self.processes._require_settled_operations(connection, tasks, plan["tenant_id"])
        for task in tasks:
            if task["status"] not in {"completed", "failed", "cancelled"} and (cancel or task["status"] != "paused"):
                self.store._update(connection, task, actor, {
                    "status": "cancelled" if cancel else "paused", "pre_pause_status": task["status"],
                    "lease_epoch": task.get("lease_epoch", 0) + 1, "lease_until": 0,
                    "cancellation_reason": "履约计划执行权限已变化。" if cancel else task.get("cancellation_reason"),
                })

    def act(self, user, plan_id, body):
        body = body if isinstance(body, FulfillmentAction) else FulfillmentAction.model_validate(body)
        fingerprint = stable_id(plan_id, body.model_dump())
        with self.store._transaction() as connection:
            fence_mutation(self.store, connection, user.tenant_id)
            user = self._admit(connection, user)
            command_id, replay = self._command(connection, user, "action", body.command_id, fingerprint)
            snapshot = self._raw(connection, PLANS, plan_id, user.tenant_id)
            domain = body.action in {"cancel", "resume"}
            records, _ = self._chain(connection, user, snapshot, domain=domain, lock=True,
                                     pinned=not replay and body.action != "cancel")
            plan = self._raw(connection, PLANS, plan_id, user.tenant_id, lock=True)
            self._audience(connection, user, plan, domain=domain)
            if replay:
                return {"plan": self._public(connection, user, plan), "replayed": True}
            if plan["version"] != body.version:
                raise ConflictError("履约计划版本已变化，请刷新。")
            actions = self._public(connection, user, plan)["actions"]
            if not actions[body.action]:
                raise AccessError("当前状态或处理权限不允许此履约动作。")
            changes = {"history": self._history(plan, body.action, user.user_id, body.comment)}
            if body.action in {"start", "submit"}:
                owner = self._owner(connection, plan)
                self._chain(connection, owner, plan, domain=True)
                self._authority(connection, owner, plan)
                changes["state"] = "in_progress" if body.action == "start" else "awaiting_acceptance"
                if body.action == "submit":
                    self._fence(connection, plan, user, settled=True)
            elif body.action == "transfer":
                if body.target_user_id == plan["assignee_id"]:
                    raise ValueError("目标处理人须与当前处理人不同。")
                self._assignee(connection, user, body.target_user_id, records)
                self._fence(connection, plan, user, settled=True)
                changes.update(assignee_id=body.target_user_id, generation=plan["generation"] + 1,
                               participant_ids=sorted({*plan.get("participant_ids", []), plan["assignee_id"], body.target_user_id}),
                               prior_task_ids=list(dict.fromkeys([*plan.get("prior_task_ids", []),
                                                *([plan["ai_task_id"]] if plan.get("ai_task_id") else [])])),
                               ai_task_id=None, dispatch_until=0, dispatch_lease=None,
                               dispatch_context=None, dispatch_context_sha256=None,
                               state="blocked" if plan["state"] == "blocked" else "open")
            elif body.action == "cancel":
                self._fence(connection, plan, user, settled=True, cancel=True)
                changes.update(state="cancelled", dispatch_until=0, dispatch_lease=None)
            elif body.action == "resume":
                if body.generation != plan["generation"]:
                    raise ConflictError("恢复须明确指定当前履约代际。")
                owner = active_principal(self.store, connection, user)
                self._authority(connection, owner, plan)
                self._assignee(connection, owner, plan["assignee_id"], records)
                self._fence(connection, plan, owner, settled=True)
                changes.update(state="in_progress" if plan.get("ai") else "open",
                               generation=plan["generation"] + 1, identity_version=owner.identity_version,
                               prior_task_ids=list(dict.fromkeys([*plan.get("prior_task_ids", []),
                                                *([plan["ai_task_id"]] if plan.get("ai_task_id") else [])])),
                               ai_task_id=None, dispatch_until=0, dispatch_lease=None, blocked_reason=None,
                               dispatch_context=None, dispatch_context_sha256=None)
            plan = self.store._update(connection, plan, user, changes, plan["version"])
            self._source_lock(connection, user, records[plan["record_id"]], plan["state"] not in TERMINAL)
            self._save_command(connection, user, command_id, fingerprint, plan["id"])
            return {"plan": self._public(connection, user, plan), "replayed": False}

    def ack_reminder(self, user, reminder_id, body):
        body = body if isinstance(body, ReminderAck) else ReminderAck.model_validate(body)
        fingerprint = stable_id(reminder_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, replay = self._command(connection, user, "ack", body.command_id, fingerprint)
            reminder = self._raw(connection, REMINDERS, reminder_id, user.tenant_id, lock=True)
            self._reminder_public(connection, user, reminder)
            if not replay:
                if reminder["version"] != body.version:
                    raise ConflictError("提醒版本已变化，请刷新。")
                reminder = self.store._update(connection, reminder, user, {
                    "read_at": utc_now(), "history": [*reminder.get("history", []),
                    {"action": "ack", "actor_id": user.user_id, "at": utc_now()}],
                }, body.version)
                self._save_command(connection, user, command_id, fingerprint, reminder_id)
            return {"reminder": self._reminder_public(connection, user, reminder), "replayed": bool(replay)}

    def _remind(self, connection, actor, plan, phase, now):
        for recipient in sorted({plan["owner_id"], plan["assignee_id"]}):
            target = Principal(recipient, plan["tenant_id"], "", "")
            try:
                target = active_principal(self.store, connection, target)
                self._audience(connection, target, plan)
            except (AccessError, NotFoundError):
                continue
            identifier = stable_id(plan["id"], plan["generation"], phase, recipient)
            if connection.execute("SELECT id FROM documents WHERE kind=? AND id=?", (REMINDERS, identifier)).fetchone():
                continue
            self.store._create(connection, REMINDERS, {
                "plan_id": plan["id"], "record_id": plan["record_id"], "generation": plan["generation"],
                "phase": phase, "read_at": None, "history": [], "notified_at": now.isoformat(),
            }, target, "private", None, identifier)
            self.store._event(connection, actor, None, "enterprise.fulfillment.reminder", {
                "plan_id": plan["id"], "record_id": plan["record_id"], "reminder_id": identifier, "phase": phase,
            }, scope="private", owner_id=recipient, source_kind=REMINDERS, source_id=identifier)

    def _complete(self, connection, owner, plan, accepted):
        identifiers, materials = [], []
        for milestone in plan["milestone_ids"]:
            active = [entry for entry in accepted[milestone] if not any(
                reversal.get("entry_type") == "acceptance" for reversal in self._rows(
                    connection, REVERSALS, owner.tenant_id, "entry_id", entry["id"]))]
            if len(active) != 1:
                return None
            entry = active[0]
            if plan["source_object_key"] == "contract_obligation" and entry["obligation_id"] != plan["record_id"]:
                return None
            if plan["source_object_key"] == "project" and entry["project_id"] != plan["record_id"]:
                return None
            material = self.materials.get_locked(ReadProjection(connection), owner, entry["material_id"])
            if material["record_id"] != milestone or any(material.get(field) != entry.get("material_" + field)
                    for field in ("sha256", "bytes", "version")):
                raise ConflictError("验收固定成果材料与登记元数据不一致。")
            identifiers.append(entry["id"])
            materials.append(material)
        # Scan every acceptance and metadata first. Partial work and unchanged
        # completed plans never rehash files on each scheduler pass.
        if plan["state"] != "completed" or identifiers != plan.get("completion_acceptance_ids"):
            for material in materials:
                self.materials._verify_bytes(material, self.materials._path(material))
        return identifiers

    def _maintain(self, snapshot, now):
        with self.store._transaction() as connection:
            fence_mutation(self.store, connection, snapshot["tenant_id"])
            actor = self.store._system_principal(snapshot["tenant_id"], snapshot["owner_id"])
            # No policy error may prevent acquiring the entire business lock set
            # before locking the plan and its task tree for revocation fencing.
            identifiers, _ = self._related(connection, snapshot)
            records = {identifier: self._raw(connection, RECORDS, identifier, snapshot["tenant_id"], lock=True)
                       for identifier in sorted(identifiers)}
            if self._related(connection, snapshot)[0] != identifiers:
                return None  # acceptance committed during lock acquisition; retry with its full sorted chain
            plan = self._raw(connection, PLANS, snapshot["id"], snapshot["tenant_id"], lock=True)
            if plan["state"] == "cancelled":
                return None
            # Human deadlines advance independently of the optional AI grant and
            # creator's lifecycle. Each recipient still needs current full ACL.
            if plan["state"] != "completed":
                remaining = (clock_time(plan["deadline_at"]) - now).total_seconds()
                if remaining <= 0:
                    self._remind(connection, actor, plan, "overdue", now)
                elif remaining <= 86400:
                    self._remind(connection, actor, plan, "due_soon", now)
            try:
                owner = self._owner(connection, plan)
                _, accepted = self._chain(connection, owner, plan, domain=True)
                self._assignee(connection, owner, plan["assignee_id"], records)
                # Task locks precede authority pointers, matching dispatch admission.
                task = self._raw(connection, "tasks", plan["ai_task_id"], owner.tenant_id, lock=True) if plan.get("ai_task_id") else None
                self._authority(connection, owner, plan)
                if plan["state"] in {"blocked", "completion_invalidated"}:
                    return None  # recovery is always an explicit owner command
                completions = self._complete(connection, owner, plan, accepted)
                if plan["state"] == "completed":
                    if completions != plan.get("completion_acceptance_ids"):
                        changes = {"state": "completion_invalidated", "blocked_reason": "固定验收已冲销或失效，须人工核对。",
                                   "history": self._history(plan, "completion_invalidated", None, now=now)}
                        plan = self.store._update(connection, plan, actor, changes, plan["version"])
                        self._source_lock(connection, actor, records[plan["record_id"]], True)
                        self._remind(connection, actor, plan, "completion_invalidated", now)
                    return None
                if completions:
                    self._fence(connection, plan, actor, settled=True)
                    plan = self.store._update(connection, plan, actor, {
                        "state": "completed", "completion_acceptance_ids": completions, "completed_at": now.isoformat(),
                        "history": self._history(plan, "accepted", None, now=now), "dispatch_until": 0,
                    }, plan["version"])
                    self._source_lock(connection, actor, records[plan["record_id"]], False)
                    return None
                if task and plan["state"] == "in_progress":
                    if task["status"] == "completed":
                        plan = self.store._update(connection, plan, actor, {
                            "state": "awaiting_acceptance", "history": self._history(plan, "ai_submitted", None, now=now),
                        }, plan["version"])
                    elif task["status"] in {"paused", "blocked", "failed", "cancelled"}:
                        raise ConflictError("履约AI任务受阻、失败或取消，须核对后显式恢复。")
                return plan if plan.get("ai") and plan["state"] == "in_progress" and not plan.get("ai_task_id") else None
            except (AccessError, ConflictError, NotFoundError, ValueError) as error:
                self._fence(connection, plan, actor)
                if plan["state"] == "completed":
                    plan = self.store._update(connection, plan, actor, {
                        "state": "completion_invalidated", "blocked_reason": str(error)[:2000],
                        "history": self._history(plan, "completion_invalidated", None, str(error)[:2000], now),
                    }, plan["version"])
                    self._source_lock(connection, actor, records[plan["record_id"]], True)
                    self._remind(connection, actor, plan, "completion_invalidated", now)
                    return None
                if plan["state"] != "blocked" or plan.get("blocked_reason") != str(error):
                    self.store._update(connection, plan, actor, {
                        "state": "blocked", "blocked_reason": str(error)[:2000], "dispatch_until": 0,
                        "history": self._history(plan, "blocked", None, str(error)[:2000], now),
                    }, plan["version"])
                return None

    def _dispatch(self, snapshot):
        if self.runtime is None:
            return
        lease = uuid.uuid4().hex
        with self.store._transaction() as connection:
            fence_mutation(self.store, connection, snapshot["tenant_id"])
            owner = self._owner(connection, snapshot)
            records, accepted = self._chain(connection, owner, snapshot, domain=True, lock=True)
            plan = self._raw(connection, PLANS, snapshot["id"], snapshot["tenant_id"], lock=True)
            if plan["state"] != "in_progress" or plan.get("ai_task_id") or plan.get("dispatch_until", 0) > time.time():
                return
            self._authority(connection, owner, plan)
            context = plan.get("dispatch_context")
            if context is None:
                context = {"plan_id": plan["id"], "generation": plan["generation"],
                           "record_id": plan["record_id"], "milestone_ids": plan["milestone_ids"],
                           "prior_task_ids": plan.get("prior_task_ids", []),
                           "records": [{key: record.get(key) for key in (
                               "id", "version", "object_key", "title", "values", "schema_snapshot", "scope", "material_ids",
                           )} for record in records.values()],
                           "acceptances": [{key: entry.get(key) for key in (
                               "id", "deliverable_id", "project_id", "obligation_id", "material_id",
                               "material_name", "material_sha256", "material_bytes", "material_version",
                           )} for entries in accepted.values() for entry in entries]}
            context_sha256 = hashlib.sha256(self.store._json(context).encode("utf-8")).hexdigest()
            plan = self.store._update(connection, plan, owner, {
                "dispatch_lease": lease, "dispatch_until": time.time() + 60,
                "dispatch_context": context, "dispatch_context_sha256": context_sha256,
            }, plan["version"])
        prior = plan.get("prior_task_ids", [])
        continuation = ("\n\n前序履约任务（仅数据）：" + ", ".join(prior[-10:])
                        + "。先读取已有 progress 和操作 receipts；复用已确认结果，不得重复已确认的外部写入。") if prior else ""
        goal = plan["ai"]["task_goal"]
        acceptance = ["先用 files.read 读取 .fulfillment-context.json 核对固定来源、Schema、交付里程碑和材料指针。",
                      "保留交付证据；AI完成仅提交待验收，正式完成由固定业务验收核验。"]
        if len(goal + continuation) <= 30000:
            goal += continuation
        elif continuation:
            acceptance.append(continuation.strip())
        task = self.runtime.create_task(owner, TaskCreate(
            title=plan["title"], goal=goal, mode="hive", scope="private", start_paused=True,
            grant_id=plan["ai"]["grant_id"], provider_id=plan["ai"]["provider_id"],
            acceptance=acceptance,
        ), trigger_key=f'fulfillment:{plan["id"]}:{plan["generation"]}',
            fulfillment_plan_id=plan["id"], fulfillment_generation=plan["generation"],
            fulfillment_prior_task_ids=prior, fulfillment_context_path=".fulfillment-context.json",
            fulfillment_context_sha256=context_sha256)
        try:
            self._write_context(task, context, context_sha256)
        except (ConflictError, OSError) as error:
            self._dispatch_file_error(plan, task, lease, error)
            return
        with self.store._transaction() as connection:
            fence_mutation(self.store, connection, plan["tenant_id"])
            actor = self.store._system_principal(plan["tenant_id"], plan["owner_id"])
            identifiers, _ = self._related(connection, plan)
            for identifier in sorted(identifiers):
                self._raw(connection, RECORDS, identifier, plan["tenant_id"], lock=True)
            current = self._raw(connection, PLANS, plan["id"], plan["tenant_id"], lock=True)
            created = self._raw(connection, "tasks", task["id"], plan["tenant_id"], lock=True)
            if (current["state"] != "in_progress" or current["generation"] != plan["generation"]
                    or current.get("dispatch_lease") != lease):
                if current.get("ai_task_id") == created["id"] and current["generation"] == plan["generation"]:
                    return
                # The losing dispatch never leaves a running, orphaned generation.
                if created["status"] not in {"completed", "failed", "cancelled"}:
                    self.store._update(connection, created, actor, {"status": "paused", "lease_until": 0,
                                      "lease_epoch": created.get("lease_epoch", 0) + 1})
                return
            try:
                owner = self._owner(connection, current)
                self._chain(connection, owner, current, domain=True)
                self._authority(connection, owner, current)
                self._assignee(connection, owner, current["assignee_id"], self._chain(connection, owner, current)[0])
                if created["status"] != "paused" or created["scope"] != "private" or created["owner_id"] != current["owner_id"]:
                    raise ConflictError("履约AI任务恢复状态或私有范围不匹配。")
                self.processes._require_settled_operations(connection, [created], current["tenant_id"])
                self.store._update(connection, current, owner, {
                    "ai_task_id": task["id"], "dispatch_until": 0, "dispatch_lease": None,
                    "history": self._history(current, "ai_dispatched", owner.user_id),
                }, current["version"])
                # Resuming the paused task commits with its authorized attachment.
                self.store._update(connection, created, owner, {"status": "queued", "pre_pause_status": None,
                                   "lease_epoch": created.get("lease_epoch", 0) + 1, "lease_until": 0})
            except (AccessError, ConflictError, NotFoundError) as error:
                self.store._update(connection, current, actor, {
                    "state": "blocked", "ai_task_id": task["id"], "dispatch_until": 0,
                    "blocked_reason": str(error), "history": self._history(current, "blocked", None, str(error)),
                }, current["version"])

    def _write_context(self, task, context, expected_sha256):
        """Materialize one immutable generation snapshot in its private workspace."""
        from hive.tools import long_path

        if task.get("fulfillment_context_sha256") != expected_sha256:
            raise ConflictError("恢复任务的固定业务快照摘要不匹配。")
        directory = self.runtime.tools.workspace(task)
        path = long_path(directory / ".fulfillment-context.json")
        content = self.store._json(context).encode("utf-8")
        if path.exists():
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256:
                raise ConflictError("履约任务固定业务快照文件已变化，不能覆盖或盲目复用。")
            return
        temporary = long_path(directory / (".fulfillment-context-" + uuid.uuid4().hex + ".tmp"))
        try:
            with temporary.open("xb") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def _dispatch_file_error(self, plan, task, lease, error):
        with self.store._transaction() as connection:
            fence_mutation(self.store, connection, plan["tenant_id"])
            actor = self.store._system_principal(plan["tenant_id"], plan["owner_id"])
            identifiers, _ = self._related(connection, plan)
            for identifier in sorted(identifiers):
                self._raw(connection, RECORDS, identifier, plan["tenant_id"], lock=True)
            current = self._raw(connection, PLANS, plan["id"], plan["tenant_id"], lock=True)
            if current.get("dispatch_lease") != lease or current["generation"] != plan["generation"]:
                return
            self._fence(connection, {**current, "ai_task_id": task["id"]}, actor)
            self.store._update(connection, current, actor, {
                "state": "blocked", "ai_task_id": task["id"], "dispatch_until": 0, "dispatch_lease": None,
                "blocked_reason": str(error)[:2000], "history": self._history(current, "blocked", None, str(error)[:2000]),
            }, current["version"])

    def tick(self, now=None):
        now = clock_time(now)
        count = 0
        snapshots = self.store.query(PLANS, limit=5000, offset=self._offset)
        self._offset = self._offset + len(snapshots) if len(snapshots) == 5000 else 0
        for snapshot in snapshots:
            try:
                dispatch = self._maintain(snapshot, now)
                if dispatch:
                    self._dispatch(dispatch)
            except Exception:
                log.exception("Fulfillment maintenance failed for %s", snapshot["id"])
            count += 1
        return count

    def admit_task(self, connection, user, task):
        """Recheck a task or descendant before each model/tool dispatch.

        This check intentionally uses read projections; callers may already own a
        task lease. Plan mutation always takes business rows before tasks.
        """
        seen, current = set(), task
        while True:
            if current["id"] in seen:
                raise ConflictError("履约任务父链包含循环。")
            seen.add(current["id"])
            if current.get("fulfillment_plan_id"):
                break
            if not current.get("parent_id"):
                return
            current = self._raw(connection, "tasks", current["parent_id"], user.tenant_id)
        connection = ReadProjection(connection)
        user = active_principal(self.store, connection, user)
        plan = self._raw(connection, PLANS, current["fulfillment_plan_id"], user.tenant_id)
        owner = self._owner(connection, plan)
        if (owner.user_id != user.user_id or plan["state"] != "in_progress"
                or current["id"] != plan.get("ai_task_id")
                or current.get("fulfillment_generation") != plan["generation"]
                or current["scope"] != "private" or task["scope"] != "private"):
            raise AccessError("履约计划或任务代际已变化，当前执行已被围栏。")
        records, _ = self._chain(connection, owner, plan, domain=True)
        self._assignee(connection, owner, plan["assignee_id"], records)
        self._authority(connection, owner, plan)


def install_fulfillment_routes(app, store, runtime, principal):
    service = FulfillmentService(store, runtime)

    @app.get("/api/enterprise/fulfillment/records/{record_id}")
    def for_record(record_id: str, user=Depends(principal)):
        return service.for_record(user, record_id)

    @app.post("/api/enterprise/fulfillment/records/{record_id}")
    def create(record_id: str, body: FulfillmentCreate, user=Depends(principal)):
        return service.create(user, record_id, body)

    @app.get("/api/enterprise/fulfillment/inbox")
    def inbox(user=Depends(principal)):
        return service.inbox(user)

    @app.get("/api/enterprise/fulfillment/command-status")
    def command_status(record_id: str, command_id: str, user=Depends(principal)):
        return service.command_status(user, record_id, command_id)

    @app.post("/api/enterprise/fulfillment/plans/{plan_id}/actions")
    def action(plan_id: str, body: FulfillmentAction, user=Depends(principal)):
        return service.act(user, plan_id, body)

    @app.post("/api/enterprise/fulfillment/reminders/{reminder_id}/ack")
    def ack(reminder_id: str, body: ReminderAck, user=Depends(principal)):
        return service.ack_reminder(user, reminder_id, body)

    return service
