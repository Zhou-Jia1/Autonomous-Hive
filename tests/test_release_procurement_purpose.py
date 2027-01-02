"""Isolated purpose capability fences and actual source/ACL integration.

Gate fixtures intentionally contain synthetic historical marker rows, never
claimed as successful purpose-correction financial business facts.
"""
import json
import uuid
from copy import deepcopy
from pathlib import Path

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as pg_fixture
from test_procurement_settlement_base import finance as finance_fixture
from test_procurement_settlement_base import new_source as old_source
from test_procurement_sourcing import operations as operations_fixture
from test_procurement_sourcing import project_cost as project_cost_fixture
from test_procurement_sourcing import sourcing as sourcing_fixture
from test_release_project_reconciliation import assert_history_fenced
from test_runtime_release import source_tree

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement_finance_contract import (
    CAPABILITY as CORE_CAPABILITY,
)
from hive.enterprise.procurement_finance_contract import (
    FACT_KINDS as CORE_FACTS,
)
from hive.enterprise.procurement_finance_contract import (
    PROTOCOL,
)
from hive.enterprise.procurement_finance_contract import (
    SOURCE_KEYS as CORE_SOURCES,
)
from hive.enterprise.procurement_purpose_contract import (
    CAPABILITY,
    FACT_KINDS,
    PAYLOAD_TYPE,
    SOURCE_KEY,
    SOURCE_KEYS,
)
from hive.enterprise.procurement_settlement_base import SettlementBase
from hive.enterprise.records import RECORDS, stable_id
from hive.store import AccessError, ConflictError
from scripts import check_release_compatibility as gate
from scripts.build_runtime_release import build_release

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
sourcing = sourcing_fixture
finance = finance_fixture
operations = operations_fixture
project_cost = project_cost_fixture


def manifests(root):
    source_tree(root)
    runtime = root / 'hive/runtime_contract.json'
    current = json.loads((Path(__file__).resolve().parents[1] / 'hive/runtime_contract.json').read_text(encoding='utf-8'))
    previous = [item for item in current['capabilities'] if item != CAPABILITY]
    runtime.write_text(json.dumps({'capabilities': previous}), encoding='utf-8')
    old, _ = build_release(root, 'fixed-n4-capabilities')
    runtime.write_text(json.dumps({'capabilities': [*previous, CAPABILITY]}), encoding='utf-8')
    new, _ = build_release(root, 'purpose-capabilities')
    return old / 'release.json', new / 'release.json'


def protocol_values():
    return {'finance_data': json.dumps({'format_version': 1, 'protocol': PROTOCOL,
        'record_ids': ['actual-original-reference'], 'fact_refs': [],
        'data': {'payload_type': PAYLOAD_TYPE, 'targets': [{'operation': 'request_settlement_reverse',
            'settlement_line_id': 'original-match', 'reservation_release_ids': ['original-release'], 'rematches': []}],
            'expected_state_digest': 'original-reviewed-state-digest'}}),
        'request_digest': 'complete-original-request-digest', 'reason': '实际原消耗的历史更正来源'}


def test_extension_vocabulary_does_not_relabel_the_original_core_capability():
    assert CORE_FACTS == gate.FACT_CAPABILITIES[CORE_CAPABILITY]
    assert CORE_SOURCES == gate.PROCUREMENT_SETTLEMENT_SOURCES
    assert FACT_KINDS == gate.FACT_CAPABILITIES[CAPABILITY]
    assert SOURCE_KEYS == gate.PROCUREMENT_PURPOSE_SOURCES
    assert not CORE_FACTS & FACT_KINDS and not CORE_SOURCES & SOURCE_KEYS
    runtime = json.loads((Path(__file__).resolve().parents[1] / 'hive/runtime_contract.json').read_text(encoding='utf-8'))
    assert CAPABILITY in runtime['capabilities'] and CORE_CAPABILITY in runtime['capabilities']


@pytest.mark.parametrize('kind', sorted(FACT_KINDS))
def test_new_closed_facts_fence_an_n4_capability_manifest(decimal_case, tmp_path, kind):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / 'release')
    assert gate.check_compatibility(old, store.data_dir, getattr(store, 'database_url', None))['compatible']
    store.create(kind, {'source_id': 'removed-original-source', 'active': False, 'status': 'closed'}, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize('kind,data', [
    ('enterprise_schemas', {'key': SOURCE_KEY}),
    ('enterprise_schema_versions', {'schema_key': SOURCE_KEY}),
    ('enterprise_records', {'object_key': SOURCE_KEY}),
    ('enterprise_record_revisions', {'schema_snapshot': {'object_key': SOURCE_KEY}}),
    ('enterprise_processes', {'definition_snapshot': {'context': {'record': {'object_key': SOURCE_KEY}}}}),
])
def test_declared_current_historical_and_orphan_source_slots_fence_n4(decimal_case, tmp_path, kind, data):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / 'release')
    store.create(kind, data, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize('kind,field', [
    ('enterprise_records', 'values'), ('enterprise_record_revisions', 'values'), ('enterprise_processes', 'snapshot'),
])
def test_complete_orphan_typed_protocol_fences_even_without_current_identity(decimal_case, tmp_path, kind, field):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / 'release')
    store.create(kind, {field: protocol_values()}, user)
    assert_history_fenced(store, old, new, {CORE_CAPABILITY, CAPABILITY})


