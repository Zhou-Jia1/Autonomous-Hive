"""Origin responsibility, funds, legacy coverage and atomic demand execution."""
import uuid
import io
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from test_procurement_lot_smoke import lots as lots_fixture
from test_procurement_lot_smoke import sourcing, operations, project_cost, decimal_case, decimal_pg_url

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement import POSTINGS, RESERVATIONS
from hive.enterprise.procurement_allocation_effects import (
    ADOPTIONS, ALLOCATIONS, ORIGIN_HEADS, PLANS, RELEASES, AllocationEffects,
)
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

lots = lots_fixture


def key():
    return uuid.uuid4().hex


@pytest.mark.parametrize('prior_anchor_protocol', [False, True])
def test_original_issue_anchor_recovers_committed_preparation_without_cross_lot_recovery(lots, monkeypatch, prior_anchor_protocol):
    c = lots
    setup = c.setup()
    issue = setup.issued['order']
    if prior_anchor_protocol:
        save = c.receipts.planning._save_command

        def previous_writer(connection, user, source, command_id, fingerprint, action,
                            result_kind, result_id, origins, anchors=()):
            # Reproduce the previously deployed QA writer's omitted issue alias
            # through its real command save path; no persisted row is patched.
            if action == 'receipt_prepare':
                anchors = [anchor for anchor in anchors if anchor != issue['id']]
            return save(connection, user, source, command_id, fingerprint, action,
                        result_kind, result_id, origins, anchors)

        monkeypatch.setattr(c.receipts.planning, '_save_command', previous_writer)
    request = {'version': issue['version'], 'order_id': issue['id'],
        'origin_versions': {p['id']: c.current(p)['version'] for p in setup.originals},
        'lines': [{'order_line_id': issue['lines'][0]['id'], 'accepted_quantity': '1',
                  'received_date': c.today.isoformat(), 'evidence': '原版订单锚点提交后核对真实准备批次'}],
        'idempotency_key': key()}
    prepared = c.receipts.prepare(c.user, request)
    for anchor in (issue['id'], issue['order_id'], prepared['batch']['id']):
        recovered = c.planning.command_status(c.user, anchor, 'receipt_prepare', request['idempotency_key'])
        assert recovered['found'] and recovered['replayed']
        assert recovered['batch']['id'] == prepared['batch']['id']
        assert {r['id'] for r in recovered['receipts']} == {r['id'] for r in prepared['receipts']}
    other_lot = next(lot_id for lot_id in setup.applied['plan']['lot_ids'] if lot_id != setup.lot_id)
    with pytest.raises(ConflictError, match='原命令'):
        c.planning.command_status(c.user, other_lot, 'receipt_prepare', request['idempotency_key'])
    assert not c.store.list(POSTINGS, c.user)


def test_origin_owner_can_reallocate_own_unused_share_in_a_readable_shared_lot(lots):
    c = lots
    setup = c.setup()
    owned = next(p for p in setup.originals if p['owner_id'] == c.member.user_id)
    facts = c.planning.summary(c.member, owned['id'])
    assert facts['actions']['plan_create'] is True
    unused = next(a for lot in facts['lots'] for a in lot['allocations']
                  if a['purchase_id'] == owned['id'] and a['lot_id'] != setup.lot_id)
    body = {'version': c.current(owned)['version'], 'origins': [{
        'purchase_id': owned['id'], 'version': c.current(owned)['version'],
        'expected_epoch': 1, 'retained_amount': '0', 'retained_reason': ''}],
        'lots': [{'key': 'mine', 'title': '本人原需求未履约份额重排'}],
        'lines': [{'key': 'one', 'purchase_id': owned['id'], 'lot_key': 'mine',
                   'quantity': '1', 'amount_cap': '50', 'item_label': '原需求同规格设备'}],
        'releases': [{'allocation_id': unused['id'], 'quantity': '1', 'amount': '50'}],
        'reason': '仅重排本人原需求的未下单份额，完整读取共同历史', 'idempotency_key': key()}
    source = c.planning.create_plan(c.member, body)['record']
    source = c.approve(source)
    assert c.planning.summary(c.member, source['id'])['actions']['plan_apply'] is True
    result = c.planning.apply_plan(c.member, source['id'], {
        'version': source['version'], 'origin_versions': {owned['id']: c.current(owned)['version']},
        'idempotency_key': key()})
    assert result['plan']['origin_ids'] == [owned['id']]


