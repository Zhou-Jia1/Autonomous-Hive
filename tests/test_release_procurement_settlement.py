"""Compatibility evidence, distinct from successful financial business proofs."""
import json
from pathlib import Path

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture, decimal_pg_url as pg_fixture
from test_runtime_release import source_tree
from test_release_project_reconciliation import assert_history_fenced

from hive.enterprise.procurement_finance_contract import CAPABILITY, FACT_KINDS, SOURCE_KEYS
from scripts import check_release_compatibility as gate
from scripts.build_runtime_release import build_release

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture


def manifests(root):
    source_tree(root)
    runtime = root / 'hive/runtime_contract.json'
    previous = json.loads((Path(__file__).resolve().parents[1] / 'hive/runtime_contract.json').read_text())['capabilities']
    previous = [item for item in previous if item != CAPABILITY]
    runtime.write_text(json.dumps({'capabilities': previous}), encoding='utf-8')
    old, _ = build_release(root, 'before-procurement-finance')
    runtime.write_text(json.dumps({'capabilities': [*previous, CAPABILITY]}), encoding='utf-8')
    current, _ = build_release(root, 'procurement-finance')
    return old / 'release.json', current / 'release.json'


def test_financial_gate_vocabulary_is_complete_and_current_runtime_declares_it():
    assert FACT_KINDS == gate.FACT_CAPABILITIES[CAPABILITY]
    assert SOURCE_KEYS == gate.PROCUREMENT_SETTLEMENT_SOURCES
    runtime = json.loads((Path(__file__).resolve().parents[1] / 'hive/runtime_contract.json').read_text())
    assert CAPABILITY in runtime['capabilities']


@pytest.mark.parametrize('kind', sorted(FACT_KINDS))
def test_even_closed_historical_financial_fact_fences_older_runtime(decimal_case, tmp_path, kind):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / 'release')
    assert gate.check_compatibility(old, store.data_dir, getattr(store, 'database_url', None))['compatible']
    store.create(kind, {'source_id': 'removed-historical-source', 'active': False, 'status': 'closed'}, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize('source', sorted(SOURCE_KEYS))
@pytest.mark.parametrize('slot', ['key', 'schema_key', 'object_key'])
def test_only_declared_source_identity_slots_imply_new_runtime(source, slot):
    assert gate.procurement_settlement_source({slot: source})
    assert gate.procurement_settlement_source({'definition_snapshot': {slot: source}})
    assert not gate.procurement_settlement_source({'description': source})


@pytest.mark.parametrize('kind,field', [('enterprise_record_revisions', 'values'), ('enterprise_processes', 'snapshot')])
def test_authentic_orphan_protocol_in_history_or_process_requires_new_runtime(decimal_case, tmp_path, kind, field):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / 'release')
    values = {'finance_data': json.dumps({'format_version': 1, 'protocol': 'procurement_settlement_v1',
        'record_ids': ['actual-historical-reference'], 'fact_refs': [], 'data': {'operation': 'invoice_register'}}),
        'reason': 'historical actual protocol', 'request_digest': 'original-request-digest'}
    store.create(kind, {field: values}, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize('version', [True, '1', 0, 2])
def test_prose_or_loose_markers_are_not_protocol(version):
    values = {'finance_data': json.dumps({'format_version': version, 'protocol': 'procurement_settlement_v1',
        'record_ids': ['ref'], 'fact_refs': [], 'data': {'operation': 'invoice_register'}}),
        'reason': 'ordinary prose', 'request_digest': 'digest'}
    assert not gate.procurement_settlement_protocol(values)
