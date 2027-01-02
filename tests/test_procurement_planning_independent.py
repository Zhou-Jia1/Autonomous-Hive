"""Independent real-service checks for allocation execution and recovery.

The test databases are disposable SQLite files and isolated actual PostgreSQL
schemas. Business approval, files, ownership transfers and accounting use their
normal services; only response loss and independent test-user provisioning are
injected. No requests are made to a running application.
"""
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from types import SimpleNamespace

import pytest
from test_procurement_lot_smoke import lots as lots_fixture
from test_procurement_lot_smoke import sourcing, operations, project_cost, decimal_case, decimal_pg_url

from hive.enterprise.lifecycle import LifecycleService
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement import POSTINGS, RESERVATIONS
from hive.enterprise.procurement_allocation_effects import (
    ALLOCATIONS, ORIGIN_HEADS, PLANS, RECEIPT_BINDINGS, RECEIPT_POSTS, AllocationEffects,
)
from hive.enterprise.project_cost import COSTS
from hive.store import AccessError, ConflictError, NotFoundError

lots = lots_fixture


def key():
    return uuid.uuid4().hex


def originals_with_projects(c):
    result = []
    for index, actor in enumerate((c.user, c.member)):
        budget = c.budget('1000')
        purchase = c.create('purchase_request', {
            'items': f'独立原需求{index}', 'quantity': 10, 'unit': '台',
            'budget': '500', 'currency': 'CNY', 'reason': '明确原责任与项目资金',
        }, approve=False, actor=actor)[0]
        c.procurement.reserve(actor, purchase['id'], {
            'version': purchase['version'], 'budget_record_id': budget['id'], 'idempotency_key': key(),
        })
        purchase = c.approve(c.current(purchase))
        project = c.project()
        baseline = c.baseline(project, budget, '1000', absorb=[purchase['id']])[0]
        result.append((c.current(purchase), project, baseline))
    return result


def body_for(c, originals):
    return {
        'version': c.current(originals[0])['version'],
        'origins': [{'purchase_id': p['id'], 'version': c.current(p)['version'],
                     'expected_epoch': 0, 'retained_amount': '0', 'retained_reason': ''}
                    for p in originals],
        'lots': [{'key': 'joined', 'title': '独立核验合并批'}],
        'lines': [{'key': str(index), 'purchase_id': p['id'], 'lot_key': 'joined',
                   'quantity': '10', 'amount_cap': '500', 'item_label': p['values']['items']}
                  for index, p in enumerate(originals)],
        'releases': [], 'reason': '保留全部原需求和原资金，以批准分配接续执行',
        'idempotency_key': key(),
    }


def prepare_actual_receipts(c, setup, quantity='1'):
    order = setup.issued['order']
    prepared = c.receipts.prepare(c.user, {
        'version': order['version'], 'order_id': order['order_id'],
        'origin_versions': {p['id']: c.current(p)['version'] for p in setup.originals},
        'lines': [{'order_line_id': line['id'], 'accepted_quantity': quantity,
                   'rejected_quantity': '0', 'received_date': c.today.isoformat(),
                   'evidence': '独立复核实际原验收，逐条核对设备'} for line in order['lines']],
        'idempotency_key': key(),
    })
    approved = []
    for receipt in prepared['receipts']:
        c.file(receipt)
        approved.append(c.approve(c.current(receipt)))
    request = {'version': prepared['batch']['version'],
               'receipt_versions': {r['id']: r['version'] for r in approved},
               'idempotency_key': key()}
    return prepared, request