def fresh_origins(c):
    result = []
    for index, actor in enumerate((c.user, c.member)):
        budget = c.budget('1000')
        p = c.create('purchase_request', {'items': f'原需求物品{index}', 'quantity': 10, 'unit': '台',
            'budget': '500', 'currency': 'CNY', 'reason': '按原负责人和原部门资金办理采购'},
            approve=False, actor=actor)[0]
        c.procurement.reserve(actor, p['id'], {'version': p['version'], 'budget_record_id': budget['id'],
                                              'idempotency_key': key()})
        result.append(c.approve(c.current(p)))
    return result


def plan_body(c, origins, *, lines=None, releases=None, lots_=None, **changes):
    with c.store._read_snapshot() as connection:
        states = [c.planning.effects.origin_state(connection, c.user, c.current(p)) for p in origins]
    body = {'version': c.current(origins[0])['version'], 'origins': [
        {'purchase_id': p['id'], 'version': c.current(p)['version'], 'expected_epoch': state['epoch'],
         'retained_amount': state['balance']['retained_amount'], 'retained_reason': '明确保留旧履约承诺而非比例推算'}
        for p, state in zip(origins, states)],
        'lots': lots_ if lots_ is not None else [{'key': 'joined', 'title': '保留原需求的合并批'}],
        'lines': lines if lines is not None else [
            {'key': f'origin-{index}', 'purchase_id': p['id'], 'lot_key': 'joined', 'quantity': '10',
             'amount_cap': '500', 'item_label': p['values']['items']} for index,p in enumerate(origins)],
        'releases': releases or [], 'reason': '明确原需求及各批执行份额，不重新占款', 'idempotency_key': key()}
    return {**body, **changes}


def apply(c, body, *, actual_file=False):
    source = c.planning.create_plan(c.user, body)['record']
    material = c.file(source) if actual_file else None
    source = c.approve(c.current(source))
    request = {'version': source['version'], 'origin_versions': {
        item['purchase_id']: c.current({'id':item['purchase_id']})['version'] for item in body['origins']},
        'idempotency_key': key()}
    if material:
        request['material_id'] = material['id']
    result = c.planning.apply_plan(c.user, source['id'], request)
    return result, source, request


def test_merge_split_keeps_two_original_owners_budgets_and_quantities_then_releases_only_unordered_share(lots):
    c = lots
    old = c.setup()
    before = c.facts(RESERVATIONS)
    second = next(lot for lot in old.applied['plan']['lot_ids'] if lot != old.lot_id)
    shares = [row for row in c.store.list(ALLOCATIONS,c.user) if row['lot_id'] == second]
    moved = shares[0]
    body = plan_body(c, old.originals, lots_=[{'key':'moved','title':'批准转移的后续批'}],
        releases=[{'allocation_id':moved['id'],'quantity':'1','amount':'50'}],
        lines=[{'key':'moved','purchase_id':moved['purchase_id'],'lot_key':'moved','quantity':'1',
                'amount_cap':'50','item_label':'原设备需求份额'}])
    result, source, request = apply(c, body)
    assert len(result['plan']['lot_ids']) == 1
    replay = c.planning.apply_plan(c.user, source['id'], request)
    assert replay['replayed'] and replay['plan']['id'] == result['plan']['id']
    c.assert_frozen(before)
    assert {c.current(p)['owner_id'] for p in old.originals} == {c.user.user_id,c.member.user_id}
    for p in old.originals:
        summary = c.planning.summary(c.user,p['id'])
        state = next(row for row in summary['origins'] if row['id'] == p['id'])
        assert state['balance']['unallocated'] == '0'
        assert state['balance']['allocated_amount_cap'] == '500'
        assert c.current(p)['values']['quantity'] == 10


