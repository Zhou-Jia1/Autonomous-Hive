"""Positive candidate limits and stale-source checks using actual approved facts."""
import pytest

from test_procurement_payables import payables as payable_fixture
from test_procurement_payables import invoices, lots, sourcing, operations, project_cost, decimal_case, decimal_pg_url

from hive.enterprise.procurement_finance_contract import ADVANCE_TRANSFERS, PAYMENT_REQUESTS, PAYMENT_MATCHES, RESERVATION_RELEASES
from hive.store import ConflictError

payables = payable_fixture


def schedule(c, payable, previous=None):
    source = c.service.create_schedule(c.user, {**c.base_body(), 'payable_id': payable['id'],
        'expected_epoch': 0, 'previous_schedule_id': previous,
        'installments': [{'key': key, 'amount': amount, 'due_date': c.today.isoformat(),
            'basis_type': 'fixed_date', 'basis_date': c.today.isoformat(),
            'basis_reason': '真实批准的稳定首期与尾款用途'} for key, amount in [('first', '40'), ('last', '42.5')]]})['record']
    return c.applied(source, 'schedule')[0]['result']


def test_legal_split_preserves_reservation_key_across_current_schedule_revision(payables):
    c = payables; payable = c.debts[0]
    old = schedule(c, payable)
    source = c.service.create_request(c.user, {**c.base_body(), 'account_id': c.account['id'],
        'lines': [{'payable_id': payable['id'], 'amount': '40',
            'schedule_id': old['id'], 'installment_key': 'first'}]})['record']
    request = c.applied(source, 'request')[0]['result']
    current = schedule(c, payable, previous=old['id'])
    assert current['id'] != old['id']
    cash = c.actual_payment(request_id=request['id'], amount='40').result['result']
    source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
        'lines': [{'key': str(i), 'payable_id': payable['id'], 'amount': '20',
            'request_id': request['id'], 'schedule_id': current['id'], 'installment_key': 'first'} for i in range(2)]})['record']
    c.applied(source, 'settlement')
    with c.store._read_snapshot() as con:
        state = c.service.payable_state(con, c.user, payable['id'])
        first = next(i for i in state['installments'] if i['key'] == 'first')
        assert state['settled_amount'] == '40' and state['reserved_amount'] == '0'
        assert first['settled_amount'] == '40' and first['open_amount'] == first['reserved_amount'] == '0'
        assert c.service.identity.state(con, c.user, cash['id'])['available_amount'] == '0'
    assert len(c.store.list(PAYMENT_MATCHES, c.user)) == len(c.store.list(RESERVATION_RELEASES, c.user)) == 2


def test_unassigned_cash_can_use_only_the_unreserved_portion_of_real_debt(payables):
    c = payables; payable = c.debts[0]
    source = c.service.create_request(c.user, {**c.base_body(), 'account_id': c.account['id'],
        'lines': [{'payable_id': payable['id'], 'amount': '40'}]})['record']
    c.applied(source, 'request')
    cash = c.actual_payment(amount='42.5').result['result']
    source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
        'lines': [{'key': 'actual-free-part', 'payable_id': payable['id'], 'amount': '42.5'}]})['record']
    c.applied(source, 'settlement')
    with c.store._read_snapshot() as con:
        state = c.service.payable_state(con, c.user, payable['id'])
        assert state['settled_amount'] == '42.5'
        assert state['reserved_amount'] == state['open_amount'] == '40'
        assert state['available_to_request'] == '0'
    assert not c.store.list(RESERVATION_RELEASES, c.user)


def test_new_reservation_blocks_previously_generated_cash_source_at_action_and_apply(payables):
    c = payables; payable = c.debts[0]
    cash = c.actual_payment(amount='82.5').result['result']
    source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
        'lines': [{'key': 'generated-before-request', 'payable_id': payable['id'], 'amount': '82.5'}]})['record']
    source, material = c.approve_source(source)
    request_source = c.service.create_request(c.user, {**c.base_body(), 'account_id': c.account['id'],
        'lines': [{'payable_id': payable['id'], 'amount': '82.5'}]})['record']
    c.applied(request_source, 'request')
    frozen = c.facts(PAYMENT_MATCHES, RESERVATION_RELEASES)
    with c.store._read_snapshot() as con:
        assert not c.service.source_actions(con, c.user, source)['actions']['settlement_apply']
    with pytest.raises(ConflictError):
        c.service.apply(c.user, source['id'], {'version': source['version'], 'material_id': material['id'],
            'idempotency_key': c.base_body()['idempotency_key']}, 'settlement')
    c.assert_frozen(frozen)
    with c.store._read_snapshot() as con:
        state = c.service.payable_state(con, c.user, payable['id'])
        assert state['reserved_amount'] == '82.5' and state['settled_amount'] == '0'


