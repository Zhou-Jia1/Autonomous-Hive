"""Real sources, actual originals and standard manual approval on both stores."""
import uuid
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from test_procurement_lot_smoke import lots as lots_fixture
from test_procurement_lot_smoke import sourcing, operations, project_cost, decimal_case, decimal_pg_url

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.procurement import POSTINGS, RESERVATIONS
from hive.enterprise.procurement_finance_contract import INVOICES, INVOICE_CANDIDATES, INVOICE_MATCHES, PAYABLES, CAPACITY_USES
from hive.enterprise.procurement_finance_profiles import ProcurementFinanceProfiles
from hive.enterprise.procurement_invoice_models import InvoiceLine
from hive.enterprise.procurement_invoices import ProcurementInvoiceService
from hive.store import AccessError, ConflictError

lots = lots_fixture


def key(): return uuid.uuid4().hex


@pytest.fixture
def invoices(lots):
    c = lots
    c.records.install(c.user, APP_BY_KEY['procurement_settlement'])
    s = c.setup()
    order = s.issued['order']
    prepared = c.receipts.prepare(c.user, {'version': order['version'], 'order_id': order['order_id'],
        'origin_versions': {p['id']: c.current(p)['version'] for p in s.originals},
        'lines': [{'order_line_id': line['id'], 'accepted_quantity': '2', 'rejected_quantity': '0',
            'received_date': c.today.isoformat(), 'evidence': '独立原需求实收二台，逐项核对'} for line in order['lines']],
        'idempotency_key': key()})
    approved = []
    for row in prepared['receipts']:
        c.file(row); approved.append(c.approve(c.current(row)))
    posted = c.receipts.post(c.user, prepared['batch']['id'], {'version': prepared['batch']['version'],
        'receipt_versions': {r['id']: r['version'] for r in approved}, 'idempotency_key': key()})
    service, profiles = ProcurementInvoiceService(c.store, c.materials), ProcurementFinanceProfiles(c.store, c.materials)
    anchor = s.originals[0]

    def approve_source(source):
        material = c.file(source)
        return c.approve(c.current(source)), material

    buyer_source = profiles.create_buyer(c.user, {'anchor_id': anchor['id'], 'version': c.current(anchor)['version'],
        'legal_name': '隔离测试真实买方资料', 'legal_identity': 'TEST-BUYER-' + key(),
        'identity_scheme': 'explicit_local', 'jurisdiction': '测试资料，不作外部税务断言',
        'reason': '人工核对买方法定资料', 'idempotency_key': key()})['record']
    buyer_source, material = approve_source(buyer_source)
    buyer = profiles.apply(c.user, buyer_source['id'], {'version': buyer_source['version'],
        'material_id': material['id'], 'idempotency_key': key()}, 'buyer')['result']
    supplier_source = profiles.create_supplier(c.user, {'anchor_id': anchor['id'], 'version': c.current(anchor)['version'],
        'buyer_id': buyer['id'], 'supplier_id': s.supplier['id'], 'legal_name': '实际供应商资料',
        'legal_identity': 'TEST-SELLER-' + key(), 'identity_scheme': 'explicit_local',
        'reason': '人工核对卖方法定资料', 'idempotency_key': key()})['record']
    supplier_source, material = approve_source(supplier_source)
    supplier = profiles.apply(c.user, supplier_source['id'], {'version': supplier_source['version'],
        'material_id': material['id'], 'idempotency_key': key()}, 'supplier')['result']

    def invoice_body(identity=None, lines=None, direction='blue', original=None):
        return {'anchor_id': anchor['id'], 'buyer_id': buyer['id'], 'supplier_profile_id': supplier['id'],
            'identity_scheme': 'literal_v1', 'official_identity': identity or 'INVOICE-' + key(),
            'invoice_type': '真实本地原件，未税务联网验真', 'invoice_date': c.today.isoformat(), 'currency': 'CNY',
            'direction': direction, 'original_invoice_id': original,
            'lines': lines or [{'key': str(i), 'kind': 'goods', 'description': '原需求规格设备', 'quantity': '2',
                'unit': '台', 'net_amount': '75', 'tax_amount': '7.5', 'gross_amount': '82.5'} for i in range(2)],
            'manual_review': '逐行对照原始发票资料人工确认', 'reason': '实际原件供应商发票登记', 'idempotency_key': key()}

    def registered(body=None):
        body = body or invoice_body()
        source = service.create_invoice(c.user, body)['record']
        source, material = approve_source(source)
        apply = {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()}
        result = service.register_invoice(c.user, source['id'], apply)
        return SimpleNamespace(**locals())

    def match_body(invoice):
        rows = []
        for line, invoice_line in zip(order['lines'], invoice['lines']):
            posting = next(row for row in posted['postings'] if row['purchase_id'] == line['purchase_id'])
            binding = next(row for row in posted['bindings'] if row['posting_id'] == posting['id'])
            rows.append({'key': str(len(rows)), 'invoice_line_id': invoice_line['id'],
                'order_ref': {'kind': 'allocated', 'order_id': order['order_id'], 'issue_id': order['id'], 'order_line_id': line['id']},
                'receipt_ref': {'posting_id': posting['id'], 'binding_id': binding['id']},
                'expected_capacity_epoch': 0, 'quantity': invoice_line['quantity'], 'unit': '台',
                'net_amount': invoice_line['net_amount'], 'tax_amount': invoice_line['tax_amount'], 'gross_amount': invoice_line['gross_amount'],
                'component_allocations': [{'invoice_component': 'net', 'order_component': 'net', 'amount': invoice_line['net_amount']},
                    {'invoice_component': 'tax', 'order_component': 'tax', 'amount': invoice_line['tax_amount']}],
                'due_basis': {'type': 'invoice_date', 'date': c.today.isoformat(), 'reason': '人工明确原票起算依据'}})
        return {'invoice_id': invoice['id'], 'expected_invoice_epoch': 0,
            'origin_versions': {p['id']: c.current(p)['version'] for p in s.originals},
            'lines': rows, 'coverage_grants': [], 'reason': '真实票单货逐行核对并本地认债', 'idempotency_key': key()}

    def matched(invoice):
        body = match_body(invoice)
        source = service.create_match(c.user, body)['record']
        source, material = approve_source(source)
        request = {'version': source['version'], 'material_id': material['id'],
            'origin_versions': {p['id']: c.current(p)['version'] for p in s.originals}, 'idempotency_key': key()}
        result = service.apply_match(c.user, source['id'], request)
        return SimpleNamespace(**locals())

    return SimpleNamespace(**{**vars(c), **locals()})


