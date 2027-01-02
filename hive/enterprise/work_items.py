"""Durable internal work projection and notification delivery.

Business completion is never a writable work-centre field. Every read and every
notification is re-authorized against its real source inside the authority fence.
"""
from __future__ import annotations

import json
import logging
import time
from collections import OrderedDict
from datetime import UTC, datetime, timedelta

from hive.enterprise.records import lock_key, stable_id
from hive.enterprise.tool_invocation import require_user_control
from hive.enterprise.tool_read_access import authority_admission_guard
from hive.enterprise.work_item_models import NotificationRead, WorkSchedule
from hive.enterprise.work_item_sources import KINDS, SOURCE_BY_KIND, WorkItemSources
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS enterprise_work_items (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,recipient_id TEXT NOT NULL,identity_version INTEGER NOT NULL,
 source TEXT NOT NULL,source_id TEXT NOT NULL,stage TEXT NOT NULL,source_version INTEGER NOT NULL,
 state TEXT NOT NULL,version INTEGER NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
 recipient_role TEXT NOT NULL DEFAULT 'responsible');
CREATE INDEX IF NOT EXISTS enterprise_work_items_recipient ON enterprise_work_items(tenant_id,recipient_id,id);
CREATE INDEX IF NOT EXISTS enterprise_work_items_source ON enterprise_work_items(tenant_id,source,source_id,recipient_id,stage);
CREATE TABLE IF NOT EXISTS enterprise_work_schedules (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,source TEXT NOT NULL,source_id TEXT NOT NULL,stage TEXT NOT NULL,
 owner_id TEXT NOT NULL,identity_version INTEGER NOT NULL,data TEXT NOT NULL,version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS enterprise_work_notifications (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,recipient_id TEXT NOT NULL,item_id TEXT NOT NULL,
 phase TEXT NOT NULL,slot TEXT NOT NULL,read_at TEXT,version INTEGER NOT NULL,created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS enterprise_work_notifications_recipient ON enterprise_work_notifications(tenant_id,recipient_id,id);
CREATE TABLE IF NOT EXISTS enterprise_work_commands (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,owner_id TEXT NOT NULL,fingerprint TEXT NOT NULL,
 action TEXT NOT NULL,target_id TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS enterprise_work_outbox (
 id TEXT PRIMARY KEY,event_seq INTEGER NOT NULL,tenant_id TEXT NOT NULL,source TEXT NOT NULL,
 source_id TEXT NOT NULL,state TEXT NOT NULL,attempts INTEGER NOT NULL,updated_at TEXT NOT NULL,
 next_attempt_at TEXT NOT NULL DEFAULT '',last_error_code TEXT);
CREATE INDEX IF NOT EXISTS enterprise_work_outbox_pending ON enterprise_work_outbox(state,event_seq);
CREATE INDEX IF NOT EXISTS enterprise_work_outbox_source ON enterprise_work_outbox(tenant_id,source,source_id,state,next_attempt_at);
CREATE TABLE IF NOT EXISTS enterprise_work_cursors (id TEXT PRIMARY KEY,event_seq INTEGER NOT NULL,after_id TEXT NOT NULL);
"""


def _time(value=None):
    result = datetime.fromisoformat(value) if isinstance(value, str) else value or datetime.now(UTC)
    if result.tzinfo is None:
        raise ValueError("事项时间必须带时区。")
    return result.astimezone(UTC)


def work_item_event_readable(store, c, user, event):
    """Exact event hook; references do not outlive the current source read gate."""
    try:
        authority_admission_guard(store, c, user.tenant_id)
        user = active_principal(store, c, user)
        payload = json.loads(event["payload"])
        row = c.execute("SELECT * FROM enterprise_work_items WHERE id=? AND tenant_id=? AND recipient_id=?",
                        (payload["item_id"], user.tenant_id, user.user_id)).fetchone()
        if (row is None or row["identity_version"] != user.identity_version
                or (row["source"], row["source_id"]) != (payload["source"], payload["source_id"])):
            return False
        WorkItemSources(store).read(c, user, row["source"], row["source_id"])
        return True
    except (AccessError, ConflictError, NotFoundError, KeyError, TypeError, ValueError):
        return False


class WorkItemService:
    def __init__(self, store, runtime=None):
        self.store, self.sources = store, WorkItemSources(store, runtime)
        self._sweep_log_times = OrderedDict()
        with store._transaction() as c:
            lock_key(store, c, "enterprise-work-item-schema-v1")
            for statement in SCHEMA.split(";"):
                if statement.strip() and "CREATE INDEX IF NOT EXISTS enterprise_work_outbox_source" not in statement:
                    c.execute(statement)
            if hasattr(store, "pool"):
                columns = {r["column_name"] for r in c.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='enterprise_work_items'")}
            else:
                columns = {r["name"] for r in c.execute("PRAGMA table_info(enterprise_work_items)")}
            if "recipient_role" not in columns:
                c.execute("ALTER TABLE enterprise_work_items ADD COLUMN recipient_role TEXT NOT NULL DEFAULT 'responsible'")
            if hasattr(store, "pool"):
                outbox_columns = {r["column_name"] for r in c.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='enterprise_work_outbox'")}
            else:
                outbox_columns = {r["name"] for r in c.execute("PRAGMA table_info(enterprise_work_outbox)")}
            if "next_attempt_at" not in outbox_columns:
                c.execute("ALTER TABLE enterprise_work_outbox ADD COLUMN next_attempt_at TEXT NOT NULL DEFAULT ''")
            if "last_error_code" not in outbox_columns:
                c.execute("ALTER TABLE enterprise_work_outbox ADD COLUMN last_error_code TEXT")
            c.execute("CREATE INDEX IF NOT EXISTS enterprise_work_outbox_source ON enterprise_work_outbox(tenant_id,source,source_id,state,next_attempt_at)")
            c.execute("INSERT INTO enterprise_work_cursors(id,event_seq,after_id) VALUES(?,0,'') ON CONFLICT(id) DO NOTHING", ("events",))
            c.execute("INSERT INTO enterprise_work_cursors(id,event_seq,after_id) VALUES(?,0,'') ON CONFLICT(id) DO NOTHING", ("sweep",))

    def _admit(self, c, user):
        authority_admission_guard(self.store, c, user.tenant_id)
        return active_principal(self.store, c, user)

    def _item(self, c, user, identifier):
        row = c.execute("SELECT * FROM enterprise_work_items WHERE id=? AND tenant_id=? AND recipient_id=?",
                        (identifier, user.tenant_id, user.user_id)).fetchone()
        if row is None:
            raise NotFoundError("事项不存在。")
        if row["identity_version"] != user.identity_version:
            raise AccessError("此事项属于已失效的成员代际。")
        view = self.sources.read(c, user, row["source"], row["source_id"])
        return dict(row), view

    @staticmethod
    def _schedule_id(tenant, view):
        return stable_id(tenant, "work-schedule-v1", view["source"], view["source_id"], view["stage"])

    def _schedule(self, c, user, view):
        row = c.execute("SELECT * FROM enterprise_work_schedules WHERE id=? AND tenant_id=?",
                        (self._schedule_id(user.tenant_id, view), user.tenant_id)).fetchone()
        if row:
            # A disable/re-enable cannot silently restore a former deadline policy.
            owner = active_principal(self.store, c, Principal(row["owner_id"], user.tenant_id, "", "",
                                                             identity_version=row["identity_version"]))
            if owner.user_id != view["source_owner_id"]:
                raise AccessError("事项期限的来源所有者已变化。")
            return {**json.loads(row["data"]), "schedule_version": row["version"]}
        return {"due_at": view["due_at"], "timezone": view["timezone"], "remind_before_minutes": 60,
                "repeat_minutes": 1440, "schedule_version": 0, "reason": None,
                "escalate_after_minutes": None, "escalate_user_ids": []}

    def _view(self, c, user, row, source):
        same_stage = source["stage"] == row["stage"]
        followed = row["recipient_role"] in {"escalation", "owner_tracking"}
        active = (source["source_open"] if followed else source["active"]) and same_stage and row["state"] == "open"
        schedule = self._schedule(c, user, source) if same_stage else None
        if row["recipient_role"] == "escalation":
            expected = stable_id(user.tenant_id, "work-escalation-v1", source["source"], source["source_id"],
                                 source["stage"], user.user_id, user.identity_version,
                                 (schedule or {}).get("schedule_version"))
            active = active and row["id"] == expected and user.user_id in (schedule or {}).get("escalate_user_ids", [])
        if schedule:
            schedule = {key: value for key, value in schedule.items() if key != "escalation_epochs"}
        return {"id": row["id"], "version": row["version"], "state": "open" if active else "closed",
                "closed_reason": None if active else "source_no_longer_actionable",
                **{key: value for key, value in source.items() if key not in {"stage", "active", "source_open"}},
                "recipient_role": row["recipient_role"],
                "schedule": schedule, "can_schedule": active and source["source_owner_id"] == user.user_id,
                "created_at": row["created_at"], "updated_at": row["updated_at"],
                "completion_authority": "source_api", "recipient_id": user.user_id}

    def get(self, user, identifier):
        with self.store._transaction() as c:
            user = self._admit(c, user)
            row, source = self._item(c, user, identifier)
            return self._view(c, user, row, source)

    def list(self, user, *, after_id="", limit=30, state="open", source=""):
        if not 1 <= limit <= 100 or state not in {"open", "closed", "all"} or source and source not in KINDS:
            raise ValueError("无效事项查询。")
        with self.store._transaction() as c:
            user = self._admit(c, user)
            if after_id:
                # Cursor control reveals no business bytes and never grants source access.
                exists = c.execute("SELECT id FROM enterprise_work_items WHERE id=? AND tenant_id=? AND recipient_id=?",
                                   (after_id, user.tenant_id, user.user_id)).fetchone()
                if not exists:
                    raise AccessError("事项游标不可用。")
            rows = list(c.execute("SELECT * FROM enterprise_work_items WHERE tenant_id=? AND recipient_id=? AND id>? ORDER BY id LIMIT 201",
                                  (user.tenant_id, user.user_id, after_id)))
            items, scanned = [], after_id
            consumed = 0
            for row in rows[:200]:
                scanned, consumed = row["id"], consumed + 1
                try:
                    if row["identity_version"] != user.identity_version:
                        continue
                    current = self.sources.read(c, user, row["source"], row["source_id"])
                    view = self._view(c, user, row, current)
                except (AccessError, NotFoundError, ConflictError, ValueError):
                    continue
                if (state == "all" or view["state"] == state) and (not source or view["source"] == source):
                    items.append(view)
                if len(items) == limit:
                    break
            more = consumed < len(rows)
            return {"items": items, "next_cursor": scanned if more else None, "has_more": more,
                    "count_is_total": False}

    def _command(self, c, user, key, action, target, body):
        identifier = stable_id(user.tenant_id, user.user_id, "work-command-v1", key)
        lock_key(self.store, c, identifier)
        fingerprint = stable_id(action, target, body.model_dump())
        row = c.execute("SELECT * FROM enterprise_work_commands WHERE id=?", (identifier,)).fetchone()
        if row:
            if row["fingerprint"] != fingerprint:
                raise ConflictError("请求标识已用于不同的事项动作。")
            return identifier, True
        return identifier, False

    def _save_command(self, c, user, identifier, action, target, body):
        c.execute("INSERT INTO enterprise_work_commands VALUES(?,?,?,?,?,?,?)", (identifier, user.tenant_id,
                  user.user_id, stable_id(action, target, body.model_dump()), action, target, utc_now()))

    def schedule(self, user, identifier, request):
        require_user_control()
        body = request if isinstance(request, WorkSchedule) else WorkSchedule.model_validate(request)
        with self.store._transaction() as c:
            user = self._admit(c, user)
            command, replay = self._command(c, user, body.idempotency_key, "schedule", identifier, body)
            row, source = self._item(c, user, identifier)
            if source["source_owner_id"] != user.user_id:
                raise AccessError("仅当前业务来源所有者可设置期限。")
            if not replay:
                if row["version"] != body.version or source["source_version"] != body.source_version or not source["source_open"] or row["stage"] != source["stage"]:
                    raise ConflictError("事项或业务来源已变化，请刷新后重新设置期限。")
                schedule_id = self._schedule_id(user.tenant_id, source)
                lock_key(self.store, c, schedule_id)
                existing = c.execute("SELECT version FROM enterprise_work_schedules WHERE id=?", (schedule_id,)).fetchone()
                data = body.model_dump(exclude={"version", "source_version", "idempotency_key"})
                epochs = {}
                for recipient in body.escalate_user_ids:
                    target = active_principal(self.store, c, Principal(recipient, user.tenant_id, "", ""))
                    target_view = self.sources.read(c, target, source["source"], source["source_id"])
                    if target_view["stage"] != source["stage"]:
                        raise ConflictError("升级来源阶段已变化。")
                    epochs[recipient] = target.identity_version
                data["escalation_epochs"] = epochs
                if existing:
                    c.execute("UPDATE enterprise_work_schedules SET data=?,version=version+1,identity_version=? WHERE id=?",
                              (self.store._json(data), user.identity_version, schedule_id))
                else:
                    c.execute("INSERT INTO enterprise_work_schedules VALUES(?,?,?,?,?,?,?,?,1)",
                              (schedule_id, user.tenant_id, source["source"], source["source_id"], source["stage"],
                               user.user_id, user.identity_version, self.store._json(data)))
                changed = c.execute("UPDATE enterprise_work_items SET version=version+1,updated_at=? WHERE id=? AND version=? RETURNING id",
                                    (utc_now(), identifier, body.version)).fetchone()
                if changed is None:
                    raise ConflictError("事项期限刚被并发更新，请刷新。")
                self._save_command(c, user, command, "schedule", identifier, body)
                self.store._event(c, user, source["task_id"], "enterprise.work_item.scheduled",
                                  {"item_id": identifier, "source": source["source"], "source_id": source["source_id"],
                                   "schedule_id": schedule_id, "request_digest": stable_id(body.model_dump())})
            row, source = self._item(c, user, identifier)
            return {"item": self._view(c, user, row, source), "replayed": replay}

    def notifications(self, user, *, after_id="", limit=30):
        if not 1 <= limit <= 100:
            raise ValueError("通知每页须为1到100条。")
        with self.store._transaction() as c:
            user = self._admit(c, user)
            if after_id and not c.execute("SELECT id FROM enterprise_work_notifications WHERE id=? AND tenant_id=? AND recipient_id=?",
                                          (after_id, user.tenant_id, user.user_id)).fetchone():
                raise AccessError("通知游标不可用。")
            rows = list(c.execute("SELECT * FROM enterprise_work_notifications WHERE tenant_id=? AND recipient_id=? AND id>? ORDER BY id LIMIT 201",
                                  (user.tenant_id, user.user_id, after_id)))
            items, consumed, scanned = [], 0, after_id
            for row in rows[:200]:
                consumed, scanned = consumed + 1, row["id"]
                try:
                    item, source = self._item(c, user, row["item_id"])
                    view = self._view(c, user, item, source)
                except (AccessError, NotFoundError, ConflictError, ValueError):
                    continue
                items.append({**dict(row), "item": view, "delivery": "internal_inbox"})
                if len(items) == limit:
                    break
            more = consumed < len(rows)
            return {"items": items, "next_cursor": scanned if more else None, "has_more": more, "count_is_total": False}

    def mark_read(self, user, identifier, request):
        require_user_control()
        body = request if isinstance(request, NotificationRead) else NotificationRead.model_validate(request)
        with self.store._transaction() as c:
            user = self._admit(c, user)
            command, replay = self._command(c, user, body.idempotency_key, "read", identifier, body)
            row = c.execute("SELECT * FROM enterprise_work_notifications WHERE id=? AND tenant_id=? AND recipient_id=?",
                            (identifier, user.tenant_id, user.user_id)).fetchone()
            if row is None:
                raise NotFoundError("通知不存在。")
            lock_key(self.store, c, "work-notification:" + identifier)
            self._item(c, user, row["item_id"])
            if not replay:
                changed = c.execute("UPDATE enterprise_work_notifications SET read_at=?,version=version+1 WHERE id=? AND version=? RETURNING id",
                                    (utc_now(), identifier, body.version)).fetchone()
                if changed is None:
                    raise ConflictError("通知版本已变化，请刷新。")
                self._save_command(c, user, command, "read", identifier, body)
            current = c.execute("SELECT id,version,read_at FROM enterprise_work_notifications WHERE id=?", (identifier,)).fetchone()
            return {"notification": dict(current), "replayed": replay, "business_completed": False}

    def _sync(self, c, user, source, identifier, now):
        user = self._admit(c, user)
        view = self.sources.read(c, user, source, identifier)
        schedule = self._schedule(c, user, view)
        raw = self.sources.raw(c, user.tenant_id, source, identifier)
        participants = {*self.sources.recipients(raw), user.user_id, *schedule.get("escalate_user_ids", [])}
        for recipient in sorted(participants):
            lock_key(self.store, c, stable_id("work-source", user.tenant_id, source, identifier, recipient))
        previous = c.execute("SELECT identity_version FROM enterprise_work_items WHERE tenant_id=? AND recipient_id=? AND source=? AND source_id=? AND stage=?",
                             (user.tenant_id, user.user_id, source, identifier, view["stage"]))
        if any(row["identity_version"] != user.identity_version for row in previous):
            return  # A later login cannot revive the same former assignment.
        active_id = stable_id(user.tenant_id, "work-item-v1", source, identifier, view["stage"], user.user_id, user.identity_version)
        c.execute("UPDATE enterprise_work_items SET state='closed',version=version+1,updated_at=? WHERE tenant_id=? AND recipient_id=? AND source=? AND source_id=? AND state='open' AND recipient_role<>'escalation' AND id<>?",
                  (now.isoformat(), user.tenant_id, user.user_id, source, identifier, active_id))
        role = "responsible" if view["active"] else "owner_tracking"
        tracking = source == "process" and view["source_open"] and view["source_owner_id"] == user.user_id
        if not (view["active"] or tracking):
            c.execute("UPDATE enterprise_work_items SET state='closed',version=version+1,updated_at=? WHERE id=? AND state='open'", (now.isoformat(), active_id))
            return
        c.execute("INSERT INTO enterprise_work_items(id,tenant_id,recipient_id,identity_version,source,source_id,stage,source_version,state,version,created_at,updated_at,recipient_role) VALUES(?,?,?,?,?,?,?,?,?,1,?,?,?) ON CONFLICT(id) DO NOTHING",
                  (active_id, user.tenant_id, user.user_id, user.identity_version, source, identifier, view["stage"], view["source_version"], "open", now.isoformat(), now.isoformat(), role))
        c.execute("UPDATE enterprise_work_items SET source_version=?,recipient_role=?,version=version+1,updated_at=? WHERE id=? AND (source_version<>? OR recipient_role<>?)",
                  (view["source_version"], role, now.isoformat(), active_id, view["source_version"], role))
        notifications = [("assigned" if role == "responsible" else "tracking", "initial")]
        if schedule["due_at"]:
            due = _time(schedule["due_at"])
            if now >= due:
                slot = int((now - due).total_seconds() // (schedule["repeat_minutes"] * 60))
                notifications.append(("overdue", f'{schedule["schedule_version"]}:{slot}'))
            elif now >= due - timedelta(minutes=schedule["remind_before_minutes"]):
                notifications.append(("due_soon", str(schedule["schedule_version"])))
        for phase, slot in notifications:
            notification_id = stable_id("work-notification-v1", active_id, phase, slot)
            c.execute("INSERT INTO enterprise_work_notifications VALUES(?,?,?,?,?,?,NULL,1,?) ON CONFLICT(id) DO NOTHING",
                      (notification_id, user.tenant_id, user.user_id, active_id, phase, slot, now.isoformat()))
        if (schedule.get("escalate_after_minutes") is not None and schedule["due_at"]
                and now >= _time(schedule["due_at"]) + timedelta(minutes=schedule["escalate_after_minutes"])):
            for recipient in schedule["escalate_user_ids"]:
                try:
                    target = active_principal(self.store, c, Principal(recipient, user.tenant_id, "", "",
                        identity_version=schedule["escalation_epochs"][recipient]))
                    self._escalate(c, target, view, schedule, now)
                except (AccessError, NotFoundError, ConflictError, ValueError):
                    continue

    def _escalate(self, c, target, source, schedule, now):
        view = self.sources.read(c, target, source["source"], source["source_id"])
        if not view["source_open"] or view["stage"] != source["stage"]:
            return
        lock_key(self.store, c, stable_id("work-source", target.tenant_id, source["source"], source["source_id"], target.user_id))
        role = "responsible" if view["active"] else "owner_tracking" if (view["source"] == "process" and view["source_owner_id"] == target.user_id) else "escalation"
        identifier = stable_id(target.tenant_id, "work-item-v1", view["source"], view["source_id"], view["stage"], target.user_id,
                               target.identity_version) if role != "escalation" else stable_id(target.tenant_id, "work-escalation-v1", view["source"], view["source_id"],
                               view["stage"], target.user_id, target.identity_version, schedule["schedule_version"])
        c.execute("INSERT INTO enterprise_work_items(id,tenant_id,recipient_id,identity_version,source,source_id,stage,source_version,state,version,created_at,updated_at,recipient_role) VALUES(?,?,?,?,?,?,?,?,?,1,?,?,?) ON CONFLICT(id) DO NOTHING",
                  (identifier, target.tenant_id, target.user_id, target.identity_version, view["source"], view["source_id"],
                   view["stage"], view["source_version"], "open", now.isoformat(), now.isoformat(), role))
        notice = stable_id("work-notification-v1", identifier, "escalated", schedule["schedule_version"])
        c.execute("INSERT INTO enterprise_work_notifications VALUES(?,?,?,?,?,?,NULL,1,?) ON CONFLICT(id) DO NOTHING",
                  (notice, target.tenant_id, target.user_id, identifier, "escalated", str(schedule["schedule_version"]), now.isoformat()))

    def ingest(self, limit=100):
        with self.store._transaction() as c:
            lock_key(self.store, c, "enterprise-work-item-event-cursor-v1")
            cursor = c.execute("SELECT event_seq FROM enterprise_work_cursors WHERE id='events'").fetchone()["event_seq"]
            rows = list(c.execute("SELECT id,tenant_id,source_kind,source_id FROM events WHERE id>? ORDER BY id LIMIT ?", (cursor, limit)))
            for row in rows:
                source = SOURCE_BY_KIND.get(row["source_kind"])
                if source and row["source_id"]:
                    deferred = c.execute("SELECT MAX(next_attempt_at) AS retry FROM enterprise_work_outbox WHERE tenant_id=? AND source=? AND source_id=? AND state='pending'",
                                         (row["tenant_id"], source, row["source_id"])).fetchone()["retry"] or ""
                    c.execute("INSERT INTO enterprise_work_outbox(id,event_seq,tenant_id,source,source_id,state,attempts,updated_at,next_attempt_at) VALUES(?,?,?,?,?,'pending',0,?,?) ON CONFLICT(id) DO NOTHING",
                              (stable_id("work-event-v1", row["id"]), row["id"], row["tenant_id"], source, row["source_id"], utc_now(), deferred))
                cursor = row["id"]
            c.execute("UPDATE enterprise_work_cursors SET event_seq=? WHERE id='events'", (cursor,))
            return len(rows)

    def tick(self, now=None, limit=100):
        now = _time(now)
        self.ingest(limit)
        # No service call opens a nested transaction. Each source is isolated, so
        # one missing/disabled user cannot block other tenants or recipients.
        with self.store._connect() as c:
            pending = [dict(row) for row in c.execute("SELECT * FROM enterprise_work_outbox WHERE state='pending' AND (next_attempt_at='' OR next_attempt_at<=?) ORDER BY event_seq,id LIMIT ?", (now.isoformat(), limit))]
        for item in pending:
            try:
                with self.store._transaction() as c:
                    authority_admission_guard(self.store, c, item["tenant_id"])
                    lock_key(self.store, c, "work-outbox:" + item["id"])
                    current = c.execute("SELECT state,next_attempt_at FROM enterprise_work_outbox WHERE id=?", (item["id"],)).fetchone()
                    if current["state"] != "pending" or current["next_attempt_at"] and current["next_attempt_at"] > now.isoformat():
                        continue
                    try:
                        raw = self.sources.raw(c, item["tenant_id"], item["source"], item["source_id"])
                    except NotFoundError:
                        raw = None
                    recipients = self.sources.recipients(raw) if raw else []
                    prior = c.execute("SELECT recipient_id FROM enterprise_work_items WHERE tenant_id=? AND source=? AND source_id=? AND state='open'",
                                      (item["tenant_id"], item["source"], item["source_id"]))
                    recipients = sorted({*recipients, *(row["recipient_id"] for row in prior)})
                    for recipient in recipients:
                        try:
                            self._sync(c, Principal(recipient, item["tenant_id"], "", ""), item["source"], item["source_id"], now)
                        except (AccessError, NotFoundError, ConflictError, ValueError):
                            # Deliberately no notification or business bytes are
                            # generated when any current source closure fails.
                            pass
                    c.execute("UPDATE enterprise_work_outbox SET state='done',attempts=attempts+1,updated_at=?,next_attempt_at='',last_error_code=NULL WHERE id=?", (now.isoformat(), item["id"]))
            except Exception:
                log.exception("Internal work source projection failed; retained for retry")
                with self.store._transaction() as c:
                    lock_key(self.store, c, "work-outbox:" + item["id"])
                    latest = c.execute("SELECT attempts,state FROM enterprise_work_outbox WHERE id=?", (item["id"],)).fetchone()
                    if latest and latest["state"] == "pending":
                        delay = min(300, 2 ** min(latest["attempts"] + 1, 8))
                        c.execute("UPDATE enterprise_work_outbox SET attempts=attempts+1,updated_at=?,next_attempt_at=?,last_error_code='projection_failed' WHERE tenant_id=? AND source=? AND source_id=? AND state='pending'",
                                  (now.isoformat(), (now + timedelta(seconds=delay)).isoformat(), item["tenant_id"], item["source"], item["source_id"]))
        self._sweep(now, limit)
        return len(pending)

    def _sweep(self, now, limit):
        with self.store._transaction() as c:
            lock_key(self.store, c, "enterprise-work-item-sweep-v1")
            cursor = c.execute("SELECT after_id FROM enterprise_work_cursors WHERE id='sweep'").fetchone()["after_id"]
            rows = list(c.execute("SELECT * FROM enterprise_work_items WHERE state='open' AND id>? ORDER BY id LIMIT ?", (cursor, limit)))
            c.execute("UPDATE enterprise_work_cursors SET after_id=? WHERE id='sweep'", (rows[-1]["id"] if len(rows) == limit else "",))
        for row in rows:
            try:
                with self.store._transaction() as c:
                    user = Principal(row["recipient_id"], row["tenant_id"], "", "", identity_version=row["identity_version"])
                    if row["recipient_role"] == "escalation":
                        user = self._admit(c, user)
                        view = self.sources.read(c, user, row["source"], row["source_id"])
                        schedule = self._schedule(c, user, view)
                        expected_id = stable_id(user.tenant_id, "work-escalation-v1", view["source"], view["source_id"],
                                                view["stage"], user.user_id, user.identity_version, schedule.get("schedule_version"))
                        valid = (view["source_open"] and view["stage"] == row["stage"] and user.user_id in schedule.get("escalate_user_ids", [])
                                 and schedule.get("escalation_epochs", {}).get(user.user_id) == user.identity_version
                                 and row["id"] == expected_id)
                        if not valid:
                            c.execute("UPDATE enterprise_work_items SET state='closed',version=version+1,updated_at=? WHERE id=? AND state='open'", (now.isoformat(), row["id"]))
                    else:
                        self._sync(c, user, row["source"], row["source_id"], now)
            except (AccessError, NotFoundError, ConflictError, ValueError):
                pass
            except Exception as error:
                # The source transaction has rolled back. The durable sweep
                # cursor already advanced; continue this bounded page so a
                # damaged source cannot suppress another source's deadline.
                # Never close the source or manufacture a business outcome.
                key = (row["tenant_id"], row["source"], row["source_id"])
                monotonic = time.monotonic()
                previous = self._sweep_log_times.get(key)
                if previous is None or monotonic - previous >= 30:
                    # Bounded diagnostics only, never an execution/agent limit.
                    self._sweep_log_times[key] = monotonic
                    self._sweep_log_times.move_to_end(key)
                    while len(self._sweep_log_times) > 1024:
                        self._sweep_log_times.popitem(last=False)
                    log.warning("Internal work sweep source retained: source=%s id=%s error_type=%s",
                                row["source"], row["source_id"], type(error).__name__)
                    log.debug("Internal work sweep retained source diagnostic", exc_info=True)
