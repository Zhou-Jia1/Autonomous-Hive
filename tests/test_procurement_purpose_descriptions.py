"""Authorized business descriptions distinguish real consumption and remain frozen in approval."""
import json
from datetime import timedelta

import pytest
from test_procurement_purpose_corrections import (  # noqa: F401 - real fixture chain.
    decimal_case,
    decimal_pg_url,
    invoices,
    key,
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

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement_finance_contract import PAYMENT_RESERVATIONS
from hive.store import AccessError

purpose = purpose_fixture


def test_four_same_source_consumptions_have_real_invoice_order_and_recording_context(purpose):
    c = purpose
    p = c.debts[0]
    source = c.service.create_request(c.user, {**c.base_body(), 'account_id': c.account['id'],
        'lines': [{'payable_id': p['id'], 'amount': '82.5'}]})['record']
    request = c.applied(source, 'request')[0]['result']
    cash = c.actual_payment(request_id=request['id'], amount='82.5').result['result']
    lines = []
    for index, amount in enumerate(['15', '15', '15', '37.5']):
        source = c.service.create_settlement(c.user, {**c.base_body(),
            'reason': f'原用途实际凭据的第{index + 1}次独立明确分配', 'payment_event_id': cash['id'],
            'lines': [{'key': key(), 'payable_id': p['id'], 'amount': amount, 'request_id': request['id']}]})['record']
        lines.append(c.applied(source, 'settlement')[0]['result'])
    before = persistent_snapshot(c)
    options = c.purpose.options(c.user, p['source_id'])
    selected = [row for row in options['targets'] if row.get('settlement_line_id') in {r['id'] for r in lines}]
    assert len(selected) == len({row['label'] for row in selected}) == 4
    invoice_identity = c.registered.body['official_identity']
    for row in selected:
        assert row['context_label'] == row['label']
        assert invoice_identity in row['label'] and c.order['order_number'] in row['label']
        assert '第' in row['label'] and '记录 ' in row['label'] and '原消费 ' in row['label']
        assert row['reservation_releases'] and row['reservation_descriptors']
        visible = json.dumps([row['label'], *[r['label'] for r in row['reservation_releases']]], ensure_ascii=False)
        assert all(identifier not in visible for identifier in [row['settlement_line_id'], p['id'], cash['id'], request['id']])
        assert row['reservation_descriptors'][0]['remaining_amount'] == '0'
    assert persistent_snapshot(c) == before


def test_server_approval_snapshot_preserves_due_slot_and_display_changes_do_not_change_financial_authority(purpose, monkeypatch):
    c = purpose
    p = c.debts[0]
    due_date = (c.today + timedelta(days=10)).isoformat()
    source = c.service.create_schedule(c.user, {**c.base_body(), 'payable_id': p['id'], 'expected_epoch': 0,
        'installments': [{'key': 'approved-stable-slot', 'amount': '82.5', 'due_date': due_date,
            'basis_type': 'fixed_date', 'basis_date': c.today.isoformat(), 'basis_reason': '实际原合同唯一明确期次及到期日'}]})['record']
    schedule = c.applied(source, 'schedule')[0]['result']
    source = c.service.create_request(c.user, {**c.base_body(), 'account_id': c.account['id'],
        'lines': [{'payable_id': p['id'], 'amount': '82.5', 'schedule_id': schedule['id'],
                   'installment_key': 'approved-stable-slot'}]})['record']
    request = c.applied(source, 'request')[0]['result']
    cash = c.actual_payment(request_id=request['id'], amount='82.5').result['result']
    source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
        'lines': [{'key': key(), 'payable_id': p['id'], 'amount': '82.5', 'request_id': request['id'],
                   'schedule_id': schedule['id'], 'installment_key': 'approved-stable-slot'}]})['record']
    line = c.applied(source, 'settlement')[0]['result']
    source, apply, _, preview = prepare(c, [request_target(line)])
    descriptor = preview['reservation_descriptors'][0]
    assert descriptor['due_date'] == due_date and descriptor['remaining_amount'] == '82.5'
    assert descriptor['installment_key'] == 'approved-stable-slot' and due_date in descriptor['label']
    assert isinstance(preview['reservations'], dict)
    original_display, original_consumption = c.purpose._reservation_description, c.purpose._consumption_description
    with monkeypatch.context() as display:
        display.setattr(c.purpose, '_reservation_description', lambda *args, **kwargs:
            {**original_display(*args, **kwargs), 'label': '后来仅显示格式发生变化', 'context_label': '后来显示上下文'})
        display.setattr(c.purpose, '_consumption_description', lambda *args, **kwargs:
            {**original_consumption(*args, **kwargs), 'context_label': '后来仅显示格式发生变化'})
        result = c.purpose.apply(c.user, source['id'], apply)
    assert result['result']['preview'] == preview
    assert result['result']['final_reservation_descriptors'] == preview['reservation_descriptors']
    assert result['result']['final_reservations'] == preview['reservations']
    before = persistent_snapshot(c)
    with monkeypatch.context() as display:
        def no_current_description(*args, **kwargs):
            raise AssertionError('History must use its actual approved display snapshot.')
        display.setattr(c.purpose, '_reservation_description', no_current_description)
        batch = c.purpose.history(c.user, source['id'])['batches'][0]
    assert batch['final_reservation_descriptors'] == preview['reservation_descriptors']
    assert persistent_snapshot(c) == before


def test_description_lookup_does_not_expose_invoice_labels_after_actual_source_read_withdrawal(purpose):
    c = purpose
    p, _, _, _, _ = request_settlement(c)
    AccessPolicy(c.store).save(c.user, 'purchase_invoice_source', {'version': 0, 'fields': {'finance_data': {'read': []}}})
    before = persistent_snapshot(c)
    with pytest.raises(AccessError):
        c.purpose.options(c.user, p['source_id'])
    assert persistent_snapshot(c) == before
    assert c.store.list(PAYMENT_RESERVATIONS, c.user)
