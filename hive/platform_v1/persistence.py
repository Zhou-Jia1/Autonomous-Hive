"""Tenant-explicit transactional repository over the existing SQLite/PG Store.

Document CAS is ``data_version``. Domain fields such as published workflow
``version`` remain data, and cannot accidentally replace optimistic concurrency.
No business users or demonstration transactions are seeded by this repository.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from hive.platform_v1.contracts import PlatformError, now_iso, require_version

_COLLECTION = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")
_RESERVED = {"id", "tenant_id", "owner_id", "company_id", "dept_id", "data_version", "created_at", "updated_at"}
_COLUMNS = "tenant_id,collection,id,version,owner_id,company_id,dept_id,data,created_at,updated_at"


def canonical_json(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, OverflowError) as error:
        raise PlatformError(422, "INVALID_JSON_VALUE", "请求包含无法持久化的值。") from error


def stable_id(*parts):
    return hashlib.sha256(canonical_json(parts).encode()).hexdigest()


class PlatformRepository:
    def __init__(self, store):
        self.store = store
        self._active = ContextVar("platform_transaction_" + uuid.uuid4().hex, default=None)
        self._initialize()

    def _initialize(self):
        field = self.store._json_text_field
        number = self.store._json_number
        statements = (
            "CREATE TABLE IF NOT EXISTS platform_schema_revisions (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)",
            """CREATE TABLE IF NOT EXISTS platform_documents (
                tenant_id TEXT NOT NULL, collection TEXT NOT NULL, id TEXT NOT NULL,
                version INTEGER NOT NULL CHECK(version>=1), owner_id TEXT, company_id TEXT, dept_id TEXT,
                data TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY(tenant_id,collection,id))""",
            "CREATE INDEX IF NOT EXISTS platform_documents_owner ON platform_documents(tenant_id,collection,owner_id,id)",
            "CREATE INDEX IF NOT EXISTS platform_documents_org ON platform_documents(tenant_id,collection,company_id,dept_id,id)",
            f"""CREATE INDEX IF NOT EXISTS platform_inventory_lot_moves ON platform_documents
                (tenant_id,company_id,({field('stock_id')}),({number('stock_version')}))
                WHERE collection='inventory.moves'""",
            f"""CREATE INDEX IF NOT EXISTS platform_history_versions ON platform_documents
                (tenant_id,({field('entity')}),({field('record_id')}),({number('record_version')}) DESC,id)
                WHERE collection='record_history'""",
            f"""CREATE INDEX IF NOT EXISTS platform_refunds_by_receipt ON platform_documents
                (tenant_id,company_id,({field('receipt_id')}),created_at,id)
                WHERE collection='ar_customer_refunds'""",
            f"""CREATE INDEX IF NOT EXISTS platform_allocations_by_receipt ON platform_documents
                (tenant_id,company_id,({field('receipt_id')}),created_at,id)
                WHERE collection='ar_advance_applications'""",
            f"""CREATE INDEX IF NOT EXISTS platform_allocations_by_invoice ON platform_documents
                (tenant_id,company_id,({field('invoice_id')}),created_at,id)
                WHERE collection='ar_advance_applications'""",
            f"""CREATE INDEX IF NOT EXISTS platform_invoices_by_customer ON platform_documents
                (tenant_id,company_id,({field('customer')}),created_at,id)
                WHERE collection='records.fin.ar_invoice'""",
            """CREATE TABLE IF NOT EXISTS platform_events (
                tenant_id TEXT NOT NULL, event_id TEXT NOT NULL, actor_id TEXT NOT NULL, topic TEXT NOT NULL,
                resource_id TEXT NOT NULL, source_version INTEGER, company_id TEXT, dept_id TEXT,
                causation_id TEXT, payload TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(tenant_id,event_id))""",
            "CREATE INDEX IF NOT EXISTS platform_events_source ON platform_events(tenant_id,resource_id,source_version,event_id)",
            """CREATE TABLE IF NOT EXISTS platform_outbox (
                tenant_id TEXT NOT NULL, event_id TEXT NOT NULL, state TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, last_error_code TEXT, updated_at TEXT NOT NULL,
                PRIMARY KEY(tenant_id,event_id))""",
            "CREATE INDEX IF NOT EXISTS platform_delivery_due ON platform_outbox(state,updated_at,tenant_id,event_id)",
            """CREATE TABLE IF NOT EXISTS platform_receivers (
                tenant_id TEXT NOT NULL, id TEXT NOT NULL, owner_id TEXT NOT NULL,
                company_id TEXT NOT NULL, dept_id TEXT NOT NULL, assignment_id TEXT NOT NULL,
                label TEXT NOT NULL, entity TEXT NOT NULL, public_key TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, disabled_at TEXT,
                PRIMARY KEY(tenant_id,id))""",
            """CREATE INDEX IF NOT EXISTS platform_receiver_scope ON platform_receivers
                (tenant_id,company_id,dept_id,entity,active)""",
            """CREATE TABLE IF NOT EXISTS platform_dispatch (
                tenant_id TEXT NOT NULL, receiver_id TEXT NOT NULL, event_id TEXT NOT NULL,
                state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, challenge TEXT, claim_key TEXT, claim_limit INTEGER,
                due DOUBLE PRECISION NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY(tenant_id,receiver_id,event_id),
                FOREIGN KEY(tenant_id,receiver_id) REFERENCES platform_receivers(tenant_id,id),
                FOREIGN KEY(tenant_id,event_id) REFERENCES platform_events(tenant_id,event_id))""",
            """CREATE INDEX IF NOT EXISTS platform_dispatch_due ON platform_dispatch
                (tenant_id,receiver_id,state,due,created_at,event_id)""",
            """CREATE INDEX IF NOT EXISTS platform_dispatch_recent ON platform_dispatch
                (tenant_id,receiver_id,updated_at DESC,event_id)""",
            """CREATE INDEX IF NOT EXISTS platform_dispatch_claim ON platform_dispatch
                (tenant_id,receiver_id,claim_key) WHERE claim_key IS NOT NULL""",
            """CREATE TABLE IF NOT EXISTS platform_receiver_claims (
                tenant_id TEXT NOT NULL, receiver_id TEXT NOT NULL, batch_id TEXT NOT NULL,
                claim_limit INTEGER NOT NULL, expires_at DOUBLE PRECISION NOT NULL,
                PRIMARY KEY(tenant_id,receiver_id,batch_id),
                FOREIGN KEY(tenant_id,receiver_id) REFERENCES platform_receivers(tenant_id,id))""",
            """CREATE INDEX IF NOT EXISTS platform_receiver_claims_expiry ON platform_receiver_claims
                (tenant_id,receiver_id,expires_at)""",
            """CREATE TABLE IF NOT EXISTS platform_receiver_acks (
                tenant_id TEXT NOT NULL, receiver_id TEXT NOT NULL, event_id TEXT NOT NULL,
                receipt_id TEXT NOT NULL, statement TEXT NOT NULL, signature TEXT NOT NULL,
                result_state TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(tenant_id,receiver_id,receipt_id),
                FOREIGN KEY(tenant_id,receiver_id,event_id) REFERENCES platform_dispatch(tenant_id,receiver_id,event_id))""",
            """CREATE INDEX IF NOT EXISTS platform_acks_event ON platform_receiver_acks
                (tenant_id,receiver_id,event_id,created_at)""",
            """CREATE TABLE IF NOT EXISTS platform_receiver_results (
                tenant_id TEXT NOT NULL, receiver_id TEXT NOT NULL, event_id TEXT NOT NULL, receipt_id TEXT NOT NULL,
                result_id TEXT NOT NULL, effect TEXT NOT NULL, outcome TEXT NOT NULL, observed_version INTEGER NOT NULL,
                statement TEXT NOT NULL, signature TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(tenant_id,receiver_id,event_id),
                UNIQUE(tenant_id,receiver_id,result_id),
                FOREIGN KEY(tenant_id,receiver_id,event_id) REFERENCES platform_dispatch(tenant_id,receiver_id,event_id),
                FOREIGN KEY(tenant_id,receiver_id,receipt_id) REFERENCES platform_receiver_acks(tenant_id,receiver_id,receipt_id))""",
            """CREATE INDEX IF NOT EXISTS platform_receiver_result_status ON platform_receiver_results
                (tenant_id,receiver_id,effect,outcome)""",
            """CREATE TABLE IF NOT EXISTS platform_event_receipts (
                tenant_id TEXT NOT NULL, event_id TEXT NOT NULL, consumer TEXT NOT NULL,
                processed_at TEXT NOT NULL, PRIMARY KEY(tenant_id,event_id,consumer))""",
            """CREATE TABLE IF NOT EXISTS platform_activity (
                tenant_id TEXT NOT NULL, event_id TEXT NOT NULL, entity TEXT NOT NULL,
                record_id TEXT NOT NULL, topic TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(tenant_id,event_id,entity,record_id))""",
            """CREATE INDEX IF NOT EXISTS platform_activity_timeline
                ON platform_activity(tenant_id,entity,record_id,created_at,event_id)""",
            """CREATE TABLE IF NOT EXISTS platform_event_totals (
                tenant_id TEXT NOT NULL, topic TEXT NOT NULL, total INTEGER NOT NULL,
                PRIMARY KEY(tenant_id,topic))""",
        )
        with self.store._transaction() as c:
            for statement in statements:
                c.execute(statement)
            versions = [r["version"] for r in c.execute("SELECT version FROM platform_schema_revisions")]
            if any(v > 1 for v in versions):
                raise PlatformError(503, "SCHEMA_NEWER_THAN_RUNTIME", "数据库版本高于当前后端，禁止降级写入。")
            c.execute("INSERT INTO platform_schema_revisions(version,applied_at) VALUES(?,?) ON CONFLICT DO NOTHING",
                      (1, now_iso()))

    @contextmanager
    def transaction(self):
        if self._active.get() is not None:
            raise RuntimeError("Pass the current connection with c=; nested platform transactions are forbidden")
        with self.store._transaction() as c:
            token = self._active.set(c)
            try:
                yield c
            finally:
                self._active.reset(token)

    @contextmanager
    def read(self):
        active = self._active.get()
        if active is not None:
            yield active
        else:
            with self.store._read_snapshot() as c:
                yield c

    @staticmethod
    def _scope(collection, tenant_id):
        if not isinstance(collection, str) or not _COLLECTION.fullmatch(collection):
            raise ValueError("Invalid platform collection")
        if not isinstance(tenant_id, str) or not tenant_id or len(tenant_id) > 200:
            raise ValueError("An explicit tenant is required")

    @staticmethod
    def _document(row):
        data = json.loads(row["data"])
        if not isinstance(data, dict) or _RESERVED.intersection(data):
            raise PlatformError(503, "STORED_DOCUMENT_INVALID", "业务记录完整性检查失败。")
        return {**data, "id": row["id"], "tenant_id": row["tenant_id"],
                "owner_id": row["owner_id"], "company_id": row["company_id"], "dept_id": row["dept_id"],
                "data_version": row["version"], "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def get(self, c, collection, tenant_id, document_id, *, lock=False, missing_ok=False):
        self._scope(collection, tenant_id)
        suffix = " FOR UPDATE" if lock and hasattr(self.store, "pool") else ""
        row = c.execute(f"SELECT {_COLUMNS} FROM platform_documents WHERE tenant_id=? AND collection=? AND id=?" + suffix,
                        (tenant_id, collection, document_id)).fetchone()
        if row is None:
            if missing_ok:
                return None
            raise PlatformError(404, "NOT_FOUND", "当前权限范围内未找到该业务记录。")
        return self._document(row)

    def get_many(self, c, collection, tenant_id, document_ids):
        """Batch an already scoped page or its references, never across tenants."""
        self._scope(collection, tenant_id)
        ids = list(dict.fromkeys(document_ids))
        found = {}
        # Also support SQLite builds with the historical 999-parameter ceiling.
        for start in range(0, len(ids), 400):
            part = ids[start:start + 400]
            marks = ",".join("?" for _ in part)
            rows = c.execute(f"SELECT {_COLUMNS} FROM platform_documents "
                             f"WHERE tenant_id=? AND collection=? AND id IN ({marks})",
                             (tenant_id, collection, *part))
            for row in rows:
                found[row["id"]] = self._document(row)
        return found

    def list(self, c, collection, tenant_id, *, limit=None, offset=0):
        self._scope(collection, tenant_id)
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("Invalid platform offset")
        query = f"SELECT {_COLUMNS} FROM platform_documents WHERE tenant_id=? AND collection=? ORDER BY id"
        args = [tenant_id, collection]
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise ValueError("Invalid platform limit")
            query += " LIMIT ? OFFSET ?"
            args += [limit, offset]
        elif offset:
            raise ValueError("An offset requires an explicit page size")
        return [self._document(row) for row in c.execute(query, tuple(args))]

    def record_history(self, c, tenant_id, entity, record_id, limit, offset):
        """Filter before paging. Keep unrelated records and old snapshots off the Python heap."""
        self._scope("record_history", tenant_id)
        field = self.store._json_text_field
        version = self.store._json_number("record_version")
        scope = f""" FROM platform_documents WHERE collection='record_history' AND tenant_id=?
                     AND {field('entity')}=? AND {field('record_id')}=?"""
        params = (tenant_id, entity, record_id)
        count = c.execute("SELECT count(*) AS n" + scope, params).fetchone()["n"]
        rows = c.execute("SELECT " + _COLUMNS + scope + f" ORDER BY {version} DESC,id LIMIT ? OFFSET ?",
                         (*params, limit, offset))
        return count, [self._document(row) for row in rows]

    def receipt_refunds(self, c, tenant_id, company_id, receipt_id):
        """Return only this receipt's history. The partial index also orders it."""
        self._scope("ar_customer_refunds", tenant_id)
        field = self.store._json_text_field("receipt_id")
        rows = c.execute(f"""SELECT {_COLUMNS} FROM platform_documents
            WHERE collection='ar_customer_refunds' AND tenant_id=? AND company_id=? AND {field}=?
            ORDER BY created_at DESC,id DESC""", (tenant_id, company_id, receipt_id))
        return [self._document(row) for row in rows]

    def advance_applications(self, c, tenant_id, company_id, field, identifier):
        self._scope("ar_advance_applications", tenant_id)
        if field not in {"receipt_id", "invoice_id"}:
            raise ValueError("Unknown advance key")
        column = self.store._json_text_field(field)
        rows = c.execute(f"""SELECT {_COLUMNS} FROM platform_documents
            WHERE collection='ar_advance_applications' AND tenant_id=? AND company_id=? AND {column}=?
            ORDER BY created_at,id""", (tenant_id, company_id, identifier))
        return [self._document(row) for row in rows]

    def customer_invoices(self, c, tenant_id, company_id, customer_id):
        self._scope("records.fin.ar_invoice", tenant_id)
        column = self.store._json_text_field("customer")
        for row in c.execute(f"""SELECT {_COLUMNS} FROM platform_documents
                WHERE collection='records.fin.ar_invoice' AND tenant_id=? AND company_id=? AND {column}=?
                ORDER BY created_at,id""", (tenant_id, company_id, customer_id)):
            yield self._document(row)

    def recent_states(self, c, tenant_id, entity, record_id, company_id):
        """Read only status codes, using the same tenant/record index as history.

        The detail strip summarizes recent transitions; the full audit remains
        independently paginated. Never infer a completed step from graph order.
        """
        self._scope("record_history", tenant_id)
        field = self.store._json_text_field
        version = self.store._json_number("record_version")
        state = ("data::jsonb -> 'snapshot' ->> 'state'" if hasattr(self.store, "pool")
                 else "json_extract(data,'$.snapshot.state')")
        rows = c.execute(f"""SELECT {state} AS current_state FROM platform_documents
            WHERE collection='record_history' AND tenant_id=? AND {field('entity')}=?
            AND {field('record_id')}=? AND company_id=? ORDER BY {version} DESC,id LIMIT 64""",
            (tenant_id, entity, record_id, company_id))
        states = []
        for item in rows:
            name = item["current_state"]
            if isinstance(name, str) and (not states or name != states[-1]):
                states.append(name)
        return list(reversed(states[:8]))

    def scan(self, c, collection, tenant_id, *, page_size=500, owner_id=None):
        self._scope(collection, tenant_id)
        if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
            raise ValueError("Invalid scan page size")
        owner_clause = " AND owner_id=?" if owner_id is not None else ""
        scope = (tenant_id, collection, owner_id) if owner_id is not None else (tenant_id, collection)
        last = ""
        while True:
            rows = c.execute(f"SELECT {_COLUMNS} FROM platform_documents WHERE tenant_id=? AND collection=?{owner_clause} AND id>? ORDER BY id LIMIT ?",
                             (*scope, last, page_size)).fetchall()
            if not rows:
                return
            for row in rows:
                yield self._document(row)
            if len(rows) < page_size:
                return
            last = rows[-1]["id"]

    def lock(self, c, tenant_id, key):
        if not isinstance(tenant_id, str) or not tenant_id:
            raise ValueError("An explicit tenant is required")
        if hasattr(self.store, "pool"):
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))",
                      ("platform:" + tenant_id + ":" + key,))

    def receiver_scope(self, c, tenant_id, company_id, dept_id, entity, *, changing=False):
        # Transactions publishing unrelated events can proceed concurrently.
        # A change in registration waits for in-flight publishers in its scope.
        if hasattr(self.store, "pool"):
            scope = stable_id(tenant_id, company_id, dept_id, entity)
            fn = "pg_advisory_xact_lock" if changing else "pg_advisory_xact_lock_shared"
            c.execute(f"SELECT {fn}(hashtextextended(?,0))", ("platform.receivers:" + scope,))

    @staticmethod
    def _identifier(value):
        if not isinstance(value, str) or not value or len(value) > 200 or any(ord(c) < 32 for c in value):
            raise PlatformError(422, "INVALID_IDENTIFIER", "业务标识格式不合法。")
        return value

    @staticmethod
    def _is_duplicate(error):
        return isinstance(error, sqlite3.IntegrityError) or getattr(error, "sqlstate", None) == "23505"

    def insert(self, c, collection, tenant_id, data, *, document_id=None, owner_id=None, company_id=None, dept_id=None):
        self._scope(collection, tenant_id)
        if not isinstance(data, dict):
            raise PlatformError(422, "INVALID_DOCUMENT", "业务数据必须是对象。")
        identifier = self._identifier(document_id or data.get("id") or uuid.uuid4().hex)
        if "tenant_id" in data and data["tenant_id"] != tenant_id:
            raise PlatformError(403, "TENANT_MISMATCH", "不能写入其他租户的数据。")
        if "id" in data and data["id"] != identifier:
            raise PlatformError(422, "IDENTIFIER_MISMATCH", "业务标识与目标不一致。")
        owner_id = owner_id if owner_id is not None else data.get("owner_id")
        company_id = company_id if company_id is not None else data.get("company_id")
        dept_id = dept_id if dept_id is not None else data.get("dept_id")
        for key, expected in (("owner_id", owner_id), ("company_id", company_id), ("dept_id", dept_id)):
            if key in data and data[key] != expected:
                raise PlatformError(422, "OWNERSHIP_MISMATCH", "业务数据归属与授权上下文不一致。")
        if "data_version" in data and data["data_version"] not in (None, 1):
            raise PlatformError(422, "INVALID_INITIAL_VERSION", "新记录不能指定历史存储版本。")
        payload = canonical_json({k: v for k, v in data.items() if k not in _RESERVED})
        stamp = now_iso()
        try:
            c.execute("INSERT INTO platform_documents(tenant_id,collection,id,version,owner_id,company_id,dept_id,data,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (tenant_id, collection, identifier, 1, owner_id, company_id, dept_id, payload, stamp, stamp))
        except Exception as error:
            if self._is_duplicate(error):
                raise PlatformError(409, "ALREADY_EXISTS", "当前租户已存在该业务标识。") from error
            raise
        return self.get(c, collection, tenant_id, identifier)

    def replace(self, c, collection, tenant_id, document_id, data, *, expected_version):
        self._scope(collection, tenant_id)
        expected_version = require_version(expected_version)
        original = self.get(c, collection, tenant_id, document_id, lock=True)
        if original["data_version"] != expected_version:
            raise PlatformError(409, "VERSION_CONFLICT", "记录已更新，请读取当前版本后再操作。")
        if not isinstance(data, dict):
            raise PlatformError(422, "INVALID_DOCUMENT", "业务数据必须是对象。")
        for key in _RESERVED - {"data_version", "updated_at"}:
            if key in data and data[key] != original[key]:
                raise PlatformError(422, "IMMUTABLE_METADATA", "不能通过普通修改改变记录归属或创建信息。")
        if "data_version" in data and data["data_version"] != expected_version:
            raise PlatformError(409, "VERSION_CONFLICT", "记录存储版本与请求不一致。")
        payload = canonical_json({k: v for k, v in data.items() if k not in _RESERVED})
        result = c.execute("UPDATE platform_documents SET data=?,version=version+1,updated_at=? WHERE tenant_id=? AND collection=? AND id=? AND version=?",
                           (payload, now_iso(), tenant_id, collection, document_id, expected_version))
        if result.rowcount != 1:
            raise PlatformError(409, "VERSION_CONFLICT", "并发修改冲突，请重新读取。")
        return self.get(c, collection, tenant_id, document_id)

    def append_event(self, c, tenant_id, actor_id, topic, resource_id, payload, *, company_id=None, dept_id=None,
                     source_version=None, causation_id=None, event_id=None):
        self._scope("events", tenant_id)
        self._identifier(actor_id)
        self._identifier(resource_id)
        if not isinstance(topic, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]{0,127}", topic):
            raise ValueError("Invalid event topic")
        if source_version is not None:
            require_version(source_version)
        identifier = self._identifier(event_id or uuid.uuid4().hex)
        self.lock(c, tenant_id, "event:" + identifier)
        encoded, stamp = canonical_json(payload), now_iso()
        previous = c.execute("SELECT * FROM platform_events WHERE tenant_id=? AND event_id=?", (tenant_id, identifier)).fetchone()
        if previous:
            expected = (actor_id, topic, resource_id, source_version, company_id, dept_id, causation_id, encoded)
            observed = tuple(previous[k] for k in ("actor_id", "topic", "resource_id", "source_version", "company_id", "dept_id", "causation_id", "payload"))
            if observed != expected:
                raise PlatformError(409, "EVENT_ID_REUSED", "同一事件标识不能对应不同业务事实。")
            stamp = previous["created_at"]
        else:
            c.execute("INSERT INTO platform_events(tenant_id,event_id,actor_id,topic,resource_id,source_version,company_id,dept_id,causation_id,payload,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (tenant_id, identifier, actor_id, topic, resource_id, source_version, company_id, dept_id, causation_id, encoded, stamp))
            c.execute("INSERT INTO platform_outbox(tenant_id,event_id,state,attempts,updated_at) VALUES(?,?,?,?,?)",
                      (tenant_id, identifier, "pending", 0, stamp))
            # Subscribe only to typed business-document facts. A local projection
            # receipt can never advance these queues or manufacture a partner ack.
            entity = payload.get("entity") if isinstance(payload, dict) else None
            if (isinstance(entity, str) and topic.startswith(entity + ".") and source_version
                    and company_id and dept_id and payload.get("record_id") == resource_id):
                self.receiver_scope(c, tenant_id, company_id, dept_id, entity)
                c.execute("""INSERT INTO platform_dispatch
                    (tenant_id,receiver_id,event_id,state,created_at,updated_at)
                    SELECT tenant_id,id,?,'pending',?,? FROM platform_receivers
                    WHERE tenant_id=? AND company_id=? AND dept_id=? AND entity=? AND active=1""",
                    (identifier, stamp, stamp, tenant_id, company_id, dept_id, entity))
        return {"id": identifier, "tenant_id": tenant_id, "actor_id": actor_id, "topic": topic,
                "resource_id": resource_id, "source_version": source_version, "company_id": company_id,
                "dept_id": dept_id, "causation_id": causation_id, "payload": json.loads(encoded), "created_at": stamp}
