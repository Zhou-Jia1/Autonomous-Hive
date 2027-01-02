"""Real paid-advance conversion must never strand its immutable cash purpose."""
import json

import pytest
from test_procurement_payables import (  # noqa: F401 - pytest resolves the imported fixture chain.
    decimal_case,
    decimal_pg_url,
    invoices,
    key,
    lots,
    operations,
    project_cost,
    sourcing,
)
from test_procurement_payables import payables as payables_fixture

from hive.enterprise.procurement_finance_contract import (
    ADVANCE_TRANSFERS,
    ADVANCES,
    PAYMENT_EVENTS,
    PAYMENT_IDENTITIES_CORRECTED,
    PAYMENT_MATCH_REVERSALS,
    PAYMENT_MATCHES,
    PAYMENT_PRINCIPAL_BASES,
    PAYMENT_RESERVATIONS,
)
from hive.store import ConflictError

payables = payables_fixture


def paid_and_fully_transferred(c):
    payable = c.debts[0]
    source = c.service.create_advance(c.user, {
        **c.base_body(), 'purchase_id': payable['purchase_id'], 'allocation_id': payable['allocation_id'],
        'buyer_id': c.buyer['id'], 'supplier_profile_id': c.supplier['id'], 'account_id': c.account['id'],
        'amount': payable['amount'], 'currency': 'CNY', 'due_date': c.today.isoformat(),
        'order_kind': 'allocated', 'issue_id': c.order['id'],
        'terms_evidence': '真实原订单批准的预付条款；单独核对原采购及资金份额',
    })['record']
    advance = c.applied(source, 'advance')[0]['result']

    def cash():
        source = c.service.create_manual_payment(c.user, {
            **c.base_body(), 'account_id': c.account['id'], 'amount': payable['amount'],
            'paid_date': c.today.isoformat(), 'source_system': 'actual-local-advance-evidence',
            'source_reference': key(), 'advance_id': advance['id'],
            'distinct_payment_reason': '真实本地人工原件；未连接银行，不改变原预付用途',
        })['record']
        return c.applied(source, 'manual')[0]['result']

    event = cash()
    source = c.service.create_advance_transfer(c.user, {
        **c.base_body(), 'advance_id': advance['id'], 'payable_id': payable['id'],
        'amount': payable['amount'], 'payment_event_id': event['id'],
    })['record']
    transfer = c.applied(source, 'advance_transfer')[0]['result']
    line = next(row for row in c.store.list(PAYMENT_MATCHES, c.user)
        if row.get('advance_id') == advance['id'])
    with c.store._read_snapshot() as con:
        assert c.service.advance_state(con, c.user, advance['id'])['remaining_amount'] == '0'
        assert c.service.identity.state(con, c.user, event['id'])['available_amount'] == '0'
        assert c.service.payable_state(con, c.user, payable['id'])['open_amount'] == '0'
    return payable, advance, event, line, transfer, cash


def correction_body(c, kind, event, line, duplicate=None):
    if kind == 'settlement_reverse':
        return {**c.base_body(), 'correction_type': kind, 'target_ids': [line['id']]}
    return {**c.base_body(), 'correction_type': kind, 'target_ids': [event['id'], duplicate['id']],
        'canonical_event_id': event['id'], 'reverse_settlement_ids': [line['id']]}


def persistent_snapshot(c):
    with c.store._read_snapshot() as con:
        return {table: [dict(row) for row in con.execute('SELECT * FROM ' + table + ' ORDER BY id')]
            for table in ['documents', 'events']}


