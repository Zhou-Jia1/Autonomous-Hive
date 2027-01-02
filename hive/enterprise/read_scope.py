"""Bounded query reuse inside one deterministic, write-free calculation.

Never keep this object on a service, transaction or user session. Each public
calculation creates a fresh scope, so the next calculation sees intervening
writes and current permission rules. Nested read projections reuse that scope.
"""
from collections import OrderedDict
from copy import deepcopy
from itertools import chain, islice
import re
import sys

from hive.enterprise.revenue_base import ReadProjection

_ATOMS = {str, int, float, bool, bytes, type(None)}


def _clone(value, memo=None):
    """Detach JSON projections without deepcopy's repeated immutable-key work.

    Container identity, aliases and cycles retain deepcopy semantics; unknown
    objects and tuples use the standard implementation with the same memo.
    """
    kind = type(value)
    if kind in _ATOMS:
        return value
    memo = {} if memo is None else memo
    if id(value) in memo:
        return memo[id(value)]
    if kind is dict:
        copied = {}; memo[id(value)] = copied
        for key, item in value.items():
            copied[key if type(key) in _ATOMS else _clone(key, memo)] = _clone(item, memo)
        return copied
    if kind is list:
        copied = []; memo[id(value)] = copied
        copied.extend(_clone(item, memo) for item in value)
        return copied
    if kind is set:
        copied = set(); memo[id(value)] = copied
        copied.update(_clone(item, memo) for item in value)
        return copied
    return deepcopy(value, memo)


class _Row(dict):
    def __getitem__(self, key):
        return tuple(self.values())[key] if isinstance(key, int) else super().__getitem__(key)


class _Cursor:
    def __init__(self, rows):
        self.rows = iter(rows)

    def fetchone(self):
        row = next(self.rows, None)
        return _Row(row) if row is not None else None

    def __iter__(self):
        return (_Row(row) for row in self.rows)


class _ReadScope:
    MAX_QUERIES = 1024
    MAX_ROWS = 1000
    MAX_BYTES = 16 * 1024 * 1024
    MAX_VALUES = 512
    MAX_VALUE_BYTES = 8 * 1024 * 1024

    def __init__(self, connection):
        self.connection = ReadProjection(connection)
        self.cache = OrderedDict()
        self.bytes = 0
        self.values = OrderedDict()
        self.value_bytes = 0

    def value(self, key, loader):
        if key in self.values:
            result, _ = self.values[key]
            self.values.move_to_end(key)
            return _clone(result)
        result = loader()
        # These are bounded in-memory projections, not permission or result
        # entries kept beyond this one write-free calculation.
        size = _size((key, result))
        if size <= self.MAX_VALUE_BYTES:
            while self.values and (len(self.values) >= self.MAX_VALUES or self.value_bytes + size > self.MAX_VALUE_BYTES):
                _, (_, released) = self.values.popitem(last=False)
                self.value_bytes -= released
            self.values[key] = (_clone(result), size)
            self.value_bytes += size
        return result

    @staticmethod
    def _key(query, parameters):
        values = []
        for parameter in parameters:
            # The PostgreSQL JSON equality adapter wraps literal scalar values.
            value = getattr(parameter, 'obj', parameter)
            if type(value) not in (str, int, float, bool, bytes, type(None)):
                return None
            values.append((type(value), value))
        return query, tuple(values)

    def execute(self, query, parameters=()):
        query = query.strip()
        if not query.upper().startswith('SELECT ') or re.search(
                r';|\bFOR\s+(?:UPDATE|SHARE)\b|\b(?:pg_advisory\w*|nextval|set_config)\s*\(', query, re.I):
            raise RuntimeError('A financial read calculation cannot mutate state or acquire locks.')
        # The adapter gives SELECT * FROM users an incidental FOR UPDATE suffix.
        query = query.replace('SELECT * FROM users WHERE', 'SELECT users.* FROM users WHERE', 1)
        key = self._key(query, parameters)
        if key is not None and key in self.cache:
            rows, _ = self.cache[key]
            self.cache.move_to_end(key)
            return _Cursor(rows)
        cursor = self.connection.execute(query, parameters)
        if key is None:
            return cursor
        rows = [_Row(row) for row in islice(cursor, self.MAX_ROWS + 1)]
        if len(rows) > self.MAX_ROWS:
            return _Cursor(chain(rows, cursor))
        size = sys.getsizeof(key) + sum(sys.getsizeof(row) + sum(sys.getsizeof(v) for v in row.values()) for row in rows)
        if size <= self.MAX_BYTES:
            while self.cache and (len(self.cache) >= self.MAX_QUERIES or self.bytes + size > self.MAX_BYTES):
                _, (_, released) = self.cache.popitem(last=False)
                self.bytes -= released
            self.cache[key] = (rows, size)
            self.bytes += size
        return _Cursor(rows)


def scope_reads(connection):
    """Use only at entry to a write-free calculation; never around a mutation."""
    nested = connection
    while isinstance(nested, ReadProjection):
        nested = nested.connection
    return nested if isinstance(nested, _ReadScope) else _ReadScope(connection)


def _size(value, seen=None):
    seen = set() if seen is None else seen
    if id(value) in seen:
        return 0
    seen.add(id(value))
    size = sys.getsizeof(value)
    if isinstance(value, dict):
        size += sum(_size(k, seen) + _size(v, seen) for k, v in value.items())
    elif isinstance(value, (tuple, list, set, frozenset)):
        size += sum(_size(v, seen) for v in value)
    return size


def actor_key(store, user):
    from hive.store import _ACTOR_CONTEXT

    active = _ACTOR_CONTEXT.get()
    request_actor = None if active is None else (
        active[0], active[1].tenant_id, active[1].user_id, active[1].role,
        getattr(active[1], 'identity_version', None), active[2])
    return (id(store), user.tenant_id, user.user_id, user.role,
            getattr(user, 'identity_version', None), request_actor)


def scoped_value(connection, key, loader):
    """Never introduce a scope around a caller's write transaction implicitly."""
    while isinstance(connection, ReadProjection):
        connection = connection.connection
    return connection.value(key, loader) if isinstance(connection, _ReadScope) else loader()
