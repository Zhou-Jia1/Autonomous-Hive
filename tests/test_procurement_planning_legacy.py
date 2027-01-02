"""Real ordering-to-cost continuity must survive the new procurement domains."""
import pytest
from test_procurement_sourcing import sourcing as sourcing_fixture
from test_procurement_sourcing import operations, project_cost, decimal_case, decimal_pg_url

sourcing = sourcing_fixture

from hive.enterprise.procurement import POSTINGS
from hive.enterprise.records import current_user
from hive.store import ConflictError


def test_project_can_post_new_actual_cost_after_the_local_order_was_issued(sourcing):
    c = sourcing
    old = c.setup(project=True)
    order = c.ready(old)
    c.issue(old, order)
    expense, material = c.create('expense', {
        'category': '订单后实际费用', 'amount': '20', 'currency': 'CNY',
        'expense_date': c.today.isoformat(), 'purpose': '订单发行后按原验收登记实际成本',
    }, material=True)
    result, _ = c.post(old.p, expense, material, old.baseline, receipt=old.received.source)
    assert result['entry']['amount'] == '20'
    assert c.cost_service.summary(c.user, old.p['id'])['totals']['actual_cost'] == '320'


def test_connection_bound_receipt_kernel_rolls_back_both_origins_when_later_line_exceeds_quantity(sourcing):
    c = sourcing
    first, second = c.setup(), c.setup()
    receipts = []
    for old, accepted in [(first, 1), (second, 5)]:
        receipts.append(c.create('purchase_receipt', {
            'request_id': old.purchase['id'], 'accepted_quantity': accepted,
            'rejected_quantity': 0, 'received_date': c.today.isoformat(),
            'evidence': '两个原需求分行实际验收，第二行超出四台余量',
        })[0])
    before = c.facts(POSTINGS)
    ids = {old.purchase['id'] for old in [first, second]} | {row['id'] for row in receipts}
    with pytest.raises(ConflictError):
        with c.store._transaction() as connection:
            user = current_user(c.store, connection, c.user)
            context = set(ids)
            for old in [first, second]:
                context.update(c.procurement._effects().operation_reference_ids(connection, user, old.purchase['id']))
            locked = c.procurement._locked_records(connection, user, context, receipts[0]['id'], ids)
            for old, receipt in zip([first, second], receipts):
                c.procurement._post_receipt_locked(connection, user, locked[receipt['id']],
                    locked[old.purchase['id']], locked_records=locked)
    c.assert_frozen(before)
    assert all(not c.current(row).get('domain_locks', {}).get('receipt_posting') for row in receipts)
