"""Compact console projection of native assistant conversations.

The console never receives model checkpoints, raw receipts or tool arguments.
The existing assistant queue, grant checks, SSE cursor and learning service are
authoritative for both this view and the full assistant workspace.
"""
from __future__ import annotations

import time
from typing import Literal

from fastapi import Query, Request
from pydantic import Field

from hive.models import Contract
from hive.store import AccessError, NotFoundError

from .console_memory import ranked_memories, suggestions
from .contracts import AssistantCreate, AttachmentRef
from .feature_api import _call, _key
from .model_notice import model_notice
from .service import PROFILES, SESSIONS, stable

INSTRUCTIONS = (
    "你是大屏中与用户持续协作的蜂巢。用对方的语言直接回答，优先给可用结果和依据。"
    "普通对话和短查询在本轮解决。天气、价格、新闻等时效信息应使用当前授权可用的查询工具，"
    "标明时间和来源；缺少地点等必要条件时只追问缺少的内容。"
    "真正需要多方向并行研究、跨步骤交付或独立复核的工作，才用 sys_delegate 一次委托。"
    "委托目标应包含用户原意、前文必要约束和可验证的交付物。汇报可观察的进度、证据和限制。"
    "记忆中的偏好只辅助当前工作；当前明确要求优先。不要声称已存储未经系统确认的记忆。"
)
CHANNEL = "hive-console-v1"


class StartConversation(Contract):
    provider_id: str = Field(min_length=1, max_length=200)
    grant_id: str = Field(min_length=1, max_length=200)


class ConversationTurn(Contract):
    content: str = Field(min_length=1, max_length=100000)
    mode: Literal["auto", "direct", "swarm"] = "auto"
    attachments: list[AttachmentRef] = Field(default_factory=list, max_length=100)


def profile_id(user):
    return stable(CHANNEL, user.tenant_id, user.user_id)


def _brief(row, fields):
    return {key: row.get(key) for key in fields}


def _session(row):
    return _brief(row, ("id", "title", "provider_id", "grant_id", "updated_at", "assistant_id"))


def _grant_usable(row):
    return (
        not row.get("revoked")
        and (row.get("expires_at") is None or row["expires_at"] > time.time())
        and (not row.get("tools") or any(not item.startswith("security.") for item in row["tools"]))
    )


class ConsoleChat:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def directory(self, user, offset=0, limit=40):
        aid = profile_id(user)
        own = {"owner_id": user.user_id}
        providers = [
            _brief(p, ("id", "name", "model", "priority"))
            for p in self.store.query("providers", user, filters=own, limit=1000)
            if p.get("enabled", True)
        ]
        providers.sort(key=lambda p: (-(p.get("priority") or 0), p["id"]))
        grants = [
            _brief(g, ("id", "name"))
            for g in self.store.query("grants", user, filters=own, limit=1000)
            if _grant_usable(g)
        ]
        rows = self.store.query(
            SESSIONS, user, filters={**own, "assistant_id": aid, "console_chat": True, "status": "active"},
            limit=limit + 1, offset=offset, order_by=[("updated_at", "desc"), ("id", "desc")],
        )
        profiles = self.store.query(PROFILES, user, filters={**own, "id": aid}, limit=1)
        return {
            "providers": providers, "grants": grants,
            "assistant_id": aid if profiles else None,
            "enabled": not profiles or profiles[0].get("enabled", True),
            "sessions": [_session(s) for s in rows[:limit] if not s.get("context")],
            "next_offset": offset + limit if len(rows) > limit else None,
        }

    def open(self, user, body, key):
        aid = profile_id(user)
        with self.store._transaction() as c:
            user = self.store._admit(c, user)
            self.service.lock(c, user, aid)
            provider = self.service._provider(user, body.provider_id, c=c)
            grant = self.service._grant(user, body.grant_id, c=c)
            if (provider["owner_id"] != user.user_id or grant["owner_id"] != user.user_id
                    or not _grant_usable(grant)):
                raise AccessError("请选用当前账号的普通工作授权和模型。")
            try:
                profile = self.service._owned(user, PROFILES, aid, c=c)
            except NotFoundError:
                data = AssistantCreate(
                    name="蜂巢对话", description="大屏的私人对话、工作习惯与蜂群协作。",
                    instructions=INSTRUCTIONS, provider_id=body.provider_id, grant_id=body.grant_id,
                    api_format=(provider.get("routing") or {}).get("api_format", "openai"),
                ).model_dump(exclude={"scope"})
                profile = self.store._create(c, PROFILES, data, user, "private", None, aid)
            if not profile.get("enabled", True) or profile["scope"] != "private":
                raise AccessError("蜂巢对话已停用或更改了共享范围，请在数字助理中检查。")
            data = {
                "assistant_id": aid, "title": "新会话", **body.model_dump(), "console_chat": True,
                "assignment_id": None, "context": None, "status": "active",
                "event_cursor": 0, "next_message_sequence": 0,
            }
            session = self.service._create_command(
                c, user, SESSIONS, data, "private", stable(CHANNEL, key), stable(data)
            )
            return _session(session)

    def memories(self, user, offset=0):
        aid = profile_id(user)
        with self.store._read_snapshot() as c:
            self.service._owned(user, PROFILES, aid, c=c)
        entries = ranked_memories(self.service.features, user, aid)
        methods = self.service.learning.list(user, aid)
        return {
            "items": [_brief(m, ("id", "content", "version", "updated_at", "learned_from"))
                      for m in entries[offset:offset + 40]],
            "next_offset": offset + 40 if len(entries) > offset + 40 else None,
            "suggestions": suggestions(self.service, user, aid, entries),
            "learning": {
                "observed": len(methods),
                "verified": sum(bool(m.get("verified_samples")) for m in methods),
                "adopted": sum(bool(m.get("skill_id")) and m.get("status") == "published_private" for m in methods),
            },
        }

    def _progress(self, c, user, identifier):
        if not identifier:
            return None
        try:
            root = self.service._owned(user, "tasks", identifier, c=c)
        except (NotFoundError, AccessError):
            return None
        # Root ownership alone does not authorize a child that has a restricted source.
        workers = c.execute(
            "SELECT id FROM documents WHERE kind='tasks' AND tenant_id=? AND owner_id=? "
            "AND " + self.store._json_text_field("root_id") + "=? AND id<>? ORDER BY created_at,id",
            (user.tenant_id, user.user_id, identifier, identifier),
        )
        overview = {**_brief(root, ("id", "status", "blocked_reason")), "total": 0, "done": 0, "workers": []}
        for child in workers:
            try:
                row = self.service._owned(user, "tasks", child["id"], c=c)
            except (NotFoundError, AccessError):
                continue
            overview["total"] += 1
            overview["done"] += int(row["status"] == "completed")
            if len(overview["workers"]) < 8:
                overview["workers"].append({
                    "id": row["id"], "title": (row.get("title") or "协作工蜂")[:120], "status": row["status"],
                    "review": bool(row.get("is_verifier")),
                })
        return overview

    def snapshot(self, user, identifier, before=None, limit=40):
        with self.store._read_snapshot() as c:
            session = self.service.get_session(user, identifier, c=c)
            if not session.get("console_chat") or session["assistant_id"] != profile_id(user):
                raise NotFoundError("大屏会话不存在。")
            rows, more = self.service._history(c, user, identifier, before=before, limit=limit)
            self.service.protect_messages(user, rows)
            turns = self.service._turn_summaries(c, user, identifier, turn_ids={m["turn_id"] for m in rows})
            by_turn = {t["id"]: t for t in turns}
            messages = []
            for row in rows:
                item = _brief(row, ("id", "turn_id", "sequence", "role", "content", "created_at", "status", "memory_action"))
                item["attachment_count"] = len(row.get("attachments", ()))
                turn = by_turn.get(row["turn_id"])
                if row["role"] == "assistant" and turn and row["status"] != "restricted":
                    item["status"] = turn["status"]
                    item["task_id"] = turn["task_id"]
                    item["mode"] = turn.get("console_mode") or turn["mode"]
                    item["error"] = public_error(turn, row.get("tool_calls", ()))
                    item["tools"] = [_brief(call, ("name", "status")) for call in row.get("tool_calls", [])[-12:]]
                    item["swarm"] = self._progress(c, user, turn["delegated_task_id"])
                messages.append(item)
            return {
                "session": _session(session), "messages": messages, "cursor": session["event_cursor"],
                "next_before": messages[0]["sequence"] if more and messages else None,
            }


