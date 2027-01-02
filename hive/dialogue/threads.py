"""A conversation turn and its native task are one private durable record."""

from __future__ import annotations

import time
import uuid
from typing import Literal

from pydantic import Field

from hive.enterprise.tool_read_access import authority_admission_guard
from hive.transaction_primitives import lock_key, stable_id
from hive.materials import filename, save_upload
from hive.models import Contract, RunCostBudget, TaskCreate
from hive.store import AccessError, ConflictError, NotFoundError
from hive.task_creation import initial_task_record
from hive.workspace_capability import file_question_language

from . import preferences as prefs

THREADS = "chat_threads"
SESSION_FIELDS = ("id", "title", "provider_id", "grant_id", "updated_at")
PAGE = 40


class OpenThread(Contract):
    provider_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=160,
        description="Null opts into this account's model routing policy.",
    )
    grant_id: str = Field(min_length=1, max_length=160)


class Send(Contract):
    content: str = Field(min_length=1, max_length=30_000)
    mode: Literal["auto", "direct", "swarm"] = "auto"
    token_budget: int | None = Field(default=None, ge=100, le=100_000_000, strict=True)
    cost_budget: RunCostBudget | None = None


def usable(grant):
    return not grant.get("revoked") and (grant.get("expires_at") is None or grant["expires_at"] > time.time())


def resources(store, c, user, session, *, selected=None):
    grant = store._get(c, "grants", session["grant_id"], user)
    if selected and session["provider_id"] is None:
        provider = store._get(c, "providers", selected["id"], user)
        if provider["owner_id"] != user.user_id:
            raise AccessError("The routing policy is limited to your own connections.")
    elif session["provider_id"] is None:
        # Policy selection never enumerates another member's shared provider.
        rows = c.execute(
            "SELECT id FROM documents WHERE tenant_id=? AND owner_id=? AND kind='providers'",
            (user.tenant_id, user.user_id),
        )
        provider = next(
            (
                p
                for row in list(rows)
                if (p := store._get(c, "providers", row["id"], user)).get("enabled", True)
            ),
            None,
        )
    else:
        provider = store._get(c, "providers", session["provider_id"], user)
    if not provider or not provider.get("enabled", True) or not usable(grant):
        raise AccessError(
            "The model or grant is unavailable. Start a conversation with an active connection."
        )
    return provider, grant


def owned(store, c, user, identifier, *, write=False):
    item = store._get(c, THREADS, identifier, user, write=write)
    if item["owner_id"] != user.user_id or item["scope"] != "private":
        raise AccessError("This conversation is private.")
    return item


def brief(user, session):
    return {**{k: session[k] for k in SESSION_FIELDS}, "assistant_id": prefs.profile(user)}


def directory(store, user, offset):
    # Providers and grants may be shared. Conversation history never is.
    active = [p for p in store.list("providers", user) if p.get("enabled", True)]
    providers = [{k: p[k] for k in ("id", "name", "model")} for p in active]
    grants = [{"id": g["id"], "name": g["name"]} for g in store.list("grants", user) if usable(g)]
    with store._read_snapshot() as c:
        user = store._read_actor(c, user)
        rows = list(
            c.execute(
                "SELECT * FROM documents WHERE kind=? AND tenant_id=? AND owner_id=? AND scope='private' "
                "ORDER BY updated_at DESC,id DESC LIMIT ? OFFSET ?",
                (THREADS, user.tenant_id, user.user_id, PAGE + 1, offset),
            )
        )
        return {
            "sessions": [brief(user, store._document(row)) for row in rows[:PAGE]],
            "assistant_id": prefs.profile(user),
            "enabled": True,
            "providers": providers,
            "grants": grants,
            "routing_available": any(p["owner_id"] == user.user_id for p in active),
            "next_offset": offset + PAGE if len(rows) > PAGE else None,
        }


def open_thread(store, user, data, key):
    identifier = stable_id("chat", prefs.profile(user), key)
    with store._transaction() as c:
        user = store._admit(c, user)
        authority_admission_guard(store, c, user.tenant_id)
        lock_key(store, c, "chat/" + identifier)
        fields = data.model_dump()
        resources(store, c, user, fields)
        try:
            thread = owned(store, c, user, identifier, write=True)
        except NotFoundError:
            thread = store._create(
                c,
                THREADS,
                {**fields, "title": "New conversation", "count": 0},
                user,
                "private",
                None,
                identifier,
            )
        if any(thread[k] != v for k, v in fields.items()):
            raise ConflictError("This conversation key is bound to a different configuration.")
        return brief(user, thread)


