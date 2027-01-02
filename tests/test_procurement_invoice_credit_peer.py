"""Actual blue/red invoice capacity, error release and stale-source checks."""
from types import SimpleNamespace
import uuid

import pytest
from test_procurement_invoices import invoices as invoice_fixture
from test_procurement_invoices import lots, sourcing, operations, project_cost, decimal_case, decimal_pg_url

from hive.enterprise.procurement_finance_contract import (
    CAPACITY_USES, COMMANDS, INVOICE_MATCHES, MATCH_REVERSALS, PAYABLES, PAYABLE_ADJUSTMENTS,
)
from hive.enterprise.records import HISTORY, RECORDS
from hive.store import ConflictError

invoices = invoice_fixture


def key():
    return uuid.uuid4().hex


@pytest.fixture
def credited(invoices):
    c = invoices
    registration = c.registered(); invoice = registration.result['invoice']
    matched = c.matched(invoice); match = matched.result['matches'][0]
    red = c.registered(c.invoice_body(lines=[{'key': 'credit', 'kind': 'goods', 'description': '真实部分红字原件',
        'quantity': '1', 'unit': '台', 'net_amount': '15', 'tax_amount': '1.5', 'gross_amount': '16.5'}],
        direction='red', original=invoice['id'])).result['invoice']
    source = c.service.create_correction(c.user, {'match_id': match['id'], 'expected_epoch': 0,
        'mode': 'credit', 'quantity': '1', 'net_amount': '15', 'tax_amount': '1.5',
        'red_invoice_id': red['id'], 'red_invoice_line_id': red['lines'][0]['id'],
        'reason': '人工核对真实蓝红票，正式贷项不重新授权原蓝票', 'idempotency_key': key()})['record']
    source, material = c.approve_source(source)
    c.service.apply_correction(c.user, source['id'], {'version': source['version'],
        'material_id': material['id'], 'idempotency_key': key()})

    def body_for(selected_invoice, quantity, net, tax, gross):
        state = c.service.summary(c.user, selected_invoice['id'])['invoice']
        row = c.match_body(invoice)['lines'][0]
        row = {**row, 'invoice_line_id': selected_invoice['lines'][0]['id'], 'quantity': quantity,
            'net_amount': net, 'tax_amount': tax, 'gross_amount': gross,
            'component_allocations': [{'invoice_component': 'net', 'order_component': 'net', 'amount': net},
                {'invoice_component': 'tax', 'order_component': 'tax', 'amount': tax}]}
        return {'invoice_id': selected_invoice['id'], 'expected_invoice_epoch': state['epoch'],
            'origin_versions': {match['purchase_id']: c.current({'id': match['purchase_id']})['version']},
            'lines': [row], 'reason': '真实原票单货核验可用片段', 'idempotency_key': key()}

    def applied_match(body):
        source = c.service.create_match(c.user, body)['record']; source, material = c.approve_source(source)
        return c.service.apply_match(c.user, source['id'], {'version': source['version'], 'material_id': material['id'],
            'origin_versions': body['origin_versions'], 'idempotency_key': key()})

    def release_remaining():
        source = c.service.create_correction(c.user, {'match_id': match['id'], 'expected_epoch': 1,
            'mode': 'release', 'quantity': '1', 'net_amount': '60', 'tax_amount': '6',
            'reason': '只完整解除贷项后剩余的错误匹配，不复活已贷减票额', 'idempotency_key': key()})['record']
        source, material = c.approve_source(source)
        return c.service.apply_correction(c.user, source['id'], {'version': source['version'],
            'material_id': material['id'], 'idempotency_key': key()})
    return SimpleNamespace(**locals())


def test_partial_red_credit_cannot_reopen_the_same_blue_invoice(credited):
    t = credited; c = t.c
    before = c.facts(RECORDS, HISTORY, COMMANDS, INVOICE_MATCHES, MATCH_REVERSALS,
        PAYABLES, PAYABLE_ADJUSTMENTS, CAPACITY_USES)
    with pytest.raises(ConflictError):
        t.applied_match(t.body_for(t.invoice, '1', '15', '1.5', '16.5'))
    c.assert_frozen(before)
    state = c.service.summary(c.user, t.invoice['id'])['invoice']['lines'][0]
    assert state['credited'] == {'quantity': '1', 'net_amount': '15', 'tax_amount': '1.5', 'gross_amount': '16.5'}
    assert state['effective_face'] == {'quantity': '1', 'net_amount': '60', 'tax_amount': '6', 'gross_amount': '66'}
    assert state['remaining']['gross_amount'] == state['remaining']['quantity'] == '0'