def project_split_order(c):
    projects = originals_with_projects(c)
    originals = [row[0] for row in projects]
    body = body_for(c, originals)
    body['lots'] = [{'key': 'joined', 'title': '真实项目首批'}, {'key': 'later', 'title': '原项目后续批'}]
    body['lines'] = [{
        'key': f'{index}-{name}', 'purchase_id': p['id'], 'lot_key': name,
        'quantity': quantity, 'amount_cap': cap, 'item_label': p['values']['items'],
    } for index, p in enumerate(originals)
        for name, quantity, cap in [('joined', '4', '200'), ('later', '6', '300')]]
    plan = c.planning.create_plan(c.user, body)['record']
    plan = c.approve(plan)
    applied = c.planning.apply_plan(c.user, plan['id'], {
        'version': plan['version'], 'origin_versions': {p['id']: c.current(p)['version'] for p in originals},
        'idempotency_key': key(),
    })
    lot_id = applied['plan']['lot_ids'][0]
    allocations = [row for row in c.store.list(ALLOCATIONS, c.user) if row['lot_id'] == lot_id]
    supplier = c.supplier()
    quotes = {p['id']: c.quote(SimpleNamespace(purchase=p), supplied_by=supplier,
                quantity='4', net_amount='150', tax_amount='15', freight_amount='5', total_amount='170')
              for p in originals}
    source = c.orders.create_order(c.user, {
        'version': 1, 'lot_id': lot_id,
        'lines': [{'allocation_id': a['id'], 'quote_id': quotes[a['purchase_id']].source['id']} for a in allocations],
        'selection_reason': '同一供应商分别报价原需求份额，金额明确',
        'single_source_reason': '实际同批设备供应且保留原报价凭据', 'idempotency_key': key(),
    })['record']
    material = c.file(source)
    source = c.approve(c.current(source))
    issued = c.orders.issue_order(c.user, source['id'], {
        'version': source['version'], 'origin_versions': {p['id']: c.current(p)['version'] for p in originals},
        'order_number': 'INDEPENDENT-' + key(), 'issue_date': c.today.isoformat(),
        'material_id': material['id'], 'idempotency_key': key(),
    })
    return SimpleNamespace(**locals())


def test_independent_actors_reverse_multi_project_apply_has_one_winner_without_moving_funds(lots):
    c = lots
    projects = originals_with_projects(c)
    originals = [row[0] for row in projects]
    actor_two = c.second_admin()
    sources = []
    for ordered in (originals, list(reversed(originals))):
        source = c.planning.create_plan(c.user, body_for(c, ordered))['record']
        sources.append(c.approve(source))
    frozen_funds = c.facts(RESERVATIONS)
    requests = [{'version': source['version'],
                 'origin_versions': {p['id']: c.current(p)['version'] for p in originals},
                 'idempotency_key': key()} for source in sources]
    barrier = Barrier(2)

    def run(index):
        barrier.wait(timeout=20)
        try:
            return c.planning.apply_plan((c.user, actor_two)[index], sources[index]['id'], requests[index])
        except ConflictError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, index) for index in (0, 1)]
        results = [future.result(timeout=45) for future in futures]
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(isinstance(result, ConflictError) for result in results) == 1
    assert len(c.store.list(PLANS, c.user)) == 1
    assert len(c.store.list(ALLOCATIONS, c.user)) == len(c.store.list(ORIGIN_HEADS, c.user)) == 2
    c.assert_frozen(frozen_funds)
    for purchase, project, baseline in projects:
        state = next(row for row in c.planning.summary(c.user, purchase['id'])['origins']
                     if row['id'] == purchase['id'])
        assert state['balance']['unallocated'] == '0'
        assert state['funding']['project_id'] == project['id']


def test_normal_team_owner_handover_keeps_allocation_and_issued_order_usable(lots):
    c = lots
    setup = c.setup()
    purchase = setup.originals[0]
    before = c.facts(PLANS, ALLOCATIONS, RESERVATIONS)
    LifecycleService(c.store).handover(c.user, {
        'source_user_id': c.user.user_id, 'target_user_id': c.member.user_id,
        'records': [{'record_id': purchase['id'], 'version': c.current(purchase)['version']}],
        'reason': '正式团队责任交接，原采购与分配事实保留', 'idempotency_key': key(),
    })
    summary = c.planning.summary(c.user, purchase['id'])
    origin = next(row for row in summary['origins'] if row['id'] == purchase['id'])
    assert origin['responsibility_at_apply']['user_id'] == c.user.user_id
    assert origin['responsibility_at_apply']['captured_at']
    assert origin['responsibility_current']['user_id'] == c.member.user_id
    prepared, request = prepare_actual_receipts(c, setup)
    posted = c.receipts.post(c.user, prepared['batch']['id'], request)
    assert len(posted['postings']) == 2
    c.assert_frozen(before)


