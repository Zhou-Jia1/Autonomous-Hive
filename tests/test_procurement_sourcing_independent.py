"""Independent integration probes for sourcing's existing business boundaries.

Each purchase, quotation, material and approval is executed by the normal
services on SQLite and an actual isolated PostgreSQL schema. Deliberate file
corruption is explicitly an integrity probe, not a seeded business success.
"""
from copy import deepcopy

import pytest
from test_procurement_sourcing import (
    decimal_case, decimal_pg_url, operations, project_cost, sourcing,
)

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement import POSTINGS, RESERVATIONS
from hive.enterprise.project_cost import COSTS
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError


def test_read_only_supplier_quote_and_funding_permissions_do_not_require_domain_writes_to_issue(sourcing):
    c = sourcing
    old = c.setup(project=True)
    order = c.ready(old)
    policy = AccessPolicy(c.store)
    for key in ('supplier', 'supplier_quote', 'budget_plan', 'project_baseline', 'expense'):
        policy.save(c.user, key, {'version': 0, 'actions': {'domain': []}})
    originals = c.facts(POSTINGS, RESERVATIONS, COSTS)
    issued = c.issue(old, order)[0]['order']
    assert issued['quantity'] == '10' and issued['total_amount'] == '460'
    c.assert_frozen(originals)
    for row in order.quotes:
        for source in (row.source, row.supplier):
            # Lock metadata protects the approved record without expanding the
            # issuer's grants or rewriting that supplier's business values.
            assert c.current(source)['values'] == source['values']
            with pytest.raises(ConflictError):
                c.records.archive(c.user, source['id'], c.current(source)['version'])


def test_unselected_private_candidate_does_not_poison_an_issued_orders_readability(sourcing):
    c = sourcing
    old = c.setup()
    chosen = c.ready(old)
    first = c.issue(old, chosen)[0]['order']
    extra = c.quote(old)
    # A later unrelated quotation's supplier becomes private. It was never
    # included in the selected comparison or any immutable order edition.
    c.store.update(RECORDS, extra.supplier['id'], c.user, {'scope': 'private'})
    result = c.sourcing.summary(c.member, old.purchase['id'])
    assert result['current_order']['id'] == first['id']
    assert extra.source['id'] not in {q['id'] for q in result['quotes']}


def test_expense_physical_integrity_is_checked_before_a_project_order_is_issued(sourcing):
    c = sourcing
    old = c.setup(project=True)
    order = c.ready(old)
    frozen = c.facts(RESERVATIONS, COSTS)
    _, path = c.materials.download(c.user, old.material['id'])
    path.write_bytes(b'changed physical accounting original')
    with pytest.raises((ValueError, ConflictError)):
        c.issue(old, order)
    c.assert_frozen(frozen)
    from hive.enterprise.procurement_sourcing import ISSUES
    assert c.store.list(ISSUES, c.user) == []


def test_original_quote_corruption_closes_the_existing_order_and_original_recovery(sourcing):
    c = sourcing
    old = c.setup()
    order = c.ready(old)
    issued, body = c.issue(old, order)
    from hive.enterprise.procurement_sourcing import ISSUES
    immutable = deepcopy(c.store.list(ISSUES, c.user))
    _, path = c.materials.download(c.user, order.quotes[0].material['id'])
    path.write_bytes(b'altered supplier quotation after local order issuance')
    for read in (
        lambda: c.sourcing.summary(c.user, old.purchase['id']),
        lambda: c.sourcing.command_status(c.user, order.source['id'], 'order_issue', body['idempotency_key']),
    ):
        with pytest.raises((ValueError, ConflictError)):
            read()
    assert c.store.list(ISSUES, c.user) == immutable
    assert immutable[0]['id'] == issued['order']['id']


