"""Independent real-service finance review; disposable SQLite and actual PG only.

Sources, files, manual approval, costs and order editions use public services.
Only independent test-admin provisioning and post-write fault injection are used.
"""
import uuid
import json
from collections import defaultdict
from pathlib import Path
from threading import current_thread
from time import monotonic
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
from test_procurement_invoices import invoices as invoice_fixture
from test_procurement_invoices import lots, sourcing, operations, project_cost, decimal_case, decimal_pg_url
from test_procurement_settlement_base import finance as finance_fixture
from test_procurement_economic_transitions import economics as economics_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement import RESERVATIONS
from hive.enterprise.procurement_allocation_effects import ALLOCATIONS
from hive.enterprise.procurement_finance_contract import (
    COMMANDS, COVERAGES, COVERAGE_RELEASES, COVERAGE_RESTORES, INVOICE_MATCHES, PAYABLES,
)
from hive.enterprise.procurement_finance_profiles import ProcurementFinanceProfiles
from hive.enterprise.procurement_effects import ADJUSTMENTS, ADJUSTMENT_REVERSALS
from hive.enterprise.project_cost import COSTS
from hive.enterprise.records import HISTORY, RECORDS
from hive.store import AccessError, ConflictError

invoices = invoice_fixture
finance = finance_fixture
economics = economics_fixture


def key():
    return uuid.uuid4().hex


def test_draft_source_original_typed_reference_survives_normal_schema_migration(finance):
    c, base = finance
    project, anchor = c.project(), c.supplier()
    with c.store._read_snapshot() as con:
        schema = c.records._schema(con, c.user, 'buyer_finance_profile')
    fields = schema['fields']
    schema = c.records.revise_schema(c.user, 'buyer_finance_profile', {
        'version': schema['version'], 'fields': [*fields, {'key': 'inspection_project',
            'label': '原买方核对项目', 'type': 'string', 'reference_key': 'project', 'required': True}],
    })
    service = ProcurementFinanceProfiles(c.store, c.materials)
    command_key = key()
    source = service.create_buyer(c.user, {'anchor_id': anchor['id'], 'version': c.current(anchor)['version'],
        'legal_name': '独立核验实际买方', 'legal_identity': 'REVIEW-' + key(), 'identity_scheme': 'explicit_local',
        'jurisdiction': '本地测试资料，不断言外部税务核验', 'reason': '原项目资料人工核对',
        'extra_values': {'inspection_project': project['id']}, 'idempotency_key': command_key})['record']
    material = c.file(source)
    schema = c.records.revise_schema(c.user, 'buyer_finance_profile', {'version': schema['version'], 'fields': fields})
    source = c.current(source)
    source = c.records.migrate(c.user, source['id'], {'version': source['version'], 'target_revision': schema['revision'],
        'values': {k: v for k, v in source['values'].items() if k != 'inspection_project'}})
    source = c.approve(source)
    AccessPolicy(c.store).save(c.user, 'project', {'version': 0, 'fields': {'scope': {'read': []}}})
    checks = {
        'record': lambda: c.records.get(c.member, source['id']),
        'history': lambda: c.records.history(c.member, source['id']),
        'materials': lambda: c.materials.list(c.member, source['id']),
        'material_verify': lambda: c.materials.verify(c.member, material['id']),
        'download': lambda: c.materials.download(c.member, material['id']),
        'process': lambda: c.processes.get(c.member, source['last_process_id']),
    }
    leaked = []
    for surface, read in checks.items():
        try:
            read()
        except AccessError:
            continue
        leaked.append(surface)
    rows, _ = c.records.records(c.member, object_key='buyer_finance_profile')
    if source['id'] in {row['id'] for row in rows}: leaked.append('list')
    if source['id'] in c.records.export_csv(c.member, 'buyer_finance_profile'): leaked.append('export')
    response = c.api(c.member).get('/api/enterprise/procurement-settlement/command-status', params={
        'anchor': source['id'], 'action': 'buyer_create', 'idempotency_key': command_key})
    if response.status_code != 403: leaked.append('status_api_' + str(response.status_code))
    with base.store._read_snapshot() as con:
        command = next(row for row in base.rows(con, c.user, COMMANDS) if row['source_id'] == source['id'])
        try:
            base.replay(con, c.member, command, anchor=source['id'])
        except AccessError:
            pass
        else:
            leaked.append('command_status')
    assert not leaked, f'Normal draft schema migration lost original source ACL: {leaked}'