@pytest.mark.parametrize('invalid', ['quantity','money','missing_owner_origin'])
def test_overallocation_and_release_with_wrong_origin_leave_all_facts_unchanged(lots, invalid):
    c=lots; old=c.setup(); frozen=c.facts(PLANS,ALLOCATIONS,RELEASES,ORIGIN_HEADS,RESERVATIONS)
    line={'key':'excess','purchase_id':old.originals[0]['id'],'lot_key':'extra',
          'quantity':'1','amount_cap':'1','item_label':'不得超配的原需求'}
    if invalid=='money': line.update(quantity='0.01',amount_cap='500')
    origins=old.originals if invalid!='missing_owner_origin' else [old.originals[1]]
    with pytest.raises(ValueError):
        c.planning.create_plan(c.user,plan_body(c,origins,lots_=[{'key':'extra','title':'不能超配'}],lines=[line]))
    c.assert_frozen(frozen)


def test_old_l_coverage_requires_explicit_approved_adoption_and_preserves_old_receipt_and_order_recovery(lots):
    c=lots
    from hive.enterprise.procurement_sourcing import ProcurementSourcingService

    legacy = ProcurementSourcingService(c.store, c.materials)
    # Source fixture setup() is shadowed by the lot fixture; create a genuine old
    # original and receipt with a known key, then issue the real whole-demand PO.
    p=fresh_origins(c)[0]
    receipt=c.create('purchase_receipt',{'request_id':p['id'],'accepted_quantity':6,'rejected_quantity':1,
        'received_date':c.today.isoformat(),'evidence':'接管前实际验收六台、拒收一台'})[0]
    old_key=key(); old_body={'version':receipt['version'],'idempotency_key':old_key}
    posting=c.procurement.post_receipt(c.user,receipt['id'],old_body)['posting']
    original=SimpleNamespace(purchase=c.current(p))
    order=c.ready(original); issued, issue_body=c.issue(original,order)
    body=plan_body(c,[p],lines=[{'key':'remaining','purchase_id':p['id'],'lot_key':'joined',
        'quantity':'4','amount_cap':'200','item_label':'明确接管旧整单待交覆盖'}])
    body['origins'][0].update(retained_amount='300',retained_reason='原实收费用保留300，待交按明确批准上限分配')
    with pytest.raises(ConflictError): c.planning.create_plan(c.user,body)
    body['origins'][0]['adopt_issue_id']=issued['order']['id']
    result, source, request=apply(c,body,actual_file=True)
    adoption=c.store.list(ADOPTIONS,c.user)[0]
    assert adoption['opening_net_received']=='6' and posting['id'] in adoption['opening_posting_ids']
    assert c.current(p)['values']['quantity']==10
    old_read=c.procurement.post_receipt(c.user,receipt['id'],old_body)
    assert old_read['replayed'] and old_read['posting']['id']==posting['id']
    recovered=legacy.command_status(c.user,order.source['id'],'order_issue',issue_body['idempotency_key'])
    assert recovered['order']['id']==issued['order']['id']
    assert recovered['summary']['actions']['create_order'] is False
    with pytest.raises(ConflictError):
        legacy.create_order(c.user,{**order.body,'version':c.current(p)['version'],'previous_issue_id':issued['order']['id'],
                                   'idempotency_key':key()})
    assert len(c.store.list(POSTINGS,c.user))==1


def test_bound_original_receipts_cannot_be_posted_one_at_a_time_outside_atomic_batch(lots):
    c=lots; old=c.setup(); order=old.issued['order']
    request={'version':order['version'],'order_id':order['order_id'],
        'origin_versions':{p['id']:c.current(p)['version'] for p in old.originals},
        'lines':[{'order_line_id':row['id'],'accepted_quantity':'1','rejected_quantity':'0',
            'received_date':c.today.isoformat(),'evidence':'真实分配批次逐行实收'} for row in order['lines']],
        'idempotency_key':key()}
    prepared=c.receipts.prepare(c.user,request)
    for receipt in prepared['receipts']:
        c.file(receipt); c.approve(c.current(receipt))
    frozen=c.facts(POSTINGS)
    with pytest.raises(ConflictError):
        c.procurement.post_receipt(c.user,prepared['receipts'][0]['id'],{
            'version':c.current(prepared['receipts'][0])['version'],'idempotency_key':key()})
    c.assert_frozen(frozen)


