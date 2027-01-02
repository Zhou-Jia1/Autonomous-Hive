"""Actual allocated two-origin local orders and independently approved receipts."""
import uuid
from types import SimpleNamespace

import pytest
from test_procurement_sourcing import sourcing as sourcing_fixture
from test_procurement_sourcing import operations, project_cost, decimal_case, decimal_pg_url

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.procurement import POSTINGS, RESERVATIONS
from hive.store import ConflictError

sourcing = sourcing_fixture


@pytest.fixture
def lots(sourcing):
    from hive.enterprise.procurement_planning import ProcurementPlanningService
    from hive.enterprise.procurement_lot_orders import ProcurementLotService
    from hive.enterprise.procurement_batch_receipts import ProcurementBatchReceiptService
    c = sourcing
    c.records.install(c.user, APP_BY_KEY['procurement_planning'])
    planning, orders, receipts = ProcurementPlanningService(c.store, c.materials), ProcurementLotService(c.store, c.materials), ProcurementBatchReceiptService(c.store, c.materials)

    def setup():
        originals = []
        for actor in (c.user, c.member):
            budget = c.budget('1000')
            p = c.create('purchase_request', {'items': '按原责任的真实设备份额', 'quantity': 10, 'unit': '台',
                'budget': '500', 'currency': 'CNY', 'reason': '保留原需求责任和明确资金归属'}, approve=False, actor=actor)[0]
            c.procurement.reserve(actor, p['id'], {'version': p['version'], 'budget_record_id': budget['id'], 'idempotency_key': uuid.uuid4().hex})
            originals.append(c.approve(c.current(p)))
        frozen = c.facts(RESERVATIONS)
        body = {'version': originals[0]['version'], 'origins': [{'purchase_id': p['id'], 'version': p['version'],
            'expected_epoch': 0, 'retained_amount': '0', 'retained_reason': ''} for p in originals],
            'lots': [{'key': 'first', 'title': '合并首批'}, {'key': 'second', 'title': '拆分后续批'}],
            'lines': [{'key': f'{i}-{key}', 'purchase_id': p['id'], 'lot_key': key, 'quantity': quantity,
                       'amount_cap': cap, 'item_label': '保持每条原需求物品行'} for i,p in enumerate(originals)
                      for key,quantity,cap in [('first','4','200'),('second','6','300')]],
            'releases': [], 'reason': '两原需求各自分为两批，合并执行且不移动原预算', 'idempotency_key': uuid.uuid4().hex}
        source = planning.create_plan(c.user, body)['record']
        source = c.approve(source)
        applied = planning.apply_plan(c.user, source['id'], {'version': source['version'],
            'origin_versions': {p['id']:c.current(p)['version'] for p in originals}, 'idempotency_key': uuid.uuid4().hex})
        c.assert_frozen(frozen)
        lot_id = applied['plan']['lot_ids'][0]
        from hive.enterprise.procurement_allocation_effects import ALLOCATIONS
        allocations = [line for line in c.store.list(ALLOCATIONS,c.user) if line['lot_id']==lot_id]
        quantity = allocations[0]['quantity']
        supplier = c.supplier()
        quotes = [c.quote(SimpleNamespace(purchase=p), supplied_by=supplier, quantity=quantity,
                   net_amount='150', tax_amount='15', freight_amount='5', total_amount='170') for p in originals]
        quote_map = {q.source['values']['purchase_id']:q for q in quotes}
        order_body = {'version':1,'lot_id':lot_id,'lines':[{'allocation_id':a['id'],'quote_id':quote_map[a['purchase_id']].source['id']} for a in allocations],
            'selection_reason':'同规格份额逐行比对原件与税费条件', 'single_source_reason':'同一合格供应商提供整批设备，保留逐行明确总价',
            'idempotency_key':uuid.uuid4().hex}
        order_source = orders.create_order(c.user,order_body)['record']
        order_material = c.file(order_source)
        order_source = c.approve(order_source)
        issue_body = {'version':order_source['version'],'origin_versions':{p['id']:c.current(p)['version'] for p in originals},
            'order_number':'BATCH-'+uuid.uuid4().hex, 'issue_date':c.today.isoformat(),'material_id':order_material['id'],
            'idempotency_key':uuid.uuid4().hex}
        issued = orders.issue_order(c.user,order_source['id'],issue_body)
        return SimpleNamespace(**locals())

    return SimpleNamespace(**{**vars(c), **locals()})