def test_options_keeps_legacy_link_on_its_actual_historical_issue(invoices):
    c = invoices
    old = c.c.c.setup(accepted=6)
    quote = c.quote(old, supplied_by=c.s.supplier)
    first = c.ready(old, [quote]); issued = c.issue(old, first)[0]['order']
    source = c.service.create_legacy_link(c.user, {'purchase_id': old.purchase['id'],
        'purchase_version': c.current(old.purchase)['version'], 'posting_id': old.received.posting['id'],
        'order_ref': {'kind': 'legacy', 'order_id': issued['order_id'], 'issue_id': issued['id']},
        'quantity': '3', 'unit': '台', 'net_amount': '120', 'tax_amount': '15', 'freight_amount': '4',
        'reason': '真实旧订单第一版批准关联', 'idempotency_key': key()})['record']
    source, material = c.approve_source(source)
    link = c.service.apply_legacy_link(c.user, source['id'], {'version': source['version'],
        'material_id': material['id'], 'idempotency_key': key()})['link']
    second = c.ready(old, [quote], previous=issued)
    next_issue = c.issue(old, second)[0]['order']
    assert next_issue['revision'] == 2 and next_issue['order_id'] == issued['order_id']
    options = c.service.options(c.user, old.purchase['id'])
    selected = [r for r in options['receipts'] if r.get('legacy_link_id') == link['id']]
    assert len(selected) == 1 and selected[0]['order_ref']['issue_id'] == issued['id']
    unlinked = [r for r in options['legacy_receipts'] if r['posting_id'] == old.received.posting['id']]
    assert len(unlinked) == 1, 'A partial approved link must leave the unlinked real fragment selectable.'
    assert (unlinked[0]['net_quantity'], unlinked[0]['remaining_unlinked_quantity']) == ('6', '3')
    source = c.service.create_legacy_link(c.user, {'purchase_id': old.purchase['id'],
        'purchase_version': c.current(old.purchase)['version'], 'posting_id': old.received.posting['id'],
        'order_ref': {'kind': 'legacy', 'order_id': next_issue['order_id'], 'issue_id': next_issue['id']},
        'quantity': '3', 'unit': '台', 'net_amount': '120', 'tax_amount': '15', 'freight_amount': '4',
        'reason': '真实剩余三台明确关联第二版原订单', 'idempotency_key': key()})['record']
    source, material = c.approve_source(source)
    next_link = c.service.apply_legacy_link(c.user, source['id'], {'version': source['version'],
        'material_id': material['id'], 'idempotency_key': key()})['link']
    complete = c.service.options(c.user, old.purchase['id'])
    assert old.received.posting['id'] not in {r['posting_id'] for r in complete['legacy_receipts']}
    fragments = [r for r in complete['receipts'] if r.get('legacy_link_id') in {link['id'], next_link['id']}]
    assert len(fragments) == 2
    assert {(r['legacy_link_id'], r['order_ref']['issue_id']) for r in fragments} == {
        (link['id'], issued['id']), (next_link['id'], next_issue['id'])}


