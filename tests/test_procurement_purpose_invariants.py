"""Further real transaction, permission and physical-evidence boundaries."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from test_procurement_purpose_corrections import (  # noqa: F401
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
from hive.enterprise.procurement_finance_contract import (
    ADVANCE_TRANSFERS,
    PAYMENT_MATCH_REVERSALS,
    PAYMENT_MATCHES,
)
from hive.enterprise.procurement_purpose_contract import PURPOSE_CORRECTIONS, RESERVATION_RESTORES, SOURCE_KEY
from hive.store import AccessError, ConflictError

purpose = purpose_fixture


def test_paid_rematch_insert_failure_restores_entire_pre_batch_database(purpose, monkeypatch):
    c = purpose
    p, _, _, line, transfer, _ = paid_and_fully_transferred(c)
    source, apply, _, _ = prepare(c, [paid_target(line, transfer, [
        {'key': key(), 'payable_id': p['id'], 'amount': '82.5'}])])
    before = persistent_snapshot(c)
    actual = c.purpose.base.fact
    def fail(con, actor, kind, *args, **kwargs):
        if kind == ADVANCE_TRANSFERS:
            raise RuntimeError('actual same batch rematch transfer insert failed')
        return actual(con, actor, kind, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(c.purpose.base, 'fact', fail)
        with pytest.raises(RuntimeError, match='rematch transfer insert'):
            c.purpose.apply(c.user, source['id'], apply)
    assert persistent_snapshot(c) == before
    c.purpose.apply(c.user, source['id'], apply)
    assert len(c.store.list(PURPOSE_CORRECTIONS, c.user)) == 1


def test_two_actual_origins_reverse_order_race_has_one_complete_winner(purpose):
    c = purpose
    source = c.service.create_request(c.user, c.request_body())['record']
    request = c.applied(source, 'request')[0]['result']
    cash = c.actual_payment(request_id=request['id']).result['result']
    source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
        'lines': [{'key': key(), 'payable_id': p['id'], 'amount': p['amount'], 'request_id': request['id']}
                  for p in c.debts]})['record']
    c.applied(source, 'settlement')
    lines = [r for r in c.store.list(PAYMENT_MATCHES, c.user) if r['source_id'] == source['id']]
    assert len({p['purchase_id'] for p in c.debts}) == len(lines) == 2
    attempts = [prepare(c, [request_target(line) for line in ordered])[:2]
                for ordered in (lines, list(reversed(lines)))]
    actors = [c.user, c.second_admin()]
    barrier = Barrier(2)
    def apply(index):
        barrier.wait(timeout=15)
        source, request = attempts[index]
        try:
            return c.purpose.apply(actors[index], source['id'], request)
        except ConflictError:
            return None
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(apply, [0, 1]))
    assert sum(r is not None for r in results) == 1
    assert len(c.store.list(PURPOSE_CORRECTIONS, c.user)) == 1
    assert len(c.store.list(RESERVATION_RESTORES, c.user)) == 2
    assert len(c.store.list(PAYMENT_MATCH_REVERSALS, c.user)) == 2
    with c.store._read_snapshot() as con:
        assert all(c.service.payable_state(con, c.user, p['id'])['reserved_amount'] == '82.5' for p in c.debts)


def test_actual_new_source_file_tamper_blocks_actions_apply_without_database_side_effect(purpose):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    source, apply, _, _ = prepare(c, [request_target(line)])
    with c.store._read_snapshot() as con:
        material = c.materials.get_locked(con, c.user, apply['material_id'])
    path = c.materials._path(material)
    content = path.read_bytes()
    assert content
    before = persistent_snapshot(c)
    path.write_bytes(b'actual deliberate changed bytes: not the approved original')
    try:
        with c.store._read_snapshot() as con:
            assert not c.purpose.source_actions(con, c.user, source)['actions']['purpose_correction_apply']
        with pytest.raises((ValueError, ConflictError)):
            c.purpose.apply(c.user, source['id'], apply)
        assert persistent_snapshot(c) == before
    finally:
        path.write_bytes(content)
    c.purpose.apply(c.user, source['id'], apply)


def test_first_schema_reference_remains_authority_after_current_schema_drops_field(purpose):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    project = c.project()
    with c.store._read_snapshot() as con:
        schema = c.records._schema(con, c.user, SOURCE_KEY)
    original_fields = schema['fields']
    c.records.revise_schema(c.user, SOURCE_KEY, {'version': schema['version'], 'fields': [*original_fields,
        {'key': 'inspection_project', 'label': '真实原件核验项目', 'type': 'string',
         'required': True, 'reference_key': 'project'}]})
    body = {**c.base_body(), 'extra_values': {'inspection_project': project['id']}, 'targets': [request_target(line)]}
    preview = c.purpose.preview(c.user, body)
    source = c.purpose.create(c.user, {**body, 'expected_state_digest': preview['state_digest']})['record']
    source, material = c.approve_source(source)
    apply = {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()}
    with c.store._read_snapshot() as con:
        schema = c.records._schema(con, c.user, SOURCE_KEY)
    c.records.revise_schema(c.user, SOURCE_KEY, {'version': schema['version'], 'fields': original_fields})
    AccessPolicy(c.store).save(c.user, 'project', {'version': 0, 'fields': {'scope': {'read': []}}})
    before = persistent_snapshot(c)
    with pytest.raises(AccessError):
        c.purpose.apply(c.user, source['id'], apply)
    assert persistent_snapshot(c) == before
