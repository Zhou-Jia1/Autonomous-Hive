"""Known PostgreSQL aborts recover after real rollback, without masking unknowns."""
import uuid
from threading import Event, Thread

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from test_enterprise_decimal import decimal_pg_url

from hive.auth import Auth
from hive.postgres import PostgresStore
from hive.store import ConflictError


@pytest.fixture
def conflict_store(tmp_path, decimal_pg_url):
    schema = 'abort_test_' + uuid.uuid4().hex
    with psycopg.connect(decimal_pg_url, autocommit=True) as connection:
        connection.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
    store = PostgresStore(tmp_path, make_conninfo(decimal_pg_url, options=f'-c search_path={schema}'))
    try:
        user, _ = Auth(store).register('abort@test.example', 'Actual abort test password', '隔离回滚核对')
        yield store, user
    finally:
        store.close()
        with psycopg.connect(decimal_pg_url, autocommit=True) as connection:
            connection.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


def test_real_lock_timeout_rolls_back_prior_write_and_original_identifier_can_retry(conflict_store):
    store, user = conflict_store
    ready, release = Event(), Event()
    def holder():
        with store._transaction() as connection:
            connection.execute('SELECT pg_advisory_xact_lock(81234567)')
            ready.set()
            assert release.wait(10)
    thread = Thread(target=holder); thread.start()
    assert ready.wait(5)
    try:
        with pytest.raises(ConflictError, match='已回滚') as failure:
            with store._transaction() as connection:
                connection.execute("SET LOCAL lock_timeout='100ms'")
                store._create(connection, 'abort_probe', {'value': '实际事务内写入'}, user, 'private', None, 'original-command')
                connection.execute('SELECT pg_advisory_xact_lock(81234567)')
        assert isinstance(failure.value.__cause__, psycopg.errors.LockNotAvailable)
        assert not store.query('abort_probe')
    finally:
        release.set(); thread.join(10)
    assert not thread.is_alive()
    with store._transaction() as connection:
        result = store._create(connection, 'abort_probe', {'value': '原标识恢复后仅一份'}, user, 'private', None, 'original-command')
    assert result['id'] == 'original-command' and len(store.query('abort_probe')) == 1


@pytest.mark.parametrize('fault', [psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure])
def test_explicit_known_abort_injection_rolls_back_real_postgres_write(conflict_store, fault):
    store, user = conflict_store
    with pytest.raises(ConflictError, match='原请求标识'):
        with store._transaction() as connection:
            store._create(connection, 'abort_probe', {'value': '实际SQL写入后注入明确abort异常'}, user, 'private', None, 'rollback-proof')
            raise fault('explicit test fault after a real SQL write; not a real deadlock claim')
    assert not store.query('abort_probe')


def test_unknown_connection_outcome_keeps_original_error_class(conflict_store):
    store, _ = conflict_store
    with pytest.raises(psycopg.OperationalError, match='unknown commit'):
        with store._transaction():
            raise psycopg.OperationalError('explicit unknown commit outcome injection')
