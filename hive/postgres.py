"""PostgreSQL adapter with pooled connections, row ownership and a transactional outbox."""

import hashlib
import json
import re
import threading
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from hive.content_schema import SCHEMA as CONTENT_SCHEMA
from hive.cluster import DDL as CLUSTER_SCHEMA, ClusterError, Membership, requested
from hive.store import ConflictError, Store

SCHEMA = """
CREATE TABLE IF NOT EXISTS hive_schema_versions(version INTEGER PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS schema_migrations(version TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS memory_terms(tenant_id TEXT NOT NULL,document_id TEXT NOT NULL,term TEXT NOT NULL,
 PRIMARY KEY(tenant_id,document_id,term));
CREATE INDEX IF NOT EXISTS memory_terms_lookup ON memory_terms(tenant_id,term,document_id);
CREATE TABLE IF NOT EXISTS runtime_nodes(id TEXT PRIMARY KEY,metrics TEXT NOT NULL,expires_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS documents(
 kind TEXT NOT NULL,id TEXT NOT NULL,tenant_id TEXT NOT NULL,owner_id TEXT NOT NULL,
 scope TEXT NOT NULL CHECK(scope IN ('private','team')),task_id TEXT,data TEXT NOT NULL,
 version INTEGER NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(kind,id));
CREATE INDEX IF NOT EXISTS documents_access ON documents(kind,tenant_id,owner_id,scope);
CREATE INDEX IF NOT EXISTS documents_task ON documents(tenant_id,task_id,kind);
CREATE INDEX IF NOT EXISTS documents_state ON documents(kind,((data::jsonb)->'status'));
CREATE INDEX IF NOT EXISTS documents_parent ON documents(kind,((data::jsonb)->'parent_id'));
CREATE INDEX IF NOT EXISTS documents_ready ON documents(kind,((data::jsonb)->'next_run_at'),((data::jsonb)->'lease_until'));
CREATE TABLE IF NOT EXISTS document_tombstones(kind TEXT NOT NULL,id TEXT NOT NULL,
 tenant_id TEXT NOT NULL,owner_id TEXT NOT NULL,scope TEXT NOT NULL,task_id TEXT,PRIMARY KEY(kind,id));
CREATE TABLE IF NOT EXISTS events(id BIGSERIAL PRIMARY KEY,tenant_id TEXT NOT NULL,owner_id TEXT NOT NULL,
 scope TEXT NOT NULL,task_id TEXT,event_type TEXT NOT NULL,payload TEXT NOT NULL,created_at TEXT NOT NULL,
 source_kind TEXT,source_id TEXT,task_owner_id TEXT,task_scope TEXT,delivery_id BIGINT UNIQUE);
CREATE SEQUENCE IF NOT EXISTS hive_delivery_sequence;
CREATE TABLE IF NOT EXISTS tenants(id TEXT PRIMARY KEY,name TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL REFERENCES tenants(id),
 name TEXT NOT NULL,email TEXT NOT NULL UNIQUE,role TEXT NOT NULL CHECK(role IN ('admin','member')),
 password_hash TEXT NOT NULL,salt TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id)
 ON DELETE CASCADE,created_at DOUBLE PRECISION NOT NULL,expires_at DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS invitations(token_hash TEXT PRIMARY KEY,tenant_id TEXT NOT NULL REFERENCES tenants(id),
 creator_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,created_at DOUBLE PRECISION NOT NULL,
 expires_at DOUBLE PRECISION NOT NULL,used_at DOUBLE PRECISION);
ALTER TABLE document_tombstones ADD COLUMN IF NOT EXISTS task_id TEXT;
ALTER TABLE events ADD COLUMN IF NOT EXISTS task_owner_id TEXT;
ALTER TABLE events ADD COLUMN IF NOT EXISTS task_scope TEXT;
ALTER TABLE events ADD COLUMN IF NOT EXISTS delivery_id BIGINT;
CREATE INDEX IF NOT EXISTS events_access_delivery ON events(tenant_id,task_id,delivery_id);
CREATE INDEX IF NOT EXISTS events_cell_witness ON events(tenant_id,source_kind,source_id,event_type);
CREATE INDEX IF NOT EXISTS events_task_replay ON events(tenant_id,task_id,id);
CREATE INDEX IF NOT EXISTS events_pending ON events(id) WHERE delivery_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS events_delivery_unique ON events(delivery_id);
UPDATE events SET scope='private',task_scope='private',task_owner_id=owner_id
 WHERE task_id IS NOT NULL AND (task_scope IS NULL OR task_owner_id IS NULL);
UPDATE events e SET scope='private',task_scope='private',task_owner_id=e.owner_id
 WHERE NOT EXISTS(SELECT 1 FROM schema_migrations WHERE version='legacy_nested_event_acl_v1')
 AND EXISTS(SELECT 1 FROM documents d WHERE d.kind='tasks' AND d.task_id IS NOT NULL
 AND d.id=e.task_id AND d.tenant_id=e.tenant_id
 UNION ALL SELECT 1 FROM document_tombstones t WHERE t.kind='tasks' AND t.task_id IS NOT NULL
 AND t.id=e.task_id AND t.tenant_id=e.tenant_id);
INSERT INTO schema_migrations(version) VALUES('legacy_nested_event_acl_v1') ON CONFLICT DO NOTHING;
UPDATE document_tombstones SET scope='private'
 WHERE kind='tasks' AND task_id IS NULL
 AND NOT EXISTS(SELECT 1 FROM schema_migrations WHERE version='legacy_tombstone_acl_v1');
UPDATE events e SET scope='private',task_scope='private',task_owner_id=e.owner_id
 WHERE NOT EXISTS(SELECT 1 FROM schema_migrations WHERE version='legacy_tombstone_acl_v1')
 AND EXISTS(SELECT 1 FROM document_tombstones t WHERE t.kind='tasks' AND t.task_id IS NULL
 AND t.id=e.task_id AND t.tenant_id=e.tenant_id);
INSERT INTO schema_migrations(version) VALUES('legacy_tombstone_acl_v1') ON CONFLICT DO NOTHING;
INSERT INTO hive_schema_versions(version) VALUES(1) ON CONFLICT DO NOTHING;
"""