def test_used_merge_material_corruption_invalidates_canonical_authority_until_restored(payables):
    c = payables
    first = c.actual_payment(amount='82.5').result['result']
    second = c.actual_payment(amount='82.5').result['result']
    source = c.service.create_correction(c.user, {**c.base_body(), 'correction_type': 'payment_identity_merge',
        'target_ids': [first['id'], second['id']], 'canonical_event_id': first['id']})['record']
    source, material = c.approve_source(source)
    c.service.apply(c.user, source['id'], {'version': source['version'], 'material_id': material['id'],
        'idempotency_key': c.base_body()['idempotency_key']}, 'correction')
    path = c.materials._path(c.store.get('enterprise_record_materials', material['id'], c.user))
    original_bytes = path.read_bytes()
    path.write_bytes(b'actual isolated media corruption after merge commit')
    with c.store._read_snapshot() as con:
        with pytest.raises(ConflictError, match='校验'):
            c.service.identity.state(con, c.user, second['id'])
        with pytest.raises(ConflictError, match='校验'):
            c.service.identity.state(con, c.user, first['id'])
    path.write_bytes(original_bytes)
    with c.store._read_snapshot() as con:
        assert c.service.identity.state(con, c.user, second['id'])['id'] == first['id']


def test_consecutive_approved_merges_converge_to_one_principal_without_losing_old_aliases(payables):
    c = payables
    first, second, third = [c.actual_payment(amount='82.5').result['result'] for _ in range(3)]
    for targets, canonical in [([first['id'], second['id']], first['id']), ([first['id'], third['id']], third['id'])]:
        source = c.service.create_correction(c.user, {**c.base_body(), 'correction_type': 'payment_identity_merge',
            'target_ids': targets, 'canonical_event_id': canonical})['record']
        c.applied(source, 'correction')
    with c.store._read_snapshot() as con:
        for cash in [first, second, third]:
            state = c.service.identity.state(con, c.user, cash['id'])
            assert state['id'] == third['id'] and state['amount'] == state['available_amount'] == '82.5'
            assert c.service.identity.members(con, c.user, cash['id']) == {first['id'], second['id'], third['id']}


def test_unexecuted_advance_converts_then_real_request_cash_settles_without_second_a_release(payables):
    from test_procurement_payment_peer import actual_advance
    from hive.enterprise.procurement_financial_floor import FinancialFloor
    c = payables; payable = c.debts[0]
    advance = actual_advance(c, payable)
    source = c.service.create_advance_transfer(c.user, {**c.base_body(), 'advance_id': advance['id'],
        'payable_id': payable['id'], 'amount': '82.5'})['record']
    c.applied(source, 'advance_transfer')
    request = next(r for r in c.store.list(PAYMENT_REQUESTS, c.user) if r.get('converted_advance_id') == advance['id'])
    with c.store._read_snapshot() as con:
        assert c.service.payable_state(con, c.user, payable['id'])['reserved_amount'] == '82.5'
        before = FinancialFloor(c.service.base).evaluate(con, c.user, [payable['purchase_id']])
    cash = c.actual_payment(request_id=request['id'], amount='82.5').result['result']
    assert cash['request_id'] == request['id'] and cash.get('advance_id') is None
    source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
        'lines': [{'key': 'actual-converted-request-cash', 'payable_id': payable['id'], 'amount': '82.5',
            'request_id': request['id']}]})['record']
    c.applied(source, 'settlement')
    with c.store._read_snapshot() as con:
        state = c.service.payable_state(con, c.user, payable['id'])
        assert state['settled_amount'] == '82.5' and state['reserved_amount'] == state['open_amount'] == '0'
        assert FinancialFloor(c.service.base).evaluate(con, c.user, [payable['purchase_id']]) == before
        assert c.service.identity.state(con, c.user, cash['id'])['available_amount'] == '0'
    assert len(c.store.list(ADVANCE_TRANSFERS, c.user)) == len(c.store.list(PAYMENT_MATCHES, c.user)) == 1


@pytest.mark.parametrize('purpose', ['request', 'advance'])
def test_identity_merge_must_not_erase_real_request_or_advance_purpose(payables, purpose):
    from test_procurement_payment_peer import actual_advance
    from hive.enterprise.procurement_finance_contract import PAYMENT_IDENTITIES_CORRECTED
    c = payables; payable = c.debts[0]
    if purpose == 'advance':
        identifier = actual_advance(c, payable)['id']
    else:
        source = c.service.create_request(c.user, {**c.base_body(), 'account_id': c.account['id'],
            'lines': [{'payable_id': payable['id'], 'amount': '40'}]})['record']
        identifier = c.applied(source, 'request')[0]['result']['id']
    source = c.service.create_manual_payment(c.user, {**c.base_body(), 'account_id': c.account['id'],
        'amount': '40', 'paid_date': c.today.isoformat(), 'source_system': 'actual-purpose-original',
        'source_reference': c.base_body()['idempotency_key'], purpose + '_id': identifier,
        'distinct_payment_reason': '实际原件明确的原申请或原预付现金用途，不得经同笔合流暗改'})['record']
    bound = c.applied(source, 'manual')[0]['result']
    other = c.actual_payment(amount='40').result['result']
    frozen = c.facts(PAYMENT_IDENTITIES_CORRECTED)
    with pytest.raises(ConflictError):
        source = c.service.create_correction(c.user, {**c.base_body(), 'correction_type': 'payment_identity_merge',
            'target_ids': [bound['id'], other['id']], 'canonical_event_id': other['id']})['record']
        c.applied(source, 'correction')
    c.assert_frozen(frozen)
    with c.store._read_snapshot() as con:
        state = c.service.identity.state(con, c.user, bound['id'])
        assert state['id'] == bound['id'] and state[purpose + '_id'] == identifier


