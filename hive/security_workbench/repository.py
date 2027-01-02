"""Transaction helpers over the real Store, with exact payload idempotency."""

import hashlib
import json
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar

from hive.store import AccessError, ConflictError, NotFoundError

PROJECTS = "security_projects"
ASSETS = "security_assets"
RUNS = "security_runs"
EVIDENCE = "security_evidence"
FINDINGS = "security_findings"
TRAFFIC = "security_traffic"
CHECKS = "security_check_results"
REPORTS = "security_reports"
COMMANDS = "security_commands"
_WRITE_AUTHORITY = ContextVar("security_domain_write_authority", default=frozenset())


def trusted_write(store):
    return id(store) in _WRITE_AUTHORITY.get()


def stable(*parts):
    return hashlib.sha256(
        json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def raw(store, c, actor, kind, identifier):
    row = c.execute(
        "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?", (kind, identifier, actor.tenant_id)
    ).fetchone()
    if not row:
        raise NotFoundError("安全工作区对象不存在。")
    return store._document(row)


def owned(store, c, actor, kind, identifier):
    actor = store._read_actor(c, actor)
    doc = raw(store, c, actor, kind, identifier)
    if doc["owner_id"] != actor.user_id or doc["scope"] != "private":
        raise AccessError("安全资料仅允许当前所有者访问。")
    return doc


def rows(store, c, actor, kind, project_id=None):
    documents = [
        store._document(row)
        for row in c.execute(
            "SELECT kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at "
            "FROM documents WHERE kind=? AND tenant_id=? AND owner_id=? AND scope='private' "
            "ORDER BY created_at,id",
            (kind, actor.tenant_id, actor.user_id),
        )
    ]
    return [doc for doc in documents if project_id is None or doc.get("project_id") == project_id]


class Repository:
    def __init__(self, store):
        self.store = store

    def admit(self, c, actor):
        """Fence grant/identity mutations before taking project or run locks."""
        from hive.enterprise.tool_read_access import authority_admission_guard

        authority_admission_guard(self.store, c, actor.tenant_id)
        return self.store._admit(c, actor)

    @contextmanager
    def trusted(self):
        marker = _WRITE_AUTHORITY.set(_WRITE_AUTHORITY.get() | {id(self.store)})
        try:
            yield
        finally:
            _WRITE_AUTHORITY.reset(marker)

    @contextmanager
    def transaction(self, c=None):
        with self.trusted(), nullcontext(c) if c is not None else self.store._transaction() as conn:
            yield conn

    def read(self, c=None):
        return nullcontext(c) if c is not None else self.store._read_snapshot()

    def lock(self, c, actor, key):
        if hasattr(self.store, "pool"):
            c.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(?,0))",
                (f"security:{actor.tenant_id}:{actor.user_id}:{key}",),
            )

    def command(self, c, actor, operation, resource_id, body, key):
        if not isinstance(key, str) or not 1 <= len(key) <= 200:
            raise ValueError("变更请求必须提供1至200字的幂等键。")
        identifier = stable(actor.tenant_id, actor.user_id, operation, resource_id, key)
        self.lock(c, actor, identifier)
        row = c.execute(
            "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (COMMANDS, identifier, actor.tenant_id),
        ).fetchone()
        signature = stable(body)
        if row:
            command = owned(self.store, c, actor, COMMANDS, identifier)
            if command["fingerprint"] != signature:
                raise ConflictError("相同请求键已用于不同的内容。")
            return identifier, command["result"]
        return identifier, None

    def complete(self, c, actor, identifier, body, result, project_id):
        self.store._create(
            c,
            COMMANDS,
            {"fingerprint": stable(body), "result": result, "project_id": project_id},
            actor,
            "private",
            None,
            identifier,
        )

    def event(self, c, actor, project_id, event_type, payload, task_id=None):
        return self.store._event(
            c,
            actor,
            task_id,
            "security." + event_type,
            {"project_id": project_id, **payload},
            scope="private",
            source_kind=PROJECTS,
            source_id=project_id,
        )