def test_actual_batch_commit_response_loss_recovers_original_postings_and_bindings(lots, monkeypatch):
    c = lots
    setup = c.setup()
    prepared, request = prepare_actual_receipts(c, setup)
    transaction = c.store._transaction

    @contextmanager
    def committed_then_lost():
        with transaction() as connection:
            yield connection
        raise OSError('independent probe: actual COMMIT succeeded, response lost')

    with monkeypatch.context() as patch:
        patch.setattr(c.store, '_transaction', committed_then_lost)
        with pytest.raises(OSError, match='actual COMMIT succeeded'):
            c.receipts.post(c.user, prepared['batch']['id'], request)
    original_postings = c.facts(POSTINGS, RECEIPT_BINDINGS, RECEIPT_POSTS)
    assert len(original_postings[POSTINGS]) == 2
    recovered = c.receipts.post(c.user, prepared['batch']['id'], request)
    assert recovered['replayed']
    assert {r['id'] for r in recovered['postings']} == {r['id'] for r in original_postings[POSTINGS]}
    c.assert_frozen(original_postings)
    with pytest.raises(ConflictError):
        c.receipts.post(c.user, prepared['batch']['id'], {**request, 'version': request['version'] + 1})


def test_independent_actors_cannot_post_two_approved_batches_past_net_order_coverage(lots):
    c = lots
    setup = c.setup()
    actor_two = c.second_admin()
    first = prepare_actual_receipts(c, setup, quantity='3')
    second = prepare_actual_receipts(c, setup, quantity='3')
    barrier = Barrier(2)

    def run(index):
        batch, request = (first, second)[index]
        barrier.wait(timeout=20)
        try:
            return c.receipts.post((c.user, actor_two)[index], batch['batch']['id'], request)
        except ConflictError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, index) for index in (0, 1)]
        results = [future.result(timeout=45) for future in futures]
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(isinstance(result, ConflictError) for result in results) == 1
    assert len(c.store.list(POSTINGS, c.user)) == len(c.store.list(RECEIPT_BINDINGS, c.user)) == 2
    assert len(c.store.list(RECEIPT_POSTS, c.user)) == 1
    with c.store._read_snapshot() as connection:
        for allocation in setup.allocations:
            state = AllocationEffects(c.store, c.materials).allocation_state(connection, c.user, allocation['id'])
            assert state['net_received'] == '3' and state['remaining'] == '1'


def test_real_project_cost_is_limited_by_its_receipt_allocation_not_global_budget(lots):
    c = lots
    setup = project_split_order(c)
    prepared, request = prepare_actual_receipts(c, setup, quantity='2')
    posted = c.receipts.post(c.user, prepared['batch']['id'], request)
    posting = posted['postings'][0]
    purchase, project, baseline = next(row for row in setup.projects if row[0]['id'] == posting['purchase_id'])
    receipt = c.current({'id': posting['receipt_id']})
    frozen = c.facts(COSTS, RESERVATIONS)
    excess, excess_file = c.expense('200.01')
    with pytest.raises(ConflictError, match='份额'):
        c.post(project, excess, excess_file, baseline, receipt=receipt)
    c.assert_frozen(frozen)
    actual, actual_file = c.expense('200')
    result, _ = c.post(project, actual, actual_file, baseline, receipt=receipt)
    assert result['entry']['purchase_receipt_id'] == receipt['id']
    assert result['entry']['purchase_id'] == purchase['id']
    allocation_id = next(row['allocation_id'] for row in posted['bindings'] if row['posting_id'] == posting['id'])
    with c.store._read_snapshot() as connection:
        state = AllocationEffects(c.store, c.materials).allocation_state(connection, c.user, allocation_id)
        assert state['current_cost'] == state['active_amount_cap'] == '200'


