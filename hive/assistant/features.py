"""Durable private assistant memory, skill, routine and canvas services.

Scheduled executions use the same idempotent turn boundary as interactive work.
The scheduler records dispatch facts; a submitted turn is never called completed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import uuid
from datetime import UTC, datetime

from hive.platform_v1.contracts import PlatformError
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

from .feature_models import (
    CanvasCreate,
    CanvasUpdate,
    Cron,
    MemoryCreate,
    MemoryUpdate,
    RoutineCreate,
    RoutineUpdate,
    SkillCreate,
    SkillPublish,
    SkillRollback,
    SkillVersion,
    aware,
)

KINDS = {name: "assistant_" + name for name in ("memories", "skills", "routines", "canvases")}


class AssistantFeatures:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        from .devices import DeviceManager

        self.devices = DeviceManager(service)

    def _references(self, actor, assistant_id=None, session_id=None, *, c=None):
        if assistant_id:
            self.service.get_assistant(actor, assistant_id, **({"c": c} if c is not None else {}))
        if session_id:
            session = self.service.get_session(actor, session_id, **({"c": c} if c is not None else {}))
            self.service.authorize_session(actor, session, c=c)
            if assistant_id and session["assistant_id"] != assistant_id:
                raise AccessError("Session does not belong to this assistant")
            return session
        return None

    def _get(self, c, kind, identifier, actor, *, write=False):
        record = self.store._get(c, KINDS.get(kind, kind), identifier, actor, write=write)
        self._references(actor, record.get("assistant_id"), record.get("session_id"), c=c)
        if kind == "memories" and not record.get("deleted_at"):
            self._source(actor, record["source"], record["assistant_id"], record.get("session_id"), c=c)
        return record

    def _list(self, actor, name, assistant_id=None, session_id=None):
        self._references(actor, assistant_id, session_id)
        result = []
        for item in self.store.list(KINDS[name], actor):
            if item.get("deleted_at"):
                continue
            if assistant_id and item.get("assistant_id") != assistant_id:
                continue
            if session_id and item.get("session_id") != session_id:
                continue
            try:
                self._references(actor, item.get("assistant_id"), item.get("session_id"))
            except (AccessError, NotFoundError, PlatformError):
                continue
            result.append(item)
        return result

    def _create(self, actor, name, data, key, request_body):
        if key is None:
            return self.store.create(KINDS[name], data, actor)
        fingerprint = hashlib.sha256(
            json.dumps(
                request_body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()
        saved, _ = self.store.create_once(
            KINDS[name], {**data, "request_fingerprint": fingerprint}, actor, key
        )
        if saved.get("request_fingerprint") != fingerprint:
            raise ConflictError("Idempotency key belongs to a different feature request")
        return saved

    def _source(self, actor, source, assistant_id, session_id, *, c=None):
        origin_session = source.get("session_id") or session_id
        if origin_session:
            self._references(actor, assistant_id, origin_session, c=c)
        if source.get("message_id"):
            message = (
                self.store._get(c, "assistant_messages", source["message_id"], actor)
                if c is not None
                else self.store.get("assistant_messages", source["message_id"], actor)
            )
            if not origin_session or message.get("session_id") != origin_session:
                raise AccessError("Memory source message must belong to its authorized session")
        if source.get("task_id"):
            if c is not None:
                self.store._get(c, "tasks", source["task_id"], actor)
            else:
                self.store.get("tasks", source["task_id"], actor)
        if source.get("kind") == "message" and not source.get("message_id"):
            raise ValueError("A message source requires message_id")
        if source.get("kind") == "task" and not source.get("task_id"):
            raise ValueError("A task source requires task_id")
        return {
            **source,
            "session_id": origin_session,
            "recorded_by": actor.user_id,
            "recorded_at": utc_now(),
        }

    def list_memories(self, actor, assistant_id=None, session_id=None):
        result = []
        for item in self._list(actor, "memories", assistant_id, session_id):
            try:
                result.append(self._memory_public(actor, item))
            except (AccessError, NotFoundError, PlatformError):
                continue
        return result

    def _memory_public(self, actor, memory):
        self._source(actor, memory["source"], memory["assistant_id"], memory.get("session_id"))
        history = []
        for revision in memory["history"]:
            try:
                self._source(actor, revision["source"], memory["assistant_id"], memory.get("session_id"))
            except (AccessError, NotFoundError, PlatformError):
                continue
            history.append(revision)
        return {**memory, "history": history}

    def context(self, actor, assistant_id, session_id, *, console_question=None):
        """Bounded reference material for the worker, with current source admission.

        Only explicitly published evaluated skills enter model context. Drafts,
        private histories, revoked source sessions and expired memories do not.
        """
        self._references(actor, assistant_id, session_id)
        result = {"memories": [], "skills": []}
        remaining = 24000
        if console_question is not None:
            from .console_memory import ranked_memories

            memories = ranked_memories(self, actor, assistant_id, console_question)[:12]
        else:
            memories = self.retrieve_memories(actor, assistant_id, limit=12)
        for memory in memories:
            content = memory["content"][: min(4000, remaining)]
            if not content:
                break
            result["memories"].append(
                {
                    "id": memory["id"],
                    "content": content,
                    "version": memory["version"],
                    "confidence": memory["confidence"],
                    "source": memory["source"],
                    "truncated": len(content) < len(memory["content"]),
                }
            )
            remaining -= len(content)
        for skill in self.list_skills(actor, assistant_id):
            if len(result["skills"]) >= 12:
                break
            published = skill.get("published_version_id")
            if not published:
                continue
            entry = (
                skill
                if skill.get("read_only")
                else next((version for version in skill["versions"] if version["id"] == published), None)
            )
            if not entry or not entry.get("evaluation", {}).get("passed"):
                continue
            content = entry["content"][: min(8000, remaining)]
            if not content:
                break
            result["skills"].append(
                {
                    "id": skill["id"],
                    "name": skill["name"],
                    "version_id": published,
                    "content": content,
                    "truncated": len(content) < len(entry["content"]),
                }
            )
            remaining -= len(content)
        return result

    @staticmethod
    def source_refs(context):
        """Keep only durable identities needed to re-admit previously injected text.

        Original source references are saved alongside the memory identity. Editing
        a memory later must not erase the authority boundary of earlier model input.
        Version fields are diagnostic; an authorized source may receive new content.
        """
        result, seen = [], set()

        def append(kind, identifier, **extra):
            if not identifier or (kind, identifier) in seen:
                return
            seen.add((kind, identifier))
            result.append({"kind": kind, "id": identifier, **extra})

        for memory in context.get("memories", []):
            append("assistant_memory", memory["id"], version=memory.get("version"))
            source = memory.get("source") or {}
            for field, kind in (
                ("session_id", "assistant_session"),
                ("message_id", "assistant_message"),
                ("task_id", "task"),
            ):
                append(kind, source.get(field))
        for skill in context.get("skills", []):
            append("assistant_skill", skill["id"], version_id=skill.get("version_id"))
        if len(result) > 128:
            raise AccessError("Too many context source references")
        return result

    def validate_context_sources(self, actor, refs):
        """Fail closed when any formerly injected reference loses current access.

        Content corrections and new versions do not force confirmation. Source
        deletion, expiry, unpublication or lost session/task access stop reuse of
        the earlier transcript/checkpoint, including an edited memory's old source.
        """
        if not isinstance(refs, list) or len(refs) > 128:
            raise AccessError("Context source references are invalid")
        skills = None
        try:
            with self.store._read_snapshot() as c:
                actor = self.store._admit(c, actor)
                for ref in refs:
                    if not isinstance(ref, dict) or not isinstance(ref.get("id"), str) or not ref["id"]:
                        raise AccessError("Context source identity is invalid")
                    kind, identifier = ref.get("kind"), ref["id"]
                    if kind == "assistant_memory":
                        memory = self._get(c, "memories", identifier, actor)
                        if memory.get("deleted_at") or (
                            memory.get("expires_at") and aware(memory["expires_at"]) <= datetime.now(UTC)
                        ):
                            raise AccessError("A previously used memory was deleted or expired")
                    elif kind == "assistant_session":
                        self._references(actor, session_id=identifier, c=c)
                    elif kind == "assistant_message":
                        message = self.store._get(c, "assistant_messages", identifier, actor)
                        self._references(actor, message.get("assistant_id"), message.get("session_id"), c=c)
                    elif kind == "task":
                        self.store._get(c, "tasks", identifier, actor)
                    elif kind == "assistant_skill":
                        if skills is None:
                            skills = {item["id"]: item for item in self.list_skills(actor)}
                        skill = skills.get(identifier)
                        if not skill or not skill.get("published_version_id"):
                            raise AccessError("A previously used skill is no longer published or visible")
                        entry = (
                            skill
                            if skill.get("read_only")
                            else next(
                                (
                                    item
                                    for item in skill["versions"]
                                    if item["id"] == skill["published_version_id"]
                                ),
                                None,
                            )
                        )
                        if not entry or not (entry.get("evaluation") or {}).get("passed"):
                            raise AccessError(
                                "A previously used skill no longer has a published evaluated version"
                            )
                    else:
                        raise AccessError("Unknown context source kind")
        except (NotFoundError, PlatformError, ValueError) as error:
            raise AccessError("Previously used reference material is no longer accessible") from error
        return True

    def retrieve_memories(self, actor, assistant_id, query="", limit=12):
        """Current-authority retrieval for the core worker; expired sources are omitted."""
        terms = {word.casefold() for word in query.split() if word.strip()}
        records = []
        for item in self.list_memories(actor, assistant_id):
            if item.get("expires_at") and aware(item["expires_at"]) <= datetime.now(UTC):
                continue
            try:
                self._source(actor, item["source"], assistant_id, item.get("session_id"))
            except (AccessError, NotFoundError, PlatformError):
                continue
            score = sum(term in item["content"].casefold() for term in terms)
            if not terms or score:
                records.append((score * item["confidence"], item))
        return [
            item
            for _, item in sorted(records, key=lambda pair: pair[0], reverse=True)[: max(0, min(limit, 100))]
        ]

    def create_memory(self, actor, body, key=None):
        data = MemoryCreate.model_validate(body).model_dump()
        self._references(actor, data["assistant_id"], data["session_id"])
        data["source"] = self._source(actor, data["source"], data["assistant_id"], data["session_id"])
        data.update(history=[], deleted_at=None)
        return self._create(actor, "memories", data, key, body)

    def update_memory(self, actor, identifier, body):
        data = MemoryUpdate.model_validate(body).model_dump(exclude_unset=True)
        version = data.pop("version")
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            old = self._get(c, "memories", identifier, actor, write=True)
            if old.get("deleted_at"):
                raise NotFoundError("Memory was deleted")
            if data.get("source") is not None:
                data["source"] = self._source(
                    actor, data["source"], old["assistant_id"], old.get("session_id")
                )
            data["history"] = [
                *old["history"],
                {
                    "content": old["content"],
                    "source": old["source"],
                    "revision": old["version"],
                    "corrected_at": utc_now(),
                },
            ]
            return self._memory_public(actor, self.store._update(c, old, actor, data, version))

    def delete_memory(self, actor, identifier, version):
        self._version(version)
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            old = self._get(c, "memories", identifier, actor, write=True)
            # Erase corrected content as well; the tombstone retains identity and time.
            return self.store._update(
                c, old, actor, {"content": "", "source": {}, "history": [], "deleted_at": utc_now()}, version
            )

    def list_skills(self, actor, assistant_id=None, session_id=None):
        result = self._list(actor, "skills", assistant_id)
        owned = {item["id"] for item in result}
        # Published projections deliberately contain no private version history or source ids.
        for item in self.store.list("assistant_skill_public", actor):
            if not item.get("published_version_id"):
                continue
            if item["skill_id"] in owned or (assistant_id and item["assistant_id"] != assistant_id):
                continue
            try:
                self.service.get_assistant(actor, item["assistant_id"])
                context = self._team_context(actor, None, require_admin=False)
                if context.company_id != item["company_id"]:
                    continue
            except (AccessError, NotFoundError, PlatformError):
                continue
            result.append({**item, "id": item["skill_id"], "read_only": True})
        return result

    @staticmethod
    def _skill_version(content, number, evaluation=None):
        return {
            "id": uuid.uuid4().hex,
            "number": number,
            "content": content,
            "evaluation": evaluation,
            "created_at": utc_now(),
        }

    def create_skill(self, actor, body, key=None):
        data = SkillCreate.model_validate(body).model_dump()
        self._references(actor, data["assistant_id"])
        first = self._skill_version(data.pop("content"), 1)
        return self._create(
            actor,
            "skills",
            {
                **data,
                "versions": [first],
                "active_version_id": first["id"],
                "published_version_id": None,
                "publication_scope": "private",
                "publication_history": [],
            },
            key,
            body,
        )

    def add_skill_version(self, actor, identifier, body):
        data = SkillVersion.model_validate(body).model_dump()
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            old = self._get(c, "skills", identifier, actor, write=True)
            entry = self._skill_version(data["content"], len(old["versions"]) + 1, data["evaluation"])
            return self.store._update(
                c,
                old,
                actor,
                {"versions": [*old["versions"], entry], "active_version_id": entry["id"]},
                data["version"],
            )

    def _team_context(self, actor, assignment_id, *, require_admin=True, c=None):
        from hive.platform_v1.identity import IdentityService
        from hive.platform_v1.persistence import PlatformRepository

        if require_admin and actor.role != "admin":
            raise AccessError("Team publication requires a current administrator")
        # Repository initialization must occur before opening our mutation transaction.
        repo = getattr(self.service, "_feature_platform_repo", None)
        if repo is None:
            if c is not None:
                raise AccessError("Team context has not been resolved")
            repo = PlatformRepository(self.store)
            self.service._feature_platform_repo = repo
        return IdentityService(repo).resolve(actor, assignment_id, c=c)

    def publish_skill(self, actor, identifier, body):
        data = SkillPublish.model_validate(body).model_dump()
        if data["scope"] == "team":
            self._team_context(actor, data["assignment_id"])
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            old = self._get(c, "skills", identifier, actor, write=True)
            target = next((item for item in old["versions"] if item["id"] == data["target_version_id"]), None)
            if target is None:
                raise NotFoundError("Skill version not found")
            if not target.get("evaluation", {}) or not target["evaluation"].get("passed"):
                raise ConflictError("Publishing requires a passed evaluation with evidence")
            if data["scope"] == "team":
                context = self._team_context(actor, data["assignment_id"], c=c)
                if not data["reviewed_for_team"]:
                    raise AccessError(
                        "Team publication requires explicit review of the exact evaluated version"
                    )
                public_id = hashlib.sha256((old["tenant_id"] + identifier).encode()).hexdigest()
                projection = {
                    "skill_id": identifier,
                    "assistant_id": old["assistant_id"],
                    "name": old["name"],
                    "content": target["content"],
                    "active_version_id": target["id"],
                    "published_version_id": target["id"],
                    "company_id": context.company_id,
                    "assignment_id": context.assignment_id,
                    "evaluation": target["evaluation"],
                }
                row = c.execute(
                    "SELECT id FROM documents WHERE kind=? AND id=?", ("assistant_skill_public", public_id)
                ).fetchone()
                if row:
                    public = self.store._get(c, "assistant_skill_public", public_id, actor, write=True)
                    self.store._update(c, public, actor, {**projection, "scope": "team"})
                else:
                    self.store._create(
                        c, "assistant_skill_public", projection, actor, "team", None, public_id
                    )
            updated = self.store._update(
                c,
                old,
                actor,
                {
                    "published_version_id": target["id"],
                    "publication_scope": data["scope"],
                    "publication_history": [
                        *old["publication_history"],
                        {
                            "target_version_id": target["id"],
                            "scope": data["scope"],
                            "published_at": utc_now(),
                        },
                    ],
                },
                data["version"],
            )
            if data["scope"] == "private":
                self._hide_public(c, actor, identifier)
            return updated

    def _hide_public(self, c, actor, identifier):
        public_id = hashlib.sha256((actor.tenant_id + identifier).encode()).hexdigest()
        row = c.execute(
            "SELECT id FROM documents WHERE kind=? AND id=?", ("assistant_skill_public", public_id)
        ).fetchone()
        if row:
            public = self.store._get(c, "assistant_skill_public", public_id, actor, write=True)
            self.store._update(c, public, actor, {"scope": "private"})

    def rollback_skill(self, actor, identifier, body):
        data = SkillRollback.model_validate(body).model_dump()
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            old = self._get(c, "skills", identifier, actor, write=True)
            if not any(item["id"] == data["target_version_id"] for item in old["versions"]):
                raise NotFoundError("Skill version not found")
            self._hide_public(c, actor, identifier)
            return self.store._update(
                c,
                old,
                actor,
                {
                    "active_version_id": data["target_version_id"],
                    "published_version_id": None,
                    "publication_scope": "private",
                },
                data["version"],
            )

    def list_routines(self, actor, assistant_id=None, session_id=None):
        return [
            self._routine_public(item) for item in self._list(actor, "routines", assistant_id, session_id)
        ]

    @staticmethod
    def _routine_public(record):
        return {key: value for key, value in record.items() if key != "webhook_secret"}

    def create_routine(self, actor, body, key=None):
        data = RoutineCreate.model_validate(body).model_dump()
        session = self._references(actor, session_id=data["session_id"])
        cron = Cron(data["cron"], data["timezone"])
        record = self._create(
            actor,
            "routines",
            {
                **data,
                "assistant_id": session["assistant_id"],
                "next_run_at": cron.next(datetime.now(UTC)).isoformat(),
                "last_run_at": None,
                "last_error": None,
                "webhook_secret": None,
                "authority_version": getattr(actor, "identity_version", None),
            },
            key,
            body,
        )
        return self._routine_public(record)

    def update_routine(self, actor, identifier, body):
        data = RoutineUpdate.model_validate(body).model_dump(exclude_unset=True)
        version = data.pop("version")
        if any(value is None for value in data.values()):
            raise ValueError("Routine fields cannot be null")
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            old = self._get(c, "routines", identifier, actor, write=True)
            combined = {**old, **data}
            cron = Cron(combined["cron"], combined["timezone"])
            if {"cron", "timezone", "enabled"}.intersection(data):
                data["next_run_at"] = cron.next(datetime.now(UTC)).isoformat()
            return self._routine_public(self.store._update(c, old, actor, data, version))

    @staticmethod
    def _version(value):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("A current positive version is required")

    def create_webhook_token(self, actor, identifier, version):
        self._version(version)
        token = secrets.token_urlsafe(40)
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            old = self._get(c, "routines", identifier, actor, write=True)
            saved = self.store._update(
                c, old, actor, {"webhook_secret": self.service.vault.seal(token)}, version
            )
        return {
            "token": token,
            "version": saved["version"],
            "url": f"/api/platform/v1/ai/routines/{identifier}/webhook",
            "signature": "HMAC-SHA256(timestamp + '.' + event_id + '.' + raw_body)",
            "headers": ["X-Assistant-Timestamp", "X-Assistant-Event-Id", "X-Assistant-Signature"],
            "max_clock_skew_seconds": 300,
        }

    def _run_record(self, c, actor, routine, event_id, trigger, now, payload_fingerprint=None):
        identifier = hashlib.sha256(
            json.dumps([routine["id"], event_id], separators=(",", ":")).encode()
        ).hexdigest()
        row = c.execute(
            "SELECT id FROM documents WHERE kind=? AND id=?", ("assistant_routine_runs", identifier)
        ).fetchone()
        if row:
            old = self.store._get(c, "assistant_routine_runs", identifier, actor)
            if old.get("payload_fingerprint") != payload_fingerprint:
                raise ConflictError("Routine event id was already used for different input")
            return old, False
        record = self.store._create(
            c,
            "assistant_routine_runs",
            {
                "routine_id": routine["id"],
                "session_id": routine["session_id"],
                "assistant_id": routine["assistant_id"],
                "event_id": event_id,
                "trigger": trigger,
                "status": "pending",
                "content": routine["content"],
                "turn_id": None,
                "error": None,
                "payload_fingerprint": payload_fingerprint,
                "scheduled_at": now.isoformat(),
            },
            actor,
            "private",
            None,
            identifier,
        )
        return record, True

    def _dispatch(self, actor, run):
        try:
            routine = self.store.get(KINDS["routines"], run["routine_id"], actor)
            with self.store._read_snapshot() as c:
                actor = self.store._admit(
                    c,
                    Principal(
                        routine["owner_id"],
                        routine["tenant_id"],
                        "",
                        "",
                        identity_version=routine.get("authority_version"),
                    ),
                )
            if not routine["enabled"]:
                raise AccessError("Routine is disabled")
            self._references(actor, routine["assistant_id"], routine["session_id"])
            receipt = self.service.submit_turn(
                actor,
                run["session_id"],
                {"content": run["content"], "mode": "task"},
                "routine:" + run["id"],
                scenario="routine",
            )
            changes = {
                "status": "submitted",
                "turn_id": receipt["turn"]["id"],
                "submitted_task_id": receipt.get("task_id"),
                "error": None,
            }
        except (AccessError, NotFoundError, ConflictError, PlatformError, ValueError) as error:
            changes = {
                "status": "blocked",
                "error": {"code": getattr(error, "code", type(error).__name__), "message": str(error)[:1000]},
            }
        with self.store._transaction() as c:
            # Save the dispatch fact after revocation too, without authorizing fresh work.
            current = self._system_get(c, "assistant_routine_runs", run["id"])
            if current["status"] != "pending":
                return current
            return self.store._update(c, current, actor, changes, current["version"])

    def run_routine(self, actor, identifier, event_id=None):
        event_id = event_id or uuid.uuid4().hex
        if not isinstance(event_id, str) or not 1 <= len(event_id) <= 200:
            raise ValueError("Provide an event id of 1-200 characters")
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            routine = self._get(c, "routines", identifier, actor, write=True)
            if not routine["enabled"]:
                raise ConflictError("Routine is disabled")
            run, _ = self._run_record(c, actor, routine, event_id, "manual", datetime.now(UTC))
        return self._dispatch(actor, run) if run["status"] == "pending" else run

    def list_routine_runs(self, actor, identifier):
        routine = self.store.get(KINDS["routines"], identifier, actor)
        self._references(actor, routine["assistant_id"], routine["session_id"])
        result = []
        for item in self.store.list("assistant_routine_runs", actor):
            if item["routine_id"] != identifier:
                continue
            projection = {key: value for key, value in item.items() if key != "content"}
            if item.get("turn_id"):
                try:
                    turn = self.store.get("assistant_turns", item["turn_id"], actor)
                    projection["turn_status"] = turn.get("status")
                except (AccessError, NotFoundError):
                    projection["turn_status"] = "unavailable"
            result.append(projection)
        return result

    @staticmethod
    def _system_get(c, kind, identifier):
        row = c.execute("SELECT * FROM documents WHERE kind=? AND id=?", (kind, identifier)).fetchone()
        if row is None:
            raise NotFoundError("Feature record not found")
        return {
            **json.loads(row["data"]),
            **{
                key: row[key]
                for key in (
                    "id",
                    "kind",
                    "tenant_id",
                    "owner_id",
                    "scope",
                    "task_id",
                    "version",
                    "created_at",
                    "updated_at",
                )
            },
        }

    def webhook(self, identifier, timestamp, event_id, signature, body):
        if not isinstance(body, bytes) or len(body) > 65536:
            raise ValueError("Webhook body exceeds 64 KiB")
        if (
            not isinstance(timestamp, str)
            or not timestamp.isdigit()
            or abs(time.time() - int(timestamp)) > 300
        ):
            raise AccessError("Webhook timestamp is missing or expired")
        if (
            not isinstance(event_id, str)
            or not 1 <= len(event_id) <= 200
            or any(ord(ch) < 32 for ch in event_id)
        ):
            raise AccessError("Webhook requires a stable event id")
        with self.store._transaction() as c:
            routine = self._system_get(c, KINDS["routines"], identifier)
            if not routine.get("webhook_secret") or not routine["enabled"]:
                raise AccessError("Webhook is disabled")
            secret = self.service.vault.open(routine["webhook_secret"])
            digest = hmac.new(
                secret.encode(), timestamp.encode() + b"." + event_id.encode() + b"." + body, hashlib.sha256
            ).hexdigest()
            if not isinstance(signature, str) or not hmac.compare_digest(
                digest, signature.removeprefix("sha256=")
            ):
                raise AccessError("Webhook signature is invalid")
            actor = self.store._admit(
                c,
                Principal(
                    routine["owner_id"],
                    routine["tenant_id"],
                    "",
                    "",
                    identity_version=routine.get("authority_version"),
                ),
            )
            self._references(actor, routine["assistant_id"], routine["session_id"], c=c)
            run, _ = self._run_record(
                c,
                actor,
                routine,
                "webhook:" + event_id,
                "webhook",
                datetime.now(UTC),
                hashlib.sha256(body).hexdigest(),
            )
        result = self._dispatch(actor, run) if run["status"] == "pending" else run
        # A trigger credential must not become read access to the private session.
        return {key: result[key] for key in ("id", "status", "created_at")}

    def tick(self, now=None):
        now = aware(now or datetime.now(UTC))
        for snapshot in self.store.list_system(KINDS["routines"]):
            if not snapshot["enabled"] or aware(snapshot["next_run_at"]) > now:
                continue
            actor = Principal(
                snapshot["owner_id"],
                snapshot["tenant_id"],
                "",
                "",
                identity_version=snapshot.get("authority_version"),
            )
            try:
                with self.store._transaction() as c:
                    actor = self.store._admit(c, actor)
                    routine = self._get(c, "routines", snapshot["id"], actor, write=True)
                    due = aware(routine["next_run_at"])
                    if not routine["enabled"] or due > now:
                        continue
                    self._references(actor, routine["assistant_id"], routine["session_id"], c=c)
                    if routine["misfire_policy"] != "skip" or (now - due).total_seconds() < 60:
                        self._run_record(c, actor, routine, "cron:" + due.isoformat(), "cron", due)
                    self.store._update(
                        c,
                        routine,
                        actor,
                        {
                            "next_run_at": Cron(routine["cron"], routine["timezone"]).next(now).isoformat(),
                            "last_run_at": now.isoformat(),
                            "last_error": None,
                        },
                        routine["version"],
                    )
            except (AccessError, NotFoundError, ConflictError, PlatformError, ValueError) as error:
                with self.store._transaction() as c:
                    current = self._system_get(c, KINDS["routines"], snapshot["id"])
                    self.store._update(
                        c,
                        current,
                        actor,
                        {
                            "enabled": False,
                            "last_error": {
                                "code": getattr(error, "code", type(error).__name__),
                                "message": str(error)[:1000],
                            },
                        },
                        current["version"],
                    )
        for run in self.store.list_system("assistant_routine_runs"):
            if run["status"] == "pending":
                actor = Principal(run["owner_id"], run["tenant_id"], "", "")
                self._dispatch(actor, run)

    def list_canvases(self, actor, assistant_id=None, session_id=None):
        return self._list(actor, "canvases", assistant_id, session_id)

    def create_canvas(self, actor, body, key=None):
        data = CanvasCreate.model_validate(body).model_dump()
        self._references(actor, data["assistant_id"], data["session_id"])
        return self._create(actor, "canvases", {**data, "versions": []}, key, body)

    def update_canvas(self, actor, identifier, body):
        data = CanvasUpdate.model_validate(body).model_dump(exclude_unset=True)
        version = data.pop("version")
        if any(value is None for value in data.values()):
            raise ValueError("Canvas fields cannot be null")
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            old = self._get(c, "canvases", identifier, actor, write=True)
            data["versions"] = [
                *old["versions"],
                {
                    "number": old["version"],
                    "html": old["html"],
                    "title": old["title"],
                    "created_at": old["updated_at"],
                },
            ]
            return self.store._update(c, old, actor, data, version)

    def preview_canvas(self, actor, identifier):
        with self.store._read_snapshot() as c:
            canvas = self._get(c, "canvases", identifier, actor)
        csp = (
            "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
            "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; "
            "object-src 'none'; frame-src 'none'; worker-src 'none'; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'self'"
        )
        # Meta repeats restrictions when an authenticated client uses iframe.srcdoc.
        import html

        document = (
            '<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="'
            + html.escape(csp, quote=True)
            + '">'
            + canvas["html"]
        )
        return document, {
            "Content-Security-Policy": csp,
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Cache-Control": "no-store",
        }