def test_options_keeps_two_same_purchase_allocations_on_corresponding_order_lines(invoices):
    c = invoices
    purchase = c.s.originals[0]
    second = next(a for a in c.store.list(ALLOCATIONS, c.user)
        if a['purchase_id'] == purchase['id'] and a['lot_id'] != c.s.lot_id)
    source = c.planning.create_plan(c.user, {'version': c.current(purchase)['version'],
        'origins': [{'purchase_id': purchase['id'], 'version': c.current(purchase)['version'],
            'expected_epoch': 1, 'retained_amount': '0', 'retained_reason': ''}],
        'lots': [{'key': 'split', 'title': '同原需求两份额同批'}],
        'lines': [{'key': str(i), 'purchase_id': purchase['id'], 'lot_key': 'split', 'quantity': '3',
            'amount_cap': '150', 'item_label': '同一原需求独立份额'} for i in range(2)],
        'releases': [{'allocation_id': second['id'], 'quantity': '6', 'amount': '300'}],
        'reason': '释放未发行后续份额并明确拆为同批两条，未触动原已执行份额', 'idempotency_key': key()})['record']
    source = c.approve(source)
    plan = c.planning.apply_plan(c.user, source['id'], {'version': source['version'],
        'origin_versions': {purchase['id']: c.current(purchase)['version']}, 'idempotency_key': key()})['plan']
    allocations = [a for a in c.store.list(ALLOCATIONS, c.user) if a['lot_id'] == plan['lot_ids'][0]]
    quote = c.quote(SimpleNamespace(purchase=purchase), supplied_by=c.s.supplier, quantity='3',
        net_amount='100', tax_amount='10', freight_amount='1', total_amount='111')
    source = c.orders.create_order(c.user, {'version': 1, 'lot_id': plan['lot_ids'][0],
        'lines': [{'allocation_id': a['id'], 'quote_id': quote.source['id']} for a in allocations],
        'selection_reason': '逐份额对照相同合格报价', 'single_source_reason': '同规格设备合并供应', 'idempotency_key': key()})['record']
    source, material = c.approve_source(source)
    order = c.orders.issue_order(c.user, source['id'], {'version': source['version'],
        'origin_versions': {purchase['id']: c.current(purchase)['version']}, 'order_number': 'REVIEW-' + key(),
        'issue_date': c.today.isoformat(), 'material_id': material['id'], 'idempotency_key': key()})['order']
    batch = c.receipts.prepare(c.user, {'version': order['version'], 'order_id': order['order_id'],
        'origin_versions': {purchase['id']: c.current(purchase)['version']},
        'lines': [{'order_line_id': line['id'], 'accepted_quantity': '1', 'rejected_quantity': '0',
            'received_date': c.today.isoformat(), 'evidence': '逐条实际独立份额验收'} for line in order['lines']],
        'idempotency_key': key()})
    approved = []
    for receipt in batch['receipts']:
        c.file(receipt); approved.append(c.approve(c.current(receipt)))
    posted = c.receipts.post(c.user, batch['batch']['id'], {'version': batch['batch']['version'],
        'receipt_versions': {r['id']: r['version'] for r in approved}, 'idempotency_key': key()})
    options = c.service.options(c.user, purchase['id'])
    found = [r for r in options['receipts'] if r.get('binding_id') in {b['id'] for b in posted['bindings']}]
    assert len(found) == 2
    for row in found:
        line = next(line for line in order['lines'] if line['id'] == row['order_ref']['order_line_id'])
        binding = next(b for b in posted['bindings'] if b['id'] == row['binding_id'])
        assert line['allocation_id'] == binding['allocation_id']


