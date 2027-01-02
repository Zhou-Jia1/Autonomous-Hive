"""Real old cost kernels and financial coverage share one approved transaction."""
import uuid
from types import SimpleNamespace

import pytest
from test_procurement_invoices import invoices as invoice_fixture
from test_procurement_invoices import lots, sourcing, operations, project_cost, decimal_case, decimal_pg_url

from hive.enterprise.procurement_finance_contract import COVERAGES, COVERAGE_RELEASES, COVERAGE_RESTORES, COMMANDS
from hive.enterprise.procurement import RESERVATIONS
from hive.enterprise.procurement_economic_transitions import ProcurementEconomicTransitions
from hive.enterprise.procurement_effects import ADJUSTMENTS
from hive.enterprise.project_cost import COSTS, REVERSALS
from hive.enterprise.records import HISTORY, RECORDS
from hive.store import ConflictError

invoices = invoice_fixture


def key(): return uuid.uuid4().hex


@pytest.fixture
def economics(invoices):
    c = invoices
    purchase = c.s.originals[0]
    reservation = c.store.get(RESERVATIONS, c.current(purchase)['domain_locks']['budget_reservation'], c.user)
    budget = c.current({'id': reservation['budget_record_id']})
    project = c.project(); baseline = c.baseline(project, budget, '1000', absorb=[purchase['id']])[0]
    expense, material = c.create('expense', {'category': '真实设备费用', 'amount': '120', 'currency': 'CNY',
        'expense_date': c.today.isoformat(), 'purpose': '明确原设备成本和原采购归属'}, material=True)
    receipt = next(r for r in c.posted['receipts'] if r['values']['request_id'] == purchase['id'])
    cost = c.post(project, expense, material, baseline, receipt=receipt)[0]['entry']
    registered = c.registered(); body = c.match_body(registered.result['invoice'])
    selected = next(row for row in body['lines'] if next(line for line in c.order['lines']
        if line['id'] == row['order_ref']['order_line_id'])['purchase_id'] == purchase['id'])
    body['coverage_grants'] = [{'cost_entry_id': cost['id'], 'payable_key': selected['key'],
        'debt_component_id': 'net', 'amount': '75', 'economic_slice_key': 'actual-original-device-cost'}]
    source = c.service.create_match(c.user, body)['record']; source, original = c.approve_source(source)
    matched = c.service.apply_match(c.user, source['id'], {'version': source['version'], 'material_id': original['id'],
        'origin_versions': {p['id']: c.current(p)['version'] for p in c.s.originals}, 'idempotency_key': key()})
    edge = c.store.list(COVERAGES, c.user)[0]
    coordinator = ProcurementEconomicTransitions(c.store, c.materials)
    posting = next(r for r in c.posted['postings'] if r['receipt_id'] == receipt['id'])
    old = SimpleNamespace(purchase=purchase, p=project, cost=cost,
                          received=SimpleNamespace(source=receipt, posting=posting))

    def transition(operation):
        if operation == 'cost_reverse':
            target = cost['id']; amount = '75'
            kernel = {'version': c.current(project)['version'], 'reason': '按真实批准资料整笔冲销成本', 'idempotency_key': key()}
        else:
            returned = c.create_return(old, '1')
            credit = c.credit(old, returned, '60', approved=False)
            credit.source = c.approve(c.current(credit.source))
            target = credit.source['id']; amount = '15'
            kernel = {'version': c.current(credit.source)['version'], 'project_version': c.current(project)['version'],
                'purchase_version': c.current(purchase)['version'], 'material_id': credit.material['id'],
                'evidence': '明确真实原成本贷项60，不按退回比例推金额', 'idempotency_key': key()}
        before = c.facts(ADJUSTMENTS, REVERSALS, COVERAGE_RELEASES, RECORDS, HISTORY)
        with pytest.raises(ConflictError, match='覆盖'):
            if operation == 'cost_reverse': coordinator.costs.reverse(c.user, target, kernel)
            else: coordinator.operations.apply_cost_adjustment(c.user, target, kernel)
        c.assert_frozen(before)
        source = coordinator.create(c.user, {'anchor_id': purchase['id'], 'operation': operation,
            'target_id': target, 'kernel_request': kernel,
            'coverage_changes': [{'action': 'release', 'coverage_id': edge['id'], 'amount': amount}],
            'reason': '同一批准候选明确变动实际成本与对应经济覆盖，保留发票债务', 'idempotency_key': key()})['record']
        source, material = c.approve_source(source)
        request = {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()}
        return source, request
    return SimpleNamespace(**locals())


