"""Local durable storage adapter.

Public operations return plain dictionaries and identities. SQLite is an implementation
detail of the local adapter; production adapters can retain the same operation boundary,
including the multi-document budget transactions.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from hive.queries import DocumentQueries
from hive.retrieval import memory_terms


class ConflictError(ValueError):
    """A version, state or resource limit prevents the requested change."""


class NotFoundError(ValueError):
    """The resource does not exist in the caller's tenant."""


class AccessError(ValueError):
    """The caller is not authorized to perform this operation."""


@dataclass(frozen=True)
class Principal:
    user_id: str
    tenant_id: str
    name: str
    email: str
    role: str = "member"
    identity_version: int | None = None

    def as_dict(self) -> dict:
        return {key: value for key, value in asdict(self).items() if key != "identity_version"}


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


_METADATA = {"id", "kind", "tenant_id", "owner_id", "scope", "task_id", "version", "created_at", "updated_at"}
_ACTOR_CONTEXT = ContextVar("hive_request_actor", default=None)


class Store(DocumentQueries):
    """Per-operation connections, WAL durability and serialized atomic mutations."""

    integrity_errors = (sqlite3.IntegrityError,)

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "hive.db"
        self._lock = threading.RLock()
        # A bare adapter accepts trusted in-process Principals. Binding Auth or
        # Runtime enrolls it in current-member enforcement before serving work.
        self.identity_required = False
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS documents (
                    kind TEXT NOT NULL, id TEXT NOT NULL, tenant_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL, scope TEXT NOT NULL CHECK(scope IN ('private','team')),
                    task_id TEXT, data TEXT NOT NULL, version INTEGER NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(kind,id)
                );
                CREATE INDEX IF NOT EXISTS documents_access
                    ON documents(kind,tenant_id,owner_id,scope);
                CREATE INDEX IF NOT EXISTS documents_task ON documents(tenant_id,task_id,kind);
                CREATE TABLE IF NOT EXISTS document_tombstones (
                    kind TEXT NOT NULL, id TEXT NOT NULL, tenant_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL, scope TEXT NOT NULL, task_id TEXT,
                    PRIMARY KEY(kind,id)
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL, scope TEXT NOT NULL, task_id TEXT,
                    event_type TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL,
                    source_kind TEXT, source_id TEXT, task_owner_id TEXT, task_scope TEXT
                );
                CREATE INDEX IF NOT EXISTS events_access ON events(tenant_id,task_id,id);
                CREATE INDEX IF NOT EXISTS events_cell_witness ON events(tenant_id,source_kind,source_id,event_type);
                CREATE TABLE IF NOT EXISTS runtime_nodes (
                    id TEXT PRIMARY KEY, metrics TEXT NOT NULL, expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tenants (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
                    name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
                    role TEXT NOT NULL CHECK(role IN ('admin','member')),
                    password_hash TEXT NOT NULL, salt TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    created_at REAL NOT NULL, expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
                CREATE TABLE IF NOT EXISTS invitations (
                    token_hash TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
                    creator_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    created_at REAL NOT NULL, expires_at REAL NOT NULL, used_at REAL
                );
                CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS memory_terms (
                    tenant_id TEXT NOT NULL, document_id TEXT NOT NULL, term TEXT NOT NULL,
                    PRIMARY KEY(tenant_id,document_id,term)
                );
                CREATE INDEX IF NOT EXISTS memory_terms_lookup ON memory_terms(tenant_id,term,document_id);
            """)
            from hive.content_schema import SCHEMA as content_schema

            connection.executescript(content_schema)
            # Serialize upgrades across Store instances/processes as well as normal writes.
            connection.execute("BEGIN IMMEDIATE")
            try:
                tombstone_columns = {
                    row["name"] for row in connection.execute("PRAGMA table_info(document_tombstones)")
                }
                if "task_id" not in tombstone_columns:
                    connection.execute("ALTER TABLE document_tombstones ADD COLUMN task_id TEXT")
                event_columns = {row["name"] for row in connection.execute("PRAGMA table_info(events)")}
                for column in ("task_owner_id", "task_scope"):
                    if column not in event_columns:
                        connection.execute(f"ALTER TABLE events ADD COLUMN {column} TEXT")
                # Historical parent visibility is unknowable for old rows. Keep them private
                # to their original event owner instead of inferring a broader current ACL.
                connection.execute("""UPDATE events SET scope='private',task_scope='private',task_owner_id=owner_id
                    WHERE task_id IS NOT NULL AND (task_scope IS NULL OR task_owner_id IS NULL)""")
                migration = "legacy_nested_event_acl_v1"
                if (
                    connection.execute(
                        "SELECT 1 FROM schema_migrations WHERE version=?", (migration,)
                    ).fetchone()
                    is None
                ):
                    # Old complete snapshots recorded the immediate task only, so they
                    # cannot prove historical visibility through a legacy ancestor.
                    connection.execute("""UPDATE events
                        SET scope='private',task_scope='private',task_owner_id=owner_id
                        WHERE EXISTS (
                            SELECT 1 FROM documents d WHERE d.kind='tasks' AND d.id=events.task_id
                            AND d.tenant_id=events.tenant_id AND d.task_id IS NOT NULL
                        ) OR EXISTS (
                            SELECT 1 FROM document_tombstones d WHERE d.kind='tasks' AND d.id=events.task_id
                            AND d.tenant_id=events.tenant_id AND d.task_id IS NOT NULL
                        )""")
                    connection.execute("INSERT INTO schema_migrations(version) VALUES(?)", (migration,))
                migration = "legacy_tombstone_acl_v1"
                if (
                    connection.execute(
                        "SELECT 1 FROM schema_migrations WHERE version=?", (migration,)
                    ).fetchone()
                    is None
                ):
                    # Older tombstones discarded ancestry. Their original task owner
                    # is the only audience we can establish without broadening access.
                    connection.execute("""UPDATE document_tombstones SET scope='private'
                        WHERE kind='tasks' AND task_id IS NULL""")
                    connection.execute("""UPDATE events
                        SET scope='private',task_scope='private',task_owner_id=owner_id
                        WHERE EXISTS (
                            SELECT 1 FROM document_tombstones d WHERE d.kind='tasks' AND d.id=events.task_id
                            AND d.tenant_id=events.tenant_id AND d.task_id IS NULL
                        )""")
                    connection.execute("INSERT INTO schema_migrations(version) VALUES(?)", (migration,))
                self._migrate_memory_index(connection)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def _index_memory(self, connection, document):
        connection.execute(
            "DELETE FROM memory_terms WHERE tenant_id=? AND document_id=?",
            (document["tenant_id"], document["id"]),
        )
        features = sorted(memory_terms(document))
        for offset in range(0, len(features), 200):
            batch = features[offset : offset + 200]
            values = [value for term in batch for value in (document["tenant_id"], document["id"], term)]
            connection.execute(
                "INSERT INTO memory_terms(tenant_id,document_id,term) VALUES "
                + ",".join("(?,?,?)" for _ in batch),
                values,
            )

    def _migrate_memory_index(self, connection):
        migration = "lexical_memory_index_v2"
        if connection.execute("SELECT 1 FROM schema_migrations WHERE version=?", (migration,)).fetchone():
            return
        for row in connection.execute("SELECT * FROM documents WHERE kind='memories'"):
            self._index_memory(connection, self._document(row))
        connection.execute("INSERT INTO schema_migrations(version) VALUES(?)", (migration,))

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA synchronous=FULL")
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _read_snapshot(self):
        with self._connect() as connection:
            connection.execute("BEGIN")
            try:
                yield connection
            finally:
                connection.rollback()

    @contextmanager
    def _transaction(self):
        """Adapter-internal transaction; native connection never escapes public methods."""
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    @staticmethod
    def _json(data):
        return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    def _read_actor(self, connection, principal):
        scoped = _ACTOR_CONTEXT.get()
        if scoped is not None and principal is not None:
            store_id, actor, admin = scoped
            if store_id != id(self) or (principal.tenant_id, principal.user_id) != (
                actor.tenant_id,
                actor.user_id,
            ):
                raise AccessError("A request actor cannot change its store or identity")
            from hive.identity import active_principal

            return active_principal(self, connection, actor, admin=admin)
        if principal is None or not getattr(self, "identity_required", False):
            return principal
        from hive.identity import active_principal

        return active_principal(self, connection, principal)

    @contextmanager
    def actor_scope(self, principal, *, admin=False):
        """Carry a user authority through control-plane calls to trusted primitives.

        Worker receipt/fault handling runs outside this short synchronous request
        scope. Nested user control calls cannot replace or weaken the authority.
        """
        existing = _ACTOR_CONTEXT.get()
        if existing is not None:
            store_id, previous, previous_admin = existing
            if store_id != id(self) or (previous.user_id, previous.tenant_id) != (
                principal.user_id,
                principal.tenant_id,
            ):
                raise AccessError("Nested request authority cannot change its identity")
            principal, admin = previous, admin or previous_admin
        token = _ACTOR_CONTEXT.set((id(self), principal, admin))
        try:
            yield
        finally:
            _ACTOR_CONTEXT.reset(token)

    def _system_admit(self, connection, tenant_id):
        from hive.identity import active_principal, membership_guard

        membership_guard(self, connection, tenant_id)
        scoped = _ACTOR_CONTEXT.get()
        if scoped is not None:
            store_id, actor, admin = scoped
            if store_id != id(self) or actor.tenant_id != tenant_id:
                raise AccessError("User control cannot cross its authenticated store or tenant")
            active_principal(self, connection, actor, admin=admin)

    def _admit(self, connection, principal):
        """Take membership before resource locks and rebind the current identity."""
        from hive.identity import membership_guard

        membership_guard(self, connection, principal.tenant_id)
        return self._read_actor(connection, principal)

    @staticmethod
    def _document(row) -> dict:
        return {**json.loads(row["data"]), **{field: row[field] for field in _METADATA}}

    @staticmethod
    def _readable(document, principal):
        return document["tenant_id"] == principal.tenant_id and (
            document["owner_id"] == principal.user_id or document["scope"] == "team"
        )

    @classmethod
    def _writable(cls, document, principal):
        return cls._readable(document, principal) and (
            document["owner_id"] == principal.user_id
            or (document["scope"] == "team" and principal.role == "admin")
        )

    def _get(self, connection, kind, document_id, principal, *, write=False):
        principal = self._read_actor(connection, principal)
        row = connection.execute(
            "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (kind, document_id, principal.tenant_id),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"{kind} document not found")
        document = self._document(row)
        from hive.enterprise.workforce_protection import readable as workforce_readable
        workforce_access = workforce_readable(self, connection, principal, document)
        if not (self._readable(document, principal) if workforce_access is None else workforce_access):
            raise AccessError("Document is private to its owner")
        if not self._parent_readable(connection, document, principal):
            raise AccessError("The parent task is private to its owner")
        from hive.enterprise.tool_read_access import control_projection, document_readable
        projected_control = control_projection(self,principal,document,connection)
        if projected_control is not None:
            if write and not self._writable(document,principal):
                raise AccessError("任务控制状态只能由本人修改。")
            return projected_control
        if not document_readable(self, connection, principal, document):
            raise AccessError("此任务业务资料当前不可读取。")
        if write and not self._writable(document, principal):
            raise AccessError("Only the owner or a team administrator can edit this document")
        if kind == "agents" and not write:
            from hive.enterprise.tool_read_access import safe_agent_projection
            return safe_agent_projection(self,connection,principal,document)
        return document

    @staticmethod
    def _visibility(connection, kind, document_id, tenant_id):
        values = (kind, document_id, tenant_id)
        row = connection.execute(
            """SELECT tenant_id,owner_id,scope,task_id FROM documents
            WHERE kind=? AND id=? AND tenant_id=?""",
            values,
        ).fetchone()
        if row is None:
            row = connection.execute(
                """SELECT tenant_id,owner_id,scope,task_id FROM document_tombstones
                WHERE kind=? AND id=? AND tenant_id=?""",
                values,
            ).fetchone()
        return row

    def _parent_readable(self, connection, document, principal):
        from hive.security_workbench.access import readable as security_readable
        if security_readable(self, connection, principal, document) is False:
            return False
        from hive.assistant.access import task_readable as assistant_task_readable
        if assistant_task_readable(self, connection, principal, document) is False:
            return False
        from hive.enterprise.workforce_protection import readable as workforce_readable
        if workforce_readable(self, connection, principal, document) is False:
            return False
        parent_id, visited = document["task_id"], set()
        while parent_id:
            if parent_id in visited:
                return False
            visited.add(parent_id)
            parent = self._visibility(connection, "tasks", parent_id, principal.tenant_id)
            if parent is None or not self._readable(parent, principal):
                return False
            parent_id = parent["task_id"]
        return True

    def _task_snapshot(self, connection, task_id, tenant_id):
        """Return the saved audience intersection of a task and any legacy ancestors."""
        if not task_id:
            return None, None
        current_id, visited, private_owners, first_owner = task_id, set(), set(), None
        while current_id:
            if current_id in visited:
                return "private", ""
            visited.add(current_id)
            task = self._visibility(connection, "tasks", current_id, tenant_id)
            if task is None:
                return "private", ""
            if first_owner is None:
                first_owner = task["owner_id"]
            if task["scope"] == "private":
                private_owners.add(task["owner_id"])
            current_id = task["task_id"]
        if private_owners:
            # An empty id denotes an empty audience when private ancestors disagree.
            return "private", next(iter(private_owners)) if len(private_owners) == 1 else ""
        return "team", first_owner

    @staticmethod
    def _fields(data):
        if not isinstance(data, Mapping):
            raise ValueError("Document data must be an object")  # noqa: TRY004 - public validation contract
        if any(not isinstance(key, str) for key in data):
            raise ValueError("Document fields must have string names")
        protected = set(data) & _METADATA
        if protected:
            raise ValueError(f"Protected document fields: {', '.join(sorted(protected))}")
        return dict(data)

    @staticmethod
    def _scope(scope):
        if scope not in {"private", "team"}:
            raise ValueError("Scope must be private or team")

    def _event(
        self,
        connection,
        principal,
        task_id,
        event_type,
        payload,
        *,
        scope="private",
        owner_id=None,
        source_kind=None,
        source_id=None,
    ):
        owner_id = owner_id or principal.user_id
        from hive.enterprise.tool_read_access import EVENT_TAG, event_protection
        if EVENT_TAG in payload:
            raise AccessError("事件任务保护标记由服务端维护。")
        protection = event_protection(self, connection, principal.tenant_id, task_id, source_kind, source_id)
        if protection:
            payload = {**payload, EVENT_TAG: protection}
        task_scope, task_owner_id = self._task_snapshot(connection, task_id, principal.tenant_id)
        if task_scope == "private" and scope == "team":
            scope, owner_id = "private", task_owner_id
        stamp = utc_now()
        cursor = connection.execute(
            """
            INSERT INTO events(tenant_id,owner_id,scope,task_id,event_type,payload,created_at,
                               source_kind,source_id,task_owner_id,task_scope) VALUES(?,?,?,?,?,?,?,?,?,?,?)
        """,
            (
                principal.tenant_id,
                owner_id,
                scope,
                task_id,
                event_type,
                self._json(payload),
                stamp,
                source_kind,
                source_id,
                task_owner_id,
                task_scope,
            ),
        )
        return {
            "id": cursor.lastrowid,
            "seq": cursor.lastrowid,
            "tenant_id": principal.tenant_id,
            "owner_id": owner_id,
            "scope": scope,
            "task_id": task_id,
            "type": event_type,
            "event_type": event_type,
            "payload": {key:value for key,value in payload.items() if key != EVENT_TAG},
            "created_at": stamp,
        }

    def _changed(self, connection, principal, document, operation):
        self._event(
            connection,
            principal,
            document["id"] if document["kind"] == "tasks" else document["task_id"],
            "doc.changed",
            {
                "kind": document["kind"],
                "id": document["id"],
                "operation": operation,
                "version": document["version"],
            },
            scope=document["scope"],
            owner_id=document["owner_id"],
            source_kind=document["kind"],
            source_id=document["id"],
        )

    def _create(self, connection, kind, data, principal, scope, task_id, document_id=None, *, trusted=False):
        if not isinstance(kind, str) or not kind:
            raise ValueError("Document kind is required")
        if kind == "tasks" and task_id is not None:
            raise ValueError("Task documents must use the parent_id field instead of task_id metadata")
        self._scope(scope)
        fields = self._fields(data)
        billing = fields.pop("_billing_receipt", None) if kind in {"decisions", "contributions", "chat_calls"} else None
        from hive.security_workbench.access import check_create as security_create
        security_create(self, connection, kind, fields, principal, scope, task_id, document_id)
        if task_id:
            if trusted:
                task = self._visibility(connection, "tasks", task_id, principal.tenant_id)
                if task is None:
                    raise NotFoundError("The original task audience is missing")
                if not self._readable(task, principal) or not self._parent_readable(
                    connection, task, principal
                ):
                    raise AccessError("The original task audience cannot authorize this receipt")
            else:
                self._get(connection, "tasks", task_id, principal)
        stamp, document_id = utc_now(), document_id or uuid.uuid4().hex
        from hive.enterprise.tool_read_access import creation_tags
        fields = creation_tags(self, connection, kind, fields, principal, scope, task_id, document_id)
        from hive.enterprise.workforce_protection import check_create as workforce_create
        workforce_create(self, connection, kind, fields, principal, scope, task_id, document_id)
        try:
            connection.execute(
                """INSERT INTO documents
                (kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,1,?,?)""",
                (
                    kind,
                    document_id,
                    principal.tenant_id,
                    principal.user_id,
                    scope,
                    task_id,
                    self._json(fields),
                    stamp,
                    stamp,
                ),
            )
        except self.integrity_errors as error:
            raise ConflictError("Document already exists") from error
        document = {
            **fields,
            "id": document_id,
            "kind": kind,
            "tenant_id": principal.tenant_id,
            "owner_id": principal.user_id,
            "scope": scope,
            "task_id": task_id,
            "version": 1,
            "created_at": stamp,
            "updated_at": stamp,
        }
        if kind == "memories":
            self._index_memory(connection, document)
        if billing is not None:
            # The private index and shared execution record must commit together.
            self._create(connection, "model_call_receipts", {
                **billing, "source_id": document_id, "source_kind": kind, "source_task": task_id,
            }, principal, "private", None)
        self._changed(connection, principal, document, "created")
        return document

    def create(self, kind, data, principal, scope="private", task_id=None) -> dict:
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            if kind in {"tasks","grants"}:
                from hive.enterprise.tool_read_access import authority_mutation_guard
                authority_mutation_guard(self,connection,principal)
            elif task_id:
                from hive.enterprise.tool_invocation import authority_guard
                authority_guard(self,connection,principal.tenant_id,principal.user_id)
            return self._create(connection, kind, data, principal, scope, task_id)

    def create_once(
        self, kind, data, principal, key, scope="private", task_id=None, guard=None
    ) -> tuple[dict, bool]:
        """Atomically deduplicate a caller's keyed creation, returning the winning document."""
        if not isinstance(key, str) or not key:
            raise ValueError("A nonempty idempotency key is required")
        document_id = hashlib.sha256(
            self._json([principal.tenant_id, principal.user_id, kind, key]).encode()
        ).hexdigest()
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            if kind in {"tasks","grants"}:
                from hive.enterprise.tool_read_access import authority_mutation_guard
                authority_mutation_guard(self,connection,principal)
            elif guard or task_id:
                from hive.enterprise.tool_invocation import authority_guard
                authority_guard(self,connection,principal.tenant_id,principal.user_id)
            self._check_guard(connection, principal, guard)
            exists = connection.execute(
                "SELECT 1 FROM documents WHERE kind=? AND id=?", (kind, document_id)
            ).fetchone()
            if exists:
                return self._get(connection, kind, document_id, principal, write=True), False
            return self._create(connection, kind, data, principal, scope, task_id, document_id), True

    def _check_guard(self, connection, principal, guard):
        if not guard:
            return
        parent = self._get(connection, "tasks", guard["task_id"], principal, write=True)
        if parent.get("lease_epoch") != guard["lease_epoch"] or parent["status"] != guard.get(
            "status", "running"
        ):
            raise ConflictError("Execution authority changed before committing a derived action")
        if parent["status"] == "running" and parent.get("lease_owner") and parent.get("lease_until", 0) <= time.time():
            raise ConflictError("Execution lease expired before committing a derived action")

    def get(self, kind, document_id, principal) -> dict:
        with self._connect() as connection:
            return self._get(connection, kind, document_id, principal)

    def list(self, kind, principal, task_id=None) -> list[dict]:
        with self._connect() as connection:
            principal = self._read_actor(connection, principal)
            if task_id:
                self._get(connection, "tasks", task_id, principal)
            query = """SELECT * FROM documents WHERE kind=? AND tenant_id=?
                       AND (owner_id=? OR scope='team')"""
            values = [kind, principal.tenant_id, principal.user_id]
            if task_id is not None:
                query += " AND task_id=?"
                values.append(task_id)
            query += " ORDER BY created_at,id"
            documents = [self._document(row) for row in connection.execute(query, values)]
            from hive.enterprise.tool_read_access import document_readable
            result = [
                document for document in documents if self._parent_readable(connection, document, principal)
                and document_readable(self, connection, principal, document)
            ]
            if kind == "agents":
                from hive.enterprise.tool_read_access import safe_agent_projection
                return [safe_agent_projection(self,connection,principal,item) for item in result]
            return result

    def _update(self, connection, document, principal, changes, expected_version=None):
        if not isinstance(changes, Mapping):
            raise ValueError("Document changes must be an object")  # noqa: TRY004 - public validation contract
        if expected_version is not None and document["version"] != expected_version:
            raise ConflictError("Document version has changed; reload before editing")
        changes = dict(changes)
        scope = changes.pop("scope", document["scope"])
        self._scope(scope)
        from hive.enterprise.tool_read_access import control_update_document
        document = control_update_document(self,connection,principal,document,changes,scope)
        fields = {key: value for key, value in document.items() if key not in _METADATA}
        from hive.enterprise.tool_read_access import validate_changes
        changes = validate_changes(self, connection, document, self._fields(changes), scope, principal)
        from hive.security_workbench.access import check_update as security_update
        security_update(self, connection, document, principal, changes, scope)
        from hive.enterprise.workforce_protection import check_update as workforce_update
        workforce_update(self, connection, document, changes, scope, principal)
        fields.update(changes)
        updated = {
            **document,
            **fields,
            "scope": scope,
            "version": document["version"] + 1,
            "updated_at": utc_now(),
        }
        connection.execute(
            """UPDATE documents SET data=?,scope=?,version=?,updated_at=?
                              WHERE kind=? AND id=?""",
            (
                self._json(fields),
                scope,
                updated["version"],
                updated["updated_at"],
                document["kind"],
                document["id"],
            ),
        )
        if document["kind"] == "memories" and set(changes) & {"problem", "solution", "applicability"}:
            self._index_memory(connection, updated)
        self._changed(connection, principal, updated, "updated")
        from hive.enterprise.tool_read_access import control_projection
        return control_projection(self,principal,updated,connection) or updated

    def update(self, kind, document_id, principal, changes, expected_version=None) -> dict:
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            if kind in {"tasks","grants"}:
                from hive.enterprise.tool_read_access import authority_mutation_guard
                authority_mutation_guard(self,connection,principal)
            document = self._get(connection, kind, document_id, principal, write=True)
            return self._update(connection, document, principal, changes, expected_version)

    def mutate(self, kind, document_id, principal, callback: Callable[[dict], dict]) -> dict:
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            if kind in {"tasks","grants"}:
                from hive.enterprise.tool_read_access import authority_mutation_guard
                authority_mutation_guard(self,connection,principal)
            document = self._get(connection, kind, document_id, principal, write=True)
            # Callers may edit their copy, but the stored before-state must stay intact.
            changes = callback(json.loads(self._json(document)))
            return self._update(connection, document, principal, changes)

    def fail_turn(self, principal, task_id, lease_epoch, step, changes, *, reject_decisions=True):
        """Fence a failed turn before atomically changing its task and decisions."""
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            from hive.enterprise.tool_read_access import authority_mutation_guard
            authority_mutation_guard(self,connection,principal)
            task = self._get(connection, "tasks", task_id, principal, write=True)
            if (
                task["status"] != "running"
                or task.get("lease_epoch") != lease_epoch
                or (task.get("lease_owner") and task.get("lease_until", 0) <= time.time())
                or task.get("step", 0) != step
            ):
                raise ConflictError("Worker ownership was superseded before recording its fault")
            if reject_decisions:
                rows = list(
                    connection.execute(
                        "SELECT * FROM documents WHERE kind='decisions' AND tenant_id=? AND task_id=? AND owner_id=?",
                        (principal.tenant_id, task_id, principal.user_id),
                    )
                )
                for row in rows:
                    decision = self._get(connection, "decisions", row["id"], principal, write=True)
                    if (
                        decision.get("step") == step
                        and decision.get("status") != "rejected"
                        and decision.get("goal_version", 1) == task.get("goal_version", 1)
                        and decision.get("policy_version", 1) == task.get("policy_version", 1)
                    ):
                        self._update(connection, decision, principal, {"status": "rejected"})
            return self._update(connection, task, principal, changes)

    def recover_interrupted_reads(self, principal, task_id, lease_epoch, step, operation_ids):
        """Reconcile only confirmed read-only receipts under the current worker fence."""
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            from hive.enterprise.tool_read_access import authority_mutation_guard
            authority_mutation_guard(self,connection,principal)
            task = self._get(connection, "tasks", task_id, principal, write=True)
            if (
                task["status"] != "running"
                or task.get("lease_epoch") != lease_epoch
                or task.get("step", 0) != step
            ):
                raise ConflictError("Worker ownership was superseded before recovering interrupted reads")
            pending = []
            for operation_id in operation_ids:
                operation = self._get(connection, "operations", operation_id, principal, write=True)
                if operation["task_id"] != task_id:
                    raise ConflictError("Interrupted read belongs to another task")
                if operation["status"] not in {"started", "unknown"}:
                    continue
                if not operation.get("replay_safe"):
                    raise ConflictError("An external operation has an unconfirmed outcome")
                pending.append(operation)
            for operation in pending:
                self._update(
                    connection,
                    operation,
                    principal,
                    {"status": "failed", "error": "Interrupted read can be retried"},
                )
            if not pending:
                return
            rows = list(
                connection.execute(
                    "SELECT * FROM documents WHERE kind='decisions' AND tenant_id=? AND task_id=? AND owner_id=?",
                    (principal.tenant_id, task_id, principal.user_id),
                )
            )
            for row in rows:
                decision = self._get(connection, "decisions", row["id"], principal, write=True)
                if (
                    decision.get("step") == step
                    and decision.get("goal_version", 1) == task.get("goal_version", 1)
                    and decision.get("policy_version", 1) == task.get("policy_version", 1)
                ):
                    self._update(connection, decision, principal, {"status": "rejected"})

    def delete(self, kind, document_id, principal) -> dict:
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            if kind in {"tasks","grants"}:
                from hive.enterprise.tool_read_access import authority_mutation_guard
                authority_mutation_guard(self,connection,principal)
            document = self._get(connection, kind, document_id, principal, write=True)
            from hive.enterprise.workforce_protection import check_delete as workforce_delete
            workforce_delete(self, connection, principal, document)
            from hive.security_workbench.access import check_delete as security_delete
            security_delete(self, connection, principal, document)
            if kind == "enterprise_proposal_handover_acceptances":
                raise AccessError("已验收的提案交接事实不可删除。")
            connection.execute(
                """INSERT OR REPLACE INTO document_tombstones
                (kind,id,tenant_id,owner_id,scope,task_id) VALUES(?,?,?,?,?,?)""",
                (
                    kind,
                    document_id,
                    document["tenant_id"],
                    document["owner_id"],
                    document["scope"],
                    document["task_id"],
                ),
            )
            connection.execute("DELETE FROM documents WHERE kind=? AND id=?", (kind, document_id))
            if kind == "memories":
                connection.execute(
                    "DELETE FROM memory_terms WHERE tenant_id=? AND document_id=?",
                    (principal.tenant_id, document_id),
                )
            self._changed(connection, principal, document, "deleted")
            return document

    def emit(self, principal, task_id, event_type, payload) -> dict:
        if not isinstance(event_type, str) or not event_type:
            raise ValueError("Event type is required")
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            task = self._get(connection, "tasks", task_id, principal) if task_id else None
            return self._event(
                connection,
                principal,
                task_id,
                event_type,
                payload,
                scope=task["scope"] if task else "private",
                owner_id=task["owner_id"] if task else principal.user_id,
            )

    def _event_readable(self, connection, row, principal):
        from hive.security_workbench.access import event_readable as security_event_readable
        if security_event_readable(self, connection, principal, row) is False:
            return False
        from hive.assistant.access import event_readable as assistant_event_readable
        if assistant_event_readable(self, connection, principal, row) is False:
            return False
        from hive.enterprise.workforce_protection import event_readable as workforce_event_readable
        if workforce_event_readable(self, connection, principal, row) is False:
            return False
        # Sharing a resource later must not publish events recorded while it was private.
        # Current ACLs can only narrow the audience saved with the event.
        if not self._readable(row, principal):
            return False
        if row["event_type"] == "enterprise.work_item.scheduled":
            from hive.enterprise.work_items import work_item_event_readable

            if not work_item_event_readable(self, connection, principal, row):
                return False
        from hive.enterprise.tool_read_access import EVENT_TAG, require_task_read
        try:
            payload = json.loads(row["payload"])
            tagged = payload.get(EVENT_TAG)
            task_ids = [row["task_id"]] if row["task_id"] else []
            if row["source_kind"] == "tasks":
                task_ids.append(row["source_id"])
            elif row["source_kind"] and row["source_id"]:
                linked = self._visibility(connection, row["source_kind"], row["source_id"], principal.tenant_id)
                if linked and linked["task_id"]:
                    task_ids.append(linked["task_id"])
            if tagged:
                if not isinstance(tagged, dict) or not tagged.get("root_id"):
                    return False
                task_ids.append(tagged["root_id"])
            for identifier in set(task_ids):
                require_task_read(self, connection, principal, identifier)
        except (AccessError, ConflictError, NotFoundError, ValueError, TypeError):
            return False
        if row["task_scope"] == "private" and row["task_owner_id"] != principal.user_id:
            return False
        # A child document can be more private than its task. Enforce both boundaries.
        if row["source_kind"]:
            source = self._visibility(connection, row["source_kind"], row["source_id"], principal.tenant_id)
            visibility = source if source else row
            if not self._readable(visibility, principal):
                return False
            if source and not self._parent_readable(connection, source, principal):
                return False
        if row["task_id"]:
            task = self._visibility(connection, "tasks", row["task_id"], principal.tenant_id)
            if task and (
                not self._readable(task, principal) or not self._parent_readable(connection, task, principal)
            ):
                return False
        return True

    def events(self, principal, task_id=None, after=0, limit=200) -> list[dict]:
        if not isinstance(after, int) or after < 0 or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("Invalid event cursor or limit (1–1000)")
        with self._connect() as connection:
            principal = self._read_actor(connection, principal)
            if task_id:
                self._get(connection, "tasks", task_id, principal)
            query, values = "SELECT * FROM events WHERE tenant_id=? AND id>?", [principal.tenant_id, after]
            if task_id is not None:
                query += " AND task_id=?"
                values.append(task_id)
            query += " ORDER BY id"
            result = []
            for row in connection.execute(query, values):
                if self._event_readable(connection, row, principal):
                    result.append(
                        {
                            "id": row["id"],
                            "seq": row["id"],
                            "tenant_id": row["tenant_id"],
                            "owner_id": row["owner_id"],
                            "scope": row["scope"],
                            "task_id": row["task_id"],
                            "type": row["event_type"],
                            "event_type": row["event_type"],
                            "payload": {key: value for key, value in json.loads(row["payload"]).items()
                                        if key != "_enterprise_task_protection"},
                            "created_at": row["created_at"],
                        }
                    )
                    if len(result) >= limit:
                        break
            return result

    def list_system(self, kind) -> list[dict]:
        """Trusted runtime-only enumeration; never expose directly through an API."""
        with self._connect() as connection:
            return [
                self._document(row)
                for row in connection.execute(
                    "SELECT * FROM documents WHERE kind=? ORDER BY created_at,id", (kind,)
                )
            ]

    def principal(self, user_id) -> Principal:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None:
                raise NotFoundError("User not found")
            principal = Principal(row["id"], row["tenant_id"], row["name"], row["email"], row["role"])
            if _ACTOR_CONTEXT.get() is not None:
                return self._read_actor(connection, principal)
            from hive.identity import active_principal

            # Resolving a persisted account always returns its current generation,
            # including after reopening the adapter before Auth is constructed.
            return active_principal(self, connection, principal)

    # ------------------------------------------------------------------
    # Runtime-owned colony records (agents, colony settings).
    # Tenant-scoped but not tied to one member's ACL: an agent serves the whole
    # team. Callers are trusted runtime code; HTTP handlers never reach these
    # without their own authorization check. Changes still emit doc.changed.
    # ------------------------------------------------------------------
    @staticmethod
    def _system_principal(tenant_id, owner_id):
        return Principal(owner_id, tenant_id, "colony", "", "admin")

    def system_get(self, kind, document_id, tenant_id) -> dict:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (kind, document_id, tenant_id),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"{kind} document not found")
            return self._document(row)

    def system_query(self, kind, tenant_id=None, filters=None, limit=1000) -> list[dict]:
        filters = dict(filters or {})
        if tenant_id is not None:
            filters["tenant_id"] = tenant_id
        return self.query(kind, None, filters=filters, limit=limit)

    def system_create(self, kind, data, tenant_id, owner_id, scope="team", document_id=None) -> dict:
        principal = self._system_principal(tenant_id, owner_id)
        with self._transaction() as connection:
            self._system_admit(connection, tenant_id)
            if kind in {"tasks","grants"}:
                from hive.enterprise.tool_read_access import authority_mutation_guard
                authority_mutation_guard(self,connection,principal)
            elif data.get("enterprise_root_task_id"):
                from hive.enterprise.tool_invocation import authority_guard
                authority_guard(self,connection,tenant_id,owner_id)
            return self._create(connection, kind, data, principal, scope, None, document_id)

    def system_create_once(
        self, kind, data, tenant_id, owner_id, key, scope="team", *, task_id=None
    ) -> tuple[dict, bool]:
        document_id = hashlib.sha256(self._json(["system", tenant_id, kind, key]).encode()).hexdigest()
        principal = self._system_principal(tenant_id, owner_id)
        with self._transaction() as connection:
            self._system_admit(connection, tenant_id)
            if kind in {"tasks","grants"}:
                from hive.enterprise.tool_read_access import authority_mutation_guard
                authority_mutation_guard(self,connection,principal)
            elif task_id:
                from hive.enterprise.tool_invocation import authority_guard
                authority_guard(self,connection,tenant_id,owner_id)
            if hasattr(self, "pool"):
                connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))", (document_id,))
            row = connection.execute(
                "SELECT * FROM documents WHERE kind=? AND id=?", (kind, document_id)
            ).fetchone()
            if row is not None:
                if task_id and (row["task_id"] != task_id or row["owner_id"] != owner_id):
                    raise ConflictError("Trusted receipt key belongs to a different task audience")
                return self._document(row), False
            return self._create(
                connection, kind, data, principal, scope, task_id, document_id, trusted=True
            ), True

    def system_mutate(self, kind, document_id, tenant_id, callback: Callable[[dict], dict]) -> dict:
        """Atomic read-modify-write; an empty change set leaves the version untouched."""
        with self._transaction() as connection:
            self._system_admit(connection, tenant_id)
            if kind in {"tasks","grants"}:
                from hive.enterprise.tool_read_access import authority_mutation_guard_for_tenant
                authority_mutation_guard_for_tenant(self,connection,tenant_id)
            row = connection.execute(
                "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (kind, document_id, tenant_id),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"{kind} document not found")
            document = self._document(row)
            changes = callback(json.loads(self._json(document)))
            if not changes:
                return document
            principal = self._system_principal(tenant_id, document["owner_id"])
            return self._update(connection, document, principal, changes)

    def system_emit(self, tenant_id, owner_id, event_type, payload, task_id=None, scope="team") -> dict:
        """Emit a colony event. A task-bound event inherits that task's audience."""
        principal = self._system_principal(tenant_id, owner_id)
        with self._transaction() as connection:
            self._system_admit(connection, tenant_id)
            if task_id:
                task = self._visibility(connection, "tasks", task_id, tenant_id)
                if task is not None:
                    if scope == "private" and task["scope"] == "private" and owner_id != task["owner_id"]:
                        raise AccessError("The source and task private event audiences do not intersect")
                    if task["scope"] == "private":
                        scope, owner_id = "private", task["owner_id"]
            return self._event(
                connection, principal, task_id, event_type, payload, scope=scope, owner_id=owner_id
            )

    def event_cursor(self, principal) -> int:
        """Latest event offset in the caller's tenant (stream position for a fresh snapshot)."""
        with self._connect() as connection:
            principal = self._read_actor(connection, principal)
            row = connection.execute(
                "SELECT MAX(id) AS cursor FROM events WHERE tenant_id=?", (principal.tenant_id,)
            ).fetchone()
            return int(row["cursor"] or 0)

    def tenant_name(self, tenant_id) -> str:
        with self._connect() as connection:
            row = connection.execute("SELECT name FROM tenants WHERE id=?", (tenant_id,)).fetchone()
            return row["name"] if row else "hive"

    def record_worker(self, worker_id, metrics, ttl=20):
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO runtime_nodes(id,metrics,expires_at) VALUES(?,?,?)
                ON CONFLICT(id) DO UPDATE SET metrics=excluded.metrics,expires_at=excluded.expires_at""",
                (worker_id, self._json(metrics), time.time() + ttl),
            )

    def append_feedback(self, principal, task_id, message):
        """Revise a goal and fence its derived work in the same transaction."""
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            from hive.enterprise.tool_read_access import authority_mutation_guard
            authority_mutation_guard(self,connection,principal)
            task = self._get(connection, "tasks", task_id, principal, write=True)
            if task["status"] in {"completed", "cancelled", "failed"}:
                raise ConflictError("The task finished before this revision; create a follow-up task")
            return self._revise_goal(
                connection, principal, task, task["goal"] + "\nUser feedback: " + message
            )

    def revise_child_goal(self, principal, parent_id, lease_epoch, child_id, goal, reason, revision_key=None):
        """A live autonomous parent may revise only its own current derived subgoal."""
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            from hive.enterprise.tool_read_access import authority_mutation_guard
            authority_mutation_guard(self,connection,principal)
            parent = self._get(connection, "tasks", parent_id, principal, write=True)
            child = self._get(connection, "tasks", child_id, principal, write=True)
            key = hashlib.sha256(
                self._json(
                    [
                        principal.tenant_id,
                        principal.user_id,
                        parent_id,
                        revision_key or f"step:{parent.get('step', 0)}:{child_id}",
                    ]
                ).encode()
            ).hexdigest()
            if (
                parent["status"] != "running"
                or parent.get("lease_epoch") != lease_epoch
                or parent.get("is_verifier")
                or parent.get("mode") == "orchestrated"
                or child.get("parent_id") != parent_id
                or child.get("parent_goal_version", 1) != parent.get("goal_version", 1)
            ):
                raise ConflictError("Only a live autonomous parent can revise its unfinished current child")
            prior = connection.execute(
                "SELECT * FROM documents WHERE kind='task_repairs' AND id=? AND tenant_id=?",
                (key, principal.tenant_id),
            ).fetchone()
            if prior:
                repair = self._get(connection, "task_repairs", key, principal)
                if repair.get("revised_goal") != goal or repair["task_id"] != child_id:
                    raise ConflictError("Revision key was reused with different inputs")
                return child
            if child["status"] in {"completed", "cancelled", "failed"}:
                raise ConflictError("A terminal child cannot be rewritten")
            self._create(
                connection,
                "task_repairs",
                {
                    "actor_kind": "autonomous_parent",
                    "parent_id": parent_id,
                    "reason": reason,
                    "previous_goal": child["goal"],
                    "revised_goal": goal,
                    "previous_goal_version": child.get("goal_version", 1),
                    "previous_progress": child.get("progress"),
                },
                principal,
                child["scope"],
                child_id,
                key,
            )
            return self._revise_goal(connection, principal, child, goal, reason=reason, repair_id=key)

    def _revise_goal(self, connection, principal, task, goal, *, reason=None, repair_id=None):
        task_id = task["id"]
        reason = reason or "任务目标已更新，旧分支由新方案接替。"
        revision = {
            "task_id": task_id,
            "goal_version": task.get("goal_version", 1) + 1,
            "repair_id": repair_id,
        }
        revised_at = utc_now()
        superseded_ids = []
        pending = [task_id]
        visited = {task_id}
        while pending:
            parent_id = pending.pop()
            children = connection.execute(
                "SELECT * FROM documents WHERE kind=? AND tenant_id=? AND "
                + self._json_field("parent_id")
                + "=?",
                ("tasks", principal.tenant_id, self._query_argument(parent_id, True)),
            )
            for row in list(children):
                if row["id"] in visited:
                    continue
                visited.add(row["id"])
                child = self._get(connection, "tasks", row["id"], principal, write=True)
                pending.append(child["id"])
                if child["status"] not in {"completed", "cancelled", "failed"}:
                    self._update(
                        connection,
                        child,
                        principal,
                        {
                            "status": "cancelled",
                            "cancellation_kind": "replanned",
                            "cancellation_reason": reason,
                            "cancelled_at": revised_at,
                            "superseded_by": revision,
                            "lease_epoch": child.get("lease_epoch", 0) + 1,
                            "lease_until": 0,
                        },
                    )
                    superseded_ids.append(child["id"])
        if repair_id:
            repair = self._get(connection, "task_repairs", repair_id, principal, write=True)
            self._update(connection, repair, principal, {"superseded_task_ids": superseded_ids})
        return self._update(
            connection,
            task,
            principal,
            {
                "goal": goal,
                "goal_version": task.get("goal_version", 1) + 1,
                "plan_revision": {**revision, "reason": reason, "revised_at": revised_at},
                "lease_epoch": task.get("lease_epoch", 0) + 1,
                "lease_until": 0,
                "status": "queued",
                "next_run_at": time.time(),
                "step": task.get("step", 0) + 1,
                "workflow_started": False,
                "workflow": task.get("workflow") if task.get("workflow_id") else None,
                "pending_artifact": None,
                "faults": 0,
                "error": None,
                "progress": None,
                "prior_progress": {
                    "goal_version": task.get("goal_version", 1),
                    "checkpoint": task.get("progress"),
                }
                if task.get("progress")
                else task.get("prior_progress"),
                "parent_review": None,
                "help_request": None,
                "blocked_reason": None,
            },
        )

    def unregister_worker(self, worker_id):
        with self._transaction() as connection:
            connection.execute("DELETE FROM runtime_nodes WHERE id=? OR expires_at<=?", (worker_id, time.time()))

    def worker_snapshots(self):
        with self._connect() as connection:
            return [
                json.loads(row["metrics"])
                for row in connection.execute(
                    "SELECT metrics FROM runtime_nodes WHERE expires_at>?", (time.time(),)
                )
            ]

    def finalize_verified(self, principal, task_id, expected_version, artifact_id, verdict_id, verdict):
        """Publish acceptance and task completion together under the parent version fence."""
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            from hive.enterprise.tool_read_access import authority_mutation_guard
            authority_mutation_guard(self,connection,principal)
            task = self._get(connection, "tasks", task_id, principal, write=True)
            if (
                task["version"] != expected_version
                or task["status"] != "waiting_children"
                or task.get("pending_artifact") != artifact_id
            ):
                raise ConflictError("Task changed while verification was being finalized")
            artifact = self._get(connection, "artifacts", artifact_id, principal, write=True)
            review = self._get(connection, "artifacts", verdict_id, principal)
            verifier = self._get(connection, "tasks", review["task_id"], principal)
            if (
                artifact["task_id"] != task_id
                or verifier.get("parent_id") != task_id
                or verifier.get("verifies_artifact") != artifact_id
                or verifier["status"] != "completed"
                or review.get("output") != verdict
            ):
                raise ConflictError("Verification evidence does not match the pending artifact")
            passed = verdict.get("passed") is True
            from hive.enterprise.artifact_proofs import record_publication, runtime_publication
            publication = runtime_publication(self, connection, principal, task, artifact, review, verifier)
            from hive.enterprise.proposal_handoff import handoff_changes

            handoff = handoff_changes(self, connection, principal, task, publication) if passed else None
            published = self._update(
                connection,
                artifact,
                principal,
                {"status": "verified" if passed else "rejected", "verification_id": verdict_id,
                 **({"publication": publication} if publication else {})},
            )
            record_publication(self, connection, principal, published, publication)
            return self._update(
                connection,
                task,
                principal,
                {
                    "status": "completed" if passed else "queued",
                    "pending_artifact": None,
                    "verified_artifact": artifact_id if passed else None,
                    "memory_pending": passed,
                    "error": None if passed else "\n".join(verdict.get("issues", [])),
                    **(handoff or {}),
                },
                expected_version=expected_version,
            )

    @staticmethod
    def _tokens(amount):
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError("Token counts must be nonnegative integers")

    def reserve_budget(self, principal, root_id, grant_id, reservation_id, amount, lease_until, *, cost_quote=None) -> dict:
        """Reserve task and grant allowance together, or leave both unchanged."""
        self._tokens(amount)
        if not reservation_id or not isinstance(reservation_id, str):
            raise ValueError("Reservation id is required")
        if not isinstance(lease_until, (int, float)) or not math.isfinite(lease_until) or lease_until <= 0:
            raise ValueError("Reservation lease must be a finite positive timestamp")
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            previous = connection.execute(
                "SELECT * FROM documents WHERE kind='reservations' AND id=?", (reservation_id,)
            ).fetchone()
            if previous:
                document = self._get(connection, "reservations", reservation_id, principal, write=True)
                if (document["root_id"], document["grant_id"], document["amount"]) != (
                    root_id,
                    grant_id,
                    amount,
                ):
                    raise ConflictError("Reservation id already has a different allocation")
                if document.get("cost_quote") != cost_quote:
                    raise ConflictError("Reservation id already has a different price quote")
                return document
            root = self._get(connection, "tasks", root_id, principal, write=True)
            if root.get("status") in {"paused", "cancelled", "failed", "completed"}:
                raise AccessError("Root task is not currently authorized to execute")
            used, reserved = root.get("tokens_used", 0), root.get("tokens_reserved", 0)
            if root.get("token_budget", 0) is not None and used + reserved + amount > root.get(
                "token_budget", 0
            ):
                raise ConflictError("Task token budget exceeded")
            from hive.run_budget import reserve
            cost_hold, quoted = reserve(root, cost_quote, amount)
            steps_used = root.get("total_steps_used", 0)
            if root.get("max_steps") is not None and steps_used >= root["max_steps"]:
                raise ConflictError("Task execution step budget exceeded")
            day = datetime.now(UTC).date().isoformat()
            grant = self._get(connection, "grants", grant_id, principal) if grant_id else None
            if grant:
                if grant.get("revoked") or (
                    grant.get("expires_at") is not None and grant["expires_at"] <= time.time()
                ):
                    raise AccessError("Authorization grant is revoked or expired")
                daily_used = grant.get("daily_used", 0) if grant.get("daily_day") == day else 0
                daily_reserved = grant.get("daily_reserved", 0) if grant.get("daily_day") == day else 0
                if grant.get(
                    "daily_tokens", 0
                ) is not None and daily_used + daily_reserved + amount > grant.get("daily_tokens", 0):
                    raise ConflictError("Grant daily token budget exceeded")
                self._update(
                    connection,
                    grant,
                    principal,
                    {"daily_day": day, "daily_used": daily_used, "daily_reserved": daily_reserved + amount},
                )
            self._update(
                connection,
                root,
                principal,
                {"tokens_reserved": reserved + amount, "total_steps_used": steps_used + 1, **cost_hold},
            )
            return self._create(
                connection,
                "reservations",
                {
                    "amount": amount,
                    "status": "reserved",
                    "root_id": root_id,
                    "grant_id": grant_id,
                    "lease_until": lease_until,
                    "budget_day": day,
                    **quoted,
                },
                principal,
                "private",
                root_id,
                document_id=reservation_id,
            )

    def settle_budget(self, principal, reservation_id, actual_tokens, *, receipt=None, cost_split=None) -> dict:
        """Idempotent reconciliation; expired reservations are charged their full estimate."""
        self._tokens(actual_tokens)
        metadata = dict(receipt or {})
        allowed = {"provider_id", "scenario", "accounting_status", "estimated", "reported_input_tokens",
                   "reported_output_tokens", "reported_total_tokens", "charged_tokens", "request_sent",
                   "stream_completed", "dispatch_state"}
        if set(metadata) - allowed:
            raise ValueError("Settlement receipt contains unsupported accounting fields")
        for key, value in metadata.items():
            if key in {"estimated", "request_sent", "stream_completed"} and type(value) is not bool:
                raise ValueError("Settlement flags must be booleans")
            if key.endswith("tokens") and value is not None:
                self._tokens(value)
            if key in {"provider_id", "scenario", "dispatch_state"} and (not isinstance(value, str) or len(value) > 200):
                raise ValueError("Settlement identifiers must be bounded strings")
        if metadata.get("accounting_status", "unknown") not in {"reported", "estimated", "unknown"}:
            raise ValueError("Settlement accounting status is invalid")
        with self._transaction() as connection:
            from hive.identity import membership_guard

            membership_guard(self, connection, principal.tenant_id)
            # Reconciliation remains authorized by the reservation itself even when
            # its owner has subsequently lost access to the parent task.
            row = connection.execute(
                "SELECT * FROM documents WHERE kind='reservations' AND id=? AND tenant_id=?",
                (reservation_id, principal.tenant_id),
            ).fetchone()
            if row is None:
                raise NotFoundError("Reservation not found")
            reservation = self._document(row)
            if not self._writable(reservation, principal):
                raise AccessError(
                    "Only the reservation owner or an authorized team administrator can settle it"
                )
            if reservation["status"] == "settled":
                return reservation
            if reservation["status"] != "reserved":
                raise ConflictError("Reservation cannot be settled in its current state")
            amount = reservation["amount"]
            expired = reservation["lease_until"] <= time.time()
            if expired:
                actual_tokens = max(actual_tokens, amount)
            # Accounting must still reconcile after a task/grant has been deleted.
            root_row = connection.execute(
                "SELECT * FROM documents WHERE kind='tasks' AND id=? AND tenant_id=?",
                (reservation["root_id"], principal.tenant_id),
            ).fetchone()
            from hive.run_budget import settle
            root = self._document(root_row) if root_row else None
            cost_changes, cost_receipt = settle(root, reservation, actual_tokens, cost_split, expired)
            if root is not None:
                self._update(
                    connection,
                    root,
                    principal,
                    {
                        "tokens_reserved": max(0, root.get("tokens_reserved", 0) - amount),
                        "tokens_used": root.get("tokens_used", 0) + actual_tokens,
                        **cost_changes,
                    },
                )
            if reservation["grant_id"]:
                grant_row = connection.execute(
                    "SELECT * FROM documents WHERE kind='grants' AND id=? AND tenant_id=?",
                    (reservation["grant_id"], principal.tenant_id),
                ).fetchone()
                if grant_row:
                    grant = self._document(grant_row)
                    if grant.get("daily_day") == reservation["budget_day"]:
                        self._update(
                            connection,
                            grant,
                            principal,
                            {
                                "daily_reserved": max(0, grant.get("daily_reserved", 0) - amount),
                                "daily_used": grant.get("daily_used", 0) + actual_tokens,
                            },
                        )
            return self._update(
                connection,
                reservation,
                principal,
                {**metadata, **cost_receipt, "status": "settled", "actual_tokens": actual_tokens, "settled_at": utc_now(),
                 **({"charged_tokens": actual_tokens} if metadata or reservation.get("provider_id") else {})},
            )