@pytest.mark.parametrize('bad', [1.5, 2, True, '1e2'])
def test_invoice_quantity_does_not_accept_float_integer_bool_or_exponent(bad):
    with pytest.raises(ValidationError):
        InvoiceLine.model_validate({'key': 'a', 'kind': 'goods', 'description': '实际原票', 'quantity': bad,
            'unit': '台', 'net_amount': '10', 'tax_amount': '1', 'gross_amount': '11'})


def test_real_two_origin_invoice_matching_recognizes_each_debt_once_without_new_budget(invoices):
    c = invoices
    frozen = c.facts(RESERVATIONS)
    r = c.registered(); assert r.result['invoice']['status'] == 'registered_local'
    m = c.matched(r.result['invoice'])
    assert len(m.result['matches']) == len(m.result['payables']) == 2
    assert {row['purchase_id'] for row in m.result['payables']} == {p['id'] for p in c.s.originals}
    assert all(row['amount'] == '82.5' for row in m.result['payables'])
    replay = c.service.apply_match(c.user, m.source['id'], m.request)
    assert replay['replayed'] and len(c.store.list(PAYABLES, c.user)) == 2
    c.assert_frozen(frozen)
    summary = c.service.summary(c.user, r.result['invoice']['id'])
    assert all(row['remaining']['gross_amount'] == '0' for row in summary['invoice']['lines'])
    with c.store._read_snapshot() as connection:
        assert c.service.debt_state(connection, c.user, m.result['payables'][0]['id'])['debt_amount'] == '82.5'


