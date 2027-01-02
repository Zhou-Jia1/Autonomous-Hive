"""Read-only startup fence for durable work-centre SQL state, never approvals."""
import hashlib
import json
import re
from pathlib import Path

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture
from test_release_enterprise_proposal import release

from scripts import check_release_compatibility as gate

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
CAPABILITY = 'enterprise-work-items-v1'
TABLES = {
    'enterprise_work_items', 'enterprise_work_schedules', 'enterprise_work_notifications',
    'enterprise_work_commands', 'enterprise_work_outbox', 'enterprise_work_cursors',
}


def contracts(tmp_path):
    current = set(json.loads((Path(gate.__file__).parents[1] / 'hive/runtime_contract.json').read_text('utf-8'))['capabilities'])
    return release(tmp_path, 'N8', current - {CAPABILITY}), release(tmp_path, 'work-centre', current | {CAPABILITY})


def snapshot(store, extra=()):
    with store._read_snapshot() as c:
        return {name: [dict(row) for row in c.execute('SELECT * FROM ' + name + ' ORDER BY id')]
                for name in ('documents', 'events', *extra)}


def require_fence(store, tmp_path, extra=()):
    older, current = contracts(tmp_path)
    before = snapshot(store, extra)
    physical = None if hasattr(store, 'pool') else hashlib.sha256((store.data_dir / 'hive.db').read_bytes()).hexdigest()
    with pytest.raises(ValueError, match=CAPABILITY):
        gate.check_compatibility(older, store.data_dir, getattr(store, 'database_url', None))
    result = gate.check_compatibility(current, store.data_dir, getattr(store, 'database_url', None))
    assert CAPABILITY in result['required_capabilities'] and result['compatible']
    assert snapshot(store, extra) == before
    if physical is not None:
        assert hashlib.sha256((store.data_dir / 'hive.db').read_bytes()).hexdigest() == physical


@pytest.mark.parametrize('name', sorted(TABLES))
@pytest.mark.parametrize('persisted_row', [False, True])
def test_each_exact_reserved_sql_format_fences_N8_even_partial_or_empty(decimal_case, tmp_path, name, persisted_row):
    store, _, _ = decimal_case
    # A deliberately incomplete schema tests format admission, never valid work
    # assignment, source authority, delivery or business completion.
    with store._transaction() as c:
        c.execute('CREATE TABLE ' + name + ' (id TEXT PRIMARY KEY)')
        if persisted_row:
            c.execute('INSERT INTO ' + name + ' (id) VALUES(?)', ('format-only',))
    require_fence(store, tmp_path, [name])


def test_real_service_initialization_persists_cursors_and_requires_capability(decimal_case, tmp_path):
    from hive.enterprise.work_items import WorkItemService

    store, _, _ = decimal_case
    WorkItemService(store)
    with store._read_snapshot() as c:
        assert {'events', 'sweep'} <= {r['id'] for r in c.execute('SELECT id FROM enterprise_work_cursors')}
    require_fence(store, tmp_path, sorted(TABLES))


def test_orphan_scheduled_event_requires_capability_without_source_tables(decimal_case, tmp_path):
    store, user, _ = decimal_case
    store.system_emit(user.tenant_id, user.user_id, 'enterprise.work_item.scheduled', {'historical_format_only': True})
    require_fence(store, tmp_path)


def test_ordinary_source_content_and_similar_unowned_sql_names_do_not_fence(decimal_case, tmp_path):
    store, user, _ = decimal_case
    store.create('ordinary_notes', {'title': 'enterprise_work_items',
        'values': {'event_type': 'enterprise.work_item.scheduled', 'enterprise_work_outbox': {}}}, user)
    store.system_emit(user.tenant_id, user.user_id, 'ordinary.note.created',
                      {'quoted': 'enterprise.work_item.scheduled'})
    with store._transaction() as c:
        c.execute('CREATE TABLE enterprise_work_items_notes(id TEXT PRIMARY KEY)')
    old, _ = contracts(tmp_path)
    before = snapshot(store, ['enterprise_work_items_notes'])
    result = gate.check_compatibility(old, store.data_dir, getattr(store, 'database_url', None))
    assert CAPABILITY not in result['required_capabilities'] and result['compatible']
    assert snapshot(store, ['enterprise_work_items_notes']) == before


def test_scanner_vocabulary_matches_actual_service_tables_and_old_fact_kinds_stay_closed():
    from hive.enterprise.work_items import SCHEMA

    actual = set(re.findall(r'CREATE TABLE IF NOT EXISTS\s+(\w+)', SCHEMA))
    assert actual == TABLES == gate.WORK_ITEMS_TABLES
    assert not any(TABLES & kinds for kinds in gate.FACT_CAPABILITIES.values())


def test_current_runtime_explicitly_declares_new_durable_contract():
    contract = Path(gate.__file__).parents[1] / 'hive/runtime_contract.json'
    assert CAPABILITY in json.loads(contract.read_text('utf-8'))['capabilities']


def test_other_database_or_postgres_schema_is_not_this_app_format(decimal_case, tmp_path):
    store, _, _ = decimal_case
    if hasattr(store, 'pool'):
        import uuid
        from psycopg import sql
        namespace = 'work_gate_neighbor_' + uuid.uuid4().hex
        with store._connect() as c:
            c.connection.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(namespace)))
            c.connection.execute(sql.SQL('CREATE TABLE {}.enterprise_work_items(id TEXT)').format(sql.Identifier(namespace)))
        try:
            old, _ = contracts(tmp_path)
            assert CAPABILITY not in gate.check_compatibility(old, store.data_dir, store.database_url)['required_capabilities']
        finally:
            with store._connect() as c:
                c.connection.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(namespace)))
    else:
        import sqlite3
        neighbor = tmp_path / 'unrelated.db'
        with sqlite3.connect(neighbor) as c:
            c.execute('CREATE TABLE enterprise_work_items(id TEXT)')
        with store._connect() as c:
            c.execute('ATTACH DATABASE ? AS unrelated', (str(neighbor),))
            assert not gate.work_items_database_capabilities(c)
        old, _ = contracts(tmp_path)
        assert CAPABILITY not in gate.check_compatibility(old, store.data_dir)['required_capabilities']
