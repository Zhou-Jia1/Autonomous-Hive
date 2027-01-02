"""Independent counterexamples using actual approved payment services only."""
import uuid

import pytest
from test_procurement_payables import payables as payable_fixture
from test_procurement_payables import invoices, lots, sourcing, operations, project_cost, decimal_case, decimal_pg_url

from hive.store import AccessError, ConflictError
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement_finance_contract import PAYMENT_IDENTITIES_CORRECTED, PAYMENT_MATCHES, RESERVATION_RELEASES
from hive.enterprise.procurement_finance_contract import CASES, PAYABLES

payables = payable_fixture


def key():
    return uuid.uuid4().hex


def actual_advance(c, payable, amount='100'):
    source = c.service.create_advance(c.user, {**c.base_body(), 'purchase_id': payable['purchase_id'],
        'allocation_id': payable['allocation_id'], 'buyer_id': c.buyer['id'], 'supplier_profile_id': c.supplier['id'],
        'account_id': c.account['id'], 'amount': amount, 'currency': 'CNY', 'due_date': c.today.isoformat(),
        'order_kind': 'allocated', 'issue_id': c.order['id'],
        'terms_evidence': '独立审查真实原订单允许预付，明确原采购和资金份额'})['record']
    return c.applied(source, 'advance')[0]['result']


def test_unexecuted_advance_conversion_cannot_duplicate_existing_payment_reservation(payables):
    c = payables; payable = c.debts[0]
    source = c.service.create_request(c.user, c.request_body())['record']
    c.applied(source, 'request')
    advance = actual_advance(c, payable)
    try:
        source = c.service.create_advance_transfer(c.user, {**c.base_body(), 'advance_id': advance['id'],
            'payable_id': payable['id'], 'amount': '82.5'})['record']
        c.applied(source, 'advance_transfer')
    except ConflictError:
        pass
    with c.store._read_snapshot() as con:
        state = c.service.payable_state(con, c.user, payable['id'])
    assert state['reserved_amount'] == '82.5', {
        'debt': state['debt_amount'], 'open': state['open_amount'], 'reserved': state['reserved_amount'],
        'reason': 'Conversion must not add another reservation to a fully reserved real payable.'}


def test_actual_advance_cash_cannot_bypass_purpose_through_ordinary_settlement(payables):
    c = payables; original, other = c.debts
    assert original['purchase_id'] != other['purchase_id'] and original['allocation_id'] != other['allocation_id']
    advance = actual_advance(c, original)
    source = c.service.create_manual_payment(c.user, {**c.base_body(), 'account_id': c.account['id'],
        'amount': '82.5', 'paid_date': c.today.isoformat(), 'source_system': 'independent-advance-original',
        'source_reference': key(), 'advance_id': advance['id'],
        'distinct_payment_reason': '真实原预付款凭据，只能归属此原采购及资金份额'})['record']
    cash = c.applied(source, 'manual')[0]['result']
    with pytest.raises((ValueError, ConflictError)):
        source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
            'lines': [{'key': 'wrong-root', 'payable_id': other['id'], 'amount': '82.5'}]})['record']
        c.applied(source, 'settlement')


def test_unassigned_cash_cannot_consume_debt_already_reserved_by_another_request(payables):
    c = payables
    source = c.service.create_request(c.user, c.request_body())['record']
    c.applied(source, 'request')
    cash = c.actual_payment(amount='82.5').result['result']
    with pytest.raises((ValueError, ConflictError)):
        source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
            'lines': [{'key': 'without-original-request', 'payable_id': c.debts[0]['id'], 'amount': '82.5'}]})['record']
        c.applied(source, 'settlement')


def test_same_reservation_split_claims_above_its_amount_are_rejected_atomically(payables):
    c = payables; payable = c.debts[0]
    source = c.service.create_request(c.user, {**c.base_body(), 'account_id': c.account['id'],
        'lines': [{'payable_id': payable['id'], 'amount': '40'}]})['record']
    request = c.applied(source, 'request')[0]['result']
    cash = c.actual_payment(request_id=request['id'], amount='60').result['result']
    before = c.facts(PAYMENT_MATCHES, RESERVATION_RELEASES)
    with pytest.raises((ValueError, ConflictError)):
        source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
            'lines': [{'key': str(i), 'payable_id': payable['id'], 'amount': '30', 'request_id': request['id']}
                      for i in range(2)]})['record']
        c.applied(source, 'settlement')
    c.assert_frozen(before)


def test_split_settlement_lines_cannot_overconsume_one_real_installment(payables):
    c = payables; payable = c.debts[0]
    source = c.service.create_schedule(c.user, {**c.base_body(), 'payable_id': payable['id'], 'expected_epoch': 0,
        'installments': [{'key': key_name, 'amount': amount, 'due_date': c.today.isoformat(),
            'basis_type': 'fixed_date', 'basis_date': c.today.isoformat(), 'basis_reason': '真实合同明确两期金额'}
            for key_name, amount in [('first', '40'), ('second', '42.5')]]})['record']
    schedule = c.applied(source, 'schedule')[0]['result']
    cash = c.actual_payment(amount='60').result['result']
    with pytest.raises((ValueError, ConflictError)):
        source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
            'lines': [{'key': str(i), 'payable_id': payable['id'], 'amount': '30',
                'schedule_id': schedule['id'], 'installment_key': 'first'} for i in range(2)]})['record']
        c.applied(source, 'settlement')