def test_same_official_invoice_identity_keeps_candidate_originals_without_second_debt(invoices):
    c = invoices
    body = c.invoice_body(); first = c.registered(body)
    second = c.registered({**body, 'idempotency_key': key()})
    assert second.result['candidate']['original_invoice_id'] == first.result['invoice']['id']
    assert len(c.store.list(INVOICES, c.user)) == len(c.store.list(INVOICE_CANDIDATES, c.user)) == 1
    assert not c.store.list(PAYABLES, c.user)


def test_second_invoice_cannot_reuse_actual_receipt_quantity_or_reset_order_capacity(invoices):
    c = invoices
    first = c.registered(); c.matched(first.result['invoice'])
    second = c.registered()
    with pytest.raises(ConflictError, match='合格量'):
        c.service.preview_match(c.user, c.match_body(second.result['invoice']))
    assert len(c.store.list(INVOICE_MATCHES, c.user)) == 2


def test_one_failed_match_row_rolls_back_every_debt_and_capacity_use(invoices, monkeypatch):
    c = invoices
    r = c.registered(); body = c.match_body(r.result['invoice'])
    source = c.service.create_match(c.user, body)['record']; source, material = c.approve_source(source)
    request = {'version': source['version'], 'material_id': material['id'],
        'origin_versions': {p['id']: c.current(p)['version'] for p in c.s.originals}, 'idempotency_key': key()}
    original = c.service.base.fact; count = 0
    def fail_second(connection, user, kind, *args, **kwargs):
        nonlocal count
        if kind == PAYABLES:
            count += 1
            if count == 2: raise RuntimeError('Injected actual second debt insert failure')
        return original(connection, user, kind, *args, **kwargs)
    monkeypatch.setattr(c.service.base, 'fact', fail_second)
    with pytest.raises(RuntimeError, match='second debt'):
        c.service.apply_match(c.user, source['id'], request)
    assert not c.store.list(PAYABLES, c.user) and not c.store.list(INVOICE_MATCHES, c.user) and not c.store.list(CAPACITY_USES, c.user)
    monkeypatch.setattr(c.service.base, 'fact', original)
    assert len(c.service.apply_match(c.user, source['id'], request)['payables']) == 2


def test_real_po_component_authority_is_stricter_than_available_allocation_budget(invoices):
    c = invoices
    body = c.invoice_body(lines=[{'key': str(i), 'kind': 'goods', 'description': '真实票面超价须差异批准',
        'quantity': '2', 'unit': '台', 'net_amount': '160', 'tax_amount': '20', 'gross_amount': '180'} for i in range(2)])
    registered = c.registered(body)
    with pytest.raises(ConflictError, match='订单授权'):
        c.service.preview_match(c.user, c.match_body(registered.result['invoice']))
    assert not c.store.list(PAYABLES, c.user)


def test_supplier_field_revocation_closes_registered_source_file_summary_and_original_key(invoices):
    from hive.enterprise.permissions import AccessPolicy
    c = invoices; r = c.registered()
    policy = AccessPolicy(c.store)
    policy.save(c.user, 'supplier', {'version': 0, 'fields': {'qualification': {'read': []}}})
    with pytest.raises(AccessError): c.service.summary(c.user, r.result['invoice']['id'])
    with pytest.raises(AccessError): c.records.get(c.user, r.source['id'])
    with pytest.raises(AccessError): c.materials.download(c.user, r.material['id'])
    with pytest.raises(AccessError): c.service.register_invoice(c.user, r.source['id'], r.apply)


def test_real_registered_red_invoice_partial_credit_releases_exact_debt_and_capacity(invoices):
    c = invoices; r = c.registered(); matched = c.matched(r.result['invoice'])
    first = matched.result['matches'][0]
    red = c.registered(c.invoice_body(lines=[{'key': 'credit', 'kind': 'goods', 'description': '实际独立红字原件',
        'quantity': '1', 'unit': '台', 'net_amount': '15', 'tax_amount': '1.5', 'gross_amount': '16.5'}],
        direction='red', original=r.result['invoice']['id']))
    body = {'match_id': first['id'], 'expected_epoch': 0, 'mode': 'credit', 'quantity': '1',
        'net_amount': '15', 'tax_amount': '1.5', 'red_invoice_id': red.result['invoice']['id'],
        'red_invoice_line_id': red.result['invoice']['lines'][0]['id'], 'reason': '真实红字分量及金额明确处置', 'idempotency_key': key()}
    source = c.service.create_correction(c.user, body)['record']; source, material = c.approve_source(source)
    applied = c.service.apply_correction(c.user, source['id'], {'version': source['version'],
        'material_id': material['id'], 'idempotency_key': key()})
    assert applied['correction']['gross_amount'] == '16.5'
    with c.store._read_snapshot() as connection:
        debt = c.service.debt_state(connection, c.user, first['payable_id'])
        assert debt['debt_amount'] == '66'
        capacity = c.service.capacity.state(connection, c.user, first['order_basis'])
        assert capacity['quantity_used'] == '1' and capacity['component_used']['net'] == '60'
    red_summary = c.service.summary(c.user, red.result['invoice']['id'])
    assert red_summary['invoice']['lines'][0]['remaining']['gross_amount'] == '0'


