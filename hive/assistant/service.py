"""Transactional conversations, current authority and durable execution intents."""

from __future__ import annotations

import hashlib
import json
import time
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path

from hive.identity import active_principal, membership_guard
from hive.mcp_client import tool_allowed
from hive.models import TaskCreate
from hive.platform_v1.authorization import AuthorizationService
from hive.platform_v1.identity import IdentityService
from hive.platform_v1.persistence import PlatformRepository
from hive.store import AccessError, ConflictError, NotFoundError
from hive.task_creation import initial_task_record

from .access import validate_session_context
from .contracts import AssistantCreate, AssistantUpdate, SessionCreate, TurnCreate

PROFILES = "assistant_profiles"
SESSIONS = "assistant_sessions"
MESSAGES = "assistant_messages"
TURNS = "assistant_turns"
ACTIVE = {"queued", "running", "waiting_task", "waiting_tools"}
TERMINAL = {"completed", "failed", "stopped", "interrupted"}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def stable(*parts):
    return hashlib.sha256(canonical(parts).encode()).hexdigest()


def grant_digest(grant):
    keys = (
        "tools",
        "domains",
        "credential_ids",
        "expires_at",
        "allow_private_network",
        "max_download_bytes",
        "tool_timeout_seconds",
    )
    return stable({key: grant.get(key) for key in keys})