def test_independent_actors_reverse_project_order_cannot_double_cover_same_costs(invoices, monkeypatch):
    c = invoices
    actor_two = c.second_admin()
    costs, projects = {}, []
    for purchase in c.s.originals:
        reservation = c.store.get(RESERVATIONS, c.current(purchase)['domain_locks']['budget_reservation'], c.user)
        budget = c.current({'id': reservation['budget_record_id']})
        project = c.project(); baseline = c.baseline(project, budget, '1000', absorb=[purchase['id']])[0]
        projects.append(project['id'])
        expense, material = c.create('expense', {'category': '独立并发成本', 'amount': '50', 'currency': 'CNY',
            'expense_date': c.today.isoformat(), 'purpose': '真实项目成本只能覆盖同一经济片段一次'}, material=True)
        receipt = next(r for r in c.posted['receipts'] if r['values']['request_id'] == purchase['id'])
        costs[purchase['id']] = c.post(project, expense, material, baseline, receipt=receipt)[0]['entry']
    sources, requests = [], []
    for i, actor in enumerate((c.user, actor_two)):
        invoice = c.registered(c.invoice_body(lines=[{'key': str(j), 'kind': 'goods', 'description': '独立真实票面一台',
            'quantity': '1', 'unit': '台', 'net_amount': '37.5', 'tax_amount': '3.75', 'gross_amount': '41.25'}
            for j in range(2)])).result['invoice']
        body = c.match_body(invoice)
        if i:
            body['lines'].reverse()
            body['origin_versions'] = dict(reversed(list(body['origin_versions'].items())))
        body['coverage_grants'] = []
        for row in body['lines']:
            line = next(line for line in c.order['lines'] if line['id'] == row['order_ref']['order_line_id'])
            body['coverage_grants'].append({'cost_entry_id': costs[line['purchase_id']]['id'],
                'payable_key': row['key'], 'debt_component_id': 'net', 'amount': '37.5',
                'economic_slice_key': 'same-actual-original-device'})
        source = c.service.create_match(actor, body)['record']; source, material = c.approve_source(source)
        sources.append(source)
        requests.append({'version': source['version'], 'material_id': material['id'],
            'origin_versions': {p['id']: c.current(p)['version'] for p in c.s.originals}, 'idempotency_key': key()})
    barrier = Barrier(2)
    timings = {}
    stage_stats, lock_events = defaultdict(lambda: defaultdict(lambda: {'count': 0, 'seconds': 0, 'max_seconds': 0})), []
    from hive.enterprise.procurement_settlement_base import SettlementBase
    from hive.enterprise.procurement_financial_floor import FinancialFloor
    from hive.enterprise.procurement_invoice_capacity import InvoiceCapacity
    from hive.enterprise import procurement_allocation_effects, procurement_settlement_base
    from hive.enterprise.records import stable_id
    project_keys = {stable_id(c.user.tenant_id, 'project-execution-project', p): p for p in projects}
    def profiled(label, method):
        def measured(*args, **kwargs):
            started = monotonic()
            try:
                return method(*args, **kwargs)
            finally:
                thread = current_thread().name
                if thread.startswith('n-review-'):
                    elapsed = monotonic() - started
                    stat = stage_stats[thread][label]
                    stat['count'] += 1; stat['seconds'] += elapsed
                    stat['max_seconds'] = max(stat['max_seconds'], elapsed)
        return measured
    for cls, methods in [(SettlementBase, ['context', 'lock_projects', 'lock', 'fact']),
                         (FinancialFloor, ['evaluate', 'commit_coverages_locked']),
                         (InvoiceCapacity, ['order_basis', 'state', 'ensure_locked'])]:
        for method in methods:
            monkeypatch.setattr(cls, method, profiled(cls.__name__ + '.' + method, getattr(cls, method)))
    def traced_lock(original):
        def locked(store, con, lock_id):
            thread = current_thread().name
            if not thread.startswith('n-review-'):
                return original(store, con, lock_id)
            event = {'thread': thread, 'lock': project_keys.get(lock_id, lock_id), 'project': lock_id in project_keys,
                     'start': monotonic()}
            lock_events.append(event)
            try:
                return original(store, con, lock_id)
            finally:
                event['elapsed'] = monotonic() - event['start']
        return locked
    for module in [procurement_allocation_effects, procurement_settlement_base]:
        monkeypatch.setattr(module, 'lock_key', traced_lock(module.lock_key))
    if hasattr(c.store, 'pool'):
        from hive.postgres import Connection
        monkeypatch.setattr(Connection, 'execute', profiled('SQL.execute', Connection.execute))
    def run(i):
        barrier.wait(timeout=20)
        started = monotonic()
        try:
            return c.service.apply_match((c.user, actor_two)[i], sources[i]['id'], requests[i])
        except Exception as error:
            return error
        finally:
            timings[i] = round(monotonic() - started, 3)
    frozen = c.facts(RESERVATIONS, COSTS)
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix='n-review-') as executor:
        results = [future.result(timeout=50) for future in [executor.submit(run, i) for i in (0, 1)]]
    artifact = {'timings': timings, 'results': [type(r).__name__ + ': ' + str(r)[:300] for r in results],
                'stage_stats': stage_stats, 'lock_events': lock_events, 'projects': projects}
    Path('.hive/diagnostics/N-REVIEW-race-' + ('postgres' if hasattr(c.store, 'pool') else 'sqlite') + '.json').write_text(
        json.dumps(artifact, ensure_ascii=False, indent=2), encoding='utf-8')
    assert sum(isinstance(r, dict) for r in results) == 1
    assert sum(isinstance(r, ConflictError) for r in results) == 1, {
        'timings': timings, 'results': [type(r).__name__ + ': ' + str(r)[:300] for r in results]}
    assert len(c.store.list(PAYABLES, c.user)) == len(c.store.list(INVOICE_MATCHES, c.user)) == 2
    assert len(c.store.list(COVERAGES, c.user)) == 2
    c.assert_frozen(frozen)
    winner = next(i for i, r in enumerate(results) if isinstance(r, dict))
    assert c.service.apply_match((c.user, actor_two)[winner], sources[winner]['id'], requests[winner])['replayed']