@pytest.mark.parametrize('operation,net', [('cost_credit', '60'), ('cost_reverse', '0')])
def test_real_cost_change_and_explicit_overlap_release_commit_and_recover_once(economics, operation, net):
    e = economics
    source, request = e.transition(operation)
    result = e.coordinator.apply(e.c.user, source['id'], request)
    scope = next(r for r in result['financial_floor']['scopes'] if r['allocation_id'] == e.edge['allocation_id'])
    assert scope['C'] == net and scope['D'] == '82.5' and scope['F'] == '82.5'
    replay = e.coordinator.apply(e.c.user, source['id'], request)
    assert replay['replayed'] and replay['result']['id'] == result['result']['id']
    assert len(e.c.store.list(COVERAGE_RELEASES, e.c.user)) == 1
    if operation == 'cost_credit':
        release = e.c.store.list(COVERAGE_RELEASES, e.c.user)[0]
        restored = _restore_credit(e, result, [{'action': 'restore', 'release_id': release['id'], 'amount': '15'}])
        scope = next(r for r in restored['result']['financial_floor']['scopes'] if r['allocation_id'] == e.edge['allocation_id'])
        assert (scope['C'], scope['D'], scope['X'], scope['F']) == ('120', '82.5', '75', '127.5')
        assert len(e.c.store.list(COVERAGE_RESTORES, e.c.user)) == 1
        # A newly named apply request cannot spend the same approved intent twice.
        source = e.coordinator.create(e.c.user, {'anchor_id': e.purchase['id'], 'operation': 'coverage_only',
            'target_id': e.edge['id'], 'coverage_changes': [{'action': 'release', 'coverage_id': e.edge['id'], 'amount': '1'}],
            'reason': '明确释放一次覆盖，禁止换key再次生效', 'idempotency_key': key()})['record']
        source, material = e.c.approve_source(source)
        request = {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()}
        e.coordinator.apply(e.c.user, source['id'], request)
        before = e.c.facts(COVERAGE_RELEASES, COVERAGE_RESTORES, COMMANDS, RECORDS, HISTORY)
        with pytest.raises(ConflictError, match='已生效'):
            e.coordinator.apply(e.c.user, source['id'], {**request, 'version': e.c.current(source)['version'], 'idempotency_key': key()})
        e.c.assert_frozen(before)


def _restore_credit(e, credited, changes):
    adjustment = credited['operation_result']['adjustment']
    source = e.coordinator.create(e.c.user, {'anchor_id': e.purchase['id'], 'operation': 'cost_credit_reverse',
        'target_id': adjustment['id'], 'kernel_request': {'version': e.c.current(e.project)['version'],
            'purchase_version': e.c.current(e.purchase)['version'], 'reason': '实际批准撤销原成本贷项', 'idempotency_key': key()},
        'coverage_changes': changes, 'reason': '原成本贷项撤销与明确覆盖变动共同核验', 'idempotency_key': key()})['record']
    source, material = e.c.approve_source(source)
    request = {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()}
    with e.c.store._read_snapshot() as connection:
        assert e.coordinator.source_actions(connection, e.c.user, source)['actions']['economic_transition_apply']
    result = e.coordinator.apply(e.c.user, source['id'], request)
    assert e.coordinator.apply(e.c.user, source['id'], request)['result']['id'] == result['result']['id']
    assert e.c.current(source)['domain_locks']['procurement_settlement']
    return {'source': source, 'result': result}


def test_uncovered_cost_credit_restoration_uses_old_fact_pointer_and_protects_financial_source(economics):
    e = economics
    source, request = e.transition('cost_credit')
    credited = e.coordinator.apply(e.c.user, source['id'], request)
    restored = _restore_credit(e, credited, [])
    scope = next(r for r in restored['result']['financial_floor']['scopes'] if r['allocation_id'] == e.edge['allocation_id'])
    assert (scope['C'], scope['D'], scope['X'], scope['F']) == ('120', '82.5', '60', '142.5')
    assert not e.c.store.list(COVERAGE_RESTORES, e.c.user)


def test_failure_after_actual_credit_and_coverage_write_rolls_back_every_effect(economics, monkeypatch):
    e = economics
    source, request = e.transition('cost_credit')
    before = e.c.facts(ADJUSTMENTS, COVERAGE_RELEASES, COMMANDS, RECORDS, HISTORY)
    commit = e.coordinator.floor.commit_coverage_changes_locked
    def fail_after_real_writes(*args, **kwargs):
        result = commit(*args, **kwargs)
        assert result
        raise RuntimeError('injected after real cost and coverage writes')
    monkeypatch.setattr(e.coordinator.floor, 'commit_coverage_changes_locked', fail_after_real_writes)
    with pytest.raises(RuntimeError, match='after real cost'):
        e.coordinator.apply(e.c.user, source['id'], request)
    e.c.assert_frozen(before)
    monkeypatch.setattr(e.coordinator.floor, 'commit_coverage_changes_locked', commit)
    assert not e.coordinator.apply(e.c.user, source['id'], request)['replayed']


def test_existing_allocation_release_cannot_reduce_cap_below_debt_cost_floor(economics):
    e = economics
    origins = e.c.s.originals
    request = {'version': e.c.current(origins[0])['version'], 'origins': [{
        'purchase_id': p['id'], 'version': e.c.current(p)['version'], 'expected_epoch': 1,
        'retained_amount': '0', 'retained_reason': ''} for p in origins], 'lots': [], 'lines': [],
        'releases': [{'allocation_id': line['allocation_id'], 'quantity': '2',
            'amount': '80' if line['purchase_id'] == e.purchase['id'] else '0',
            'close_order_id': e.c.order['order_id']} for line in e.c.order['lines']],
        'reason': '显式关闭全部尚未交付覆盖，但不能释放仍有真实债务的资金', 'idempotency_key': key()}
    before = e.c.facts(RECORDS, HISTORY, COVERAGES, COVERAGE_RELEASES)
    with pytest.raises(ConflictError, match='金融下限'):
        e.c.planning.create_plan(e.c.user, request)
    e.c.assert_frozen(before)