def test_order_new_edition_does_not_reset_prior_economic_line_consumption(invoices):
    c = invoices; r = c.registered(); c.matched(r.result['invoice'])
    old = c.s.issued['order']
    source = c.orders.create_order(c.user, {**c.s.order_body, 'previous_issue_id': old['id'], 'idempotency_key': key()})['record']
    source, material = c.approve_source(source)
    new = c.orders.issue_order(c.user, source['id'], {'version': source['version'],
        'origin_versions': {p['id']: c.current(p)['version'] for p in c.s.originals},
        'order_number': old['order_number'], 'issue_date': c.today.isoformat(), 'material_id': material['id'], 'idempotency_key': key()})['order']
    assert new['revision'] == 2
    with c.store._read_snapshot() as connection:
        basis = c.service.capacity.order_basis(connection, c.user, {'kind': 'allocated', 'order_id': new['order_id'],
            'issue_id': new['id'], 'order_line_id': new['lines'][0]['id']})
        state = c.service.capacity.state(connection, c.user, basis)
        assert state['quantity_used'] == '2' and state['component_used']['net'] == '75'
        assert state['component_caps']['net'] == '150'


def test_current_source_actions_open_only_after_real_original_and_standard_manual_approval(invoices):
    c = invoices
    source = c.service.create_invoice(c.user, c.invoice_body())['record']
    with c.store._read_snapshot() as connection:
        assert c.service.source_actions(connection, c.user, c.current(source))['actions']['invoice_register'] is False
    source, material = c.approve_source(source)
    with c.store._read_snapshot() as connection:
        assert c.service.source_actions(connection, c.user, c.current(source))['actions']['invoice_register'] is True
    c.service.register_invoice(c.user, source['id'], {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()})
    with c.store._read_snapshot() as connection:
        assert c.service.source_actions(connection, c.user, c.current(source))['actions']['invoice_register'] is False


