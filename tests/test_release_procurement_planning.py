"""Allocation facts and authentic orphaned approvals fence incompatible runtimes.

Each database case uses an isolated SQLite database or actual PostgreSQL schema;
deleting current rows simulates historical recovery, never production cleanup.
"""
import json
from pathlib import Path

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture, decimal_pg_url as pg_fixture
from test_procurement_lot_smoke import lots as lots_fixture
from test_procurement_lot_smoke import sourcing, operations, project_cost
from test_release_procurement_sourcing import CAPABILITY as SOURCING
from test_release_procurement_sourcing import PREVIOUS_CAPABILITIES
from test_release_project_reconciliation import assert_history_fenced
from test_runtime_release import source_tree

from hive.enterprise.procurement_allocation_effects import FACT_KINDS
from scripts import check_release_compatibility as gate
from scripts.build_runtime_release import build_release

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
lots = lots_fixture
CAPABILITY = "enterprise-procurement-planning-v1"
OLD_CAPABILITIES = [*PREVIOUS_CAPABILITIES, SOURCING]
SOURCES = ["procurement_allocation_plan", "procurement_lot_order_source"]


def manifests(root):
    source_tree(root)
    contract = root / 'hive/runtime_contract.json'
    contract.write_text(json.dumps({'capabilities': OLD_CAPABILITIES}), encoding='utf-8')
    old, _ = build_release(root, 'previous-allocation-runtime')
    contract.write_text(json.dumps({'capabilities': [*OLD_CAPABILITIES, CAPABILITY]}), encoding='utf-8')
    current, _ = build_release(root, 'allocation-runtime')
    return old / 'release.json', current / 'release.json'


def test_allocation_fact_vocabulary_and_actual_fixed_release_capability(tmp_path):
    assert len(FACT_KINDS) == 14
    assert FACT_KINDS == gate.FACT_CAPABILITIES[CAPABILITY]
    source_tree(tmp_path)
    contract = Path(__file__).resolve().parents[1] / 'hive/runtime_contract.json'
    (tmp_path / 'hive/runtime_contract.json').write_bytes(contract.read_bytes())
    release, manifest = build_release(tmp_path, 'declared-allocation-runtime')
    assert CAPABILITY in manifest['capabilities']
    assert CAPABILITY in gate.declared_capabilities(release / 'release.json')


@pytest.mark.parametrize('kind', sorted(FACT_KINDS))
def test_every_historical_fact_kind_requires_allocation_runtime_even_when_inactive(decimal_case, tmp_path, kind):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / 'release')
    assert gate.check_compatibility(old, store.data_dir, getattr(store, 'database_url', None))['compatible']
    store.create(kind, {'source_id': 'removed-source', 'status': 'closed', 'active': False,
                        'purchase_id': 'removed-original'}, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.parametrize('kind,container,key', [
    ('enterprise_schemas', None, 'key'), ('enterprise_schema_versions', None, 'schema_key'),
    ('enterprise_records', None, 'object_key'), ('enterprise_record_revisions', None, 'object_key'),
    ('enterprise_records', 'schema_snapshot', 'key'), ('enterprise_processes', None, 'object_key'),
    ('enterprise_processes', 'definition_snapshot', 'object_key'),
    ('enterprise_processes', 'context', 'object_key'),
])
def test_declared_current_and_historical_source_slots_require_capability_before_application(decimal_case, tmp_path, source, kind, container, key):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / 'release')
    value = {key: source, 'active': False, 'status': 'archived'}
    store.create(kind, {container: value} if container else value, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize('source', SOURCES)
def test_same_source_words_in_unrelated_records_and_prose_do_not_fence_old_runtime(decimal_case, tmp_path, source):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / 'release')
    for kind, value in [
        ('unrelated_document', {'object_key': source}),
        ('enterprise_records', {'object_key': 'project', 'values': {'object_key': source}}),
        ('enterprise_record_revisions', {'values': {'reason': source}}),
        ('enterprise_processes', {'description': source, 'context': {'prose': source}}),
    ]:
        store.create(kind, value, user)
    assert gate.check_compatibility(old, store.data_dir, getattr(store, 'database_url', None))['compatible']


PLAN_VALUES = {'reason': '明确批准责任及资金分配', 'request_digest': 'generated-request-digest',
    'proposal': json.dumps({'format_version': 1, 'origin_ids': ['original-demand'],
        'request': {'origins': [{'purchase_id': 'original-demand'}], 'lines': []},
        'origins': [{'id': 'original-demand', 'effective': {'quantity': '10', 'budget': '500'}}]})}
