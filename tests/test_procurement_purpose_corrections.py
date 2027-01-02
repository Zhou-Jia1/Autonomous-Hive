"""Actual source/file/manual-approval purpose correction chains on both real stores."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier

import pytest
from test_procurement_advance_reversal import (
    paid_and_fully_transferred,
    persistent_snapshot,
    request_settlement,
)
from test_procurement_payables import (  # noqa: F401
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

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.procurement_finance_contract import (
    ADVANCE_TRANSFERS,
    PAYMENT_EVENTS,
    PAYMENT_MATCH_REVERSALS,
    PAYMENT_PRINCIPAL_BASES,
    PAYMENT_RESERVATIONS,
)
from hive.enterprise.procurement_purpose_contract import (
    ADVANCE_TRANSFER_INVERSES,
    PURPOSE_CORRECTIONS,
    RESERVATION_RESTORES,
)
from hive.enterprise.procurement_purpose_corrections import ProcurementPurposeCorrectionService
from hive.store import ConflictError

payables = payable_fixture


@pytest.fixture
def purpose(payables):
    c = payables
    c.records.install(c.user, APP_BY_KEY['procurement_purpose_corrections'])
    c.purpose = ProcurementPurposeCorrectionService(c.store, c.materials)
    return c


def prepare(c, targets):
    body = {**c.base_body(), 'targets': targets}
    candidate = c.purpose.preview(c.user, body)
    create = {**body, 'expected_state_digest': candidate['state_digest']}
    source = c.purpose.create(c.user, create)['record']
    source, material = c.approve_source(source)
    apply = {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()}
    return source, apply, create, candidate


def request_target(line, rematches=()):
    return {'operation': 'request_settlement_reverse', 'settlement_line_id': line['id'], 'rematches': list(rematches)}


def paid_target(line, transfer, rematches=()):
    return {'operation': 'paid_advance_transfer_inverse', 'settlement_line_id': line['id'],
        'advance_transfer_id': transfer['id'], 'rematches': list(rematches)}


def unpaid(c, *, observation='not_executed'):
    p = c.debts[0]
    source = c.service.create_advance(c.user, {**c.base_body(), 'purchase_id': p['purchase_id'],
        'allocation_id': p['allocation_id'], 'buyer_id': c.buyer['id'], 'supplier_profile_id': c.supplier['id'],
        'account_id': c.account['id'], 'amount': '82.5', 'currency': 'CNY', 'due_date': c.today.isoformat(),
        'order_kind': 'allocated', 'issue_id': c.order['id'], 'terms_evidence': '原订单真实未付预付条款及标准人工批准'})['record']
    advance = c.applied(source, 'advance')[0]['result']
    source = c.service.create_advance_transfer(c.user, {**c.base_body(), 'advance_id': advance['id'],
        'payable_id': p['id'], 'amount': p['amount']})['record']
    transfer = c.applied(source, 'advance_transfer')[0]['result']
    app = next(r for r in c.store.list('enterprise_payable_payment_requests', c.user)
        if r.get('converted_advance_id') == advance['id'])
    if observation:
        source = c.service.create_execution_observation(c.user, {**c.base_body(), 'request_id': app['id'],
            'state': observation})['record']
        c.applied(source, 'execution')
    return p, advance, transfer, app


def test_request_reverse_restores_original_consumption_and_real_same_purpose_rematch(purpose):
    c = purpose
    p, request, cash, line, _ = request_settlement(c)
    source, apply, create, preview = prepare(c, [request_target(line)])
    assert preview['changes'][0]['reservation_restore_amount'] == '82.5'
    before_cash = c.facts(PAYMENT_EVENTS, PAYMENT_PRINCIPAL_BASES)
    result = c.purpose.apply(c.user, source['id'], apply)
    assert result['result_kind'] == PURPOSE_CORRECTIONS
    with c.store._read_snapshot() as con:
        state = c.service.payable_state(con, c.user, p['id'])
        payment = c.service.identity.state(con, c.user, cash['id'])
    assert state['settled_amount'] == '0' and state['reserved_amount'] == '82.5'
    assert payment['available_amount'] == '82.5' and payment['request_id'] == request['id']
    assert len(c.store.list(RESERVATION_RESTORES, c.user)) == 1
    assert c.purpose.create(c.user, create)['replayed']
    source2 = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
        'lines': [{'key': key(), 'payable_id': p['id'], 'amount': p['amount'], 'request_id': request['id']}]})['record']
    c.applied(source2, 'settlement')
    with c.store._read_snapshot() as con:
        state = c.service.payable_state(con, c.user, p['id'])
    assert state['settled_amount'] == '82.5' and state['reserved_amount'] == '0'
    assert c.purpose.apply(c.user, source['id'], apply)['replayed']
    c.assert_frozen(before_cash)
    assert len(c.store.list(PURPOSE_CORRECTIONS, c.user)) == 1


@pytest.mark.parametrize('same_batch', [False, True])
def test_paid_inverse_restores_A_and_keeps_cash_purpose_through_real_retransfer(purpose, same_batch):
    c = purpose
    p, advance, cash, line, transfer, _ = paid_and_fully_transferred(c)
    rematches = [{'key': key(), 'payable_id': p['id'], 'amount': p['amount']}] if same_batch else []
    source, apply, _, _ = prepare(c, [paid_target(line, transfer, rematches)])
    before_cash = c.facts(PAYMENT_EVENTS, PAYMENT_PRINCIPAL_BASES)
    c.purpose.apply(c.user, source['id'], apply)
    with c.store._read_snapshot() as con:
        state = c.service.advance_state(con, c.user, advance['id'])
        payment = c.service.identity.state(con, c.user, cash['id'])
    assert state['remaining_amount'] == ('0' if same_batch else '82.5')
    assert payment['advance_id'] == advance['id'] and not payment.get('request_id')
    assert next(t for t in state['transfers'] if t['id'] == transfer['id'])['inversed_amount'] == '82.5'
    if not same_batch:
        source2 = c.service.create_advance_transfer(c.user, {**c.base_body(), 'advance_id': advance['id'],
            'payment_event_id': cash['id'], 'payable_id': p['id'], 'amount': p['amount']})['record']
        c.applied(source2, 'advance_transfer')
    with c.store._read_snapshot() as con:
        assert c.service.advance_state(con, c.user, advance['id'])['remaining_amount'] == '0'
        assert c.service.payable_state(con, c.user, p['id'])['settled_amount'] == '82.5'
    c.assert_frozen(before_cash)
    assert len(c.store.list(ADVANCE_TRANSFER_INVERSES, c.user)) == 1
    assert c.purpose.apply(c.user, source['id'], apply)['replayed']


def test_unpaid_conversion_inverse_uses_approved_not_executed_evidence(purpose):
    c = purpose
    p, advance, transfer, _app = unpaid(c)
    source, apply, _, _ = prepare(c, [{'operation': 'unpaid_advance_transfer_inverse', 'advance_transfer_id': transfer['id']}])
    c.purpose.apply(c.user, source['id'], apply)
    with c.store._read_snapshot() as con:
        state = c.service.payable_state(con, c.user, p['id'])
        a = c.service.advance_state(con, c.user, advance['id'])
    assert state['reserved_amount'] == state['settled_amount'] == '0'
    assert a['remaining_amount'] == '82.5'
    assert len(c.store.list(PAYMENT_RESERVATIONS, c.user)) == 1
    assert len(c.store.list(ADVANCE_TRANSFERS, c.user)) == 1
    assert not c.store.list(PAYMENT_EVENTS, c.user)


def test_whole_request_S_reverse_with_partial_same_batch_rematch_keeps_original_R_slot(purpose):
    c = purpose
    p, request, cash, line, _ = request_settlement(c)
    source, apply, _, preview = prepare(c, [request_target(line, [
        {'key': key(), 'payable_id': p['id'], 'amount': '40'}])])
    assert preview['changes'][0]['settlement_reversal_amount'] == '82.5'
    assert preview['changes'][0]['rematch_amount'] == '40'
    c.purpose.apply(c.user, source['id'], apply)
    with c.store._read_snapshot() as con:
        state = c.service.payable_state(con, c.user, p['id'])
        payment = c.service.identity.state(con, c.user, cash['id'])
    assert state['settled_amount'] == '40' and state['reserved_amount'] == '42.5'
    assert payment['available_amount'] == '42.5' and payment['request_id'] == request['id']
    assert c.store.list(PAYMENT_MATCH_REVERSALS, c.user)[0]['amount'] == '82.5'


def test_complete_paid_candidate_allows_net_rematch_when_inverse_alone_exceeds_real_F(purpose):
    c = purpose
    p, advance, _, line, transfer, _ = paid_and_fully_transferred(c)
    source2 = c.service.create_advance(c.user, {**c.base_body(), 'purchase_id': p['purchase_id'],
        'allocation_id': p['allocation_id'], 'buyer_id': c.buyer['id'], 'supplier_profile_id': c.supplier['id'],
        'account_id': c.account['id'], 'amount': '100', 'currency': 'CNY', 'due_date': c.today.isoformat(),
        'order_kind': 'allocated', 'issue_id': c.order['id'],
        'terms_evidence': '实际独立第二预付义务，保留完整金融下限与原份额上限'})['record']
    c.applied(source2, 'advance')
    before = persistent_snapshot(c)
    with pytest.raises(ConflictError, match='下限|上限|预算'):
        c.purpose.preview(c.user, {**c.base_body(), 'targets': [paid_target(line, transfer)]})
    assert persistent_snapshot(c) == before
    candidate = next(row for row in c.purpose.options(c.user, p['source_id'])['targets']
        if row.get('advance_transfer_id') == transfer['id'])
    assert candidate['eligible'] and candidate['requires_rematch']
    source, apply, _, _ = prepare(c, [paid_target(line, transfer, candidate['default_rematches'])])
    c.purpose.apply(c.user, source['id'], apply)
    with c.store._read_snapshot() as con:
        assert c.service.advance_state(con, c.user, advance['id'])['remaining_amount'] == '0'
        assert c.service.payable_state(con, c.user, p['id'])['settled_amount'] == '82.5'


@pytest.mark.parametrize('blocked', ['unknown', 'cash', 'no_evidence'])
def test_unpaid_inverse_never_treats_unknown_actual_cash_or_absent_proof_as_unexecuted(purpose, blocked):
    c = purpose
    _, _, transfer, app = unpaid(c, observation='outcome_unknown' if blocked == 'unknown' else None if blocked == 'no_evidence' else 'not_executed')
    if blocked == 'cash':
        c.actual_payment(request_id=app['id'], amount='82.5')
    before = persistent_snapshot(c)
    with pytest.raises(ConflictError):
        c.purpose.preview(c.user, {**c.base_body(), 'targets': [
            {'operation': 'unpaid_advance_transfer_inverse', 'advance_transfer_id': transfer['id']}]})
    assert persistent_snapshot(c) == before


def test_actual_batch_failure_rolls_back_S_R_batch_and_source_then_original_key_succeeds(purpose, monkeypatch):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    source, apply, _, _ = prepare(c, [request_target(line)])
    before = persistent_snapshot(c)
    actual = c.purpose.base.fact
    def fail(con, actor, kind, *args, **kwargs):
        if kind == RESERVATION_RESTORES:
            raise RuntimeError('actual reservation restore insert failure')
        return actual(con, actor, kind, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(c.purpose.base, 'fact', fail)
        with pytest.raises(RuntimeError, match='actual reservation'):
            c.purpose.apply(c.user, source['id'], apply)
    assert persistent_snapshot(c) == before
    assert c.purpose.apply(c.user, source['id'], apply)['result_kind'] == PURPOSE_CORRECTIONS
    with pytest.raises(ConflictError):
        c.purpose.apply(c.user, source['id'], {**apply, 'material_id': key()})
    with pytest.raises(ConflictError):
        c.purpose.apply(c.user, source['id'], {**apply, 'idempotency_key': key()})


def test_commit_success_response_loss_recovers_same_batch_and_consumption(purpose, monkeypatch):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    source, apply, _, _ = prepare(c, [request_target(line)])
    transaction = c.store._transaction
    @contextmanager
    def committed_then_lost():
        with transaction() as con:
            yield con
        raise OSError('actual purpose COMMIT response lost')
    with monkeypatch.context() as patch:
        patch.setattr(c.store, '_transaction', committed_then_lost)
        with pytest.raises(OSError, match='COMMIT response lost'):
            c.purpose.apply(c.user, source['id'], apply)
    assert c.purpose.status(c.user, source['id'], apply['idempotency_key'])['found']
    assert c.purpose.apply(c.user, source['id'], apply)['replayed']
    assert len(c.store.list(PURPOSE_CORRECTIONS, c.user)) == len(c.store.list(RESERVATION_RESTORES, c.user)) == 1


def test_two_authenticated_actors_compete_for_one_actual_consumption(purpose):
    c = purpose
    _, _, _, line, _ = request_settlement(c)
    attempts = [prepare(c, [request_target(line)])[:2] for _ in range(2)]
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
    assert len(c.store.list(RESERVATION_RESTORES, c.user)) == 1
    assert len(c.store.list(PAYMENT_MATCH_REVERSALS, c.user)) == 1


def test_server_options_and_HTTP_preview_use_real_consumption_not_user_guessed_ids(purpose):
    c = purpose
    p, _, _, line, _ = request_settlement(c)
    options = c.purpose.options(c.user, p['source_id'])
    selected = next(row for row in options['targets'] if row.get('settlement_line_id') == line['id'])
    assert selected['eligible'] and selected['amount'] == '82.5'
    assert selected['reservation_release_ids'] and selected['rematch_payables'][0]['id'] == p['id']
    client = c.api(c.user)
    response = client.post('/api/enterprise/procurement-settlement/purpose-corrections/preview', json={
        **c.base_body(), 'targets': [request_target(line)]})
    assert response.status_code == 200, response.text
    assert response.json()['state_digest']