def test_covered_cost_debt_and_formal_credit_release_are_one_financial_transition(invoices):
    from hive.enterprise.procurement_finance_contract import COVERAGES, COVERAGE_RELEASES
    c = invoices
    purchase = c.s.originals[0]
    reservation = c.store.get(RESERVATIONS, c.current(purchase)['domain_locks']['budget_reservation'], c.user)
    budget = c.current({'id': reservation['budget_record_id']})
    project = c.project(); baseline = c.baseline(project, budget, '1000', absorb=[purchase['id']])[0]
    expense, material = c.create('expense', {'category': '原设备实际费用', 'amount': '120', 'currency': 'CNY',
        'expense_date': c.today.isoformat(), 'purpose': '真实费用与采购发票明确经济重叠'}, material=True)
    receipt = next(row for row in c.posted['receipts'] if row['values']['request_id'] == purchase['id'])
    cost = c.post(project, expense, material, baseline, receipt=receipt)[0]['entry']
    registration = c.registered(); body = c.match_body(registration.result['invoice'])
    selected = next(row for row in body['lines'] if next(line for line in c.order['lines'] if line['id'] == row['order_ref']['order_line_id'])['purchase_id'] == purchase['id'])
    with pytest.raises(ConflictError, match='金融下限'):
        c.service.preview_match(c.user, body)
    body['coverage_grants'] = [{'cost_entry_id': cost['id'], 'payable_key': selected['key'], 'debt_component_id': 'net',
        'amount': '75', 'economic_slice_key': 'actual-approved-device-net'}]
    source = c.service.create_match(c.user, body)['record']; source, original = c.approve_source(source)
    matched = c.service.apply_match(c.user, source['id'], {'version': source['version'], 'material_id': original['id'],
        'origin_versions': {p['id']: c.current(p)['version'] for p in c.s.originals}, 'idempotency_key': key()})
    match = next(row for row in matched['matches'] if row['purchase_id'] == purchase['id'])
    edge = c.store.list(COVERAGES, c.user)[0]
    red = c.registered(c.invoice_body(lines=[{'key': 'credit', 'kind': 'goods', 'description': '批准红字差价',
        'quantity': '1', 'unit': '台', 'net_amount': '15', 'tax_amount': '1.5', 'gross_amount': '16.5'}],
        direction='red', original=registration.result['invoice']['id']))
    correction = {'match_id': match['id'], 'expected_epoch': 0, 'mode': 'credit', 'quantity': '0',
        'net_amount': '15', 'tax_amount': '1.5', 'red_invoice_id': red.result['invoice']['id'],
        'red_invoice_line_id': red.result['invoice']['lines'][0]['id'], 'reason': '仅真实票据差价，成本未自动减少', 'idempotency_key': key()}
    with pytest.raises(ConflictError, match='净债务组件'):
        c.service.create_correction(c.user, correction)
    correction['coverage_releases'] = [{'coverage_id': edge['id'], 'amount': '15'}]
    fixed = c.service.create_correction(c.user, correction)['record']; fixed, original = c.approve_source(fixed)
    c.service.apply_correction(c.user, fixed['id'], {'version': fixed['version'], 'material_id': original['id'], 'idempotency_key': key()})
    assert len(c.store.list(COVERAGE_RELEASES, c.user)) == 1
    with c.store._read_snapshot() as connection:
        assert c.service.debt_state(connection, c.user, match['payable_id'])['debt_amount'] == '66'
        assert c.service.coverage_options(connection, c.user, match['payable_id'])[0]['active_amount'] == '60'


def test_actual_return_replacement_coverage_transfer_and_explicit_release_never_recognize_second_debt(invoices):
    from hive.enterprise.procurement_finance_contract import COVERAGE_TRANSFERS
    c = invoices; registered = c.registered(); matched = c.matched(registered.result['invoice'])
    match = matched.result['matches'][0]
    purchase = next(p for p in c.s.originals if p['id'] == match['purchase_id'])
    posting = next(row for row in c.posted['postings'] if row['id'] == match['receipt_posting_id'])
    receipt = next(row for row in c.posted['receipts'] if row['id'] == posting['receipt_id'])
    old = SimpleNamespace(purchase=purchase, received=SimpleNamespace(source=receipt, posting=posting))
    returned = c.create_return(old, '1'); c.confirm(old, returned)
    line = next(row for row in c.order['lines'] if row['id'] == match['order_ref']['order_line_id'])
    prepared = c.receipts.prepare(c.user, {'version': c.order['version'], 'order_id': c.order['order_id'],
        'origin_versions': {p['id']: c.current(p)['version'] for p in c.s.originals},
        'lines': [{'order_line_id': line['id'], 'accepted_quantity': '1', 'received_date': c.today.isoformat(),
                   'evidence': '真实退回后补验设备'}], 'idempotency_key': key()})
    child = prepared['receipts'][0]; c.file(child); child = c.approve(c.current(child))
    replacement = c.receipts.post(c.user, prepared['batch']['id'], {'version': prepared['batch']['version'],
        'receipt_versions': {child['id']: child['version']}, 'idempotency_key': key()})
    binding = replacement['bindings'][0]
    source = c.service.create_correction(c.user, {'match_id': match['id'], 'expected_epoch': 0,
        'mode': 'transfer', 'quantity': '1', 'net_amount': '0', 'tax_amount': '0',
        'replacement_receipt': {'posting_id': replacement['postings'][0]['id'], 'binding_id': binding['id']},
        'reason': '原票经济交付只迁移到真实补验，不再认债', 'idempotency_key': key()})['record']
    source, material = c.approve_source(source)
    moved = c.service.apply_correction(c.user, source['id'], {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()})['correction']
    assert len(c.store.list(PAYABLES, c.user)) == 2
    with c.store._read_snapshot() as connection:
        assert c.service._posting_used(connection, c.user, posting['id']) == 1
        assert c.service._posting_used(connection, c.user, replacement['postings'][0]['id']) == 1
    source = c.service.create_correction(c.user, {'match_id': match['id'], 'expected_epoch': 1,
        'mode': 'release', 'quantity': '2', 'net_amount': '75', 'tax_amount': '7.5',
        'transfer_releases': [{'transfer_id': moved['id'], 'quantity': '1'}],
        'reason': '明确解除错误匹配及已迁履约，原债务和使用量一同处置', 'idempotency_key': key()})['record']
    source, material = c.approve_source(source)
    c.service.apply_correction(c.user, source['id'], {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()})
    with c.store._read_snapshot() as connection:
        assert c.service._posting_used(connection, c.user, posting['id']) == 0
        assert c.service._posting_used(connection, c.user, replacement['postings'][0]['id']) == 0
        assert c.service.debt_state(connection, c.user, match['payable_id'])['debt_amount'] == '0'
    assert len(c.store.list(COVERAGE_TRANSFERS, c.user)) == 2