def test_coordinator_credit_restore_and_failed_edge_commit_keep_original_keys_atomic(economics, monkeypatch):
    e = economics; c = e.c
    source, request = e.transition('cost_credit')
    first = e.coordinator.apply(c.user, source['id'], request)
    release = first['coverage_changes'][0]
    adjustment = first['operation_result']['adjustment']
    restored_source = e.coordinator.create(c.user, {'anchor_id': e.purchase['id'],
        'operation': 'cost_credit_reverse', 'target_id': adjustment['id'],
        'kernel_request': {'version': c.current(e.project)['version'], 'purchase_version': c.current(e.purchase)['version'],
            'reason': '依真实核对冲销原成本贷项并恢复明确覆盖', 'idempotency_key': key()},
        'coverage_changes': [{'action': 'restore', 'release_id': release['id'], 'amount': '15'}],
        'reason': '原实际成本与经济覆盖恢复必须同一次批准提交', 'idempotency_key': key()})['record']
    restored_source, material = c.approve_source(restored_source)
    restore_request = {'version': restored_source['version'], 'material_id': material['id'], 'idempotency_key': key()}
    before = c.facts(ADJUSTMENTS, ADJUSTMENT_REVERSALS, COVERAGES, COVERAGE_RELEASES, COVERAGE_RESTORES, COMMANDS, RECORDS, HISTORY)
    commit = e.coordinator.floor.commit_coverage_changes_locked
    def fail_after_actual_child_and_edge(*args, **kwargs):
        result = commit(*args, **kwargs)
        assert result
        raise RuntimeError('independent fault after actual old child and restored edge')
    monkeypatch.setattr(e.coordinator.floor, 'commit_coverage_changes_locked', fail_after_actual_child_and_edge)
    with pytest.raises(RuntimeError, match='actual old child'):
        e.coordinator.apply(c.user, restored_source['id'], restore_request)
    c.assert_frozen(before)
    monkeypatch.setattr(e.coordinator.floor, 'commit_coverage_changes_locked', commit)
    result = e.coordinator.apply(c.user, restored_source['id'], restore_request)
    scope = next(s for s in result['financial_floor']['scopes'] if s['allocation_id'] == e.edge['allocation_id'])
    assert (scope['C'], scope['D'], scope['X'], scope['F']) == ('120', '82.5', '75', '127.5')
    assert e.coordinator.apply(c.user, restored_source['id'], restore_request)['replayed']
    assert len(c.store.list(ADJUSTMENT_REVERSALS, c.user)) == len(c.store.list(COVERAGE_RESTORES, c.user)) == 1