def test_old_unbound_actual_cost_after_adoption_uses_explicit_retained_amount(lots):
    c = lots
    purchase, project, baseline = originals_with_projects(c)[0]
    receipt = c.create('purchase_receipt', {
        'request_id': purchase['id'], 'accepted_quantity': 6, 'rejected_quantity': 0,
        'received_date': c.today.isoformat(), 'evidence': '接管前原整单实际六台验收',
    }, approve=False)[0]
    c.file(receipt)
    receipt = c.approve(c.current(receipt))
    posting = c.procurement.post_receipt(c.user, receipt['id'], {
        'version': receipt['version'], 'idempotency_key': key(),
    })['posting']
    expense, material = c.expense('140')
    cost = c.post(project, expense, material, baseline, receipt=receipt)[0]['entry']
    old = SimpleNamespace(purchase=purchase, p=project, cost=cost,
                          received=SimpleNamespace(source=receipt, posting=posting))
    order = c.ready(old)
    issued = c.issue(old, order)[0]
    body = body_for(c, [purchase])
    body['origins'][0].update(retained_amount='300', retained_reason='原实际履约费用明确保留三百',
                              adopt_issue_id=issued['order']['id'])
    body['lines'][0].update(quantity='4', amount_cap='200')
    source = c.planning.create_plan(c.user, body)['record']
    adoption_file = c.file(source)
    source = c.approve(c.current(source))
    c.planning.apply_plan(c.user, source['id'], {
        'version': source['version'], 'origin_versions': {purchase['id']: c.current(purchase)['version']},
        'material_id': adoption_file['id'], 'idempotency_key': key(),
    })
    frozen = c.facts(COSTS, POSTINGS, RESERVATIONS)
    excess, excess_file = c.expense('160.01')
    with pytest.raises(ConflictError, match='保留金额'):
        c.post(project, excess, excess_file, baseline, receipt=receipt)
    c.assert_frozen(frozen)
    actual, actual_file = c.expense('160')
    c.post(project, actual, actual_file, baseline, receipt=receipt)
    state = next(row for row in c.planning.summary(c.user, purchase['id'])['origins']
                 if row['id'] == purchase['id'])
    assert state['legacy_cost'] == state['balance']['retained_amount'] == '300'
    assert state['balance']['legacy_net_received'] == '6'
    assert len(c.store.list(POSTINGS, c.user)) == 1


def test_reversing_real_k3_credit_cannot_exceed_a_later_approved_allocation_cap(lots):
    c = lots
    setup = project_split_order(c)
    prepared, request = prepare_actual_receipts(c, setup, quantity='2')
    posted = c.receipts.post(c.user, prepared['batch']['id'], request)
    posting = posted['postings'][0]
    purchase, project, baseline = next(row for row in setup.projects if row[0]['id'] == posting['purchase_id'])
    receipt = c.current({'id': posting['receipt_id']})
    actual, actual_file = c.expense('200')
    cost = c.post(project, actual, actual_file, baseline, receipt=receipt)[0]['entry']
    old = SimpleNamespace(purchase=purchase, p=project, cost=cost,
                          received=SimpleNamespace(source=receipt, posting=posting))
    returned = c.create_return(old, '1')
    credit = c.credit(old, returned, '50')
    adjustment = c.apply_credit(old, credit)[0]['adjustment']
    with c.store._read_snapshot() as connection:
        states = [AllocationEffects(c.store, c.materials).allocation_state(connection, c.user, a['id'])
                  for a in setup.allocations]
    body = body_for(c, setup.originals)
    body['origins'] = [{**row, 'expected_epoch': 1} for row in body['origins']]
    body['lots'], body['lines'] = [], []
    body['releases'] = [{'allocation_id': state['id'], 'quantity': state['ordered_open'],
                         'amount': '50' if state['purchase_id'] == purchase['id'] else '0',
                         'close_order_id': setup.issued['order']['order_id']} for state in states]
    source = c.planning.create_plan(c.user, body)['record']
    closure_file = c.file(source)
    source = c.approve(c.current(source))
    c.planning.apply_plan(c.user, source['id'], {
        'version': source['version'], 'origin_versions': {p['id']: c.current(p)['version'] for p in setup.originals},
        'material_id': closure_file['id'], 'idempotency_key': key(),
    })
    with c.store._read_snapshot() as connection:
        state = AllocationEffects(c.store, c.materials).allocation_state(connection, c.user,
            next(a['id'] for a in setup.allocations if a['purchase_id'] == purchase['id']))
        assert state['current_cost'] == state['active_amount_cap'] == '150'
    from hive.enterprise.procurement_effects import ADJUSTMENT_REVERSALS
    frozen = c.facts(COSTS, ADJUSTMENT_REVERSALS)
    with pytest.raises(ConflictError, match='份额'):
        c.reverse_credit(old, adjustment)
    c.assert_frozen(frozen)