def test_two_origins_two_lots_real_order_and_atomic_original_receipts(lots):
    c = lots
    s = c.setup()
    order = s.issued['order']
    assert len(order['lines']) == 2 and order['total_amount'] == '340'
    assert {c.current(p)['owner_id'] for p in s.originals} == {c.user.user_id,c.member.user_id}
    body = {'version':order['version'],'order_id':order['order_id'],
        'origin_versions':{p['id']:c.current(p)['version'] for p in s.originals},
        'lines':[{'order_line_id':line['id'],'accepted_quantity':'2','rejected_quantity':'1',
                  'received_date':c.today.isoformat(),'evidence':'实际逐件验收，本批合格2、拒收1'} for line in order['lines']],
        'idempotency_key':uuid.uuid4().hex}
    prepared = c.receipts.prepare(c.user,body)
    assert len(prepared['receipts'])==2 and all(row['status']=='draft' for row in prepared['receipts'])
    postbody = {'version':prepared['batch']['version'], 'receipt_versions':{row['id']:row['version'] for row in prepared['receipts']},'idempotency_key':uuid.uuid4().hex}
    with pytest.raises(ConflictError): c.receipts.post(c.user,prepared['batch']['id'],postbody)
    approved=[]
    for receipt in prepared['receipts']:
        c.file(receipt); approved.append(c.approve(c.current(receipt)))
    postbody['receipt_versions']={row['id']:row['version'] for row in approved}
    result = c.receipts.post(c.user,prepared['batch']['id'],postbody)
    assert len(result['postings'])==len(result['bindings'])==2
    assert all(row['accepted_quantity']=='2' and row['rejected_quantity']=='1' for row in result['postings'])
    replay=c.receipts.post(c.user,prepared['batch']['id'],postbody)
    assert replay['replayed'] and {row['id'] for row in replay['postings']}=={row['id'] for row in result['postings']}
    assert len(c.store.list(POSTINGS,c.user))==2
    first = result['postings'][0]
    origin = next(p for p in s.originals if p['id']==first['purchase_id'])
    returned_old = SimpleNamespace(purchase=origin, received=SimpleNamespace(
        source=c.current({'id':first['receipt_id']}), posting=first))
    returned = c.create_return(returned_old,'1')
    c.confirm(returned_old,returned)
    from hive.enterprise.procurement_allocation_effects import AllocationEffects
    bound = next(row for row in result['bindings'] if row['posting_id']==first['id'])
    with c.store._read_snapshot() as connection:
        state = AllocationEffects(c.store,c.materials).allocation_state(connection,c.user,bound['allocation_id'])
        assert state['net_received']=='1' and state['returned']=='1'
    replacement_body = {**body,'origin_versions':{p['id']:c.current(p)['version'] for p in s.originals},
        'lines':[{'order_line_id':bound['order_line_id'],'accepted_quantity':'1','rejected_quantity':'0',
                  'received_date':c.today.isoformat(),'evidence':'实际退回后补验一件，不重复原合格量'}],
        'idempotency_key':uuid.uuid4().hex}
    replacement = c.receipts.prepare(c.user,replacement_body)
    child=replacement['receipts'][0]; c.file(child); child=c.approve(c.current(child))
    replaced=c.receipts.post(c.user,replacement['batch']['id'],{'version':replacement['batch']['version'],
        'receipt_versions':{child['id']:child['version']},'idempotency_key':uuid.uuid4().hex})
    assert len(replaced['postings'])==1 and len(c.store.list(POSTINGS,c.user))==3
    with c.store._read_snapshot() as connection:
        assert AllocationEffects(c.store,c.materials).allocation_state(connection,c.user,bound['allocation_id'])['net_received']=='2'


def test_number_quantity_schema_cannot_round_large_decimal_in_child_receipt():
    from hive.enterprise.procurement_batch_receipts import ProcurementBatchReceiptService
    with pytest.raises(ValueError):
        ProcurementBatchReceiptService._schema_quantity({'type':'number'},'9007199254740993')
    assert ProcurementBatchReceiptService._schema_quantity({'type':'decimal'},'9007199254740993.01')=='9007199254740993.01'


