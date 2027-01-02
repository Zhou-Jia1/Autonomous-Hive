"""Read reuse never becomes a transaction/session permission cache."""
import sqlite3

import pytest

from hive.enterprise.read_scope import scope_reads, scoped_value
from hive.enterprise.revenue_base import ReadProjection


def test_repeated_projection_reads_reuse_one_query_but_next_calculation_sees_changes():
    raw = sqlite3.connect(':memory:'); raw.row_factory = sqlite3.Row
    raw.execute('CREATE TABLE rules(id TEXT, allowed INTEGER)')
    raw.execute("INSERT INTO rules VALUES('field',1)")
    calls = []
    raw.set_trace_callback(calls.append)
    first = scope_reads(raw)
    query = 'SELECT id,allowed FROM rules WHERE id=?'
    assert first.execute(query, ('field',)).fetchone()['allowed'] == 1
    nested = scope_reads(ReadProjection(first))
    assert nested is first and list(nested.execute(query, ('field',)))[0][1] == 1
    assert len(calls) == 1
    raw.execute("UPDATE rules SET allowed=0 WHERE id='field'")
    second = scope_reads(raw)
    assert second is not first and second.execute(query, ('field',)).fetchone()['allowed'] == 0
    raw.close()


@pytest.mark.parametrize('sql', ["UPDATE rules SET allowed=0", "DELETE FROM rules", 'SELECT 1; DELETE FROM rules',
    'SELECT pg_advisory_xact_lock(1)', 'SELECT id FROM rules FOR UPDATE'])
def test_read_scope_cannot_be_used_to_write_or_take_business_locks(sql):
    with pytest.raises(RuntimeError, match='cannot mutate'):
        scope_reads(sqlite3.connect(':memory:')).execute(sql)


def test_large_result_is_streamed_without_truncation_or_unbounded_cache():
    raw = sqlite3.connect(':memory:'); raw.row_factory = sqlite3.Row
    scope = scope_reads(raw)
    scope.MAX_ROWS = 2
    query = 'SELECT 1 AS n UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4'
    assert [row['n'] for row in scope.execute(query)] == [1, 2, 3, 4]
    assert not scope.cache
    scope.MAX_QUERIES = 1
    scope.execute('SELECT 1 AS n')
    scope.execute('SELECT 2 AS n')
    assert len(scope.cache) == 1
    raw.close()


def test_cached_projection_detaches_mutable_aliases_cycles_and_tuple_children():
    raw = sqlite3.connect(':memory:')
    scope = scope_reads(raw)
    shared = [{'id': 'immutable-id'}]
    original = {'left': shared, 'right': shared, 'tuple': (shared,), 'ids': {'one', 'two'}}
    original['self'] = original
    first = scoped_value(scope, ('projection',), lambda: original)
    first['left'][0]['id'] = 'caller mutation'
    second = scoped_value(scope, ('projection',), lambda: pytest.fail('must reuse this snapshot projection'))
    assert second['left'][0]['id'] == 'immutable-id'
    assert second['left'] is second['right'] is second['tuple'][0]
    assert second['self'] is second and second is not original
    second['ids'].clear()
    assert scoped_value(scope, ('projection',), lambda: None)['ids'] == {'one', 'two'}
    raw.close()