def test_supplier_revocation_closes_new_order_and_bound_receipt_all_read_surfaces(lots):
    c = lots
    setup = c.setup()
    prepared, request = prepare_actual_receipts(c, setup)
    c.receipts.post(c.user, prepared['batch']['id'], request)
    receipt = c.current(prepared['receipts'][0])
    material_id = receipt['material_ids'][0]
    AccessPolicy(c.store).save(c.user, 'supplier', {
        'version': 0, 'fields': {'qualification': {'read': []}},
    })
    reads = [
        lambda: c.records.get(c.member, setup.order_source['id']),
        lambda: c.records.history(c.member, setup.order_source['id']),
        lambda: c.records.get(c.member, receipt['id']),
        lambda: c.records.history(c.member, receipt['id']),
        lambda: c.materials.list(c.member, receipt['id']),
        lambda: c.materials.download(c.member, material_id),
        lambda: c.processes.get(c.member, receipt['last_process_id']),
        lambda: c.planning.summary(c.member, setup.originals[0]['id']),
        lambda: c.orders.quote_options(c.member, setup.lot_id),
        lambda: c.planning.command_status(c.user, prepared['batch']['id'], 'receipt_post', request['idempotency_key']),
    ]
    for read in reads:
        with pytest.raises(AccessError):
            read()
    for kind, identifier in [('procurement_lot_order_source', setup.order_source['id']),
                             ('purchase_receipt', receipt['id'])]:
        rows, count = c.records.records(c.member, object_key=kind)
        assert rows == [] and count == 0
        assert identifier not in c.records.export_csv(c.member, kind)


def test_prepared_receipt_original_schema_reference_is_kept_after_normal_draft_migration(lots):
    c = lots
    setup = c.setup()
    project = c.project()
    with c.store._read_snapshot() as connection:
        schema = c.records._schema(connection, c.user, 'purchase_receipt')
    original_fields = schema['fields']
    schema = c.records.revise_schema(c.user, 'purchase_receipt', {
        'version': schema['version'], 'fields': [*original_fields, {
            'key': 'inspection_project', 'label': '原验收依据项目', 'type': 'string',
            'required': True, 'reference_key': 'project',
        }],
    })
    order = setup.issued['order']
    prepare_key = key()
    prepared = c.receipts.prepare(c.user, {
        'version': order['version'], 'order_id': order['order_id'],
        'origin_versions': {p['id']: c.current(p)['version'] for p in setup.originals},
        'lines': [{'order_line_id': order['lines'][0]['id'], 'accepted_quantity': '1',
                   'received_date': c.today.isoformat(), 'evidence': '依实际项目依据形成原验收草稿',
                   'extra_values': {'inspection_project': project['id']}}],
        'idempotency_key': prepare_key,
    })
    receipt = prepared['receipts'][0]
    material = c.file(receipt)
    schema = c.records.revise_schema(c.user, 'purchase_receipt', {
        'version': schema['version'], 'fields': original_fields,
    })
    receipt = c.current(receipt)
    values = {k: v for k, v in receipt['values'].items() if k != 'inspection_project'}
    receipt = c.records.migrate(c.user, receipt['id'], {
        'version': receipt['version'], 'target_revision': schema['revision'], 'values': values,
    })
    receipt = c.approve(c.current(receipt))
    AccessPolicy(c.store).save(c.user, 'project', {'version': 0, 'fields': {'scope': {'read': []}}})
    checks = {
        'record': lambda: c.records.get(c.member, receipt['id']),
        'history': lambda: c.records.history(c.member, receipt['id']),
        'material_list': lambda: c.materials.list(c.member, receipt['id']),
        'material_verify': lambda: c.materials.verify(c.member, material['id']),
        'material': lambda: c.materials.download(c.member, material['id']),
        'process': lambda: c.processes.get(c.member, receipt['last_process_id']),
        'batch_summary': lambda: c.planning.summary(c.member, prepared['batch']['id']),
        'recovery': lambda: c.planning.command_status(c.user, prepared['batch']['id'], 'receipt_prepare', prepare_key),
    }
    leaked = []
    for surface, read in checks.items():
        try:
            read()
        except AccessError:
            pass
        else:
            leaked.append(surface)
    rows, _ = c.records.records(c.member, object_key='purchase_receipt')
    if receipt['id'] in {row['id'] for row in rows}:
        leaked.append('list')
    if receipt['id'] in c.records.export_csv(c.member, 'purchase_receipt'):
        leaked.append('export')
    assert leaked == [], f'Original receipt-schema reference bypassed by normal draft migration: {leaked}'