class AssistantService:
    def __init__(self, runtime):
        self.runtime, self.store, self.vault = runtime, runtime.store, runtime.vault
        self.data_dir = Path(runtime.tools.data_dir)
        self.repo = getattr(self.store, "_assistant_platform_repository", None) or PlatformRepository(
            self.store
        )
        self.store._assistant_platform_repository = self.repo
        with self.store._transaction() as c:
            c.execute(
                "CREATE INDEX IF NOT EXISTS assistant_engine_documents ON documents(("
                + self.store._json_text_field("execution_engine")
                + "),id) WHERE kind='tasks'"
            )
            c.execute(
                "CREATE INDEX IF NOT EXISTS assistant_reserved_documents ON documents(("
                + self.store._json_text_field("status")
                + "),id) WHERE kind='reservations'"
            )
            c.execute(
                "CREATE INDEX IF NOT EXISTS assistant_background_roots ON documents(created_at,id) WHERE kind='tasks' AND "
                + self.store._json_text_field("assistant_origin_turn_id")
                + " IS NOT NULL"
            )
            c.execute(
                "CREATE INDEX IF NOT EXISTS assistant_event_cursors ON events(tenant_id,owner_id,source_kind,source_id,id)"
            )
            c.execute(
                "CREATE INDEX IF NOT EXISTS assistant_session_documents ON documents(tenant_id,owner_id,kind,("
                + self.store._json_text_field("session_id")
                + "),created_at,id)"
            )
        self.identity = IdentityService(self.repo)
        self.authorization = AuthorizationService(self.repo)
        self._features = None
        self._learning = None
        self.platform = None
        self.store._assistant_service = self

    @property
    def features(self):
        if self._features is None:
            from .features import AssistantFeatures

            self._features = AssistantFeatures(self)
        return self._features

    @property
    def learning(self):
        if self._learning is None:
            from .learning import AssistantLearning

            self._learning = AssistantLearning(self)
        return self._learning

    def lock(self, c, principal, key):
        membership_guard(self.store, c, principal.tenant_id)
        active_principal(self.store, c, principal)
        if hasattr(self.store, "pool"):
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))", ("assistant:" + key,))

    def _owned(self, principal, kind, identifier, *, c=None):
        row = (
            self.store._get(c, kind, identifier, principal)
            if c is not None
            else self.store.get(kind, identifier, principal)
        )
        if row["owner_id"] != principal.user_id:
            raise NotFoundError("助理资源不存在。")
        return row

    def _rows(self, c, principal, kind, **filters):
        clauses, values = (
            ["kind=?", "tenant_id=?", "owner_id=?"],
            [kind, principal.tenant_id, principal.user_id],
        )
        for key, value in filters.items():
            clauses.append(self.store._json_field(key) + "=?")
            values.append(self.store._query_argument(value, True))
        return [
            self.store._document(row)
            for row in c.execute(
                "SELECT * FROM documents WHERE " + " AND ".join(clauses) + " ORDER BY created_at,id", values
            )
        ]

    def _turn_summaries(self, c, principal, session_id, *, turn_ids=None):
        # Never load the potentially large model checkpoints for a directory or
        # conversation view. Those are execution state, not display history.
        fields = (
            "session_id",
            "assistant_id",
            "mode",
            "status",
            "error",
            "generation",
            "delegated_task_id",
            "coding_run_id",
            "assistant_message_id",
            "user_message_id",
        )
        columns = [
            "id",
            "task_id",
            "created_at",
            "updated_at",
            *(self.store._json_text_field(key) + " AS " + key for key in fields),
        ]
        constraint = ""
        args = [TURNS, principal.tenant_id, principal.user_id, self.store._query_argument(session_id, True)]
        if turn_ids is not None:
            if not turn_ids:
                return []
            columns.append(self.store._json_text_field("console_mode") + " AS console_mode")
            columns.append(self.store._json_text_field("model_failure") + " AS model_failure")
            constraint = " AND id IN (" + ",".join("?" for _ in turn_ids) + ")"
            args.extend(turn_ids)
        rows = c.execute(
            "SELECT "
            + ",".join(columns)
            + " FROM documents WHERE kind=? AND tenant_id=? AND owner_id=? AND "
            + self.store._json_field("session_id")
            + "=?" + constraint + " ORDER BY created_at,id",
            args,
        )
        return [{**dict(row), "generation": int(row["generation"])} for row in rows]

    def _grant(self, principal, identifier, *, c=None):
        grant = (
            self.store._get(c, "grants", identifier, principal)
            if c is not None
            else self.store.get("grants", identifier, principal)
        )
        if grant.get("revoked") or grant.get("expires_at") is not None and grant["expires_at"] <= time.time():
            raise AccessError("助理的工作授权已撤销或过期。")
        return grant

    def _provider(self, principal, identifier, *, c=None):
        provider = (
            self.store._get(c, "providers", identifier, principal)
            if c is not None
            else self.store.get("providers", identifier, principal)
        )
        if not provider.get("enabled", True):
            raise AccessError("助理的模型连接已停用。")
        return provider

    def get_assistant(self, principal, identifier, *, c=None):
        return (
            self.store._get(c, PROFILES, identifier, principal)
            if c is not None
            else self.store.get(PROFILES, identifier, principal)
        )

    def _create_command(self, c, principal, kind, data, scope, key, fingerprint):
        if not key:
            return self.store._create(c, kind, data, principal, scope, None)
        if not isinstance(key, str) or len(key) > 200:
            raise ValueError("请求键格式无效。")
        identifier = stable(principal.tenant_id, principal.user_id, kind, key)
        self.lock(c, principal, identifier)
        old = c.execute("SELECT id FROM documents WHERE kind=? AND id=?", (kind, identifier)).fetchone()
        if old:
            saved = self._owned(principal, kind, identifier, c=c)
            if saved.get("creation_fingerprint") != fingerprint:
                raise ConflictError("同一请求键已用于不同的创建内容。")
            return saved
        return self.store._create(
            c, kind, {**data, "creation_fingerprint": fingerprint}, principal, scope, None, identifier
        )

    def create_assistant(self, principal, body, key=None):
        data = AssistantCreate.model_validate(body).model_dump()
        with self.store._transaction() as c:
            principal = self.store._admit(c, principal)
            self._grant(principal, data["grant_id"], c=c)
            self._provider(principal, data["provider_id"], c=c)
            self._route_providers(principal, data, c=c)
            if data["scope"] == "team" and principal.role != "admin":
                raise AccessError("团队助理由当前团队管理员发布。")
            scope = data.pop("scope")
            return self._create_command(c, principal, PROFILES, data, scope, key, stable(body))

    def update_assistant(self, principal, identifier, body):
        command = AssistantUpdate.model_validate(body)
        with self.store._transaction() as c:
            principal = self.store._admit(c, principal)
            current = self._owned(principal, PROFILES, identifier, c=c)
            values = {key: value for key, value in current.items() if key in AssistantCreate.model_fields}
            changes = command.model_dump(exclude_unset=True, exclude={"version"})
            data = AssistantCreate.model_validate({**values, **changes}).model_dump()
            if data["scope"] == "team" and principal.role != "admin":
                raise AccessError("团队助理由当前团队管理员发布。")
            self._grant(principal, data["grant_id"], c=c)
            self._provider(principal, data["provider_id"], c=c)
            self._route_providers(principal, data, c=c)
            return self.store._update(c, current, principal, data, command.version)

    def _route_providers(self, principal, data, *, c):
        identifiers = list(data.get("fallback_provider_ids", []))
        for route in data.get("model_routes", {}).values():
            identifiers.extend([route["provider_id"], *route.get("fallback_provider_ids", [])])
        for identifier in dict.fromkeys(identifiers):
            self._provider(principal, identifier, c=c)

    def list_assistants(self, principal, *, limit=100, offset=0):
        rows = self.store.query(
            PROFILES, principal, limit=limit, offset=offset, order_by=[("updated_at", "desc")]
        )
        return {"items": rows, "next_offset": offset + len(rows) if len(rows) == limit else None}

    def authorize_session(self, principal, session, *, c=None):
        with nullcontext(c) if c is not None else self.store._read_snapshot() as conn:
            if not validate_session_context(self.store, conn, principal, session):
                raise AccessError("会话所属的成员或任职上下文已失效。")
            if session.get("context"):
                from hive.platform_v1.contracts import PlatformContext

                self.authorization.require(PlatformContext(**session["context"]), "ai:assistant", c=conn)
        return session

    def create_session(self, principal, body, key=None):
        data = SessionCreate.model_validate(body)
        with self.store._transaction() as c:
            principal = self.store._admit(c, principal)
            assistant = self.get_assistant(principal, data.assistant_id, c=c)
            if not assistant.get("enabled", True):
                raise AccessError("助理已停用。")
            provider_id = data.provider_id or assistant["provider_id"]
            grant_id = data.grant_id or assistant["grant_id"]
            self._provider(principal, provider_id, c=c)
            self._grant(principal, grant_id, c=c)
            context = (
                self.identity.resolve(principal, data.assignment_id, c=c) if data.assignment_id else None
            )
            if context:
                self.authorization.require(context, "ai:assistant", c=c)
            return self._create_command(
                c,
                principal,
                SESSIONS,
                {
                    "assistant_id": assistant["id"],
                    "title": data.title,
                    "provider_id": provider_id,
                    "grant_id": grant_id,
                    "assignment_id": data.assignment_id,
                    "context": asdict(context) if context else None,
                    "status": "active",
                    "event_cursor": 0,
                    "next_message_sequence": 0,
                },
                "private",
                key,
                stable(body),
            )

    def get_session(self, principal, identifier, *, c=None):
        session = self._owned(principal, SESSIONS, identifier, c=c)
        return self.authorize_session(principal, session, c=c)

    def list_sessions(self, principal, *, limit=100, offset=0):
        rows = self.store.query(
            SESSIONS, principal, limit=limit, offset=offset, order_by=[("updated_at", "desc")]
        )
        visible = []
        for row in rows:
            try:
                self.authorize_session(principal, row)
                with self.store._read_snapshot() as c:
                    turns = self._turn_summaries(c, principal, row["id"])
                visible.append(
                    {
                        **row,
                        "active_turn_count": sum(t["status"] in ACTIVE for t in turns),
                        "turn_status": turns[-1]["status"] if turns else None,
                    }
                )
            except AccessError:
                continue
        return {"items": visible, "next_offset": offset + len(rows) if len(rows) == limit else None}

    def _emit(self, c, principal, session, event_type, payload):
        event = self.store._event(
            c,
            principal,
            None,
            event_type,
            {**payload, "session_id": session["id"]},
            source_kind=SESSIONS,
            source_id=session["id"],
        )
        current = self.store._get(c, SESSIONS, session["id"], principal)
        self.store._update(c, current, principal, {"event_cursor": event["id"]})
        return event

    def emit(self, principal, session_id, event_type, payload):
        with self.store._transaction() as c:
            principal = self.store._admit(c, principal)
            session = self.get_session(principal, session_id, c=c)
            return self._emit(c, principal, session, event_type, payload)

    def submit_turn(self, principal, session_id, body, key, *, scenario=None, console_mode=None):
        data = TurnCreate.model_validate(body)
        if not isinstance(key, str) or not key.strip() or len(key) > 200:
            raise ValueError("提交消息需要 Idempotency-Key。")
        identifier = stable(principal.tenant_id, principal.user_id, session_id, key)
        if scenario not in {None, "routine"}:
            raise ValueError("内部运行场景无效。")
        fingerprint = stable(data.model_dump(), scenario)
        if console_mode is not None:
            if console_mode not in {"auto", "direct", "swarm"} or scenario is not None:
                raise ValueError("大屏对话模式无效。")
            fingerprint = stable(fingerprint, console_mode)
        with self.store._transaction() as c:
            self.lock(c, principal, session_id)
            session = self.get_session(principal, session_id, c=c)
            if console_mode is not None:
                from .console_chat import profile_id

                if not session.get("console_chat") or session["assistant_id"] != profile_id(principal):
                    raise AccessError("请使用当前账号的大屏会话。")
            assistant = self.get_assistant(principal, session["assistant_id"], c=c)
            if not assistant.get("enabled", True) or session["status"] != "active":
                raise AccessError("助理或会话当前不可执行。")
            grant = self._grant(principal, session["grant_id"], c=c)
            scenario = scenario or (
                "task" if data.mode == "task" else "coding" if data.mode == "coding" else "chat"
            )
            route = assistant.get("model_routes", {}).get(scenario, {})
            provider_id = route.get("provider_id", session["provider_id"])
            api_format = route.get("api_format", assistant.get("api_format", "openai"))
            provider = self._provider(principal, provider_id, c=c)
            if session.get("console_chat") and not route:
                from hive.model_routing import ordinary_configuration

                configured = ordinary_configuration(provider)
                api_format = configured.get("api_format", "openai")
                route = {"reasoning_effort": configured.get("reasoning_effort")}
            if data.mode == "coding" and api_format != "openai":
                raise ValueError(
                    "当前 Swarm 编码中继需要 Chat Completions 兼容模型，请为编码场景选择对应连接。"
                )
            old = c.execute("SELECT id FROM documents WHERE kind=? AND id=?", (TURNS, identifier)).fetchone()
            if old:
                turn = self._owned(principal, TURNS, identifier, c=c)
                if turn["fingerprint"] != fingerprint:
                    raise ConflictError("同一请求键已提交不同的消息。")
                return {"turn": turn, "task_id": turn["task_id"], "event_cursor": session["event_cursor"]}
            for ref in data.attachments:
                material = self.store._get(c, "materials", ref.id, principal)
                if material["owner_id"] != principal.user_id or material["task_id"] != session.get(
                    "workspace_task_id"
                ):
                    raise AccessError("附件不属于当前会话。")
            if data.mode == "coding":
                if not data.repository_id:
                    raise ValueError("编码模式需要选择已上传的源码快照。")
                self.runtime.tools.coding._owned(principal, "coding_sources", data.repository_id, c=c)
                if not tool_allowed("coding.run", grant["tools"]):
                    raise AccessError("当前授权未包含蜂巢并行编码。")
            _, task_fields = initial_task_record(
                TaskCreate(
                    title=data.content[:200],
                    goal=data.content[:30000],
                    provider_id=provider_id,
                    grant_id=session["grant_id"],
                ),
                extra={
                    "execution_engine": "assistant",
                    "assistant_session_id": session_id,
                    "assistant_turn_id": identifier,
                    **({"console_chat": True} if session.get("console_chat") else {}),
                    "max_steps": None,
                },
            )
            task_fields.update(
                assistant_profile_id=assistant["id"],
                assistant_tools_snapshot=assistant.get("tools", []),
                assistant_grant_digest=grant_digest(grant),
            )
            task = self.store._create(c, "tasks", task_fields, principal, "private", None)
            sequence = session.get("next_message_sequence", 0)
            user_message = self.store._create(
                c,
                MESSAGES,
                {
                    "role": "user",
                    "content": data.content,
                    "session_id": session_id,
                    "assistant_id": assistant["id"],
                    "turn_id": identifier,
                    "status": "completed",
                    "sequence": sequence + 1,
                    "attachments": [r.model_dump() for r in data.attachments],
                },
                principal,
                "private",
                task["id"],
            )
            answer = self.store._create(
                c,
                MESSAGES,
                {
                    "role": "assistant",
                    "content": "",
                    "session_id": session_id,
                    "assistant_id": assistant["id"],
                    "turn_id": identifier,
                    "status": "queued",
                    "sequence": sequence + 2,
                    "tool_calls": [],
                },
                principal,
                "private",
                task["id"],
            )
            turn = self.store._create(
                c,
                TURNS,
                {
                    "session_id": session_id,
                    "assistant_id": assistant["id"],
                    "fingerprint": fingerprint,
                    **({"console_mode": console_mode} if console_mode else {}),
                    "content": data.content,
                    "mode": data.mode,
                    "repository_id": data.repository_id,
                    "attachments": [r.model_dump() for r in data.attachments],
                    "status": "queued",
                    "error": None,
                    "provider_id": provider_id,
                    "api_format": api_format,
                    "scenario": scenario,
                    "fallback_provider_ids": route.get(
                        "fallback_provider_ids", assistant.get("fallback_provider_ids", [])
                    ),
                    "reasoning_effort": route.get("reasoning_effort"),
                    "user_message_id": user_message["id"],
                    "assistant_message_id": answer["id"],
                    "assistant_snapshot": {
                        k: v for k, v in assistant.items() if k in AssistantCreate.model_fields
                    },
                    "grant_digest": grant_digest(grant),
                    "history_sequence": sequence,
                    "lease_until": 0,
                    "generation": 0,
                    "checkpoint": None,
                    "retry_at": 0,
                },
                principal,
                "private",
                task["id"],
                identifier,
            )
            if console_mode and not data.attachments:
                from .console_memory import remember_turn

                memory_action = remember_turn(self, c, principal, session, user_message)
                if memory_action:
                    self.store._update(c, user_message, principal, {"memory_action": memory_action})
            session = self.store._update(
                c,
                session,
                principal,
                {
                    "next_message_sequence": sequence + 2,
                    "title": data.content[:80] if session["title"] == "新会话" else session["title"],
                },
            )
            event = self._emit(
                c,
                principal,
                session,
                "assistant.turn_state",
                {
                    "turn_id": identifier,
                    "task_id": task["id"],
                    "status": "queued",
                    "message_id": answer["id"],
                },
            )
            return {"turn": turn, "task_id": task["id"], "event_cursor": event["id"]}

    def get_turn(self, principal, identifier, *, c=None):
        turn = self._owned(principal, TURNS, identifier, c=c)
        self.get_session(principal, turn["session_id"], c=c)
        return turn

    def authorize_run(self, principal, turn, *, task=None):
        if turn.get("reference_sources"):
            self.features.validate_context_sources(principal, turn["reference_sources"])
        with self.store._read_snapshot() as c:
            current = self.get_turn(principal, turn["id"], c=c)
            if current["status"] not in ACTIVE or current["generation"] != turn["generation"]:
                raise ConflictError("回复已停止或由新的执行代际接管。")
            session = self.get_session(principal, current["session_id"], c=c)
            profile = self.get_assistant(principal, current["assistant_id"], c=c)
            if not profile.get("enabled", True):
                raise AccessError("助理已停用。")
            grant = self._grant(principal, session["grant_id"], c=c)
            if grant_digest(grant) != current["grant_digest"]:
                raise AccessError("工作授权范围已变化，请在新消息中继续。")
            provider = self._provider(principal, current.get("provider_id", session["provider_id"]), c=c)
            live_task = self.store._get(c, "tasks", current["task_id"], principal)
            if live_task["status"] not in {"queued", "running", "waiting_external", "waiting_children"}:
                raise AccessError("关联任务已停止。")
            if task and not self.runtime.same_execution_generation(live_task, task):
                raise ConflictError("关联任务的执行租约已变化。")
            provider = {
                **provider,
                "api_format": current.get(
                    "api_format", current["assistant_snapshot"].get("api_format", "openai")
                ),
                "fallbacks": [
                    {"id": value, "api_format": current.get("api_format", "openai")}
                    for value in current.get("fallback_provider_ids", [])
                ],
                **(
                    {"reasoning_effort": current["reasoning_effort"]}
                    if current.get("reasoning_effort")
                    else {}
                ),
            }
            return current, session, profile, grant, provider, live_task

    def tag_sources(self, principal, turn, context):
        refs = self.features.source_refs(context)
        existing = turn.get("reference_sources", [])
        refs = list({canonical(r): r for r in [*existing, *refs]}.values())
        self.features.validate_context_sources(principal, refs)
        with self.store._transaction() as c:
            current = self.get_turn(principal, turn["id"], c=c)
            if current["generation"] != turn["generation"] or current["status"] != "running":
                raise ConflictError("回复已停止。")
            saved = self.store._update(c, current, principal, {"reference_sources": refs})
            message = self.store._get(c, MESSAGES, current["assistant_message_id"], principal)
            self.store._update(c, message, principal, {"reference_sources": refs})
            return saved

    def append_text(self, principal, identifier, text, *, generation=None):
        if not text:
            return
        with self.store._transaction() as c:
            principal = self.store._admit(c, principal)
            turn = self.get_turn(principal, identifier, c=c)
            if (
                turn["status"] not in {"queued", "running"}
                or generation is not None
                and turn["generation"] != generation
            ):
                raise ConflictError("回复已停止。")
            session = self.get_session(principal, turn["session_id"], c=c)
            message = self._owned(principal, MESSAGES, turn["assistant_message_id"], c=c)
            if len(message["content"]) + len(text) > 2_000_000:
                raise ValueError("本条回复过长，请将详细结果保存为文件。")
            self.store._update(
                c, message, principal, {"content": message["content"] + text, "status": "streaming"}
            )
            return self._emit(
                c,
                principal,
                session,
                "assistant.text_delta",
                {
                    "turn_id": identifier,
                    "task_id": turn["task_id"],
                    "message_id": message["id"],
                    "text": text,
                },
            )

    def finish(self, principal, identifier, status, *, error=None, generation=None, model_failure=None):
        if status not in TERMINAL:
            raise ValueError("回复终态无效。")
        with self.store._transaction() as c:
            principal = self.store._admit(c, principal)
            turn = self.get_turn(principal, identifier, c=c)
            if turn["status"] in TERMINAL:
                return turn
            if generation is not None and turn["generation"] != generation:
                raise ConflictError("执行代际已变化。")
            message = self._owned(principal, MESSAGES, turn["assistant_message_id"], c=c)
            self.store._update(c, message, principal, {"status": status, "error": error})
            changed = self.store._update(
                c, turn, principal, {"status": status, "error": error, "lease_until": 0,
                                     **({"model_failure": model_failure} if model_failure else {})}
            )
            task = self.store._get(c, "tasks", turn["task_id"], principal)
            if task["status"] not in {"cancelled", "paused", "failed", "completed"}:
                task_status = (
                    "completed"
                    if status == "completed"
                    else "cancelled"
                    if status == "stopped"
                    else "blocked"
                )
                updates = {"status": task_status, "lease_until": 0, "error": error}
                if status == "completed":
                    artifact = self.store._create(
                        c,
                        "artifacts",
                        {
                            "summary": message["content"][:1200],
                            "status": "produced",
                            "reference_sources": message.get("reference_sources", []),
                            "output": {
                                "content": message["content"],
                                "turn_id": identifier,
                                "session_id": turn["session_id"],
                            },
                            "evidence": [],
                            "lessons": [],
                        },
                        principal,
                        "private",
                        task["id"],
                    )
                    updates["assistant_artifact_id"] = artifact["id"]
                self.store._update(c, task, principal, updates)
            session = self.get_session(principal, turn["session_id"], c=c)
            self._emit(
                c,
                principal,
                session,
                "assistant.turn_state",
                {
                    "turn_id": identifier,
                    "task_id": turn["task_id"],
                    "message_id": message["id"],
                    "status": status,
                    "error": error,
                },
            )
            return changed

    def stop(self, principal, identifier, reason, *, stop_task=False):
        turn = self.get_turn(principal, identifier)
        if stop_task and turn.get("delegated_task_id"):
            self.runtime.control(principal, turn["delegated_task_id"], "cancel")
        if stop_task and turn.get("coding_run_id"):
            self.runtime.tools.coding.cancel(principal, turn["coding_run_id"], reason)
        if stop_task:
            for run in self.store.query(
                "coding_runs", principal, filters={"origin_task_id": turn["task_id"]}, limit=1000
            ):
                self.runtime.tools.coding.cancel(principal, run["id"], reason)
        return self.finish(principal, identifier, "stopped", error=reason)

    def resume(self, principal, identifier):
        prior = self.get_turn(principal, identifier)
        if prior.get("reference_sources"):
            self.features.validate_context_sources(principal, prior["reference_sources"])
        with self.store._transaction() as c:
            self.lock(c, principal, prior["session_id"])
            turn = self.get_turn(principal, identifier, c=c)
            if turn["status"] not in {"interrupted", "failed", "stopped"}:
                raise ConflictError("当前回复不能恢复。")
            session = self.get_session(principal, turn["session_id"], c=c)
            grant = self._grant(principal, session["grant_id"], c=c)
            if grant_digest(grant) != turn["grant_digest"]:
                raise AccessError("原执行授权范围已经变化，请使用新消息继续。")
            task = self.store._get(c, "tasks", turn["task_id"], principal)
            self.store._update(
                c,
                task,
                principal,
                {"status": "queued", "lease_until": 0, "lease_epoch": task["lease_epoch"] + 1, "error": None},
            )
            self.store._update(
                c,
                self.store._get(c, MESSAGES, turn["assistant_message_id"], principal),
                principal,
                {"status": "queued", "error": None},
            )
            saved = self.store._update(
                c,
                turn,
                principal,
                {"status": "queued", "error": None, "model_failure": None, "lease_until": 0,
                 "generation": turn["generation"] + 1},
            )
            self._emit(
                c,
                principal,
                session,
                "assistant.turn_state",
                {"turn_id": identifier, "status": "queued", "task_id": task["id"]},
            )
            return saved

    def checkpoint(self, principal, turn, checkpoint, **changes):
        def update(current):
            if current["generation"] != turn["generation"] or current["status"] not in ACTIVE:
                raise ConflictError("执行代际已停止。")
            return {"checkpoint": checkpoint, **changes}

        return self.store.mutate(TURNS, turn["id"], principal, update)

    def retire(self, row, reason):
        """Record a lost-authority stop without reading or publishing its content."""
        with self.store._transaction() as c:
            raw = c.execute(
                "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (TURNS, row["id"], row["tenant_id"]),
            ).fetchone()
            if not raw:
                return
            turn = self.store._document(raw)
            if (
                turn["owner_id"] != row["owner_id"]
                or turn["generation"] != row["generation"]
                or turn["status"] not in ACTIVE
            ):
                return
            actor = self.store._system_principal(row["tenant_id"], row["owner_id"])
            task_row = c.execute(
                "SELECT * FROM documents WHERE kind='tasks' AND id=? AND tenant_id=?",
                (turn["task_id"], row["tenant_id"]),
            ).fetchone()
            if task_row:
                task = self.store._document(task_row)
                if (
                    task["owner_id"] != row["owner_id"]
                    or task.get("assistant_turn_id") != turn["id"]
                    or task.get("execution_engine") != "assistant"
                ):
                    raise ConflictError("退役记录与原助理任务不符。")
                if task["status"] not in {"completed", "cancelled", "failed"}:
                    self.store._update(
                        c,
                        task,
                        actor,
                        {
                            "status": "blocked",
                            "blocked_reason": "authority",
                            "error": reason[:1000],
                            "lease_until": 0,
                            "lease_epoch": task["lease_epoch"] + 1,
                        },
                    )
            self.store._update(
                c, turn, actor, {"status": "interrupted", "error": reason[:1000], "lease_until": 0}
            )
            message_row = c.execute(
                "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (MESSAGES, turn["assistant_message_id"], row["tenant_id"]),
            ).fetchone()
            if message_row:
                message = self.store._document(message_row)
                if message["owner_id"] == row["owner_id"] and message.get("turn_id") == turn["id"]:
                    self.store._update(c, message, actor, {"status": "interrupted", "error": reason[:1000]})

    def claim(self, principal, identifier, worker_id):
        observed = self.get_turn(principal, identifier)
        with self.store._transaction() as c:
            self.lock(c, principal, observed["session_id"])
            turn = self.get_turn(principal, identifier, c=c)
            if turn["session_id"] != observed["session_id"]:
                raise ConflictError("会话绑定在领取前发生变化。")
            if turn["status"] != "queued" or turn.get("retry_at", 0) > time.time():
                raise ConflictError("回复已经由其他工作者接管。")
            # Under the session lock, check only for an ordering conflict. Older
            # turns can contain large tool/model checkpoints that must not be
            # loaded twice just to claim the next message.
            session_key = self.store._json_text_field("session_id")
            status = self.store._json_text_field("status")
            lease = self.store._json_number("lease_until")
            conflict = c.execute(
                "SELECT 1 FROM documents WHERE kind=? AND tenant_id=? AND owner_id=? AND id<>? "
                f"AND {session_key}=? AND (({status}='running' AND {lease}>?) OR "
                f"({status}='queued' AND (created_at<? OR (created_at=? AND id<?)))) LIMIT 1",
                (TURNS, principal.tenant_id, principal.user_id, identifier, turn["session_id"],
                 time.time(), turn["created_at"], turn["created_at"], identifier),
            ).fetchone()
            if conflict is not None:
                raise ConflictError("当前会话按消息顺序执行。")
            session = self.get_session(principal, turn["session_id"], c=c)
            grant = self._grant(principal, session["grant_id"], c=c)
            if grant_digest(grant) != turn["grant_digest"]:
                raise AccessError("工作授权范围已变化。")
            task = self.store._get(c, "tasks", turn["task_id"], principal)
            task = self.store._update(
                c,
                task,
                principal,
                {
                    "status": "running",
                    "lease_epoch": task["lease_epoch"] + 1,
                    "lease_owner": worker_id,
                    "lease_until": time.time() + 180,
                },
            )
            turn = self.store._update(
                c,
                turn,
                principal,
                {
                    "status": "running",
                    "generation": turn["generation"] + 1,
                    "lease_until": time.time() + 180,
                    "worker_id": worker_id,
                },
            )
            self._emit(
                c,
                principal,
                session,
                "assistant.turn_state",
                {"turn_id": identifier, "task_id": task["id"], "status": "running"},
            )
            return turn, task

    def turn_context(self, principal, turn):
        if turn.get("console_mode"):
            return self.features.context(
                principal, turn["assistant_id"], turn["session_id"], console_question=turn["content"]
            )
        return self.features.context(principal, turn["assistant_id"], turn["session_id"])

    def delegate(self, principal, turn, goal):
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 100000:
            raise ValueError("蜂巢委托目标必须是 1 到 100000 个字符。")
        context = self.turn_context(principal, turn)
        self.tag_sources(principal, turn, context)
        prior_requests = []
        if turn.get("console_mode") == "swarm":
            # Keep a short user-only trail for explicit follow-ups such as
            # "按上面两个方案做对比". Do not forward model/tool transcripts.
            previous = self.history(principal, turn["session_id"], before=turn["history_sequence"] + 1, limit=10)
            prior_requests = [
                m["content"][:1000] for m in previous["items"]
                if m["role"] == "user" and not m.get("memory_action") and m["status"] == "completed"
            ][-3:]
        with self.store._transaction() as c:
            self.lock(c, principal, turn["id"])
            current = self.get_turn(principal, turn["id"], c=c)
            if current["status"] != "running" or current["generation"] != turn["generation"]:
                raise ConflictError("回复已停止。")
            session = self.get_session(principal, current["session_id"], c=c)
            self._grant(principal, session["grant_id"], c=c)
            self._provider(principal, session["provider_id"], c=c)
            identifier = stable("assistant-delegate", turn["id"], goal)
            old = c.execute("SELECT id FROM documents WHERE kind='tasks' AND id=?", (identifier,)).fetchone()
            if old:
                return self.store._get(c, "tasks", identifier, principal)
            # TaskCreate has a bounded display goal. Preserve a larger explicit
            # request in the root execution context instead of silently clipping
            # its final requirements; children and verifiers inherit that context.
            goal_summary = (
                goal
                if len(goal) <= 30000
                else "按 assistant_context.request 中保存的完整要求执行并验收。该字段保留全部原始要求，不能仅按本标题推断任务。"
            )
            _, fields = initial_task_record(
                TaskCreate(
                    title=goal[:200],
                    goal=goal_summary,
                    grant_id=session["grant_id"],
                    provider_id=current.get("provider_id", session["provider_id"]),
                    mode="hybrid",
                ),
                extra={
                    "assistant_session_id": session["id"],
                    "assistant_origin_turn_id": turn["id"],
                    "assistant_api_format": current.get("api_format", "openai"),
                    "assistant_reasoning_effort": current.get("reasoning_effort"),
                    "assistant_model_routes": current["assistant_snapshot"].get("model_routes", {}),
                    "assistant_profile_id": current["assistant_id"],
                    "assistant_tools_snapshot": current["assistant_snapshot"].get("tools", []),
                    "assistant_grant_digest": current["grant_digest"],
                    "assistant_context": {
                        "instructions": current["assistant_snapshot"]["instructions"],
                        "references": context,
                        **({"recent_user_requests_for_reference_only": prior_requests} if prior_requests else {}),
                        **({"request": goal} if len(goal) > 30000 else {}),
                    },
                },
            )
            return self.store._create(c, "tasks", fields, principal, "private", None, identifier)

    def prepare_inputs(self, principal, turn, task):
        from hive.materials import save_upload

        for ref in turn.get("attachments", []):
            material, source = self.runtime.tools.materials.path(principal, ref["id"])
            session = self.get_session(principal, turn["session_id"])
            if material["task_id"] != session.get("workspace_task_id"):
                raise AccessError("附件不属于当前会话。")
            if hashlib.sha256(source.read_bytes()).hexdigest() != material["sha256"]:
                raise ValueError("会话附件完整性验证失败。")
            target = self.runtime.tools.scoped_path(
                task, "inputs/" + material["file_id"][:12] + "-" + material["name"]
            )
            if not target.exists():
                with source.open("rb") as stream:
                    save_upload(stream, target)

    def record_tool(self, principal, turn, call, result=None, *, status="running"):
        with self.store._transaction() as c:
            message = self._owned(principal, MESSAGES, turn["assistant_message_id"], c=c)
            current = self.get_turn(principal, turn["id"], c=c)
            if current["generation"] != turn["generation"] or current["status"] != "running":
                raise ConflictError("回复已停止。")
            calls = list(message.get("tool_calls", []))
            item = {
                "id": call["id"],
                "name": call["name"],
                "arguments": call.get("arguments", {}),
                "status": status,
                "receipt": result,
            }
            index = next((i for i, r in enumerate(calls) if r["id"] == call["id"]), None)
            if index is None:
                calls.append(item)
            else:
                calls[index] = item
            self.store._update(c, message, principal, {"tool_calls": calls})
            session = self.get_session(principal, turn["session_id"], c=c)
            self._emit(
                c,
                principal,
                session,
                "assistant.tool_completed" if status != "running" else "assistant.tool_started",
                {"turn_id": turn["id"], "task_id": turn["task_id"], "tool_call": item},
            )

    def detail(self, principal, identifier):
        with self.store._read_snapshot() as c:
            session = self.get_session(principal, identifier, c=c)
            messages, more = self._history(c, principal, identifier, limit=200)
            turns = self._turn_summaries(c, principal, identifier)
            for message in messages:
                if message.get("reference_sources"):
                    try:
                        self.features.validate_context_sources(principal, message["reference_sources"])
                    except (AccessError, NotFoundError):
                        message.update(
                            content="本条回复的部分来源已不可访问。", tool_calls=[], status="restricted"
                        )
            session_field = self.store._json_field("assistant_session_id")
            root_field = self.store._json_text_field("root_id")
            tasks = [
                self.store._document(r)
                for r in c.execute(
                    "SELECT * FROM documents WHERE kind='tasks' AND tenant_id=? AND owner_id=? AND ("
                    + session_field
                    + "=? OR "
                    + root_field
                    + " IN (SELECT id FROM documents WHERE kind='tasks' AND tenant_id=? AND owner_id=? AND "
                    + session_field
                    + "=?)) ORDER BY created_at,id",
                    (
                        principal.tenant_id,
                        principal.user_id,
                        self.store._query_argument(identifier, True),
                        principal.tenant_id,
                        principal.user_id,
                        self.store._query_argument(identifier, True),
                    ),
                )
            ]
            tasks = [
                t
                for t in tasks
                if t.get("execution_engine") != "assistant_workspace"
                and self.store._parent_readable(c, t, principal)
            ]
            artifacts = []
            for task in tasks:
                for row in c.execute(
                    "SELECT * FROM documents WHERE kind='artifacts' AND tenant_id=? AND task_id=? AND owner_id=?",
                    (principal.tenant_id, task["id"], principal.user_id),
                ):
                    artifact = self.store._document(row)
                    if self.store._parent_readable(c, artifact, principal):
                        artifacts.append(artifact)
            return {
                "session": session,
                "messages": messages,
                "turns": [self.public_turn(t) for t in turns],
                "tasks": tasks,
                "artifacts": artifacts,
                "event_cursor": session["event_cursor"],
                "messages_has_more": more,
                "messages_next_before": messages[0]["sequence"] if more and messages else None,
            }

    def _history(self, c, principal, identifier, *, before=None, limit=200):
        session_field, sequence_field = (
            self.store._json_field("session_id"),
            self.store._json_text_field("sequence"),
        )
        clauses, params = (
            ["kind=?", "tenant_id=?", "owner_id=?", session_field + "=?"],
            [MESSAGES, principal.tenant_id, principal.user_id, self.store._query_argument(identifier, True)],
        )
        if before is not None:
            clauses.append("CAST(" + sequence_field + " AS BIGINT)<?")
            params.append(before)
        params.append(limit + 1)
        rows = list(
            c.execute(
                "SELECT * FROM documents WHERE "
                + " AND ".join(clauses)
                + " ORDER BY CAST("
                + sequence_field
                + " AS BIGINT) DESC LIMIT ?",
                params,
            )
        )
        messages = [self.store._document(r) for r in rows[:limit]]
        messages.reverse()
        return messages, len(rows) > limit

    def protect_messages(self, principal, messages):
        # A page often contains many replies backed by identical references.
        # Keep all decisions local to this page and this principal.
        checked = {}
        for message in messages:
            if message.get("reference_sources"):
                refs = message["reference_sources"]
                signature = canonical(refs)
                if signature not in checked:
                    try:
                        self.features.validate_context_sources(principal, refs)
                        checked[signature] = True
                    except (AccessError, NotFoundError):
                        checked[signature] = False
                if not checked[signature]:
                    message.update(content="本条回复的部分来源已不可访问。", tool_calls=[], status="restricted")

    def history(self, principal, identifier, *, before=None, limit=100):
        with self.store._read_snapshot() as c:
            self.get_session(principal, identifier, c=c)
            messages, more = self._history(
                c, principal, identifier, before=before, limit=min(max(limit, 1), 500)
            )
            self.protect_messages(principal, messages)
            return {
                "items": messages,
                "has_more": more,
                "next_before": messages[0]["sequence"] if more and messages else None,
            }

    @staticmethod
    def public_turn(turn):
        fields = (
            "id",
            "session_id",
            "assistant_id",
            "task_id",
            "mode",
            "status",
            "error",
            "generation",
            "created_at",
            "updated_at",
            "delegated_task_id",
            "coding_run_id",
            "assistant_message_id",
            "user_message_id",
        )
        return {key: turn.get(key) for key in fields}

    def events(self, principal, identifier, *, after=0, limit=200):
        with self.store._read_snapshot() as c:
            self.get_session(principal, identifier, c=c)
            rows = list(
                c.execute(
                    "SELECT * FROM events WHERE tenant_id=? AND owner_id=? AND source_kind=? AND source_id=? AND event_type LIKE ? AND id>? ORDER BY id LIMIT ?",
                    (
                        principal.tenant_id,
                        principal.user_id,
                        SESSIONS,
                        identifier,
                        "assistant.%",
                        after,
                        min(max(limit, 1), 500),
                    ),
                )
            )
            items = []
            for row in rows:
                payload, event_type = json.loads(row["payload"]), row["event_type"]
                if not self.store._event_readable(c, row, principal):
                    payload = {
                        "session_id": identifier,
                        "turn_id": payload.get("turn_id"),
                        "status": "restricted",
                    }
                    event_type = "assistant.content_restricted"
                items.append(
                    {
                        "id": row["id"],
                        "event_type": event_type,
                        "type": event_type,
                        "payload": payload,
                        "created_at": row["created_at"],
                    }
                )
            return {"items": items, "next_cursor": items[-1]["id"] if items else after}

    def workspace(self, principal):
        providers = self.store.query("providers", principal, limit=1000)
        grants = self.store.query("grants", principal, limit=1000)
        assignments = []
        try:
            assignments = self.identity.contexts(principal)
        except (ValueError, AccessError):
            pass
        assistants, sessions = self.list_assistants(principal), self.list_sessions(principal)
        desktop_ready, desktop_reason = (False, "执行电脑服务尚未安装。")
        if getattr(self, "desktops", None):
            desktop_ready, desktop_reason = self.desktops.driver.available()
        return {
            "user": principal.as_dict(),
            "assistants": assistants["items"],
            "sessions": sessions["items"],
            "assistants_next_offset": assistants["next_offset"],
            "sessions_next_offset": sessions["next_offset"],
            "providers": [
                {k: r.get(k) for k in ("id", "name", "model", "enabled", "max_output_tokens")}
                for r in providers
            ],
            "grants": [
                {k: r.get(k) for k in ("id", "name", "tools", "expires_at", "revoked")} for r in grants
            ],
            "assignments": assignments,
            "capabilities": {
                "chat": True,
                "tools": True,
                "coding": {"enabled": self.runtime.tools.coding.health()["ready"]},
                "desktop": {"enabled": desktop_ready, "reason": desktop_reason},
            },
        }

    def session_workspace(self, principal, identifier):
        detail = self.detail(principal, identifier)
        files, coding = [], []
        for task in detail["tasks"]:
            view = self.runtime.tools.materials.workspace(
                principal, task["id"], include_inputs=True, universe=False
            )
            files.extend(view.get("files", []))
        for run in self.runtime.tools.coding.list(principal, limit=200)["items"]:
            if run["task_id"] in {task["id"] for task in detail["tasks"]} or run.get("origin_task_id") in {
                task["id"] for task in detail["tasks"]
            }:
                coding.append(run)
        return {
            "files": files,
            "artifacts": detail["artifacts"],
            "tasks": detail["tasks"],
            "coding_runs": coding,
            "capabilities": self.workspace(principal)["capabilities"],
        }

    def upload(self, principal, identifier, name, stream):
        with self.store._transaction() as c:
            self.lock(c, principal, identifier)
            session = self.get_session(principal, identifier, c=c)
            task_id = session.get("workspace_task_id")
            if not task_id:
                _, fields = initial_task_record(
                    TaskCreate(title="会话附件", goal="保存用户上传的会话材料"),
                    extra={
                        "status": "waiting_external",
                        "execution_engine": "assistant_workspace",
                        "assistant_session_id": identifier,
                    },
                )
                task_id = self.store._create(c, "tasks", fields, principal, "private", None)["id"]
                self.store._update(c, session, principal, {"workspace_task_id": task_id})
        return self.runtime.tools.materials.upload(principal, task_id, name, stream)
