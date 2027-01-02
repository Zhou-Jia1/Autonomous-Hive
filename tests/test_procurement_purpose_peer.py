"""Independent real-service evidence; failures retain before/after audit snapshots.

Snapshots contain private isolated fixture documents and never enter portable
published evidence. No positive business fact or approved flag is hand inserted.
"""
import hashlib
import json
import os
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from test_procurement_purpose_corrections import (  # noqa: F401 - actual fixture chain.
    decimal_case,
    decimal_pg_url,
    invoices,
    key,
    lots,
    operations,
    paid_and_fully_transferred,
    paid_target,
    payables,
    persistent_snapshot,
    prepare,
    project_cost,
    request_settlement,
    request_target,
    sourcing,
)
from test_procurement_purpose_corrections import purpose as purpose_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement_finance_contract import ADVANCES
from hive.enterprise.procurement_purpose_contract import PURPOSE_CORRECTIONS
from hive.enterprise.procurement_purpose_state import PurposeState
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

purpose = purpose_fixture
EVIDENCE = Path(__file__).resolve().parents[1] / '.purpose-peer' / os.environ.get('PURPOSE_PEER_LABEL', 'unlabeled')


def record(c, label, observed, before, after):
    backend = 'postgres' if hasattr(c.store, 'pool') else 'sqlite'
    private = EVIDENCE / 'private'
    private.mkdir(parents=True, exist_ok=True)
    encoded = lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    b, a = encoded(before), encoded(after)
    (private / (label + '-' + backend + '-before.json')).write_bytes(b)
    (private / (label + '-' + backend + '-after.json')).write_bytes(a)
    summary = {'case': label, 'backend': backend, 'observed': observed,
        'before_snapshot_sha256': hashlib.sha256(b).hexdigest(),
        'after_snapshot_sha256': hashlib.sha256(a).hexdigest(), 'snapshot_unchanged': a == b,
        'private_snapshots_not_for_portable_publication': True}
    (EVIDENCE / (label + '-' + backend + '.json')).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    assert a == b, 'Read-only review observation unexpectedly mutated persistent documents/events.'


def test_status_same_key_across_create_and_apply_must_not_silently_select_an_action(purpose):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    source, apply, create, _ = prepare(c, [request_target(line)])
    apply = {**apply, 'idempotency_key': create['idempotency_key']}
    applied = c.purpose.apply(c.user, source['id'], apply)
    assert applied['result_kind'] == PURPOSE_CORRECTIONS
    before = persistent_snapshot(c)
    ambiguous, recovered, ambiguity_message = False, None, None
    try:
        # Source ID is explicitly in both command anchor sets. The original
        # purchase anchor may be unrelated to this randomly ordered debt slice.
        recovered = c.purpose.status(c.user, source['id'], create['idempotency_key'])
    except ConflictError as error:
        # The source is a valid common anchor for both real commands. The
        # protocol requires an explicit refusal; its wording is not the contract.
        ambiguous, ambiguity_message = True, str(error)
    record(c, 'status-action-ambiguity', {'create_result_kind': RECORDS,
        'apply_result_kind': PURPOSE_CORRECTIONS, 'explicit_ambiguity_error': ambiguous,
        'ambiguity_error_message': ambiguity_message,
        'status_found': bool(recovered and recovered.get('found')),
        'status_result_kind': recovered.get('result_kind') if recovered else None}, before, persistent_snapshot(c))
    assert ambiguous, 'Same legitimate key exists in both action namespaces; status silently returns apply.'


@pytest.mark.parametrize('purpose_kind', ['request', 'advance'])
def test_historical_cash_and_purpose_balances_share_the_shanghai_recorded_day(purpose, monkeypatch, purpose_kind):
    c = purpose
    if purpose_kind == 'request':
        p, _, cash, line, _ = request_settlement(c)
        targets = [request_target(line)]
        advance = None
    else:
        p, advance, cash, line, transfer, _ = paid_and_fully_transferred(c)
        targets = [paid_target(line, transfer)]
    source, apply, _, _ = prepare(c, targets)
    # Real service commit across Shanghai midnight: no positive ledger row edits.
    next_local_day = c.today + timedelta(days=1)
    next_midnight = datetime.combine(next_local_day, time(0, 30), ZoneInfo('Asia/Shanghai')).astimezone(UTC)
    with monkeypatch.context() as patch:
        patch.setattr('hive.enterprise.procurement_settlement_base.utc_now', lambda: next_midnight.isoformat())
        c.purpose.apply(c.user, source['id'], apply)
    before = persistent_snapshot(c)
    with c.store._read_snapshot() as connection:
        state = c.service.payable_state(connection, c.user, p['id'], c.today.isoformat())
        payment = c.service.identity.state(connection, c.user, cash['id'], c.today.isoformat())
        actual_advance = c.purpose.base.raw(connection, c.user, ADVANCES, advance['id']) if advance else None
        a = PurposeState(c.purpose.base).advance_remaining(connection, c.user, actual_advance, c.today.isoformat()) if advance else None
    observed = {'as_of_local_day': c.today.isoformat(), 'correction_recorded_at_utc': next_midnight.isoformat(),
        'correction_local_day': next_local_day.isoformat(), 'historical_S': state['settled_amount'],
        'historical_R': state['reserved_amount'], 'historical_A': str(a) if a is not None else None,
        'cash_allocated_same_asof': payment['allocated_amount'], 'cash_available_same_asof': payment['available_amount']}
    record(c, 'historical-day-' + purpose_kind, observed, before, persistent_snapshot(c))
    assert state['settled_amount'] == payment['allocated_amount'], observed