@pytest.mark.parametrize('field,value',[('quantity','9'),('budget','499')])
def test_k3_approved_change_cannot_undercut_active_allocation_quantity_or_money(lots,field,value):
    c=lots; old=c.setup(); p=old.originals[0]
    request={'purchase_id':p['id'],'version':c.current(p)['version'],'quantity':'10','budget':'500','currency':'CNY',
        'unit':'台','change_type':'amend','reason':'不得越过既有有效分配','idempotency_key':key(),field:value}
    frozen=c.facts(RESERVATIONS,ALLOCATIONS,ORIGIN_HEADS)
    with pytest.raises(ConflictError): c.operation_service.create_change(c.user,request)
    c.assert_frozen(frozen)


def test_actual_commit_response_loss_recovers_original_plan_without_duplicate_allocation(lots,monkeypatch):
    c=lots; originals=fresh_origins(c); body=plan_body(c,originals)
    transaction=c.store._transaction
    @contextmanager
    def lost_after_commit():
        with transaction() as connection:
            yield connection
        raise OSError('actual SQL COMMIT succeeded; caller did not receive its response')
    monkeypatch.setattr(c.store,'_transaction',lost_after_commit)
    with pytest.raises(OSError): c.planning.create_plan(c.user,body)
    monkeypatch.setattr(c.store,'_transaction',transaction)
    recovered=c.planning.command_status(c.user,originals[0]['id'],'plan_create',body['idempotency_key'])
    assert recovered['found'] and recovered['record']['object_key']=='procurement_allocation_plan'
    repeated=c.planning.create_plan(c.user,body)
    assert repeated['record']['id']==recovered['record']['id']
    assert len([r for r in c.store.list(RECORDS,c.user) if r.get('object_key')=='procurement_allocation_plan'])==1
    assert not c.store.list(ALLOCATIONS,c.user)


def test_original_other_budget_read_revocation_closes_plan_history_process_and_recovery(lots):
    c=lots; originals=fresh_origins(c); body=plan_body(c,originals)
    source=c.planning.create_plan(c.user,body)['record']; material=c.file(source); source=c.approve(c.current(source))
    AccessPolicy(c.store).save(c.user,'budget_plan',{'version':0,'fields':{'planned_amount':{'read':[]}}})
    for read in [lambda:c.records.get(c.member,source['id']),lambda:c.records.history(c.member,source['id']),
        lambda:c.materials.download(c.member,material['id']),lambda:c.processes.get(c.user,source['last_process_id']),
        lambda:c.planning.command_status(c.user,originals[0]['id'],'plan_create',body['idempotency_key'])]:
        with pytest.raises(AccessError): read()


def test_a_non_evidence_empty_attachment_does_not_replace_or_invalidate_the_real_receipt_original(lots):
    c=lots; old=c.setup(); order=old.issued['order']
    prepared=c.receipts.prepare(c.user,{'version':order['version'],'order_id':order['order_id'],
        'origin_versions':{p['id']:c.current(p)['version'] for p in old.originals},
        'lines':[{'order_line_id':row['id'],'accepted_quantity':'1','rejected_quantity':'0',
            'received_date':c.today.isoformat(),'evidence':'实际原件证明本次分行实收'} for row in order['lines']],
        'idempotency_key':key()})
    approved=[]
    for receipt in prepared['receipts']:
        c.materials.upload(c.user,receipt['id'],c.current(receipt)['version'],key(),'empty-appendix.txt',io.BytesIO(b''))
        c.file(receipt)
        approved.append(c.approve(c.current(receipt)))
    result=c.receipts.post(c.user,prepared['batch']['id'],{'version':prepared['batch']['version'],
        'receipt_versions':{row['id']:row['version'] for row in approved},'idempotency_key':key()})
    assert len(result['postings'])==2