def test_current_required_receipt_schema_and_exact_decimals_are_enforced_atomically(lots):
    from hive.enterprise.procurement_allocation_effects import PREPARATIONS, RECEIPT_BATCHES
    from hive.enterprise.records import HISTORY, RECORDS
    c = lots
    setup = c.setup()
    project = c.project()
    with c.store._read_snapshot() as connection:
        schema = c.records._schema(connection, c.user, 'purchase_receipt')
    fields = [{**field, 'type': 'decimal', 'minimum': '0'} if field['key'] in {'accepted_quantity', 'rejected_quantity'}
              else field for field in schema['fields']]
    c.records.revise_schema(c.user, 'purchase_receipt', {
        'version': schema['version'], 'fields': [*fields,
            {'key': 'inspection_reference', 'label': '实际检验批号', 'type': 'string', 'required': True},
            {'key': 'inspection_project', 'label': '真实检验项目', 'type': 'string',
             'required': True, 'reference_key': 'project'}],
    })
    order = setup.issued['order']
    request = {
        'version': order['version'], 'order_id': order['order_id'],
        'origin_versions': {p['id']: c.current(p)['version'] for p in setup.originals},
        'lines': [{'order_line_id': line['id'], 'accepted_quantity': '0.125', 'rejected_quantity': '0',
                   'received_date': c.today.isoformat(), 'evidence': '精确数量与实际检验批次逐行对应',
                   'extra_values': {'inspection_project': project['id'], 'inspection_reference': 'REAL-INSPECTION'}}
                  for line in order['lines']],
        'idempotency_key': key(),
    }
    del request['lines'][1]['extra_values']['inspection_reference']
    frozen = c.facts(RECORDS, HISTORY, PREPARATIONS, RECEIPT_BATCHES)
    with pytest.raises(ValueError):
        c.receipts.prepare(c.user, request)
    c.assert_frozen(frozen)
    request['lines'][1]['extra_values']['inspection_reference'] = 'SECOND-INSPECTION'
    prepared = c.receipts.prepare(c.user, request)
    assert len(prepared['receipts']) == 2
    approved = []
    for receipt in prepared['receipts']:
        assert receipt['values']['accepted_quantity'] == '0.125'
        assert receipt['values']['inspection_project'] == project['id']
        assert receipt['schema_snapshot'][-2]['key'] == 'inspection_reference'
        c.file(receipt)
        approved.append(c.approve(c.current(receipt)))
    posted = c.receipts.post(c.user, prepared['batch']['id'], {
        'version': prepared['batch']['version'], 'receipt_versions': {r['id']: r['version'] for r in approved},
        'idempotency_key': key(),
    })
    assert len(posted['postings']) == 2
    assert all(row['accepted_quantity'] == '0.125' for row in posted['postings'])


