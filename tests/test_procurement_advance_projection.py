"""Actual advance remainder/history, never a guessed share of scope A."""
import pytest
from test_procurement_payables import payables as payable_fixture
from test_procurement_payables import invoices, lots, sourcing, operations, project_cost, decimal_case, decimal_pg_url
from test_procurement_payment_peer import actual_advance

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement_finance_contract import ADVANCES, ADVANCE_TRANSFERS, COMMANDS, PAYMENT_REQUESTS
from hive.enterprise.records import RECORDS, HISTORY
from hive.store import AccessError

payables = payable_fixture


def test_real_partial_then_full_transfer_projects_exact_remainder_without_read_writes(payables):
    c = payables; payable = c.debts[0]
    advance = actual_advance(c, payable, '82.5')
    def state():
        return next(r for r in c.service.summary(c.user, c.anchor['id'])['advances'] if r['id'] == advance['id'])
    original = state()
    assert (original['original_amount'], original['transferred_amount'], original['remaining_amount']) == ('82.5', '0', '82.5')
    assert original['transfers'] == []
    for amount, total, remaining in [('40', '40', '42.5'), ('42.5', '82.5', '0')]:
        source = c.service.create_advance_transfer(c.user, {**c.base_body(), 'advance_id': advance['id'],
            'payable_id': payable['id'], 'amount': amount})['record']
        c.applied(source, 'advance_transfer')
        before = c.facts(ADVANCES, ADVANCE_TRANSFERS, COMMANDS, PAYMENT_REQUESTS, RECORDS, HISTORY)
        projected = state()
        assert projected['transferred_amount'] == total and projected['remaining_amount'] == remaining
        assert all(r['converted_request_id'] and r['source_id'] and r['payable_id'] == payable['id']
                   and r['payment_event_id'] is None and r['settlement_line_id'] is None for r in projected['transfers'])
        c.assert_frozen(before)
    assert projected['transfer_status'] == 'fully_transferred_local' and len(projected['transfers']) == 2
    assert projected['bank_status'] == projected['accounting_status'] == 'not_connected'


def test_advance_projection_keeps_real_approved_typed_reference_authority(payables):
    c = payables; payable = c.debts[0]; project = c.project()
    with c.store._read_snapshot() as con:
        schema = c.records._schema(con, c.user, 'purchase_advance_source')
    c.records.revise_schema(c.user, 'purchase_advance_source', {'version': schema['version'],
        'fields': [*schema['fields'], {'key': 'inspection_project', 'label': '实际预付核对项目',
            'type': 'string', 'reference_key': 'project', 'required': True}]})
    source = c.service.create_advance(c.user, {**c.base_body(), 'purchase_id': payable['purchase_id'],
        'allocation_id': payable['allocation_id'], 'buyer_id': c.buyer['id'], 'supplier_profile_id': c.supplier['id'],
        'account_id': c.account['id'], 'amount': '40', 'currency': 'CNY', 'due_date': c.today.isoformat(),
        'order_kind': 'allocated', 'issue_id': c.order['id'], 'terms_evidence': '真实原订单和独立项目依据人工核验',
        'extra_values': {'inspection_project': project['id']}})['record']
    advance = c.applied(source, 'advance')[0]['result']
    policy = AccessPolicy(c.store).save(c.user, 'project', {'version': 0, 'fields': {'scope': {'read': []}}})
    with c.store._read_snapshot() as con:
        with pytest.raises(AccessError): c.service.advance_state(con, c.user, advance['id'])
    AccessPolicy(c.store).save(c.user, 'project', {'version': policy['version'], 'fields': {}})
    with c.store._read_snapshot() as con:
        assert c.service.advance_state(con, c.user, advance['id'])['remaining_amount'] == '40'