@pytest.mark.parametrize('purpose', ['request', 'advance'])
def test_same_real_purpose_can_merge_without_rewriting_obligations(payables, purpose):
    from test_procurement_payment_peer import actual_advance
    from hive.enterprise.procurement_finance_contract import ADVANCE_TRANSFERS, PAYMENT_PRINCIPAL_BASES
    c = payables; payable = c.debts[0]
    if purpose == 'advance':
        identifier = actual_advance(c, payable)['id']
    else:
        source = c.service.create_request(c.user, {**c.base_body(), 'account_id': c.account['id'],
            'lines': [{'payable_id': payable['id'], 'amount': '40'}]})['record']
        identifier = c.applied(source, 'request')[0]['result']['id']
    cash = []
    for _ in range(2):
        source = c.service.create_manual_payment(c.user, {**c.base_body(), 'account_id': c.account['id'],
            'amount': '40', 'paid_date': c.today.isoformat(), 'source_system': 'actual-same-purpose-original',
            'source_reference': c.base_body()['idempotency_key'], purpose + '_id': identifier,
            'distinct_payment_reason': '独立原件后续核实同一实际现金且原用途完全一致'})['record']
        cash.append(c.applied(source, 'manual')[0]['result'])
    obligations = c.facts(PAYMENT_REQUESTS, ADVANCE_TRANSFERS, PAYMENT_PRINCIPAL_BASES)
    source = c.service.create_correction(c.user, {**c.base_body(), 'correction_type': 'payment_identity_merge',
        'target_ids': [p['id'] for p in cash], 'canonical_event_id': cash[0]['id']})['record']
    c.applied(source, 'correction')
    c.assert_frozen(obligations)
    with c.store._read_snapshot() as con:
        for event in cash:
            state = c.service.identity.state(con, c.user, event['id'])
            assert state['id'] == cash[0]['id'] and state[purpose + '_id'] == identifier
            assert state['amount'] == state['available_amount'] == '40'


@pytest.mark.parametrize('purpose', ['request', 'advance'])
def test_alias_and_linked_source_cannot_claim_a_conflicting_purpose(payables, purpose):
    from test_procurement_payment_peer import actual_advance
    from hive.enterprise.procurement_finance_contract import PAYMENT_EVENTS, PAYMENT_PRINCIPAL_BASES, PAYMENT_ALIASES
    c = payables; payable = c.debts[0]
    if purpose == 'advance':
        identifier = actual_advance(c, payable)['id']
    else:
        source = c.service.create_request(c.user, {**c.base_body(), 'account_id': c.account['id'],
            'lines': [{'payable_id': payable['id'], 'amount': '40'}]})['record']
        identifier = c.applied(source, 'request')[0]['result']['id']
    reference = c.base_body()['idempotency_key']
    source = c.service.create_manual_payment(c.user, {**c.base_body(), 'account_id': c.account['id'],
        'amount': '40', 'paid_date': c.today.isoformat(), 'source_system': 'actual-alias-purpose-original',
        'source_reference': reference, purpose + '_id': identifier,
        'distinct_payment_reason': '实际原件明确的原用途，不得在别名声明中擦除'})['record']
    bound = c.applied(source, 'manual')[0]['result']
    frozen = c.facts(PAYMENT_EVENTS, PAYMENT_PRINCIPAL_BASES, PAYMENT_ALIASES)
    for same_alias in [True, False]:
        with pytest.raises(ConflictError):
            source = c.service.create_manual_payment(c.user, {**c.base_body(), 'account_id': c.account['id'],
                'amount': '40', 'paid_date': c.today.isoformat(), 'source_system': 'actual-alias-purpose-original',
                'source_reference': reference if same_alias else c.base_body()['idempotency_key'],
                'linked_event_id': None if same_alias else bound['id'],
                'distinct_payment_reason': '未声明原用途的别名应拒绝，不应暗改实际用途'})['record']
            c.applied(source, 'manual')
    c.assert_frozen(frozen)