def test_second_actual_posting_failure_rolls_back_first_posting_and_all_bindings(lots, monkeypatch):
    from hive.enterprise.procurement_allocation_effects import RECEIPT_BINDINGS, RECEIPT_POSTS
    from hive.enterprise.records import RECORDS, HISTORY
    c=lots; s=c.setup(); order=s.issued['order']
    body={'version':order['version'],'order_id':order['order_id'],
        'origin_versions':{p['id']:c.current(p)['version'] for p in s.originals},
        'lines':[{'order_line_id':line['id'],'accepted_quantity':'1','received_date':c.today.isoformat(),
                  'evidence':'逐行实际核验原始实物后登记'} for line in order['lines']], 'idempotency_key':uuid.uuid4().hex}
    prepared=c.receipts.prepare(c.user,body)
    approved=[]
    for receipt in prepared['receipts']:
        c.file(receipt); approved.append(c.approve(c.current(receipt)))
    request={'version':prepared['batch']['version'],'receipt_versions':{row['id']:row['version'] for row in approved},'idempotency_key':uuid.uuid4().hex}
    original=c.facts(POSTINGS,RECEIPT_BINDINGS,RECEIPT_POSTS,RECORDS,HISTORY)
    kernel=c.receipts.sourcing.procurement._post_receipt_locked
    count=0
    def fail_second(*args,**kwargs):
        nonlocal count
        count+=1
        if count==2: raise RuntimeError('Injected second SQL posting failure after the first actual insert')
        return kernel(*args,**kwargs)
    monkeypatch.setattr(c.receipts.sourcing.procurement,'_post_receipt_locked',fail_second)
    with pytest.raises(RuntimeError,match='second SQL'):
        c.receipts.post(c.user,prepared['batch']['id'],request)
    assert count==2
    c.assert_frozen(original)
    monkeypatch.setattr(c.receipts.sourcing.procurement,'_post_receipt_locked',kernel)
    result=c.receipts.post(c.user,prepared['batch']['id'],request)
    assert len(result['postings'])==len(result['bindings'])==2


@pytest.mark.parametrize('disposition',['revise','close'])
def test_revised_order_disables_older_prepared_batch_but_preserves_original_prepare_receipt(lots,disposition):
    c=lots; s=c.setup(); order=s.issued['order']
    request={'version':order['version'],'order_id':order['order_id'],
        'origin_versions':{p['id']:c.current(p)['version'] for p in s.originals},
        'lines':[{'order_line_id':line['id'],'accepted_quantity':'1','received_date':c.today.isoformat(),
                  'evidence':'准备后尚未完成登记的实际收货清单'} for line in order['lines']], 'idempotency_key':uuid.uuid4().hex}
    pending=c.receipts.prepare(c.user,request)
    approved=[]
    for child in pending['receipts']:
        c.file(child);approved.append(c.approve(c.current(child)))
    if disposition=='revise':
        create_body={**s.order_body,'previous_issue_id':order['id'],'idempotency_key':uuid.uuid4().hex}
        source=c.orders.create_order(c.user,create_body)['record']
        material=c.file(source);source=c.approve(c.current(source))
        issued=c.orders.issue_order(c.user,source['id'],{'version':source['version'],
            'origin_versions':{p['id']:c.current(p)['version'] for p in s.originals},
            'order_number':order['order_number'],'issue_date':c.today.isoformat(),'material_id':material['id'],
            'idempotency_key':uuid.uuid4().hex})['order']
        assert issued['revision']==2 and issued['order_id']==order['order_id']
    else:
        from hive.enterprise.procurement_allocation_effects import ALLOCATIONS
        allocations={row['id']:row for row in c.store.list(ALLOCATIONS,c.user)}
        close={'version':c.current(s.originals[0])['version'],
            'origins':[{'purchase_id':p['id'],'version':c.current(p)['version'],'expected_epoch':1,
                'retained_amount':'0','retained_reason':''} for p in s.originals], 'lots':[],'lines':[],
            'releases':[{'allocation_id':line['allocation_id'],'quantity':allocations[line['allocation_id']]['quantity'],
                'amount':allocations[line['allocation_id']]['amount_cap'],'close_order_id':order['order_id']} for line in order['lines']],
            'reason':'明确关闭订单全部未交覆盖并释放原份额，保留原单与准备记录','idempotency_key':uuid.uuid4().hex}
        source=c.planning.create_plan(c.user,close)['record'];material=c.file(source);source=c.approve(c.current(source))
        c.planning.apply_plan(c.user,source['id'],{'version':source['version'],
            'origin_versions':{p['id']:c.current(p)['version'] for p in s.originals},'material_id':material['id'],
            'idempotency_key':uuid.uuid4().hex})
    with c.store._read_snapshot() as connection:
        with pytest.raises(ConflictError,match='版本|关闭'):
            c.receipts.validate_postable(connection,c.user,pending['batch'])
    facts=c.planning.summary(c.user,pending['batch']['id'])
    current_batch=next(batch for lot in facts['lots'] for batch in lot['receipts'] if batch['id']==pending['batch']['id'])
    assert current_batch['actions']['post'] is False
    # A committed preparation is still a real historical receipt, even though
    # current action availability correctly requires a new preparation.
    replay=c.receipts.prepare(c.user,request)
    assert replay['replayed'] and replay['batch']['id']==pending['batch']['id']
    post={'version':pending['batch']['version'],'receipt_versions':{row['id']:row['version'] for row in approved},
          'idempotency_key':uuid.uuid4().hex}
    with pytest.raises(ConflictError,match='版本|关闭'):
        c.receipts.post(c.user,pending['batch']['id'],post)
    assert not c.store.list(POSTINGS,c.user)