class Record(dict):
    def __getitem__(self, key):
        return tuple(self.values())[key] if isinstance(key, int) else super().__getitem__(key)


class Cursor:
    def __init__(self, cursor, lastrowid=None):
        self.cursor = cursor
        self.lastrowid = lastrowid

    @property
    def rowcount(self):
        """Match SQLite for optimistic writes and ON CONFLICT DO NOTHING receipts."""
        return self.cursor.rowcount

    def fetchone(self):
        row = self.cursor.fetchone()
        return Record(row) if row is not None else None

    def fetchall(self):
        return [Record(row) for row in self.cursor.fetchall()]

    def __iter__(self):
        return (Record(row) for row in self.cursor)


class Connection:
    """Translate the shared repository's bounded SQL vocabulary to PostgreSQL."""

    def __init__(self, connection, transactional=False):
        self.connection = connection
        self.transactional = transactional

    def execute(self, query, parameters=()):
        query = query.strip().replace("?", "%s")
        if query.startswith("INSERT OR REPLACE INTO document_tombstones"):
            query = query.replace("INSERT OR REPLACE", "INSERT", 1)
            query += (
                " ON CONFLICT(kind,id) DO UPDATE SET tenant_id=EXCLUDED.tenant_id,"
                "owner_id=EXCLUDED.owner_id,scope=EXCLUDED.scope,task_id=EXCLUDED.task_id"
            )
        if self.transactional:
            if query.startswith("SELECT * FROM documents WHERE kind='reservations' AND id="):
                self.connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (parameters[0],)
                )
            if re.match(r"SELECT \* FROM (documents|users) WHERE", query, re.IGNORECASE):
                query += " FOR UPDATE"
            elif query.startswith("SELECT i.* FROM invitations"):
                query += " FOR UPDATE OF i"
        event_insert = query.startswith("INSERT INTO events(")
        if event_insert:
            query += " RETURNING id"
        cursor = self.connection.execute(query, parameters)
        event_id = cursor.fetchone()["id"] if event_insert else None
        return Cursor(cursor, event_id)