def test_error_release_after_partial_credit_releases_only_real_remaining_components(credited):
    t = credited; c = t.c
    t.release_remaining()
    with c.store._read_snapshot() as con:
        capacity = c.service.capacity.state(con, c.user, t.match['order_basis'])
        assert capacity['quantity_used'] == '0'
        assert capacity['component_used'] == {'net': '0', 'tax': '0', 'freight': '0'}
        assert c.service.debt_state(con, c.user, t.match['payable_id'])['debt_amount'] == '0'
    state = c.service.summary(c.user, t.invoice['id'])['invoice']['lines'][0]
    assert state['remaining'] == {'quantity': '1', 'net_amount': '60', 'tax_amount': '6', 'gross_amount': '66'}
    red = c.service.summary(c.user, t.red['id'])['invoice']['lines'][0]
    assert red['used']['gross_amount'] == '16.5' and red['remaining']['gross_amount'] == '0'


def test_error_release_reopens_only_net_blue_and_genuinely_new_blue_can_use_real_capacity(credited):
    t = credited; c = t.c; t.release_remaining()
    restored = t.applied_match(t.body_for(t.invoice, '1', '60', '6', '66'))
    assert restored['payables'][0]['amount'] == '66'
    state = c.service.summary(c.user, t.invoice['id'])['invoice']
    assert state['lines'][0]['remaining']['gross_amount'] == '0'
    new_invoice = c.registered(c.invoice_body(lines=[{'key': 'new', 'kind': 'goods',
        'description': '不同真实蓝票独立原件，可用真实剩余订单容量', 'quantity': '1', 'unit': '台',
        'net_amount': '15', 'tax_amount': '1.5', 'gross_amount': '16.5'}])).result['invoice']
    additional = t.applied_match(t.body_for(new_invoice, '1', '15', '1.5', '16.5'))
    assert additional['payables'][0]['amount'] == '16.5'
    with c.store._read_snapshot() as con:
        capacity = c.service.capacity.state(con, c.user, t.match['order_basis'])
        assert capacity['quantity_used'] == '2' and capacity['component_used']['net'] == '75'


def test_source_approved_before_credit_is_revalidated_at_apply(invoices):
    c = invoices; registration = c.registered(); invoice = registration.result['invoice']
    pending = c.service.create_match(c.user, c.match_body(invoice))['record']
    pending, material = c.approve_source(pending)
    request = {'version': pending['version'], 'material_id': material['id'],
        'origin_versions': {p['id']: c.current(p)['version'] for p in c.s.originals}, 'idempotency_key': key()}
    match = c.matched(invoice).result['matches'][0]
    red = c.registered(c.invoice_body(lines=[{'key': 'credit', 'kind': 'goods', 'description': '真实待匹配变更红字',
        'quantity': '1', 'unit': '台', 'net_amount': '15', 'tax_amount': '1.5', 'gross_amount': '16.5'}],
        direction='red', original=invoice['id'])).result['invoice']
    source = c.service.create_correction(c.user, {'match_id': match['id'], 'expected_epoch': 0,
        'mode': 'credit', 'quantity': '1', 'net_amount': '15', 'tax_amount': '1.5',
        'red_invoice_id': red['id'], 'red_invoice_line_id': red['lines'][0]['id'],
        'reason': '原待匹配来源之后发生真实红字，旧来源须重新核验', 'idempotency_key': key()})['record']
    source, original = c.approve_source(source)
    c.service.apply_correction(c.user, source['id'], {'version': source['version'],
        'material_id': original['id'], 'idempotency_key': key()})
    before = c.facts(RECORDS, HISTORY, COMMANDS, INVOICE_MATCHES, MATCH_REVERSALS, PAYABLES, CAPACITY_USES)
    with pytest.raises(ConflictError): c.service.apply_match(c.user, pending['id'], request)
    c.assert_frozen(before)