@pytest.mark.parametrize('kind,data', [
    ('enterprise_record_revisions', {'description': SOURCE_KEY, 'values': {'protocol': PROTOCOL, 'payload_type': PAYLOAD_TYPE}}),
    ('enterprise_processes', {'snapshot': {'notes': json.dumps(protocol_values())}, 'metadata': {'object_key': SOURCE_KEY}}),
    ('enterprise_records', {'object_key': 'ordinary_note', 'values': {'notes': SOURCE_KEY, 'payload_type': PAYLOAD_TYPE}}),
])
def test_prose_and_untyped_markers_do_not_force_the_new_capability(decimal_case, tmp_path, kind, data):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / 'release')
    store.create(kind, data, user)
    result = gate.check_compatibility(old, store.data_dir, getattr(store, 'database_url', None))
    assert CAPABILITY not in result['required_capabilities']


@pytest.mark.parametrize('mutation', ['boolean-version', 'wrong-version', 'wrong-protocol', 'empty-refs',
    'bad-record-ref', 'bad-fact-ref', 'missing-type', 'loose-type', 'empty-targets', 'bad-operation',
    'missing-state', 'extra-envelope'])
def test_orphan_protocol_requires_the_typed_source_schema(mutation):
    values = protocol_values()
    payload = json.loads(values['finance_data'])
    if mutation == 'boolean-version': payload['format_version'] = True
    elif mutation == 'wrong-version': payload['format_version'] = 2
    elif mutation == 'wrong-protocol': payload['protocol'] = 'free_text'
    elif mutation == 'empty-refs': payload['record_ids'] = []
    elif mutation == 'bad-record-ref': payload['record_ids'] = [None]
    elif mutation == 'bad-fact-ref': payload['fact_refs'] = [{'kind': 'fake'}]
    elif mutation == 'missing-type': payload['data'].pop('payload_type')
    elif mutation == 'loose-type': payload['data']['payload_type'] = PAYLOAD_TYPE + ' '
    elif mutation == 'empty-targets': payload['data']['targets'] = []
    elif mutation == 'bad-operation': payload['data']['targets'][0]['operation'] = []
    elif mutation == 'missing-state': payload['data'].pop('expected_state_digest')
    else: payload['extra'] = True
    values['finance_data'] = json.dumps(payload)
    assert not gate.procurement_purpose_protocol(values)


def purpose_source(c, base):
    c.records.install(c.user, APP_BY_KEY['procurement_purpose_corrections'])
    anchor = c.supplier()
    fingerprint = stable_id('purpose-source-integration', anchor['id'])
    data = json.loads(protocol_values()['finance_data'])['data']
    with c.store._transaction() as connection:
        command_id, _ = base.command(connection, c.user, 'purpose_correction_create', uuid.uuid4().hex)
        source = base.make_source(connection, c.user, SOURCE_KEY, anchor, data,
            '核对原消耗并保留指定用途', command_id, record_ids=[anchor['id']], fingerprint=fingerprint)
        base.save_command(connection, c.user, command_id, fingerprint, 'purpose_correction_create',
            source, RECORDS, source['id'], record_ids=[anchor['id']], generated=True)
    return anchor, source


def test_normal_install_has_a_separate_complete_source_schema(finance):
    c, base = finance
    _, source = purpose_source(c, base)
    schema = next(s for s in c.records.schemas(c.user) if s['key'] == SOURCE_KEY)
    assert {f['key'] for f in schema['fields'] if f['required']} == {'finance_data', 'reason', 'request_digest'}
    assert schema['app_key'] == 'procurement_purpose_corrections'
    assert source['status'] == 'draft' and c.records.get(c.user, source['id'])['id'] == source['id']
    assert all(not c.store.list(kind, c.user) for kind in FACT_KINDS)


@pytest.mark.parametrize('first_only', [False, True])
def test_purpose_source_current_and_first_references_guard_real_read_surfaces(finance, first_only):
    c, base = finance
    _, source = purpose_source(c, base)
    material = c.file(source)
    source = c.approve(c.current(source))
    if first_only:
        # Adversarially remove current direct refs. The immutable first revision
        # must still guard access; this is not a positive financial write fixture.
        with c.store._transaction() as connection:
            current = c.store._get(connection, RECORDS, source['id'], c.user, write=True)
            values = deepcopy(current['values'])
            payload = json.loads(values['finance_data'])
            payload['record_ids'] = []
            values['finance_data'] = json.dumps(payload)
            c.store._update(connection, current, c.user, {'values': values}, current['version'])
    AccessPolicy(c.store).save(c.user, 'supplier', {'version': 0, 'fields': {'qualification': {'read': []}}})
    for read in [lambda: c.records.get(c.user, source['id']), lambda: c.records.history(c.user, source['id']),
        lambda: c.materials.list(c.user, source['id']), lambda: c.materials.download(c.user, material['id']),
        lambda: c.processes.get(c.user, source['last_process_id'])]:
        with pytest.raises(AccessError):
            read()