@pytest.mark.parametrize('entry', ['create', 'issue'])
def test_subset_supplier_order_writes_only_selected_origin_but_keeps_whole_lot_read_acl(lots, entry):
    c = lots
    setup = c.setup()
    lot_id = next(identifier for identifier in setup.applied['plan']['lot_ids'] if identifier != setup.lot_id)
    allocation = next(row for row in c.store.list(ALLOCATIONS, c.user)
                      if row['lot_id'] == lot_id and c.current({'id': row['purchase_id']})['owner_id'] == c.member.user_id)
    purchase = c.current({'id': allocation['purchase_id']})
    other = next(p for p in setup.originals if p['id'] != purchase['id'])
    supplier = c.supplier(actor=c.member)
    quote = c.quote(SimpleNamespace(purchase=purchase), supplied_by=supplier, actor=c.member,
                    quantity='6', net_amount='200', tax_amount='20', freight_amount='10', total_amount='230')
    # The member can inspect the whole lot but owns/domain-controls only the
    # selected original. This is a normal same-team purchase, not an admin race.
    options = c.orders.quote_options(c.member, lot_id)
    assert len(options['allocations']) == 2
    disabled = []
    summary = c.planning.summary(c.member, lot_id)
    if not next(row for row in summary['lots'] if row['id'] == lot_id)['actions']['create_order']:
        disabled.append('lot.create_order')
    with c.store._read_snapshot() as connection:
        policy = AccessPolicy(c.store)
        assert policy.access(connection, c.member, c.current(purchase))['actions']['domain']
        assert not policy.access(connection, c.member, c.current(other))['actions']['domain']
    other_before = c.current(other)['version']
    create = {'version': options['version'], 'lot_id': lot_id,
              'lines': [{'allocation_id': allocation['id'], 'quote_id': quote.source['id']}],
              'selection_reason': '仅选择本责任人的此供应商份额；同批其他供应商另行办理',
              'single_source_reason': '本供应商对应的该条份额实际批准报价', 'idempotency_key': key()}
    source = c.orders.create_order(c.member if entry == 'create' else c.user, create)['record']
    material = c.file(source, actor=c.member if entry == 'create' else c.user)
    if entry == 'issue':
        LifecycleService(c.store).handover(c.user, {
            'source_user_id': c.user.user_id, 'target_user_id': c.member.user_id,
            'records': [{'record_id': source['id'], 'version': c.current(source)['version']}],
            'reason': '由本条份额责任人接续真实订单办理', 'idempotency_key': key(),
        })
    source = c.approve(c.current(source), actor=c.member)
    if not c.planning.summary(c.member, source['id'])['actions']['lot_order_issue']:
        disabled.append('source.issue')
    issued = c.orders.issue_order(c.member, source['id'], {
        'version': source['version'], 'origin_versions': {purchase['id']: c.current(purchase)['version']},
        'order_number': 'SUBSET-' + key(), 'issue_date': c.today.isoformat(),
        'material_id': material['id'], 'idempotency_key': key(),
    })
    assert {line['purchase_id'] for line in issued['order']['lines']} == {purchase['id']}
    assert issued['order']['origin_ids'] == [purchase['id']]
    summary = c.planning.summary(c.member, source['id'])
    lot = next(row for row in summary['lots'] if row['id'] == lot_id)
    order = next(row for row in lot['current_orders'] if row['id'] == issued['order']['id'])
    if not order['actions']['prepare_receipt']:
        disabled.append('order.prepare_receipt')
    if not lot['actions']['revise_order']:
        disabled.append('lot.revise_order')
    prepared = c.receipts.prepare(c.member, {
        'version': issued['order']['version'], 'order_id': issued['order']['order_id'],
        'origin_versions': {purchase['id']: c.current(purchase)['version']},
        'lines': [{'order_line_id': issued['order']['lines'][0]['id'], 'accepted_quantity': '1',
                   'received_date': c.today.isoformat(), 'evidence': '本供应商仅对所选原需求实际交付一台'}],
        'idempotency_key': key(),
    })
    receipt = prepared['receipts'][0]
    c.file(receipt, actor=c.member)
    receipt = c.approve(c.current(receipt), actor=c.member)
    summary = c.planning.summary(c.member, prepared['batch']['id'])
    lot = next(row for row in summary['lots'] if row['id'] == lot_id)
    if not next(row for row in lot['receipts'] if row['id'] == prepared['batch']['id'])['actions']['post']:
        disabled.append('batch.post')
    posted = c.receipts.post(c.member, prepared['batch']['id'], {
        'version': prepared['batch']['version'], 'receipt_versions': {receipt['id']: receipt['version']},
        'idempotency_key': key(),
    })
    assert len(posted['postings']) == 1
    assert posted['postings'][0]['purchase_id'] == purchase['id']
    revision = c.orders.create_order(c.member, {
        **create, 'previous_issue_id': issued['order']['id'], 'idempotency_key': key(),
        'selection_reason': '实际验收后修订本供应商订单，保留原订单覆盖和真实收货',
    })['record']
    revision_file = c.file(revision, actor=c.member)
    revision = c.approve(c.current(revision), actor=c.member)
    if not c.planning.summary(c.member, revision['id'])['actions']['lot_order_issue']:
        disabled.append('revision.issue')
    revised = c.orders.issue_order(c.member, revision['id'], {
        'version': revision['version'], 'origin_versions': {purchase['id']: c.current(purchase)['version']},
        'order_number': issued['order']['order_number'], 'issue_date': c.today.isoformat(),
        'material_id': revision_file['id'], 'idempotency_key': key(),
    })
    assert revised['order']['revision'] == 2
    assert revised['order']['order_id'] == issued['order']['order_id']
    other_allocation = next(row for row in c.store.list(ALLOCATIONS, c.user)
                            if row['lot_id'] == lot_id and row['purchase_id'] == other['id'])
    other_quote = c.quote(SimpleNamespace(purchase=other), quantity='6', net_amount='200',
                          tax_amount='20', freight_amount='10', total_amount='230')
    with pytest.raises(AccessError):
        c.orders.create_order(c.member, {
            **create, 'lines': [{'allocation_id': other_allocation['id'], 'quote_id': other_quote.source['id']}],
            'idempotency_key': key(),
        })
    assert c.current(other)['version'] == other_before
    # Choosing a subset must not grant access to a subsequently hidden other
    # origin in the lot's already-approved merged context.
    AccessPolicy(c.store).save(c.user, 'purchase_request', {
        'version': 0, 'actions': {'read': [{'type': 'owner'}]},
    })
    with pytest.raises(AccessError):
        c.orders.quote_options(c.member, lot_id)
    assert disabled == [], f'Legal member actions incorrectly disabled by unrelated origin domain ACL: {disabled}'


