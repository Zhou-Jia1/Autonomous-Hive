"""Actual cash birth and approved merge history use one Shanghai recorded business day."""
import hashlib
import json
import os
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from test_procurement_payables import (  # noqa: F401 - real fixture dependency chain.
    decimal_case,
    decimal_pg_url,
    invoices,
    key,
    lots,
    operations,
    project_cost,
    sourcing,
)
from test_procurement_payables import payables as payable_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.store import AccessError, ConflictError

payables = payable_fixture


def snapshot(c):
    with c.store._read_snapshot() as con:
        return {table: [dict(row) for row in con.execute('SELECT * FROM ' + table + ' ORDER BY id')]
                for table in ('documents', 'events')}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def record(c, name, observed, comparisons):
    root = Path(__file__).resolve().parents[1] / '.purpose-time' / os.environ.get('PURPOSE_TIME_LABEL', 'unlabeled')
    root.mkdir(parents=True, exist_ok=True)
    backend = 'postgres' if hasattr(c.store, 'pool') else 'sqlite'
    path = root / (name + '-' + backend + '.json')
    assert not path.exists(), 'Never overwrite earlier historical-read evidence.'
    intervals = [{'before_sha256': digest(before), 'after_sha256': digest(after),
                  'snapshot_unchanged': before == after,
                  'documents': len(before['documents']), 'events': len(before['events'])}
                 for before, after in comparisons]
    value = {'case': name, 'backend': backend, 'observed': observed,
             'read_intervals': intervals, 'snapshot_unchanged': all(r['snapshot_unchanged'] for r in intervals),
             'financial_rows_hand_seeded': False, 'production_data_used': False}
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    assert value['snapshot_unchanged'], 'A historical read modified persisted documents/events.'


def tomorrow_at_half_past_midnight(c):
    tomorrow = c.today + timedelta(days=1)
    local = datetime.combine(tomorrow, time(0, 30), ZoneInfo('Asia/Shanghai'))
    return tomorrow.isoformat(), local.astimezone(ZoneInfo('UTC')).isoformat()


def amounts(state):
    return {k: state[k] for k in ('amount', 'allocated_amount', 'available_amount', 'canonical_event_id')}


def test_actual_cash_principal_is_born_on_its_recorded_shanghai_day(payables, monkeypatch):
    c = payables
    tomorrow, stamp = tomorrow_at_half_past_midnight(c)
    # The real service registers the real source, nonempty material and manual
    # approval; only the financial fact clock moves across the business midnight.
    with monkeypatch.context() as clock:
        clock.setattr('hive.enterprise.procurement_settlement_base.utc_now', lambda: stamp)
        cash = c.actual_payment(amount='82.5').result['result']
    before = snapshot(c)
    with c.store._read_snapshot() as con:
        previous = c.service.identity.state(con, c.user, cash['id'], c.today.isoformat())
        next_day = c.service.identity.state(con, c.user, cash['id'], tomorrow)
    after = snapshot(c)
    record(c, 'cash-birth', {'recorded_at': stamp, 'previous_business_day': c.today.isoformat(),
        'next_business_day': tomorrow, 'previous': amounts(previous), 'next': amounts(next_day)}, [(before, after)])
    assert [previous[k] for k in ('amount', 'allocated_amount', 'available_amount')] == ['0', '0', '0']
    assert [next_day[k] for k in ('amount', 'allocated_amount', 'available_amount')] == ['82.5', '0', '82.5']


def test_actual_future_merge_keeps_each_cash_canonical_before_its_recorded_day(payables, monkeypatch):
    c = payables
    first = c.actual_payment(amount='82.5').result['result']
    second = c.actual_payment(amount='82.5').result['result']
    project = c.project()
    with c.store._read_snapshot() as con:
        schema = c.records._schema(con, c.user, 'payment_identity_correction_source')
    c.records.revise_schema(c.user, 'payment_identity_correction_source', {'version': schema['version'],
        'fields': [*schema['fields'], {'key': 'inspection_project', 'label': '真实原同笔现金核验项目',
            'type': 'string', 'required': True, 'reference_key': 'project'}]})
    source = c.service.create_correction(c.user, {**c.base_body(), 'correction_type': 'payment_identity_merge',
        'target_ids': [first['id'], second['id']], 'canonical_event_id': first['id'],
        'reverse_settlement_ids': [], 'extra_values': {'inspection_project': project['id']}})['record']
    source, material = c.approve_source(source)
    apply = {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()}
    tomorrow, stamp = tomorrow_at_half_past_midnight(c)
    with monkeypatch.context() as clock:
        clock.setattr('hive.enterprise.procurement_settlement_base.utc_now', lambda: stamp)
        c.service.apply(c.user, source['id'], apply, 'correction')
    before = snapshot(c)
    with c.store._read_snapshot() as con:
        old = [c.service.identity.state(con, c.user, row['id'], c.today.isoformat()) for row in (first, second)]
        new = [c.service.identity.state(con, c.user, row['id'], tomorrow) for row in (first, second)]
        attached = c.materials.get_locked(con, c.user, material['id'])
    normal_after = snapshot(c)
    path, original = c.materials._path(attached), c.materials._path(attached).read_bytes()
    assert original
    material_refused = False
    path.write_bytes(b'actual deliberately damaged future merge approval original')
    try:
        with c.store._read_snapshot() as con, pytest.raises((ConflictError, ValueError)):
            c.service.identity.state(con, c.user, second['id'], tomorrow)
        material_refused = True
        corrupt_after = snapshot(c)
    finally:
        path.write_bytes(original)
    AccessPolicy(c.store).save(c.user, 'project', {'version': 0, 'fields': {'scope': {'read': []}}})
    acl_before = snapshot(c)
    with c.store._read_snapshot() as con, pytest.raises(AccessError):
        c.service.identity.state(con, c.user, second['id'], tomorrow)
    acl_after = snapshot(c)
    record(c, 'merge-day', {'recorded_at': stamp, 'previous_business_day': c.today.isoformat(),
        'next_business_day': tomorrow, 'original_event_ids': [first['id'], second['id']],
        'previous': [amounts(s) for s in old], 'next': [amounts(s) for s in new],
        'selected_merge_damaged_original_refused': material_refused,
        'selected_merge_current_reference_withdrawal_refused': True},
        [(before, normal_after), (normal_after, corrupt_after), (acl_before, acl_after)])
    assert [s['canonical_event_id'] for s in old] == [first['id'], second['id']]
    assert all(s['amount'] == s['available_amount'] == '82.5' and s['allocated_amount'] == '0' for s in old)
    assert all(s['canonical_event_id'] == first['id'] and s['amount'] == '82.5' for s in new)


@pytest.mark.parametrize('stamp,expected', [
    ('2026-11-10T15:59:59.999999Z', '2026-11-10'),
    ('2026-11-10T16:00:00Z', '2026-11-11'),
    ('2026-11-11T00:30:00+08:00', '2026-11-11'),
    ('2026-11-10T12:30:00-04:00', '2026-11-11'),
])
def test_financial_business_day_obeys_midnight_invariant_across_timezone_notation(stamp, expected):
    from hive.enterprise.procurement_time import local_day
    assert local_day({'recorded_at': stamp}) == expected


@pytest.mark.parametrize('row', [{}, {'recorded_at': '2026-11-10T16:30:00'},
                                {'recorded_at': 'not-a-time'}, {'recorded_at': 123}])
def test_financial_history_rejects_ambiguous_or_invalid_recording_clock(row):
    from hive.enterprise.procurement_time import local_day
    with pytest.raises(ConflictError):
        local_day(row)