def test_original_material_corruption_closes_completed_status_as_well_as_history(purpose):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    source, apply, _, _ = prepare(c, [request_target(line)])
    c.purpose.apply(c.user, source['id'], apply)
    with c.store._read_snapshot() as connection:
        material = c.materials.get_locked(connection, c.user, apply['material_id'])
    path = c.materials._path(material)
    content = path.read_bytes()
    assert content
    before = persistent_snapshot(c)
    rejected_status, rejected_history, rejected_replay, recovered = False, False, False, None
    path.write_bytes(b'actual deliberate changed bytes after approved purpose application')
    try:
        try:
            c.purpose.history(c.user, source['id'])
        except (ValueError, ConflictError):
            rejected_history = True
        try:
            recovered = c.purpose.status(c.user, source['id'], apply['idempotency_key'])
        except (ValueError, ConflictError):
            rejected_status = True
        try:
            c.purpose.apply(c.user, source['id'], apply)
        except (ValueError, ConflictError):
            rejected_replay = True
        record(c, 'completed-status-material', {'history_rejects_damaged_original': rejected_history,
            'status_rejects_damaged_original': rejected_status,
            'apply_replay_rejects_damaged_original': rejected_replay,
            'status_found': bool(recovered and recovered.get('found')),
            'status_result_kind': recovered.get('result_kind') if recovered else None}, before, persistent_snapshot(c))
    finally:
        path.write_bytes(content)
    assert rejected_history
    assert rejected_status and rejected_replay, 'Completed status/apply replay returns the batch despite its damaged approved original.'


def test_options_eligibility_uses_all_actual_origin_domain_permissions(purpose):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    anchor = c.current({'id': line['source_id']})
    AccessPolicy(c.store).save(c.user, 'purchase_request', {'version': 0, 'actions': {'domain': []}})
    before = persistent_snapshot(c)
    options = c.purpose.options(c.user, anchor['id'])
    selected = next(row for row in options['targets'] if row.get('settlement_line_id') == line['id'])
    denied = False
    try:
        c.purpose.preview(c.user, {'anchor_id': anchor['id'], 'version': anchor['version'],
            'reason': '实际原消耗权限核对', 'idempotency_key': key(), 'targets': [request_target(line)]})
    except AccessError:
        denied = True
    record(c, 'options-origin-domain', {'options_says_eligible': selected['eligible'],
        'real_preview_refuses_origin_domain': denied}, before, persistent_snapshot(c))
    assert denied
    assert not selected['eligible'], 'Writable source anchor masks a denied actual original purchase domain permission.'


def test_common_command_status_cannot_bypass_purpose_original_material_verification(purpose):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    source, apply, _, _ = prepare(c, [request_target(line)])
    c.purpose.apply(c.user, source['id'], apply)
    with c.store._read_snapshot() as connection:
        material = c.materials.get_locked(connection, c.user, apply['material_id'])
    path = c.materials._path(material)
    content = path.read_bytes()
    before = persistent_snapshot(c)
    path.write_bytes(b'actual changed approved purpose bytes before common status query')
    try:
        with c.api(c.user) as client:
            response = client.get('/api/enterprise/procurement-settlement/command-status', params={
                'anchor': source['id'], 'action': 'purpose_correction_apply',
                'idempotency_key': apply['idempotency_key']})
        record(c, 'common-status-material', {'http_status': response.status_code,
            'accepted_damaged_original': response.status_code == 200,
            'found': response.json().get('found', False)}, before, persistent_snapshot(c))
    finally:
        path.write_bytes(content)
    assert response.status_code == 409, 'The shared command-status path bypasses the new purpose material authority.'
