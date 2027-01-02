"""Private preferences and globally ordered, fully reauthorized work queries.

Each page deliberately recomputes the entire authorized projection. This is an
O(N) consistency strategy, not a claim of an indexed real-time source search.
Only IDs, ranks and sort keys are persisted in query rows; payloads are reread.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta

from hive.enterprise.records import lock_key, stable_id
from hive.enterprise.tool_invocation import require_user_control
from hive.enterprise.work_item_sources import SOURCE_BY_KIND
from hive.enterprise.work_items import WorkItemService
from hive.enterprise.work_view_models import (
    PersonalPriority,
    PrivateVersioned,
    QueryCreate,
    ViewCreate,
    ViewDefault,
    ViewEdit,
    WorkQuery,
    utc_instant,
)
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS enterprise_work_view_preferences (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,user_id TEXT NOT NULL,identity_version INTEGER NOT NULL,
 data TEXT NOT NULL,version INTEGER NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS enterprise_work_view_priorities (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,user_id TEXT NOT NULL,identity_version INTEGER NOT NULL,
 item_id TEXT NOT NULL,stage TEXT NOT NULL,priority TEXT NOT NULL,version INTEGER NOT NULL,updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS enterprise_work_view_priorities_user ON enterprise_work_view_priorities(tenant_id,user_id,identity_version,item_id);
CREATE TABLE IF NOT EXISTS enterprise_work_view_commands (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,user_id TEXT NOT NULL,identity_version INTEGER NOT NULL,
 action TEXT NOT NULL,target_id TEXT NOT NULL,fingerprint TEXT NOT NULL,request_json TEXT NOT NULL,
 receipt_json TEXT NOT NULL,result_version INTEGER NOT NULL,created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS enterprise_work_view_commands_user ON enterprise_work_view_commands(tenant_id,user_id,identity_version,created_at);
CREATE TABLE IF NOT EXISTS enterprise_work_view_query_sessions (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,user_id TEXT NOT NULL,identity_version INTEGER NOT NULL,
 query_json TEXT NOT NULL,signature TEXT NOT NULL,page_size INTEGER NOT NULL,created_at TEXT NOT NULL,expires_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS enterprise_work_view_query_expiry ON enterprise_work_view_query_sessions(expires_at);
CREATE TABLE IF NOT EXISTS enterprise_work_view_query_rows (
 session_id TEXT NOT NULL,rank INTEGER NOT NULL,item_id TEXT NOT NULL,sort_key TEXT NOT NULL,
 PRIMARY KEY(session_id,rank));
"""