def test_real_approved_new_source_is_protected_without_faking_correction_facts(finance):
    c, base = finance
    _, source = purpose_source(c, base)
    material = c.file(source)
    source = c.approve(c.current(source))
    with c.store._transaction() as connection:
        assert base.approved(connection, c.user, source, SOURCE_KEY)['payload_type'] == PAYLOAD_TYPE
        base.material(connection, c.user, source, material['id'])
        base.mark_effective(connection, c.user, source)
    current = c.current(source)
    assert current['domain_locks']['procurement_purpose_corrections'] is True
    with pytest.raises(ConflictError, match='领域占用'):
        c.records.archive(c.user, source['id'], current['version'])
    assert all(not c.store.list(kind, c.user) for kind in FACT_KINDS)


def test_new_facts_and_payload_cannot_borrow_old_correction_authority(finance):
    c, base = finance
    _, old = old_source(c, base)
    with pytest.raises(ConflictError, match='独立'), c.store._transaction() as connection:
        base.fact(connection, c.user, next(iter(FACT_KINDS)), uuid.uuid4().hex, old, {})
    for kind, data in [(SOURCE_KEY, {'operation': 'settlement_reverse'}),
        ('purchase_settlement_correction_source', {'payload_type': PAYLOAD_TYPE})]:
        with pytest.raises(ConflictError, match='用途更正'):
            base._source_payload(kind, {'format_version': 1, 'protocol': PROTOCOL,
                'record_ids': ['anchor'], 'fact_refs': [], 'data': data})
    assert all(not c.store.list(kind, c.user) for kind in FACT_KINDS)


def test_source_titles_are_bounded_and_do_not_recursively_copy_anchor_titles(finance):
    c, base = finance
    c.records.install(c.user, APP_BY_KEY['procurement_purpose_corrections'])
    anchor = c.supplier()
    anchor['title'] = '采购财务 · ' * 12 + '旧已批准来源'
    opaque = 'd' * 64
    with c.store._transaction() as connection:
        source = base.make_source(connection, c.user, SOURCE_KEY, anchor,
            {'payload_type': PAYLOAD_TYPE, 'source_id': opaque},
            '更正原消耗 ' + opaque, uuid.uuid4().hex)
    assert '采购财务' not in source['title'] and opaque not in source['title']
    assert source['title'].startswith('付款用途更正来源') and len(source['title']) <= 124
    assert '更正原消耗' in source['title']


@pytest.mark.parametrize('kind,data,expected', [
    ('buyer_finance_profile', {'legal_name': '实际买方法人'}, '实际买方法人'),
    ('purchase_invoice_source', {'official_identity': '原票号-FP2026-0110'}, '原票号-FP2026-0110'),
])
def test_source_title_uses_an_explicit_business_label(kind, data, expected):
    title = SettlementBase._source_title({'name': '当前来源类型'}, kind, data, 'fallback核对依据')
    assert title == '当前来源类型 · ' + expected


def test_source_title_never_projects_account_payload_or_opaque_references():
    private = {'account_number': 'SYNTHETIC-SECRET-ACCOUNT', 'account_holder': 'SYNTHETIC-SECRET-HOLDER',
        'bank_name': 'SYNTHETIC-SECRET-BANK', 'secret_ref': 'SYNTHETIC-OPAQUE-REFERENCE'}
    title = SettlementBase._source_title({'name': '收款账户来源'}, 'supplier_account_change', private,
        '核对原件 ' + ' '.join(private.values()))
    assert title == '收款账户来源 · 核对原件'
    assert all(value not in title for value in private.values())
    assert SettlementBase._source_title({'name': '更正来源'}, SOURCE_KEY, {},
        '原消耗' + 'c' * 64 + '改正') == '更正来源 · 原消耗改正'


def test_normal_app_install_and_purpose_routes_are_bound_without_a_network_server(tmp_path):
    from fastapi.testclient import TestClient

    from hive.api import create_app

    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        assert client.post('/api/auth/register', json={'email': 'purpose-install@example.test',
            'password': 'isolated purpose integration password', 'name': '隔离管理员'}).status_code == 200
        path = '/api/enterprise/apps/procurement_purpose_corrections/install'
        installed = client.post(path)
        assert installed.status_code == 200
        assert [s['key'] for s in installed.json()['schemas']] == [SOURCE_KEY]
        assert client.post(path).json() == installed.json()
        assert app.state.enterprise_procurement_purpose.__class__.__name__ == 'ProcurementPurposeCorrectionService'
        route_paths = {r.path for r in app.routes}
        prefix = '/api/enterprise/procurement-settlement/purpose-corrections'
        assert {prefix, prefix + '/preview', prefix + '/status', prefix + '/history',
            prefix + '/options', prefix + '/{source_id}/apply'} <= route_paths
        assert client.get('/api/enterprise/records').json() == []
        assert client.post('/api/auth/logout').status_code == 200
