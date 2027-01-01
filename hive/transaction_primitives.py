"""Shared transaction primitives. No business models, route registration or worker startup."""
from __future__ import annotations

import hashlib
import json

COLUMNS = "kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at"


class ReadProjection:
    """Keep trusted metadata readers from taking incidental business row locks.

    The PostgreSQL adapter translates SELECT * on documents to FOR UPDATE. Summary
    and visibility checks must instead read the same transaction without acquiring
    unrelated row locks after the sorted write-lock set.
    """
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, parameters=()):
        query = query.strip()
        if query.startswith("SELECT * FROM documents WHERE"):
            query = query.replace("SELECT *", "SELECT " + COLUMNS, 1)
        return self.connection.execute(query, parameters)


def stable_id(*parts):
    return hashlib.sha256(
        json.dumps(parts, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def lock_key(store, connection, key):
    if hasattr(store, "pool"):
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))", (key,))