@pytest.mark.parametrize('kind', ['settlement_reverse', 'payment_identity_merge'])
def test_approved_correction_never_strands_fully_transferred_actual_advance_cash(payables, tmp_path, kind):
    c = payables
    payable, advance, event, line, transfer, cash = paid_and_fully_transferred(c)
    duplicate = cash() if kind == 'payment_identity_merge' else None
    body = correction_body(c, kind, event, line, duplicate)
    before = c.facts(ADVANCES, ADVANCE_TRANSFERS, PAYMENT_EVENTS, PAYMENT_PRINCIPAL_BASES,
        PAYMENT_MATCHES, PAYMENT_MATCH_REVERSALS, PAYMENT_IDENTITIES_CORRECTED)
    stored = persistent_snapshot(c)
    try:
        source = c.service.create_correction(c.user, body)['record']
        c.applied(source, 'correction')
    except ConflictError as error:
        assert '预付' in str(error) and '逆核转' in str(error)
        c.assert_frozen(before)
        assert persistent_snapshot(c) == stored
        return

    with c.store._read_snapshot() as con:
        ap = c.service.payable_state(con, c.user, payable['id'])
        a = c.service.advance_state(con, c.user, advance['id'])
        payment = c.service.identity.state(con, c.user, event['id'])
    observed = {'correction': kind, 'debt': ap['debt_amount'], 'settled': ap['settled_amount'],
        'advance_original': a['original_amount'], 'advance_remaining': a['remaining_amount'],
        'cash_amount': payment['amount'], 'cash_available': payment['available_amount'],
        'cash_advance_id': payment['advance_id'], 'transfer_id': transfer['id']}
    (tmp_path / 'advance-reversal-observed.json').write_text(json.dumps(observed, indent=2), encoding='utf-8')
    # A future explicit reverse-conversion protocol may replace this rejection;
    # today's correction must preserve the approved A/S and original purpose.
    assert not (a['remaining_amount'] == '0' and ap['settled_amount'] == '0'
        and payment['available_amount'] == payment['amount']), observed


def ordinary_settlement(c, payable):
    cash = c.actual_payment(amount=payable['amount']).result['result']
    source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
        'lines': [{'key': key(), 'payable_id': payable['id'], 'amount': payable['amount']}]})['record']
    return cash, c.applied(source, 'settlement')[0]['result']


def request_settlement(c):
    payable = c.debts[0]
    source = c.service.create_request(c.user, {**c.base_body(), 'account_id': c.account['id'],
        'lines': [{'payable_id': payable['id'], 'amount': payable['amount']}]})['record']
    request = c.applied(source, 'request')[0]['result']

    def cash():
        return c.actual_payment(request_id=request['id'], amount=payable['amount']).result['result']

    event = cash()
    source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': event['id'],
        'lines': [{'key': key(), 'payable_id': payable['id'], 'amount': payable['amount'],
            'request_id': request['id']}]})['record']
    return payable, request, event, c.applied(source, 'settlement')[0]['result'], cash


@pytest.mark.parametrize('kind', ['settlement_reverse', 'payment_identity_merge'])
def test_approved_request_cash_reversal_keeps_restorable_reservation(payables, tmp_path, kind):
    c = payables
    payable, request, event, line, cash = request_settlement(c)
    duplicate = cash() if kind == 'payment_identity_merge' else None
    before = persistent_snapshot(c)
    try:
        source = c.service.create_correction(c.user, correction_body(c, kind, event, line, duplicate))['record']
        c.applied(source, 'correction')
    except ConflictError as error:
        assert '申请' in str(error) and '恢复' in str(error)
        assert persistent_snapshot(c) == before
        return
    with c.store._read_snapshot() as con:
        ap = c.service.payable_state(con, c.user, payable['id'])
        payment = c.service.identity.state(con, c.user, event['id'])
        reservations = c.store.list(PAYMENT_RESERVATIONS, c.user)
        remaining = sum(c.service.reservation_remaining(con, c.user, r)
            for r in reservations if r['request_id'] == request['id'])
    rematch_error = ''
    try:
        c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': payment['id'],
            'lines': [{'key': key(), 'payable_id': payable['id'], 'amount': payable['amount'],
                'request_id': request['id']}]})
    except ConflictError as error:
        rematch_error = str(error)
    observed = {'correction': kind, 'settled': ap['settled_amount'], 'cash_available': payment['available_amount'],
        'cash_request_id': payment['request_id'], 'reservation_remaining': str(remaining), 'rematch_error': rematch_error}
    (tmp_path / 'request-reversal-observed.json').write_text(json.dumps(observed, ensure_ascii=False, indent=2), encoding='utf-8')
    assert not (ap['settled_amount'] == '0' and payment['available_amount'] == payable['amount']
        and remaining == 0 and rematch_error), observed