def test_legacy_unbound_receipt_needs_explicit_approved_link_and_obeys_its_quantity_amounts(invoices):
    c = invoices
    old = c.c.c.setup(accepted=6)
    quote = c.quote(old, supplied_by=c.s.supplier)
    formal = c.ready(old, [quote]); issued = c.issue(old, formal)[0]['order']
    order_ref = {'kind': 'legacy', 'order_id': issued['order_id'], 'issue_id': issued['id']}
    invoice = c.registered(c.invoice_body(lines=[{'key': 'old', 'kind': 'goods', 'description': '旧实际履约发票原件',
        'quantity': '3', 'unit': '台', 'net_amount': '120', 'tax_amount': '15', 'gross_amount': '135'}])).result['invoice']
    row = {'key': 'old', 'invoice_line_id': invoice['lines'][0]['id'], 'order_ref': order_ref,
        'receipt_ref': {'posting_id': old.received.posting['id']}, 'quantity': '3', 'unit': '台',
        'net_amount': '120', 'tax_amount': '15', 'gross_amount': '135',
        'component_allocations': [{'invoice_component': 'net', 'order_component': 'net', 'amount': '120'},
                                 {'invoice_component': 'tax', 'order_component': 'tax', 'amount': '15'}],
        'due_basis': {'type': 'invoice_date', 'date': c.today.isoformat(), 'reason': '对照真实旧发票起算依据'}}
    body = {'invoice_id': invoice['id'], 'expected_invoice_epoch': 0,
        'origin_versions': {old.purchase['id']: c.current(old.purchase)['version']}, 'lines': [row],
        'reason': '旧实际交付和历史发行原件明确关联', 'idempotency_key': key()}
    with pytest.raises(ConflictError, match='历史订单关联'):
        c.service.preview_match(c.user, body)
    link_source = c.service.create_legacy_link(c.user, {'purchase_id': old.purchase['id'],
        'purchase_version': c.current(old.purchase)['version'], 'posting_id': old.received.posting['id'],
        'order_ref': order_ref, 'quantity': '3', 'unit': '台', 'net_amount': '120', 'tax_amount': '15',
        'freight_amount': '4', 'reason': '核对历史订单及旧验收原件，仅明确三台和本组成', 'idempotency_key': key()})['record']
    link_source, material = c.approve_source(link_source)
    link = c.service.apply_legacy_link(c.user, link_source['id'], {'version': link_source['version'],
        'material_id': material['id'], 'idempotency_key': key()})['link']
    body['lines'][0]['receipt_ref']['legacy_link_id'] = link['id']
    assert c.service.preview_match(c.user, body)['valid']
    source = c.service.create_match(c.user, body)['record']; source, material = c.approve_source(source)
    applied = c.service.apply_match(c.user, source['id'], {'version': source['version'], 'material_id': material['id'],
        'origin_versions': {old.purchase['id']: c.current(old.purchase)['version']}, 'idempotency_key': key()})
    assert applied['payables'][0]['allocation_id'] is None and applied['payables'][0]['amount'] == '135'
    # A second explicit fragment of the same original posting remains usable;
    # each link keeps its own quantity/amount authority and the posting is global.
    next_source = c.service.create_legacy_link(c.user, {'purchase_id': old.purchase['id'],
        'purchase_version': c.current(old.purchase)['version'], 'posting_id': old.received.posting['id'],
        'order_ref': order_ref, 'quantity': '3', 'unit': '台', 'net_amount': '120', 'tax_amount': '15',
        'freight_amount': '4', 'reason': '真实原验收剩余三台的第二次明确批准关联', 'idempotency_key': key()})['record']
    next_source, material = c.approve_source(next_source)
    second_link = c.service.apply_legacy_link(c.user, next_source['id'], {'version': next_source['version'],
        'material_id': material['id'], 'idempotency_key': key()})['link']
    other = c.registered(c.invoice_body(lines=[{'key': 'old-next', 'kind': 'goods', 'description': '原验收剩余三台',
        'quantity': '3', 'unit': '台', 'net_amount': '120', 'tax_amount': '15', 'gross_amount': '135'}])).result['invoice']
    next_body = {**body, 'invoice_id': other['id'], 'idempotency_key': key(),
        'lines': [{**row, 'invoice_line_id': other['lines'][0]['id'],
                   'receipt_ref': {'posting_id': old.received.posting['id'], 'legacy_link_id': second_link['id']}}]}
    source = c.service.create_match(c.user, next_body)['record']; source, material = c.approve_source(source)
    second = c.service.apply_match(c.user, source['id'], {'version': source['version'], 'material_id': material['id'],
        'origin_versions': {old.purchase['id']: c.current(old.purchase)['version']}, 'idempotency_key': key()})
    assert second['payables'][0]['amount'] == '135'