def test_legacy_debt_blocks_old_k3_budget_cut_and_inadequate_retained_adoption(invoices):
    c = invoices
    old = c.c.c.setup(accepted=6)
    quote = c.quote(old, supplied_by=c.s.supplier)
    formal = c.ready(old, [quote]); issued = c.issue(old, formal)[0]['order']
    order_ref = {'kind': 'legacy', 'order_id': issued['order_id'], 'issue_id': issued['id']}
    source = c.service.create_legacy_link(c.user, {'purchase_id': old.purchase['id'],
        'purchase_version': c.current(old.purchase)['version'], 'posting_id': old.received.posting['id'],
        'order_ref': order_ref, 'quantity': '3', 'unit': '台', 'net_amount': '120', 'tax_amount': '15',
        'freight_amount': '4', 'reason': '核对真实旧票单货的三台明确组成', 'idempotency_key': key()})['record']
    source, material = c.approve_source(source)
    link = c.service.apply_legacy_link(c.user, source['id'], {'version': source['version'],
        'material_id': material['id'], 'idempotency_key': key()})['link']
    invoice = c.registered(c.invoice_body(lines=[{'key': 'old', 'kind': 'goods', 'description': '真实旧设备发票',
        'quantity': '3', 'unit': '台', 'net_amount': '120', 'tax_amount': '15', 'gross_amount': '135'}])).result['invoice']
    body = {'invoice_id': invoice['id'], 'expected_invoice_epoch': 0,
        'origin_versions': {old.purchase['id']: c.current(old.purchase)['version']},
        'lines': [{'key': 'old', 'invoice_line_id': invoice['lines'][0]['id'], 'order_ref': order_ref,
            'receipt_ref': {'posting_id': old.received.posting['id'], 'legacy_link_id': link['id']},
            'quantity': '3', 'unit': '台', 'net_amount': '120', 'tax_amount': '15', 'gross_amount': '135',
            'component_allocations': [{'invoice_component': 'net', 'order_component': 'net', 'amount': '120'},
                {'invoice_component': 'tax', 'order_component': 'tax', 'amount': '15'}],
            'due_basis': {'type': 'invoice_date', 'date': c.today.isoformat(), 'reason': '明确旧原票起算'}}],
        'reason': '旧未绑定履约明确人工批准认债', 'idempotency_key': key()}
    source = c.service.create_match(c.user, body)['record']; source, material = c.approve_source(source)
    c.service.apply_match(c.user, source['id'], {'version': source['version'], 'material_id': material['id'],
        'origin_versions': {old.purchase['id']: c.current(old.purchase)['version']}, 'idempotency_key': key()})
    frozen = c.facts(RECORDS, HISTORY, RESERVATIONS, PAYABLES)
    with pytest.raises(ConflictError, match='金融'):
        c.change(old, '10', '134')
    c.assert_frozen(frozen)
    body = {'version': c.current(old.purchase)['version'], 'origins': [{'purchase_id': old.purchase['id'],
        'version': c.current(old.purchase)['version'], 'expected_epoch': 0, 'retained_amount': '134',
        'retained_reason': '旧已收履约由原需求保留，未来四台转新份额', 'adopt_issue_id': issued['id']}],
        'lots': [{'key': 'next', 'title': '接管原旧订单剩余四台'}],
        'lines': [{'key': 'remain', 'purchase_id': old.purchase['id'], 'lot_key': 'next', 'quantity': '4',
            'amount_cap': '366', 'item_label': '原需求剩余真实待交设备'}], 'releases': [],
        'reason': '保留旧履约并精确接管当前旧订单剩余覆盖', 'idempotency_key': key()}
    with pytest.raises(ConflictError, match='金融'):
        c.planning.create_plan(c.user, body)
    c.assert_frozen(frozen)
    body['origins'][0]['retained_amount'] = '135'; body['lines'][0]['amount_cap'] = '365'
    body['idempotency_key'] = key()
    source = c.planning.create_plan(c.user, body)['record']; material = c.file(source); source = c.approve(c.current(source))
    c.planning.apply_plan(c.user, source['id'], {'version': source['version'],
        'origin_versions': {old.purchase['id']: c.current(old.purchase)['version']}, 'material_id': material['id'],
        'idempotency_key': key()})
    from hive.enterprise.procurement_financial_floor import FinancialFloor
    with c.store._read_snapshot() as con:
        floor = FinancialFloor(c.service.base).evaluate(con, c.user, [old.purchase['id']])
    retained = next(s for s in floor['scopes'] if s['allocation_id'] is None)
    assert (retained['D'], retained['cap'], retained['F']) == ('135', '135', '135')