class PostgresStore(Store):
    integrity_errors = (psycopg.IntegrityError,)

    def __init__(self, data_dir, database_url, pool_size=16):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.database_url = database_url
        self._lock = threading.RLock()
        self.identity_required = False
        self.pool = ConnectionPool(
            database_url,
            min_size=1,
            max_size=pool_size,
            timeout=10,
            open=True,
            kwargs={"autocommit": True, "row_factory": dict_row},
        )
        self.cluster = None
        try:
            self.pool.wait(timeout=15)
            with self.pool.connection() as connection, connection.transaction():
                connection.execute("SELECT pg_advisory_xact_lock(48731021)")
                for statement in (SCHEMA + CONTENT_SCHEMA + ";" + CLUSTER_SCHEMA).split(";"):
                    if statement.strip():
                        connection.execute(statement)
                self.cluster = Membership.enroll(self, connection)
                self._migrate_memory_index(Connection(connection, transactional=True))
            if self.cluster:
                self.cluster.start()
        except BaseException:
            if self.cluster:
                try:
                    self.cluster.close()
                except Exception:
                    self.cluster._cleanup()
            self.pool.close()
            raise

    @contextmanager
    def _connect(self):
        with self.pool.connection() as connection:
            yield Connection(connection)

    @contextmanager
    def _read_snapshot(self):
        with self.pool.connection() as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            yield Connection(connection)

    @contextmanager
    def _transaction(self):
        try:
            with self.pool.connection() as connection, connection.transaction():
                connection.execute("SET LOCAL lock_timeout='8s'")
                if self.cluster:
                    self.cluster.assert_current(connection)
                else:
                    # An idle standalone API must not keep writing if a cluster
                    # was explicitly enrolled after it started.
                    connection.execute("SELECT pg_advisory_xact_lock_shared(48731021)")
                    if connection.execute("SELECT 1 FROM hive_deployment").fetchone():
                        raise ConflictError("The database switched to cluster mode. This process is unregistered.")
                yield Connection(connection, transactional=True)
                if self.cluster:
                    self.cluster.assert_current(connection, commit=True)
        except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected,
                psycopg.errors.SerializationFailure) as error:
            # The transaction context has already rolled back. Connection loss
            # and other unknown commit outcomes deliberately do not enter here.
            raise ConflictError('Concurrent transaction rolled back. Keep the request ID to check and recover the original request.') from error

    @staticmethod
    def _json_field(field):
        return f"(data::jsonb -> '{field}')"

    @staticmethod
    def _json_text_field(field):
        return f"(data::jsonb ->> '{field}')"

    @staticmethod
    def _query_argument(value, is_json=False):
        return Jsonb(value) if is_json else value

    @staticmethod
    def _json_number(field):
        return f"((data::jsonb ->> '{field}')::numeric)"

    @staticmethod
    def _ready_priority():
        return "COALESCE((data::jsonb->>'priority')::numeric,0)-COALESCE((data::jsonb->>'last_scheduled_at')::numeric,EXTRACT(EPOCH FROM created_at::timestamptz))/60"

    def create_once(self, kind, data, principal, key, scope="private", task_id=None, guard=None):
        if not isinstance(key, str) or not key:
            raise ValueError("A nonempty idempotency key is required")
        document_id = hashlib.sha256(
            self._json([principal.tenant_id, principal.user_id, kind, key]).encode()
        ).hexdigest()
        with self._transaction() as connection:
            principal = self._admit(connection, principal)
            self._check_guard(connection, principal, guard)
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))", (document_id,))
            exists = connection.execute(
                "SELECT 1 FROM documents WHERE kind=? AND id=?", (kind, document_id)
            ).fetchone()
            if exists:
                return self._get(connection, kind, document_id, principal, write=True), False
            return self._create(connection, kind, data, principal, scope, task_id, document_id), True

    def publish_events(self):
        # Assign stream offsets after producer commits. Identity allocation alone can be
        # observed out of commit order and would cause SSE consumers to miss late commits.
        with self._transaction() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(48731022)")
            connection.execute("""WITH pending AS MATERIALIZED (
                SELECT id FROM events WHERE delivery_id IS NULL ORDER BY id LIMIT 5000 FOR UPDATE
            ), numbered AS MATERIALIZED (
                SELECT id,nextval('hive_delivery_sequence') AS offset FROM pending ORDER BY id
            ) UPDATE events e SET delivery_id=n.offset FROM numbered n WHERE e.id=n.id""")

    def events(self, principal, task_id=None, after=0, limit=200):
        if not isinstance(after, int) or after < 0 or not 1 <= limit <= 1000:
            raise ValueError("Invalid event cursor or limit")
        self.publish_events()
        with self._connect() as connection:
            principal = self._read_actor(connection, principal)
            if task_id:
                self._get(connection, "tasks", task_id, principal)
            query = "SELECT * FROM events WHERE tenant_id=? AND delivery_id>?"
            values = [principal.tenant_id, after]
            if task_id:
                query += " AND task_id=?"
                values.append(task_id)
            query += " ORDER BY delivery_id"
            result = []
            for row in connection.execute(query, values):
                if self._event_readable(connection, row, principal):
                    result.append(
                        {
                            "id": row["delivery_id"],
                            "seq": row["delivery_id"],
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

    def event_cursor(self, principal) -> int:
        self.publish_events()
        with self._connect() as connection:
            principal = self._read_actor(connection, principal)
            row = connection.execute(
                "SELECT MAX(delivery_id) AS cursor FROM events WHERE tenant_id=?", (principal.tenant_id,)
            ).fetchone()
            return int(row["cursor"] or 0)

    def worker_snapshots(self):
        if not self.cluster:
            return super().worker_snapshots()
        with self._connect() as c:
            return [json.loads(r["metrics"]) for r in c.execute("""
                SELECT n.metrics FROM runtime_nodes n JOIN hive_members m
                  ON n.metrics::jsonb->>'node_id'=m.node_id
                  AND n.metrics::jsonb->>'node_generation'=m.generation::text
                WHERE LEAST(n.expires_at,m.expires_at)>EXTRACT(EPOCH FROM clock_timestamp())""")]

    def close(self):
        try:
            if self.cluster:
                self.cluster.close()
        finally:
            self.pool.close()


def open_store(data_dir, database_url=None):
    if requested() and not database_url:
        raise ClusterError("Multi-node execution requires shared PostgreSQL. Local SQLite fallback is unavailable")
    store = PostgresStore(data_dir, database_url) if database_url else Store(data_dir)
    store.identity_required = True
    return store
