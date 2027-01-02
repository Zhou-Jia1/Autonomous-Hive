"""Committed recovery must retain the same physical-evidence authority as history."""
import pytest
from test_procurement_purpose_corrections import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    invoices,
    lots,
    operations,
    payables,
    persistent_snapshot,
    prepare,
    project_cost,
    request_settlement,
    request_target,
    sourcing,
)
from test_procurement_purpose_corrections import purpose as purpose_fixture

from hive.enterprise.procurement_purpose_contract import PURPOSE_CORRECTIONS
from hive.store import ConflictError

purpose = purpose_fixture


def test_committed_replay_and_status_reject_damaged_actual_purpose_original(purpose):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    source, apply, create, _ = prepare(c, [request_target(line)])
    c.purpose.apply(c.user, source['id'], apply)
    with c.store._read_snapshot() as con:
        material = c.materials.get_locked(con, c.user, apply['material_id'])
    path = c.materials._path(material)
    content = path.read_bytes()
    before = persistent_snapshot(c)
    path.write_bytes(b'actual post-commit corruption of the approved purpose original')
    observed = {}
    try:
        for name, operation in [('apply_original_key', lambda: c.purpose.apply(c.user, source['id'], apply)),
                                ('create_original_key', lambda: c.purpose.create(c.user, create)),
                                ('status_original_key', lambda: c.purpose.status(c.user, source['id'], apply['idempotency_key'], 'purpose_correction_apply')),
                                ('status_create_original_key', lambda: c.purpose.status(c.user, source['id'], create['idempotency_key'], 'purpose_correction_create'))]:
            try:
                operation()
                observed[name] = 'accepted_damaged_original'
            except (ValueError, RuntimeError) as error:
                observed[name] = type(error).__name__
        client = c.api(c.user)
        for action, key in [('purpose_correction_apply', apply['idempotency_key']),
                            ('purpose_correction_create', create['idempotency_key'])]:
            response = client.get('/api/enterprise/procurement-settlement/command-status', params={
                'anchor': source['id'], 'action': action, 'idempotency_key': key})
            observed['generic_' + action] = str(response.status_code) if response.status_code in (403, 409) else 'accepted_damaged_original'
        assert persistent_snapshot(c) == before
        assert all(value != 'accepted_damaged_original' for value in observed.values()), observed
    finally:
        path.write_bytes(content)


def test_generated_source_recovery_before_any_own_file_or_approval_remains_legal(purpose):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    body = {**c.base_body(), 'targets': [request_target(line)]}
    preview = c.purpose.preview(c.user, body)
    create = {**body, 'expected_state_digest': preview['state_digest']}
    source = c.purpose.create(c.user, create)['record']
    assert not source.get('material_ids')
    assert c.purpose.create(c.user, create)['replayed']
    status = c.purpose.status(c.user, source['id'], create['idempotency_key'], 'purpose_correction_create')
    assert status['found'] and status['result_kind'] == 'enterprise_records'
    response = c.api(c.user).get('/api/enterprise/procurement-settlement/command-status', params={
        'anchor': source['id'], 'action': 'purpose_correction_create', 'idempotency_key': create['idempotency_key']})
    assert response.status_code == 200, response.text
    assert response.json()['found'] and not c.store.list(PURPOSE_CORRECTIONS, c.user)


def test_same_transport_key_for_two_actions_requires_explicit_action_without_false_result(purpose):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    source, apply, create, _ = prepare(c, [request_target(line)])
    apply = {**apply, 'idempotency_key': create['idempotency_key']}
    applied = c.purpose.apply(c.user, source['id'], apply)
    before = persistent_snapshot(c)
    with pytest.raises(ConflictError, match='多种|action|原操作'):
        c.purpose.status(c.user, source['id'], create['idempotency_key'])
    created = c.purpose.status(c.user, source['id'], create['idempotency_key'], 'purpose_correction_create')
    recovered = c.purpose.status(c.user, source['id'], create['idempotency_key'], 'purpose_correction_apply')
    assert created['result_kind'] == 'enterprise_records'
    assert recovered['result_kind'] == PURPOSE_CORRECTIONS and recovered['result']['id'] == applied['result']['id']
    client = c.api(c.user)
    response = client.get('/api/enterprise/procurement-settlement/purpose-corrections/status', params={
        'anchor': source['id'], 'action': 'purpose_correction_apply', 'idempotency_key': create['idempotency_key']})
    assert response.status_code == 200 and response.json()['result_kind'] == PURPOSE_CORRECTIONS
    ambiguous = client.get('/api/enterprise/procurement-settlement/purpose-corrections/status', params={
        'anchor': source['id'], 'idempotency_key': create['idempotency_key']})
    assert ambiguous.status_code == 409, ambiguous.text
    assert persistent_snapshot(c) == before