def test_unit_capacity_component_projection_preserves_fifty_digits_and_one_cent():
    from hive.enterprise.procurement_invoice_capacity import InvoiceCapacity
    from hive.enterprise.procurement_finance_contract import CAPACITIES, CAPACITY_HEADS
    large = '12345678901234567890123456789012345678901234567890'
    caps = {'net': large + '.02', 'tax': '0', 'freight': '0'}
    uses = [{'id': 'consume', 'quantity': '1', 'components': {'net': large + '.01'}, 'direction': 'consume'},
            {'id': 'release', 'quantity': '0', 'components': {'net': '0.01'}, 'direction': 'release'}]
    class Base:
        def rows(self, c, u, kind, *args):
            return [{'capacity_id': 'cap', 'epoch': 1}] if kind == CAPACITY_HEADS else uses
        def raw(self, c, u, kind, identifier):
            assert kind == CAPACITIES
            return {'id': 'cap', 'economic_line_id': 'line', 'epoch': 1, 'quantity_cap': '1', 'component_caps': caps}
        def context(self, *args, **kwargs): return set()
    reader = object.__new__(InvoiceCapacity); reader.base = Base()
    state = reader.state(None, None, {'economic_line_id': 'line'})
    assert state['component_used']['net'] == large
    assert state['component_remaining']['net'] == '0.02'


def test_unit_debt_projection_preserves_fifty_digits_after_one_cent_credit():
    from hive.enterprise.procurement_finance_contract import PAYABLE_ADJUSTMENTS
    large = '12345678901234567890123456789012345678901234567890'
    class Base:
        def context(self, *args, **kwargs): return set()
        def raw(self, *args): return {'id': 'p', 'amount': large + '.01', 'currency': 'CNY', 'purchase_id': 'origin',
            'components': [{'id': 'net', 'kind': 'net', 'amount': large + '.01'}], 'record_ids': []}
        def rows(self, c, u, kind, *args):
            assert kind == PAYABLE_ADJUSTMENTS
            return [{'debt_component_id': 'net', 'direction': 'credit', 'amount': '0.01'}]
        def view(self, value): return value
    service = object.__new__(ProcurementInvoiceService); service.base = Base()
    state = service.debt_state(None, None, 'p')
    assert state['debt_amount'] == large and state['components'][0]['amount'] == large