def test_generic_source_and_process_recheck_hidden_funding_before_business_invalidity(sourcing):
    c = sourcing
    old = c.setup(project=True)
    order = c.ready(old)
    c.issue(old, order)
    # The file is now invalid, but inaccessible financing must still be rejected
    # before emitting business validity details from the financial closure.
    _, path = c.materials.download(c.user, order.material['id'])
    path.write_bytes(b'invalid order original')
    AccessPolicy(c.store).save(c.user, 'budget_plan', {
        'version': 0, 'fields': {'planned_amount': {'read': []}}})
    for read in (
        lambda: c.records.get(c.member, order.source['id']),
        lambda: c.records.history(c.member, order.source['id']),
        lambda: c.materials.download(c.member, order.material['id']),
        lambda: c.processes.get(c.user, c.current(order.source)['last_process_id']),
        lambda: c.sourcing.summary(c.member, old.purchase['id']),
    ):
        with pytest.raises(AccessError):
            read()


@pytest.mark.parametrize('project', [False, True])
@pytest.mark.parametrize('damaged', ['purchase_pointer', 'budget_pointer'])
def test_active_funding_ledger_without_matching_record_pointers_cannot_fund_an_order(sourcing, project, damaged):
    c = sourcing
    old = c.setup(project=project)
    order = c.ready(old)
    purchase, budget = c.current(old.purchase), c.current(old.budget)
    assert purchase['domain_locks']['budget_reservation']
    assert budget['domain_locks']['budget_reservations']
    # Deliberate partial-state corruption: normal transactions maintain all
    # pointers atomically, so a lone ledger is not proof of usable funding.
    target = purchase if damaged == 'purchase_pointer' else budget
    locks = dict(target['domain_locks'])
    if damaged == 'purchase_pointer':
        locks.pop('budget_reservation')
        c.store.update(RECORDS, target['id'], c.user, {'domain_locks': locks})
    elif project:
        # Project allocation is the actual funding envelope protocol. Its
        # budget record has project_controls, not a budget_reservations map.
        parent = next(row for row in c.store.list(RESERVATIONS, c.user)
                      if row.get('source_kind') == 'project_allocation' and row['purchase_id'] == old.p['id'])
        c.store.update(RESERVATIONS, parent['id'], c.user, {'status': 'released'})
    else:
        locks['budget_reservations'] = {}
        c.store.update(RECORDS, target['id'], c.user, {'domain_locks': locks})
    original = c.facts(RESERVATIONS, COSTS)
    with pytest.raises(ConflictError):
        c.issue(old, order)
    c.assert_frozen(original)


def test_project_funded_purchase_created_by_actual_cost_uses_parent_envelope_without_child_budget_map(sourcing):
    c = sourcing
    budget, project = c.budget('2000'), c.project()
    baseline = c.baseline(project, budget, '1000')[0]
    purchase = c.create('purchase_request', {'items': '项目内直接筹资设备', 'quantity': 10, 'unit': '台',
        'budget': '500', 'currency': 'CNY', 'reason': '按项目资金归属直接列采购承诺'})[0]
    received = c.receipt(purchase, accepted=6)
    expense, original = c.create('expense', {'category': '项目采购', 'amount': '300', 'currency': 'CNY',
        'expense_date': c.today.isoformat(), 'purpose': '实际验收后的项目采购费用'}, material=True)
    c.post(project, expense, original, baseline, receipt=received.source)
    current = c.current(purchase)
    child = next(row for row in c.store.list(RESERVATIONS, c.user)
                 if row['id'] == current['domain_locks']['budget_reservation'])
    assert child['source_kind'] == 'project_purchase' and child['parent_project_id'] == project['id']
    assert child['id'] not in c.current(budget).get('domain_locks', {}).get('budget_reservations', {})
    from types import SimpleNamespace
    old = SimpleNamespace(purchase=current)
    order = c.ready(old)
    issued = c.issue(old, order)[0]['order']
    assert issued['funding_snapshot']['parent_project_id'] == project['id']
    assert issued['funding_snapshot']['baseline_source_id'] == baseline['baseline_record_id']