def send(runtime, user, session_id, data, key, files=()):
    store = runtime.store
    if not data.content.strip():
        raise ValueError("Enter a message.")
    if len(files) > 20 or (files and data.mode == "direct"):
        raise ValueError("Use Auto or Swarm for up to 20 attachments.")
    identifier = stable_id("chat-turn", prefs.profile(user), session_id, key)
    with store._read_snapshot() as c:
        thread = owned(store, c, user, session_id)
        resources(store, c, user, thread)
    # Do not lock the database while hashing or copying attachments. The file IDs
    # are unique to this attempt. Only the winning transaction creates material rows.
    staged = []
    committing = False
    try:
        left = 200_000_000
        for upload in files:
            name, uid = filename(upload.filename), uuid.uuid4().hex
            path = store.data_dir / "materials" / user.tenant_id / identifier / uid / name
            metadata = save_upload(upload.file, path, maximum=min(left, 100_000_000))
            left -= metadata["bytes"]
            staged.append((path, {"name": name, "file_id": uid, **metadata}))
        fingerprint = stable_id(data.model_dump(), [(m["name"], m["sha256"]) for _, m in staged])
        with store._transaction() as c:
            user = store._admit(c, user)
            authority_admission_guard(store, c, user.tenant_id)
            lock_key(store, c, "chat/" + session_id)
            thread = owned(store, c, user, session_id, write=True)
            _, grant = resources(store, c, user, thread)
            if files:
                from hive.tools import tool_allowed

                if not all(
                    tool_allowed(name, grant.get("tools", [])) for name in ("materials.copy", "files.read")
                ):
                    raise AccessError("Attachments require materials.copy and files.read on this grant.")
            if c.execute("SELECT 1 FROM documents WHERE kind='tasks' AND id=?", (identifier,)).fetchone():
                previous = store._get(c, "tasks", identifier, user)
                if previous.get("chat_request") != fingerprint or previous.get("chat_session") != session_id:
                    raise ConflictError("This send key is bound to a different message.")
                return {"turn_id": identifier}
            goal = data.content.strip()
            preference = prefs.command(goal) if not staged else None
            capability = file_question_language(goal) if not staged else None
            action = None
            if preference is not None:
                if prefs.sensitive(preference) or len(preference) > 600 or not preference:
                    action = "sensitive"
                    goal = "[Preference withheld]"
                else:
                    action = prefs.save(store, c, user, preference, "turn/" + identifier)
            work = (data.mode == "swarm" or staged) and not (action or capability)
            index = thread["count"] + 1
            title = "Personal preference" if action else " ".join(goal.split())[:100]
            request = TaskCreate(
                title=title,
                goal=goal,
                grant_id=thread["grant_id"],
                provider_id=thread["provider_id"],
                token_budget=data.token_budget,
                cost_budget=data.cost_budget,
                mode="hybrid",
                scope="private",
            )
            scope, fields = initial_task_record(
                request,
                extra={
                    "chat_session": session_id,
                    "chat_index": index,
                    "chat_mode": data.mode,
                    "chat_phase": "work" if work else "dialog",
                    "chat_request": fingerprint,
                    "attachment_count": len(staged),
                    **({"memory_action": action} if action else {}),
                },
            )
            store._create(c, "tasks", fields, user, scope, None, identifier)
            for _, material in staged:
                store._create(c, "materials", material, user, scope, identifier)
            store._update(c, thread, user, {"count": index, **({"title": title} if index == 1 else {})})
            committing = True
        return {"turn_id": identifier}
    finally:
        if not committing:
            for path, _ in staged:
                path.unlink(missing_ok=True)
                try:
                    path.parent.rmdir()
                except OSError:
                    pass


def control(runtime, user, identifier, action):
    store = runtime.store
    with store._read_snapshot() as c:
        task = store._get(c, "tasks", identifier, user)
        if task["owner_id"] != user.user_id or not task.get("chat_session"):
            raise NotFoundError("Conversation turn not found.")
        session = owned(store, c, user, task["chat_session"])
        if action == "resume":
            resources(store, c, user, session)
            if task["status"] not in {"blocked", "paused"}:
                raise ConflictError("Only a stopped or blocked turn can resume.")
            if task.get("blocked_reason") == "external_write":
                raise ConflictError("Reconcile the operation in the workspace before resuming.")
    runtime.control(
        user, identifier, "pause" if action == "stop" else "resume", expected_version=task["version"]
    )
    return {"turn_id": identifier}