@pytest.mark.parametrize('damage', ['missing_pointer', 'missing_revision', 'other_receipt_revision', 'digest_mismatch'])
def test_deliberately_damaged_preparation_first_revision_fails_closed_on_read_and_post(lots, damage):
    """Deliberate ledger damage, distinct from the normal migration regression.

    Only disposable test facts are damaged, after normal prepare/files/approval.
    Neither approved statuses nor the successful business flow are synthesized.
    """
    from hive.enterprise.procurement_allocation_effects import PREPARATIONS
    from hive.enterprise.records import HISTORY
    c = lots
    setup = c.setup()
    prepared, request = prepare_actual_receipts(c, setup)
    receipt = c.current(prepared['receipts'][0])
    other_receipt = prepared['receipts'][1]
    preparations = c.store.list(PREPARATIONS, c.user)
    first = next(row for row in preparations if row['receipt_id'] == receipt['id'])
    second = next(row for row in preparations if row['receipt_id'] == other_receipt['id'])
    assert first['receipt_revision_id'] and second['receipt_revision_id']
    with c.store._transaction() as connection:
        if damage == 'missing_revision':
            connection.execute('DELETE FROM documents WHERE kind=? AND id=? AND tenant_id=?',
                               (HISTORY, first['receipt_revision_id'], c.user.tenant_id))
        else:
            changes = {
                'missing_pointer': {'receipt_revision_id': None},
                'other_receipt_revision': {'receipt_revision_id': second['receipt_revision_id']},
                'digest_mismatch': {'receipt_values_digest': '0' * 64},
            }[damage]
            c.store._update(connection, first, c.user, changes, first['version'])
    frozen = c.facts(POSTINGS, RECEIPT_BINDINGS, RECEIPT_POSTS)
    errors = (AccessError, ConflictError, NotFoundError)
    for read in [lambda: c.records.get(c.member, receipt['id']),
                 lambda: c.records.history(c.member, receipt['id']),
                 lambda: c.materials.download(c.member, receipt['material_ids'][0]),
                 lambda: c.processes.get(c.member, receipt['last_process_id']),
                 lambda: c.planning.summary(c.user, prepared['batch']['id'])]:
        with pytest.raises(errors):
            read()
    for read in [lambda: c.records.records(c.member, object_key='purchase_receipt')[0],
                 lambda: c.records.export_csv(c.member, 'purchase_receipt')]:
        try:
            value = read()
        except errors:
            pass
        else:
            if isinstance(value, list):
                assert receipt['id'] not in {row['id'] for row in value}
            else:
                assert receipt['id'] not in value
    with pytest.raises(errors):
        c.receipts.post(c.user, prepared['batch']['id'], request)
    c.assert_frozen(frozen)