def test_fixed_request_installment_cannot_be_changed_by_cash_match(payables):
    c = payables; payable = c.debts[0]
    source = c.service.create_schedule(c.user, {**c.base_body(), 'payable_id': payable['id'], 'expected_epoch': 0,
        'installments': [{'key': key_name, 'amount': amount, 'due_date': c.today.isoformat(),
            'basis_type': 'fixed_date', 'basis_date': c.today.isoformat(), 'basis_reason': '真实合同明确首期与尾款'}
            for key_name, amount in [('first', '40'), ('second', '42.5')]]})['record']
    schedule = c.applied(source, 'schedule')[0]['result']
    source = c.service.create_request(c.user, {**c.base_body(), 'account_id': c.account['id'],
        'lines': [{'payable_id': payable['id'], 'amount': '40',
            'schedule_id': schedule['id'], 'installment_key': 'first'}]})['record']
    request = c.applied(source, 'request')[0]['result']
    cash = c.actual_payment(request_id=request['id'], amount='40').result['result']
    with pytest.raises((ValueError, ConflictError)):
        source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
            'lines': [{'key': 'different-purpose', 'payable_id': payable['id'], 'amount': '40',
                'request_id': request['id'], 'schedule_id': schedule['id'], 'installment_key': 'second'}]})['record']
        c.applied(source, 'settlement')


def test_canonical_cash_merge_keeps_its_approved_correction_original_acl(payables):
    c = payables
    first = c.actual_payment(amount='82.5').result['result']
    second = c.actual_payment(amount='82.5').result['result']
    project = c.project()
    with c.store._read_snapshot() as con:
        schema = c.records._schema(con, c.user, 'payment_identity_correction_source')
    c.records.revise_schema(c.user, 'payment_identity_correction_source', {'version': schema['version'],
        'fields': [*schema['fields'], {'key': 'inspection_project', 'label': '原同笔核验项目',
            'type': 'string', 'required': True, 'reference_key': 'project'}]})
    source = c.service.create_correction(c.user, {**c.base_body(), 'correction_type': 'payment_identity_merge',
        'target_ids': [first['id'], second['id']], 'canonical_event_id': first['id'],
        'extra_values': {'inspection_project': project['id']}})['record']
    correction = c.applied(source, 'correction')[0]['result']
    AccessPolicy(c.store).save(c.user, 'project', {'version': 0, 'fields': {'scope': {'read': []}}})
    with c.store._read_snapshot() as con:
        with pytest.raises(AccessError):
            c.service.base.context(con, c.user, fact_refs=[(PAYMENT_IDENTITIES_CORRECTED, correction['id'])])
        with pytest.raises(AccessError):
            c.service.identity.state(con, c.user, second['id'])


def test_shared_correction_source_types_each_keep_public_summary_usable(payables):
    c = payables
    match = c.matched.result['matches'][0]
    invoice_source = c.c.service.create_correction(c.user, {'match_id': match['id'], 'expected_epoch': 0,
        'mode': 'release', 'quantity': match['quantity'], 'net_amount': match['net_amount'], 'tax_amount': match['tax_amount'],
        'reason': '真实发票匹配货币更正公共面板派发核验', 'idempotency_key': key()})['record']
    invoice_source, _ = c.approve_source(invoice_source)
    source = c.service.create_request(c.user, c.request_body())['record']
    request = c.applied(source, 'request')[0]['result']
    payment_source = c.service.create_correction(c.user, {**c.base_body(), 'correction_type': 'reservation_release',
        'target_ids': [request['id']]})['record']
    payment_source, _ = c.approve_source(payment_source)
    observation_source = c.service.create_execution_observation(c.user, {**c.base_body(),
        'request_id': request['id'], 'state': 'outcome_unknown'})['record']
    observation_source, _ = c.approve_source(observation_source)
    client = c.api(c.user)
    for source, action in [(invoice_source, 'invoice_correction_apply'),
                           (payment_source, 'payment_correction_apply'),
                           (observation_source, 'execution_observation_apply')]:
        response = client.get('/api/enterprise/procurement-settlement/summary', params={'anchor': source['id']})
        assert response.status_code == 200, response.text
        assert action in response.json()['actions']