@pytest.mark.parametrize('kind', ['settlement_reverse', 'payment_identity_merge'])
@pytest.mark.parametrize('purpose', ['advance', 'request'])
def test_previous_version_approved_source_is_rechecked_by_actions_apply_and_kernel(payables, monkeypatch, kind, purpose):
    c = payables
    if purpose == 'advance':
        payable, _, event, line, _, cash = paid_and_fully_transferred(c)
        reason = '逆核转'
    else:
        payable, _, event, line, cash = request_settlement(c)
        reason = '恢复原申请占用'
    duplicate = cash() if kind == 'payment_identity_merge' else None
    body = correction_body(c, kind, event, line, duplicate)
    if kind == 'settlement_reverse':
        _, ordinary = ordinary_settlement(c, c.debts[1])
        body['target_ids'].insert(0, ordinary['id'])
    # Model an intent accepted before this guard existed. Only the intake check
    # is temporarily absent; the actual generator, files, process and independent
    # identity/account facts remain real. Never seed an approved source or S.
    with monkeypatch.context() as previous_intake:
        previous_intake.setattr(c.service, '_check_correction_reversals', lambda *args: None)
        source = c.service.create_correction(c.user, body)['record']
    source, material = c.approve_source(source)
    apply = {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()}
    before = persistent_snapshot(c)
    with c.store._read_snapshot() as con:
        actions = c.service.source_actions(con, c.user, source)
    assert actions['actions']['payment_correction_apply'] is False
    assert reason in actions['reasons']['payment_correction_apply']
    assert persistent_snapshot(c) == before
    for _ in range(2):
        with pytest.raises(ConflictError, match=reason):
            c.service.apply(c.user, source['id'], apply, 'correction')
        assert persistent_snapshot(c) == before
    with c.store._transaction() as con, pytest.raises(ConflictError, match=reason):
        c.service._reverse_match(con, c.user, source, line, 'Kernel caller must not bypass purpose')
    assert persistent_snapshot(c) == before
    options = c.service.summary(c.user, payable['source_id'])
    candidate = next(row for row in options['settlement_lines'] if row['id'] == line['id'])
    assert candidate['ordinary_reversal_supported'] is False and reason in candidate['ordinary_reversal_reason']
    assert persistent_snapshot(c) == before


def test_ordinary_nonadvance_settlement_can_still_be_reversed_and_replayed(payables):
    c = payables
    payable = c.debts[0]
    cash, line = ordinary_settlement(c, payable)
    options = c.service.summary(c.user, payable['source_id'])
    candidate = next(row for row in options['settlement_lines'] if row['id'] == line['id'])
    assert candidate['ordinary_reversal_supported'] is True and not candidate['ordinary_reversal_reason']
    source = c.service.create_correction(c.user, correction_body(c, 'settlement_reverse', cash, line))['record']
    source, material = c.approve_source(source)
    with c.store._read_snapshot() as con:
        assert c.service.source_actions(con, c.user, source)['actions']['payment_correction_apply'] is True
    apply = {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()}
    result = c.service.apply(c.user, source['id'], apply, 'correction')
    assert result['result_kind'] == PAYMENT_MATCH_REVERSALS
    assert c.service.apply(c.user, source['id'], apply, 'correction')['replayed']
    assert len(c.store.list(PAYMENT_MATCH_REVERSALS, c.user)) == 1
    with c.store._read_snapshot() as con:
        ap = c.service.payable_state(con, c.user, payable['id'])
        payment = c.service.identity.state(con, c.user, cash['id'])
    assert ap['settled_amount'] == '0' and ap['open_amount'] == payable['amount']
    assert payment['available_amount'] == payable['amount'] and not payment.get('advance_id')
    assert len(c.store.list(PAYMENT_EVENTS, c.user)) == len(c.store.list(PAYMENT_PRINCIPAL_BASES, c.user)) == 1