class WorkViewError(ConflictError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class WorkViewService:
    def __init__(self, store, runtime=None, *, work_items=None):
        self.store = store
        self.work = work_items or WorkItemService(store, runtime)
        with store._transaction() as c:
            lock_key(store, c, "enterprise-work-views-schema-v1")
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    c.execute(statement)

    @staticmethod
    def _scope(user):
        return (user.tenant_id, user.user_id, user.identity_version)

    def _id(self, user, kind, *parts):
        return stable_id("work-views-v1", *self._scope(user), kind, *parts)

    def _preferences(self, c, user):
        row = c.execute(
            "SELECT * FROM enterprise_work_view_preferences WHERE id=?", (self._id(user, "preferences"),)
        ).fetchone()
        return (
            {**json.loads(row["data"]), "version": row["version"]}
            if row
            else {"views": [], "default_view_id": None, "version": 0}
        )

    def settings(self, user):
        with self.store._transaction() as c:
            user = self.work._admit(c, user)
            settings = self._preferences(c, user)
            # Invalid conditions remain editable and are never silently broadened.
            collection = self._collection(c, user)
            for view in settings["views"]:
                try:
                    self._validate_query(
                        c,
                        user,
                        WorkQuery.model_validate(view["query"]),
                        collection,
                        view.get("responsible_identity_versions"),
                    )
                    view["needs_adjustment"] = False
                except (AccessError, WorkViewError):
                    view["needs_adjustment"] = True
            return {
                **settings,
                "default_query": WorkQuery().model_dump(),
                "identity_version": user.identity_version,
            }

    def _collection(self, c, user):
        priorities = {
            r["item_id"]: dict(r)
            for r in c.execute(
                "SELECT * FROM enterprise_work_view_priorities WHERE tenant_id=? AND user_id=? AND identity_version=?",
                self._scope(user),
            )
        }
        result = []
        # No LIMIT or scan cap: every currently authorized item participates.
        rows = c.execute(
            "SELECT * FROM enterprise_work_items WHERE tenant_id=? AND recipient_id=? AND identity_version=? ORDER BY id",
            self._scope(user),
        )
        for row in list(rows):
            try:
                source = self.work.sources.read(c, user, row["source"], row["source_id"])
                view = self.work._view(c, user, row, source)
                priority = priorities.get(row["id"])
                if priority and priority["stage"] != row["stage"]:
                    priority = None
                view.update(
                    personal_priority=priority["priority"] if priority else "none",
                    personal_priority_version=priority["version"] if priority else 0,
                    source_due_at=source["due_at"],
                    source_timezone=source["timezone"],
                    station_due_at=(view["schedule"] or {}).get("due_at"),
                    station_timezone=(view["schedule"] or {}).get("timezone", source["timezone"]),
                )
                result.append(view)
            except (AccessError, NotFoundError, ConflictError, ValueError):
                continue
        return result

    @staticmethod
    def _current_role(user, view, schedule, now):
        if view["active"]:
            return "responsible"
        if view["source"] == "process" and view["source_open"] and view["source_owner_id"] == user.user_id:
            return "owner_tracking"
        if (
            view["source_open"]
            and schedule.get("due_at")
            and schedule.get("escalate_after_minutes") is not None
            and user.user_id in schedule.get("escalate_user_ids", [])
            and schedule.get("escalation_epochs", {}).get(user.user_id) == user.identity_version
            and now
            >= datetime.fromisoformat(schedule["due_at"])
            + timedelta(minutes=schedule["escalate_after_minutes"])
        ):
            return "escalation"
        return None

    def _refresh_projection(self, c, user):
        # A freshly rebuilt query must not wait for the asynchronous outbox to
        # discover newly actionable native sources. Follow the current-user part
        # of the canonical projector and its epoch/stage non-resurrection rules.
        # Do not call _sync: it also emits notifications and synchronizes SLA
        # escalation recipients. Reads here only align this user's work rows.
        rows = list(
            c.execute(
                "SELECT kind,id FROM documents WHERE tenant_id=? AND kind IN ('enterprise_processes','enterprise_fulfillment_plans','enterprise_reconciliation_cases','tasks') ORDER BY kind,id",
                (user.tenant_id,),
            )
        )
        now = datetime.now(UTC)
        for row in rows:
            try:
                source, source_id = SOURCE_BY_KIND[row["kind"]], row["id"]
                view = self.work.sources.read(c, user, source, source_id)
                schedule = self.work._schedule(c, user, view)
                role = self._current_role(user, view, schedule, now)
                lock_key(
                    self.store, c, stable_id("work-source", user.tenant_id, source, source_id, user.user_id)
                )
                previous = c.execute(
                    "SELECT identity_version FROM enterprise_work_items WHERE tenant_id=? AND recipient_id=? AND source=? AND source_id=? AND stage=?",
                    (user.tenant_id, user.user_id, source, source_id, view["stage"]),
                )
                if role != "escalation" and any(
                    item["identity_version"] != user.identity_version for item in previous
                ):
                    continue
                item_id = stable_id(
                    user.tenant_id,
                    "work-item-v1",
                    source,
                    source_id,
                    view["stage"],
                    user.user_id,
                    user.identity_version,
                )
                if role == "escalation":
                    item_id = stable_id(
                        user.tenant_id,
                        "work-escalation-v1",
                        source,
                        source_id,
                        view["stage"],
                        user.user_id,
                        user.identity_version,
                        schedule["schedule_version"],
                    )
                c.execute(
                    "UPDATE enterprise_work_items SET state='closed',version=version+1,updated_at=? WHERE tenant_id=? AND recipient_id=? AND source=? AND source_id=? AND state='open' AND recipient_role<>'escalation' AND id<>?",
                    (now.isoformat(), user.tenant_id, user.user_id, source, source_id, item_id),
                )
                if role is None:
                    c.execute(
                        "UPDATE enterprise_work_items SET state='closed',version=version+1,updated_at=? WHERE id=? AND state='open'",
                        (now.isoformat(), item_id),
                    )
                    continue
                c.execute(
                    "INSERT INTO enterprise_work_items(id,tenant_id,recipient_id,identity_version,source,source_id,stage,source_version,state,version,created_at,updated_at,recipient_role) VALUES(?,?,?,?,?,?,?,?,?,1,?,?,?) ON CONFLICT(id) DO NOTHING",
                    (
                        item_id,
                        user.tenant_id,
                        user.user_id,
                        user.identity_version,
                        source,
                        source_id,
                        view["stage"],
                        view["source_version"],
                        "open",
                        now.isoformat(),
                        now.isoformat(),
                        role,
                    ),
                )
                c.execute(
                    "UPDATE enterprise_work_items SET source_version=?,recipient_role=?,version=version+1,updated_at=? WHERE id=? AND (source_version<>? OR recipient_role<>?)",
                    (view["source_version"], role, now.isoformat(), item_id, view["source_version"], role),
                )
            except (AccessError, NotFoundError, ConflictError, ValueError):
                continue

    def _signature(self, c, user, collection):
        # Membership and unprojected native source changes invalidate an existing
        # session too. Do not wait for the background worker to notice them.
        members = [
            dict(row)
            for row in c.execute("SELECT id,role FROM users WHERE tenant_id=? ORDER BY id", (user.tenant_id,))
        ]
        states = [
            dict(row)
            for row in c.execute(
                "SELECT id,version FROM documents WHERE tenant_id=? AND kind='member_states' ORDER BY id",
                (user.tenant_id,),
            )
        ]
        visible_sources = {(item["source"], item["source_id"]) for item in collection}
        sources = []
        now = datetime.now(UTC)
        for row in c.execute(
            "SELECT kind,id,version FROM documents WHERE tenant_id=? AND kind IN ('enterprise_processes','enterprise_fulfillment_plans','enterprise_reconciliation_cases','tasks') ORDER BY kind,id",
            (user.tenant_id,),
        ):
            source = SOURCE_BY_KIND[row["kind"]]
            try:
                view = self.work.sources.read(c, user, source, row["id"])
                schedule = self.work._schedule(c, user, view)
                role = self._current_role(user, view, schedule, now)
                if role is None and (source, row["id"]) not in visible_sources:
                    continue
            except (AccessError, NotFoundError, ConflictError, ValueError):
                continue
            # Time alone can make a configured escalation newly visible, even
            # when this source already has a closed historical row. Its current
            # eligibility and policy participate without waiting for the worker.
            sources.append(
                {**dict(row), "role": role, "stage": view["stage"], "schedule": stable_id(schedule)}
            )
        return stable_id(collection, members, states, sources)

    def _validate_query(self, c, user, query, collection, epochs=None):
        visible = {
            user.user_id,
            *(identifier for item in collection for identifier in item["responsible_user_ids"]),
        }
        current_epochs = {}
        for identifier in query.responsible_user_ids:
            try:
                current = active_principal(self.store, c, Principal(identifier, user.tenant_id, "", ""))
            except AccessError as error:
                raise WorkViewError(
                    "condition_adjustment_required", "责任人成员已失效，请调整条件。"
                ) from error
            if identifier not in visible:
                raise WorkViewError("condition_adjustment_required", "当前无权使用此责任人条件，请调整条件。")
            if epochs is not None and epochs.get(identifier) != current.identity_version:
                raise WorkViewError("condition_adjustment_required", "责任人成员代际已变化，请明确调整条件。")
            current_epochs[identifier] = current.identity_version
        return current_epochs

    def options(self, user):
        with self.store._transaction() as c:
            user = self.work._admit(c, user)
            candidates = {
                user.user_id,
                *(
                    identifier
                    for item in self._collection(c, user)
                    for identifier in item["responsible_user_ids"]
                ),
            }
            people = []
            for identifier in sorted(candidates):
                try:
                    current = active_principal(self.store, c, Principal(identifier, user.tenant_id, "", ""))
                    people.append({"user_id": identifier, "name": current.name})
                except AccessError:
                    pass
            return {
                "responsible_users": people,
                "sources": ["process", "fulfillment", "reconciliation", "task"],
                "sorts": ["station_due", "source_due", "personal_priority"],
                "default_sort": "station_due",
                "undated_position": "last",
                "priority_scope": "personal_item_stage",
                "identity_version": user.identity_version,
            }

    def _command(self, c, user, action, target, body):
        identifier = self._id(user, "command", body.idempotency_key)
        lock_key(self.store, c, identifier)
        fingerprint = stable_id(action, target, body.model_dump())
        row = c.execute("SELECT * FROM enterprise_work_view_commands WHERE id=?", (identifier,)).fetchone()
        if row and row["fingerprint"] != fingerprint:
            raise WorkViewError("idempotency_conflict", "请求键已用于不同动作或内容；请核对原请求结果。")
        return identifier, json.loads(row["receipt_json"]) if row else None, fingerprint

    def _receipt(self, c, user, identifier, action, target, body, fingerprint, receipt, version):
        c.execute(
            "INSERT INTO enterprise_work_view_commands VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                identifier,
                *self._scope(user),
                action,
                target,
                fingerprint,
                self.store._json(body.model_dump()),
                self.store._json(receipt),
                version,
                utc_now(),
            ),
        )
        return receipt

    def _reauthorize_receipt(self, c, user, receipt):
        collection = None
        for view in receipt.get("views", []):
            if collection is None:
                collection = self._collection(c, user)
            self._validate_query(
                c,
                user,
                WorkQuery.model_validate(view["query"]),
                collection,
                view.get("responsible_identity_versions"),
            )
        return receipt

    def _mutate(self, user, action, target, body):
        require_user_control()
        with self.store._transaction() as c:
            user = self.work._admit(c, user)
            identifier, replay, fingerprint = self._command(c, user, action, target, body)
            if replay is not None:
                return self._reauthorize_receipt(c, user, replay)
            preference_id = self._id(user, "preferences")
            lock_key(self.store, c, preference_id)
            current = self._preferences(c, user)
            if body.version != current["version"]:
                raise WorkViewError("version_conflict", "个人设置已变化，请刷新并核对后重试。")
            views = current["views"]
            selected = next((view for view in views if view["id"] == target), None)
            if action in {"edit", "delete"} and selected is None:
                raise NotFoundError("个人视图不存在。")
            if action in {"create", "edit"}:
                query = body.query
                epochs = None
                if query is not None:
                    epochs = self._validate_query(c, user, query, self._collection(c, user))
                name = body.name if body.name is not None else selected["name"]
                if any(view["id"] != target and view["name"].casefold() == name.casefold() for view in views):
                    raise WorkViewError("duplicate_name", "已有同名个人视图，请使用其他名称。")
                if action == "create":
                    target = self._id(user, "view", body.idempotency_key)
                    views.append(
                        {
                            "id": target,
                            "name": name,
                            "query": body.query.model_dump(),
                            "responsible_identity_versions": epochs,
                        }
                    )
                else:
                    selected["name"] = name
                    if query is not None:
                        selected["query"] = query.model_dump()
                        selected["responsible_identity_versions"] = epochs
            elif action == "delete":
                views.remove(selected)
                if current["default_view_id"] == target:
                    current["default_view_id"] = None
            elif action == "default":
                if body.view_id is not None:
                    view = next((view for view in views if view["id"] == body.view_id), None)
                    if view is None:
                        raise NotFoundError("个人视图不存在。")
                    self._validate_query(
                        c,
                        user,
                        WorkQuery.model_validate(view["query"]),
                        self._collection(c, user),
                        view.get("responsible_identity_versions"),
                    )
                current["default_view_id"] = body.view_id
            elif action == "reset":
                current["default_view_id"] = None
            data = {"views": views, "default_view_id": current["default_view_id"]}
            version = current["version"] + 1
            if current["version"] == 0:
                c.execute(
                    "INSERT INTO enterprise_work_view_preferences VALUES(?,?,?,?,?,?,?)",
                    (preference_id, *self._scope(user), self.store._json(data), version, utc_now()),
                )
            else:
                changed = c.execute(
                    "UPDATE enterprise_work_view_preferences SET data=?,version=?,updated_at=? WHERE id=? AND version=? RETURNING id",
                    (self.store._json(data), version, utc_now(), preference_id, body.version),
                ).fetchone()
                if not changed:
                    raise WorkViewError("version_conflict", "个人设置已变化。")
            receipt = {
                **data,
                "version": version,
                "view_id": target
                if action in {"create", "edit", "delete"}
                else body.view_id
                if action == "default"
                else None,
                "action": action,
                "idempotency_key": body.idempotency_key,
                "identity_version": user.identity_version,
            }
            # Command target is the original URL target, not the generated ID.
            return self._receipt(
                c,
                user,
                identifier,
                action,
                "" if action == "create" else target,
                body,
                fingerprint,
                receipt,
                version,
            )

    def create(self, user, request):
        return self._mutate(user, "create", "", ViewCreate.model_validate(request))

    def edit(self, user, identifier, request):
        return self._mutate(user, "edit", identifier, ViewEdit.model_validate(request))

    def delete(self, user, identifier, request):
        return self._mutate(user, "delete", identifier, PrivateVersioned.model_validate(request))

    def set_default(self, user, request):
        return self._mutate(user, "default", "", ViewDefault.model_validate(request))

    def reset(self, user, request):
        return self._mutate(user, "reset", "", PrivateVersioned.model_validate(request))

    def history(self, user):
        with self.store._transaction() as c:
            user = self.work._admit(c, user)
            return {
                "items": [
                    dict(row)
                    for row in c.execute(
                        "SELECT action,target_id,result_version,created_at FROM enterprise_work_view_commands WHERE tenant_id=? AND user_id=? AND identity_version=? ORDER BY created_at,id",
                        self._scope(user),
                    )
                ]
            }

    def priority(self, user, item_id, request):
        require_user_control()
        body = PersonalPriority.model_validate(request)
        with self.store._transaction() as c:
            user = self.work._admit(c, user)
            command, replay, fingerprint = self._command(c, user, "priority", item_id, body)
            item, source = self.work._item(c, user, item_id)
            if source["stage"] != item["stage"] or self.work._view(c, user, item, source)["state"] != "open":
                raise WorkViewError("item_stage_changed", "事项阶段已失效，请重新选择当前事项。")
            if replay is not None:
                return replay
            identifier = self._id(user, "priority", item_id, item["stage"])
            lock_key(self.store, c, identifier)
            row = c.execute(
                "SELECT * FROM enterprise_work_view_priorities WHERE id=?", (identifier,)
            ).fetchone()
            version = row["version"] if row else 0
            if body.version != version:
                raise WorkViewError("version_conflict", "个人优先级已变化，请刷新后核对。")
            if row:
                changed = c.execute(
                    "UPDATE enterprise_work_view_priorities SET priority=?,version=version+1,updated_at=? WHERE id=? AND version=? RETURNING id",
                    (body.priority, utc_now(), identifier, body.version),
                ).fetchone()
                if changed is None:
                    raise WorkViewError("version_conflict", "个人优先级已变化，请刷新后核对。")
            else:
                c.execute(
                    "INSERT INTO enterprise_work_view_priorities VALUES(?,?,?,?,?,?,?,?,?)",
                    (identifier, *self._scope(user), item_id, item["stage"], body.priority, 1, utc_now()),
                )
            receipt = {
                "item_id": item_id,
                "personal_priority": body.priority,
                "version": version + 1,
                "action": "priority",
                "idempotency_key": body.idempotency_key,
                "identity_version": user.identity_version,
            }
            return self._receipt(
                c, user, command, "priority", item_id, body, fingerprint, receipt, version + 1
            )

    @staticmethod
    def _due(item, field):
        value = item[field + "_at"]
        if not value:
            return None
        # Native source/SLA contracts already allow aware ISO strings with a
        # space or omitted seconds. Compare those valid existing values too.
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is None:
            raise ValueError("来源期限须含明确时区。")
        return instant.astimezone(UTC).isoformat()

    def _ordered(self, collection, query):
        items = []
        due_from = utc_instant(query.due_from) if query.due_from else None
        due_before = utc_instant(query.due_before) if query.due_before else None
        for item in collection:
            if query.sources and item["source"] not in query.sources:
                continue
            if query.state != "all" and item["state"] != query.state:
                continue
            if query.responsible_user_ids and not set(query.responsible_user_ids).intersection(
                item["responsible_user_ids"]
            ):
                continue
            due = self._due(item, query.due_field)
            if due is None:
                if query.undated == "exclude" or due_from or due_before:
                    continue
            elif query.undated == "only" or due_from and due < due_from or due_before and due >= due_before:
                continue
            items.append(item)

        def key(item):
            due = self._due(item, query.sort if query.sort != "personal_priority" else query.due_field)
            deadline = (due is None, due or "", item["id"])
            return (
                (
                    deadline[0],
                    {"urgent": 0, "high": 1, "normal": 2, "low": 3, "none": 4}[item["personal_priority"]],
                    *deadline[1:],
                )
                if query.sort == "personal_priority"
                else deadline
            )

        return [(item, key(item)) for item in sorted(items, key=key)]

    def cleanup(self, c, now):
        # TTL is fixed at creation. Expired rows cannot be revived by later pages.
        rows = c.execute(
            "DELETE FROM enterprise_work_view_query_rows WHERE session_id IN (SELECT id FROM enterprise_work_view_query_sessions WHERE expires_at<=?)",
            (now,),
        )
        sessions = c.execute("DELETE FROM enterprise_work_view_query_sessions WHERE expires_at<=?", (now,))
        return {
            "rows": (rows.cursor if hasattr(rows, "cursor") else rows).rowcount,
            "sessions": (sessions.cursor if hasattr(sessions, "cursor") else sessions).rowcount,
        }

    def tick(self):
        """Normal worker maintenance; only expired private query storage changes."""
        with self.store._transaction() as c:
            lock_key(self.store, c, "enterprise-work-view-query-cleanup-v1")
            return self.cleanup(c, utc_now())

    def query(self, user, request):
        body = QueryCreate.model_validate(request)
        with self.store._transaction() as c:
            user = self.work._admit(c, user)
            self.cleanup(c, utc_now())
            self._refresh_projection(c, user)
            query = body.query
            responsible_epochs = None
            if query is None:
                settings = self._preferences(c, user)
                view_id = body.view_id if body.view_id is not None else settings["default_view_id"]
                if view_id is not None:
                    view = next((view for view in settings["views"] if view["id"] == view_id), None)
                    if view is None:
                        raise NotFoundError("个人视图不存在。")
                    query = WorkQuery.model_validate(view["query"])
                    responsible_epochs = view.get("responsible_identity_versions")
                else:
                    query = WorkQuery()
            collection = self._collection(c, user)
            self._validate_query(c, user, query, collection, responsible_epochs)
            ordered = self._ordered(collection, query)
            session = secrets.token_urlsafe(24)
            now = datetime.now(UTC)
            expires = (now + timedelta(minutes=15)).isoformat()
            c.execute(
                "INSERT INTO enterprise_work_view_query_sessions VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    session,
                    *self._scope(user),
                    self.store._json(query.model_dump()),
                    self._signature(c, user, collection),
                    body.limit,
                    now.isoformat(),
                    expires,
                ),
            )
            for rank, (item, key) in enumerate(ordered):
                c.execute(
                    "INSERT INTO enterprise_work_view_query_rows VALUES(?,?,?,?)",
                    (session, rank, item["id"], self.store._json(key)),
                )
            return self._page(
                session,
                query,
                ordered[: body.limit],
                0,
                len(ordered) > body.limit,
                expires,
                user.identity_version,
            )

    @staticmethod
    def _page(session, query, rows, offset, more, expires, identity_version):
        next_offset = offset + len(rows)
        return {
            "session_id": session,
            "query": query.model_dump(),
            "items": [item for item, _ in rows],
            "next_cursor": stable_id("work-view-page-v1", session, next_offset) + "." + str(next_offset)
            if more
            else None,
            "has_more": more,
            "count_is_total": False,
            "expires_at": expires,
            "consistency": "full_authorized_projection_revalidation",
            "undated_position": "last",
            "identity_version": identity_version,
        }

    def validate(self, user, session_id):
        """Recheck a session without replacing its ID, rank rows or loaded window."""
        with self.store._read_snapshot() as c:
            user = self.work._admit(c, user)
            row = c.execute(
                "SELECT page_size FROM enterprise_work_view_query_sessions WHERE id=? AND tenant_id=? AND user_id=? AND identity_version=?",
                (session_id, *self._scope(user)),
            ).fetchone()
            if row is None:
                raise WorkViewError("query_expired", "查询不可用或已过期，请重新建立查询。")
            offset = row["page_size"]
        # page() already owns complete current-source/permission/signature/TTL
        # verification, including when this internal offset has no result rows.
        cursor = stable_id("work-view-page-v1", session_id, offset) + "." + str(offset)
        current = self.page(user, session_id, cursor)
        return {
            "session_id": session_id,
            "identity_version": current["identity_version"],
            "expires_at": current["expires_at"],
            "valid": True,
        }

    def page(self, user, session_id, cursor):
        # Commit maintenance before a possible expired/invalid cursor error; an
        # exception in the reader transaction must not resurrect expired rows.
        with self.store._transaction() as c:
            user = self.work._admit(c, user)
            self.cleanup(c, utc_now())
        with self.store._transaction() as c:
            user = self.work._admit(c, user)
            row = c.execute(
                "SELECT * FROM enterprise_work_view_query_sessions WHERE id=? AND tenant_id=? AND user_id=? AND identity_version=?",
                (session_id, *self._scope(user)),
            ).fetchone()
            if row is None or row["expires_at"] <= utc_now():
                raise WorkViewError("query_expired", "查询不可用或已过期，请重新建立查询。")
            try:
                digest, text = cursor.rsplit(".", 1)
                offset = int(text)
                if (
                    offset <= 0
                    or text != str(offset)
                    or digest != stable_id("work-view-page-v1", session_id, offset)
                    or offset % row["page_size"]
                ):
                    raise ValueError()
            except (ValueError, AttributeError):
                raise WorkViewError("invalid_cursor", "分页游标不属于此查询。") from None
            collection = self._collection(c, user)
            if self._signature(c, user, collection) != row["signature"]:
                raise WorkViewError("query_invalidated", "事项、期限、责任或权限已变化，请重新建立查询。")
            query = WorkQuery.model_validate(json.loads(row["query_json"]))
            self._validate_query(c, user, query, collection)
            by_id = {item["id"]: item for item in collection}
            ranks = list(
                c.execute(
                    "SELECT * FROM enterprise_work_view_query_rows WHERE session_id=? AND rank>=? ORDER BY rank LIMIT ?",
                    (session_id, offset, row["page_size"] + 1),
                )
            )
            return self._page(
                session_id,
                query,
                [(by_id[r["item_id"]], json.loads(r["sort_key"])) for r in ranks[: row["page_size"]]],
                offset,
                len(ranks) > row["page_size"],
                row["expires_at"],
                user.identity_version,
            )