def test_worker_admin_pass_does_not_create_cases_for_another_disabled_owner(invoices):
    from datetime import timedelta
    from hive.auth import Auth
    from hive.enterprise.procurement_payables import ProcurementPayableService
    from hive.runtime import _ProcurementSettlementMaintenance
    c = invoices
    service = ProcurementPayableService(c.store, c.materials)
    def owned_payable(actor):
        purchase = next(p for p in c.s.originals if p['owner_id'] == actor.user_id)
        body = c.invoice_body(lines=[{'key': 'own', 'kind': 'goods', 'description': '本责任人的真实设备发票',
            'quantity': '1', 'unit': '台', 'net_amount': '37.5', 'tax_amount': '3.75', 'gross_amount': '41.25'}])
        body['anchor_id'] = purchase['id']
        source = c.service.create_invoice(actor, body)['record']; source, material = c.approve_source(source)
        invoice = c.service.register_invoice(actor, source['id'], {'version': source['version'],
            'material_id': material['id'], 'idempotency_key': key()})['invoice']
        line = next(row for row in c.order['lines'] if row['purchase_id'] == purchase['id'])
        posting = next(row for row in c.posted['postings'] if row['purchase_id'] == purchase['id'])
        binding = next(row for row in c.posted['bindings'] if row['posting_id'] == posting['id'])
        row = c.match_body(invoice)['lines'][0]
        row['order_ref'] = {'kind': 'allocated', 'order_id': c.order['order_id'],
            'issue_id': c.order['id'], 'order_line_id': line['id']}
        row['receipt_ref'] = {'posting_id': posting['id'], 'binding_id': binding['id']}
        source = c.service.create_match(actor, {'invoice_id': invoice['id'], 'expected_invoice_epoch': 0,
            'origin_versions': {purchase['id']: c.current(purchase)['version']}, 'lines': [row],
            'reason': '以本责任人身份真实匹配原票单货并确认本地债务', 'idempotency_key': key()})['record']
        source, material = c.approve_source(source)
        return purchase, c.service.apply_match(actor, source['id'], {'version': source['version'],
            'material_id': material['id'], 'origin_versions': {purchase['id']: c.current(purchase)['version']},
            'idempotency_key': key()})['payables'][0]
    owned_payable(c.user)
    purchase, payable = owned_payable(c.member)
    source = service.create_schedule(c.member, {'anchor_id': purchase['id'], 'version': c.current(purchase)['version'],
        'payable_id': payable['id'], 'expected_epoch': 0, 'installments': [{'key': 'overdue', 'amount': '41.25',
            'due_date': (c.today - timedelta(days=1)).isoformat(), 'basis_type': 'fixed_date',
            'basis_date': c.today.isoformat(), 'basis_reason': '真实本地合同的已到期条款'}],
        'reason': '按原责任人真实批准分期，不作团队责任转交', 'idempotency_key': key()})['record']
    source, material = c.approve_source(source)
    service.apply(c.member, source['id'], {'version': source['version'], 'material_id': material['id'],
        'idempotency_key': key()}, 'schedule')
    Auth(c.store).set_member_status(c.user, c.member.user_id, {'version': 0, 'enabled': False,
        'reason': '正常暂停第二原责任人，未转交其任何财务来源'})
    result = _ProcurementSettlementMaintenance(c.store).tick()
    assert not c.store.list(CASES, c.user), {'maintenance': result,
        'reason': 'The active administrator pass must not maintain the disabled second owner by proxy.'}


def test_worker_uses_current_source_owner_after_normal_team_finance_handover(payables):
    from datetime import timedelta
    from hive.enterprise.lifecycle import LifecycleService
    from hive.enterprise.records import RECORDS
    from hive.runtime import _ProcurementSettlementMaintenance
    c = payables; payable = c.debts[0]
    source = c.service.create_schedule(c.user, {**c.base_body(), 'payable_id': payable['id'], 'expected_epoch': 0,
        'installments': [{'key': 'overdue', 'amount': payable['amount'],
            'due_date': (c.today - timedelta(days=1)).isoformat(), 'basis_type': 'fixed_date',
            'basis_date': c.today.isoformat(), 'basis_reason': '真实合同明确到期日'}]})['record']
    c.applied(source, 'schedule')
    match_source = c.current({'id': payable['source_id']})
    assert match_source['scope'] == 'team' and match_source['owner_id'] == c.user.user_id
    LifecycleService(c.store).handover(c.user, {'source_user_id': c.user.user_id,
        'target_user_id': c.member.user_id,
        'records': [{'record_id': match_source['id'], 'version': match_source['version']}],
        'reason': '正常团队财务责任交接，原发票匹配与应付事实不改写', 'idempotency_key': key()})
    assert c.store.get(RECORDS, match_source['id'], c.user)['owner_id'] == c.member.user_id
    with c.store._read_snapshot() as con:
        assert all(con.execute('SELECT owner_id FROM documents WHERE kind=? AND tenant_id=? AND id=?',
            (PAYABLES, c.user.tenant_id, p['id'])).fetchone()['owner_id'] == c.user.user_id for p in c.debts)
    result = _ProcurementSettlementMaintenance(c.store).tick()
    cases = [r for r in c.store.list(CASES, c.user) if r['payable_id'] == payable['id']]
    assert len(cases) == 1, result
    assert cases[0]['actor_id'] == cases[0]['responsible_user_id'] == c.member.user_id, {
        'maintenance': result, 'reason': 'After audited handover, current source responsibility drives maintenance.'}