ORDER_VALUES = {'lot_id': 'original-lot', 'selection_reason': '固定逐份额报价和税费口径',
    'request_digest': 'generated-request-digest', 'order_data': json.dumps({
        'format_version': 1, 'origin_ids': ['original-demand'], 'lot_id': 'original-lot',
        'order_id': 'local-order-chain', 'lines': [{'allocation_id': 'original-share', 'quantity': '4'}]})}


@pytest.mark.parametrize('values', [PLAN_VALUES, ORDER_VALUES])
@pytest.mark.parametrize('kind,slot', [('enterprise_record_revisions', 'values'), ('enterprise_processes', 'snapshot')])
def test_complete_orphaned_generated_protocol_remains_fenced_after_type_metadata_loss(decimal_case, tmp_path, values, kind, slot):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / 'release')
    store.create(kind, {'record_id': 'removed-source', slot: values}, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize('values,payload_field', [(PLAN_VALUES, 'proposal'), (ORDER_VALUES, 'order_data')])
@pytest.mark.parametrize('damage', ['digest', 'origins', 'format_bool', 'nested', 'reason', 'invalid_json'])
def test_partial_generated_protocol_and_arbitrary_nested_copy_do_not_invent_a_contract(decimal_case, tmp_path, values, payload_field, damage):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / 'release')
    changed = dict(values)
    payload = json.loads(changed[payload_field])
    if damage == 'digest':
        changed.pop('request_digest')
    elif damage == 'origins':
        payload['origin_ids'] = []
        changed[payload_field] = json.dumps(payload)
    elif damage == 'format_bool':
        payload['format_version'] = True
        changed[payload_field] = json.dumps(payload)
    elif damage == 'nested':
        changed = {'metadata': values}
    elif damage == 'reason':
        changed.pop('reason' if payload_field == 'proposal' else 'selection_reason')
    else:
        changed[payload_field] = '{incomplete-json'
    store.create('enterprise_record_revisions', {'values': changed, 'metadata': {'values': values}}, user)
    store.create('enterprise_processes', {'snapshot': changed, 'context': {'prose': values}}, user)
    assert gate.check_compatibility(old, store.data_dir, getattr(store, 'database_url', None))['compatible']


@pytest.mark.parametrize('source_type', SOURCES)
@pytest.mark.parametrize('keep', ['revision', 'process'])
def test_actual_manual_source_approval_survives_loss_of_current_sources_and_schemas(lots, tmp_path, source_type, keep):
    from hive.enterprise.processes import PROCESSES
    from hive.enterprise.records import HISTORY, RECORDS, SCHEMAS, SCHEMA_HISTORY

    c = lots
    actual = c.setup()
    source = c.current(actual.source if source_type == SOURCES[0] else actual.order_source)
    assert source['status'] == 'approved' and source['last_process_id']
    flow = c.processes.get(c.user, source['last_process_id'])
    assert flow['status'] == 'completed'
    assert flow['snapshot'] == source['values']
    source_ids = {row['id'] for row in c.store.list(RECORDS, c.user) if row['object_key'] in SOURCES}
    selected_kind = HISTORY if keep == 'revision' else PROCESSES
    survivors = [row for row in c.store.list(selected_kind, c.user) if row.get('record_id') == source['id']]
    assert survivors
    remove = [(RECORDS, identifier) for identifier in source_ids]
    for kind, key in [(SCHEMAS, 'key'), (SCHEMA_HISTORY, 'schema_key')]:
        remove.extend((kind, row['id']) for row in c.store.list(kind, c.user) if row.get(key) in SOURCES)
    for kind in FACT_KINDS:
        remove.extend((kind, row['id']) for row in c.store.list(kind, c.user))
    for kind in (HISTORY, PROCESSES):
        remove.extend((kind, row['id']) for row in c.store.list(kind, c.user)
                      if row.get('record_id') in source_ids and not (kind == selected_kind and row.get('record_id') == source['id']))
    with c.store._transaction() as connection:
        for kind, identifier in remove:
            connection.execute('DELETE FROM documents WHERE kind=? AND id=? AND tenant_id=?', (kind, identifier, c.user.tenant_id))
    old, new = manifests(tmp_path / 'release')
    required = set(gate.check_compatibility(new, c.store.data_dir, getattr(c.store, 'database_url', None))['required_capabilities'])
    assert CAPABILITY in required
    assert_history_fenced(c.store, old, new, required)
