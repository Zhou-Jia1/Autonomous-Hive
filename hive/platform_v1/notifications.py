"""Account-specific, in-app receipts projected against current business access."""
from __future__ import annotations

from heapq import nlargest
import re

from . import catalog
from .contracts import PlatformError, now_iso


_TITLES = {
    "approval": "待审批",
    "reminder": "审批催办",
    "overdue": "审批已超时",
    "workflow_cc": "流程抄送",
    "handoff": "跨部门交接",
}


class NotificationService:
    def __init__(self, repo, authorization, records):
        self.repo = repo
        self.authorization = authorization
        self.records = records

    def _event(self, c, ctx, row, action):
        self.repo.append_event(c, ctx.tenant_id, ctx.user_id, "platform.notification." + action,
            row["id"], {"kind": row["kind"]}, source_version=row["data_version"],
            company_id=row["company_id"], dept_id=row["dept_id"])

    def deliver(self, c, ctx, user_id, kind, instance, identifier):
        """Persist a reference only. Titles and summaries are not permanent grants."""
        self.repo.lock(c, ctx.tenant_id, "notification:" + identifier)
        if self.repo.get(c, "notifications", ctx.tenant_id, identifier, missing_ok=True):
            return
        note = self.repo.insert(c, "notifications", ctx.tenant_id, {
            "user_id": user_id, "kind": kind, "instance_id": instance["id"], "read_at": None,
        }, document_id=identifier, owner_id=user_id,
            company_id=instance.get("company_id"), dept_id=instance.get("dept_id"))
        self._event(c, ctx, note, "created")

    def _source(self, c, ctx, note):
        if (note.get("owner_id") != ctx.user_id or note.get("user_id") != ctx.user_id
                or note.get("company_id") != ctx.company_id or note.get("kind") not in _TITLES):
            return None
        if note.get("instance_id"):
            return self.repo.get(c, "workflow_instances", ctx.tenant_id, note["instance_id"], missing_ok=True)
        if note["kind"] == "handoff":
            if note.get("entity") and note.get("record_id"):
                return note
            # Compatibility for handoffs linked before typed references. Never
            # echo a stored URL, arbitrary title or body into the client.
            match = re.fullmatch(r"([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*)/([a-zA-Z0-9_-]+)", note.get("link") or "")
            if match:
                return {"entity": match[1], "record_id": match[2]}
        return None

    def _project(self, c, ctx, note):
        source = self._source(c, ctx, note)
        if not source:
            return None
        entity, record_id = source["entity"], source["record_id"]
        try:
            record = self.records.get_in_transaction(c, ctx, entity, record_id)
        except PlatformError as error:
            if error.code in {"NOT_FOUND", "ENTITY_NOT_FOUND", "FORBIDDEN", "POLICY_DENIED"}:
                return None
            raise
        if record.get("company_id") != note["company_id"]:
            return None
        kind = note["kind"]
        approval = kind in {"approval", "reminder"} or (kind == "overdue" and source.get("started_by") != ctx.user_id)
        if approval and not self.authorization.visible(ctx, record, action="approve", c=c):
            return None
        defn = catalog.definition(entity)
        projected = self.authorization.project(ctx, defn, record, c=c)
        label = projected.get(defn.get("titleField")) or projected.get("code")
        body = defn["name"]
        if isinstance(label, str) and label.strip():
            body += " · " + label.strip()[:160]
        return {"id": note["id"], "kind": kind, "title": _TITLES[kind], "body": body,
                "link": f"{entity}/{record_id}", "priority": "high" if kind == "overdue" else "normal",
                "created_at": note["created_at"], "updated_at": note["updated_at"], "read_at": note.get("read_at"),
                "count": 1, "dedupe": note["id"], "channels": {"inapp": "delivered"}}

    def _visible(self, c, ctx, *, unread_only, kind=None):
        for row in self.repo.scan(c, "notifications", ctx.tenant_id, owner_id=ctx.user_id):
            if (unread_only and row.get("read_at")) or (kind and row.get("kind") != kind):
                continue
            view = self._project(c, ctx, row)
            if view:
                yield row, view

    def list(self, ctx, *, unread_only=False, kind=None, limit=100):
        with self.repo.read() as c:
            self.authorization.effective(ctx, c=c)
            unread = 0

            def views():
                nonlocal unread
                for _, view in self._visible(c, ctx, unread_only=unread_only, kind=kind):
                    if not view["read_at"]:
                        unread += 1
                    yield view

            items = nlargest(limit, views(), key=lambda r: (r["created_at"], r["id"]))
            return {"items": items, "unread": unread}

    def _one(self, c, ctx, identifier):
        row = self.repo.get(c, "notifications", ctx.tenant_id, identifier, missing_ok=True)
        view = self._project(c, ctx, row) if row else None
        if not view:
            raise PlatformError(404, "NOT_FOUND", "消息不存在或当前任职不可访问。")
        return row, view

    def get(self, ctx, identifier):
        with self.repo.read() as c:
            self.authorization.effective(ctx, c=c)
            return self._one(c, ctx, identifier)[1]

    def _read(self, c, ctx, row, stamp):
        if row.get("read_at"):
            return
        updated = self.repo.replace(c, "notifications", ctx.tenant_id, row["id"],
            {**row, "read_at": stamp}, expected_version=row["data_version"])
        self._event(c, ctx, updated, "read")

    def mark_one(self, c, ctx, identifier):
        # Use the same lock for bulk and individual reads; distinct retry keys
        # cannot double-deliver the same receipt or race on the row revision.
        self.repo.lock(c, ctx.tenant_id, "notification-receipts:" + ctx.user_id)
        row, _ = self._one(c, ctx, identifier)
        self._read(c, ctx, row, now_iso())
        # Only cache a reference in platform_commands. The response is rendered
        # against current visibility for every request, including exact retries.
        return {"id": row["id"]}

    def mark_all(self, c, ctx):
        self.repo.lock(c, ctx.tenant_id, "notification-receipts:" + ctx.user_id)
        stamp, count = now_iso(), 0
        for row, _ in self._visible(c, ctx, unread_only=True):
            self._read(c, ctx, row, stamp)
            count += 1
        return {"read": count}