def public_error(turn, calls=()):
    status = turn.get("status")
    if status not in {"failed", "interrupted", "stopped"}:
        return None
    if status == "stopped":
        return "已停止"
    error = turn.get("error") or ""
    if turn.get("model_failure") or error == "模型连接暂时不可用。":
        completed = sum(call.get("status") == "completed" for call in calls)
        prefix = f"已有 {completed} 次工具调用完成，后续回复中断。" if completed else ""
        return prefix + model_notice(turn.get("model_failure"))
    if "授权" in error or "权限" in error:
        return "工作授权有变化，请检查系统设置后再发一条消息。"
    if "模型" in error:
        return "模型没有完成回复，请检查模型连接或重试。"
    if turn.get("delegated_task_id"):
        return "蜂群工作未完成，可查看执行详情。"
    return "回复中断，已保留当前进度。"


def compact_event(event):
    """Never put raw tool inputs, usage receipts or exception bodies on the dock."""
    data = event["payload"]
    payload = {key: data[key] for key in ("session_id", "turn_id", "message_id", "status") if key in data}
    if event["type"] == "assistant.text_delta":
        payload["text"] = data.get("text", "")
    return {"id": event["id"], "type": event["type"], "payload": payload}


def install_console_routes(router, service, principal):
    chat = ConsoleChat(service)

    @router.get("/console")
    def directory(request: Request, offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=100)):
        return _call(chat.directory, principal(request), offset, limit)

    @router.post("/console/sessions", status_code=201)
    def start(request: Request, body: StartConversation):
        return _call(chat.open, principal(request), body, _key(request))

    @router.get("/console/memories")
    def preferences(request: Request, offset: int = Query(0, ge=0)):
        return _call(chat.memories, principal(request), offset)

    @router.get("/console/sessions/{identifier}")
    def snapshot(identifier: str, request: Request, before: int | None = Query(None, ge=1),
                 limit: int = Query(40, ge=2, le=100)):
        return _call(chat.snapshot, principal(request), identifier, before, limit)

    @router.post("/console/sessions/{identifier}/turns", status_code=202)
    def send(identifier: str, request: Request, body: ConversationTurn):
        command = {
            "content": body.content, "attachments": [ref.model_dump() for ref in body.attachments],
            "mode": "task" if body.mode == "swarm" else "chat",
        }
        result = _call(service.submit_turn, principal(request), identifier, command, _key(request), console_mode=body.mode)
        return {"turn_id": result["turn"]["id"], "task_id": result["task_id"], "cursor": result["event_cursor"]}

