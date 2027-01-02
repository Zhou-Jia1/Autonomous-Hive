"""Real invoice AP, independent account approval and manual cash evidence."""
import json
import uuid
from contextlib import contextmanager
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
from test_procurement_invoices import invoices as invoice_fixture
from test_procurement_invoices import lots,sourcing,operations,project_cost,decimal_case,decimal_pg_url

from hive.enterprise.procurement_finance_contract import (
    ACCOUNTS, FINANCE_SECRETS, PAYMENT_EVENTS, PAYMENT_MATCHES, PAYMENT_MATCH_REVERSALS,
    PAYMENT_PRINCIPAL_BASES, PAYMENT_RESERVATIONS, RESERVATION_RELEASES,
)
from hive.enterprise.procurement_payables import ProcurementPayableService
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

invoices=invoice_fixture

def key():return uuid.uuid4().hex


@pytest.fixture
def payables(invoices):
    c=invoices
    service=ProcurementPayableService(c.store,c.materials)
    registered=c.registered();matched=c.matched(registered.result['invoice'])
    debts=matched.result['payables'];anchor=c.anchor
    independent=c.processes.create_definition(c.user,{'name':'账户独立复核实际节点','nodes':[
        {'id':'review','type':'approval','assignee_ids':[c.member.user_id],'next':'end'},
        {'id':'end','type':'end'}]})
    secret_body={'buyer_id':c.buyer['id'],'supplier_profile_id':c.supplier['id'],
        'account_holder':'隔离实际供应商收款人','account_number':'SYNTHETIC-ONLY-9387265140',
        'bank_name':'隔离本地凭据银行字段，未联网核验','currency':'CNY','idempotency_key':key()}
    secret=c.profiles.submit_secret(c.user,secret_body)
    account_body={'anchor_id':anchor['id'],'version':c.current(anchor)['version'],
        'buyer_id':c.buyer['id'],'supplier_profile_id':c.supplier['id'],'secret_ref':secret['secret_ref'],
        'checker_user_id':c.member.user_id,'reason':'实际复核供应商账户与真实非空资料', 'idempotency_key':key()}
    account_source=c.profiles.create_account(c.user,account_body)['record']
    material=c.file(account_source)
    process=c.processes.start(c.user,{'record_id':account_source['id'],'definition_id':independent['id'],'idempotency_key':key()})
    assert process['status']=='waiting_approval'
    process=c.processes.act(c.member,process['id'],{'version':process['version'],'action':'approve','comment':'本人独立对照实际账户原件'})
    assert process['status']=='completed'
    account_source=c.current(account_source)
    account=c.profiles.apply(c.user,account_source['id'],{'version':account_source['version'],
        'material_id':material['id'],'idempotency_key':key()},'account')['result']

    def base_body():
        return {'anchor_id':anchor['id'],'version':c.current(anchor)['version'],'reason':'实际原件逐项核对后本地协同登记','idempotency_key':key()}
    def applied(source,category):
        source,material=c.approve_source(source)
        body={'version':source['version'],'material_id':material['id'],'idempotency_key':key()}
        return service.apply(c.user,source['id'],body,category),body
    def request_body():
        return {**base_body(),'account_id':account['id'],'lines':[{'payable_id':p['id'],'amount':p['amount']} for p in debts]}
    def actual_payment(request_id=None,reference=None,linked=None,amount='165'):
        body={**base_body(),'account_id':account['id'],'amount':amount,'paid_date':c.today.isoformat(),
            'source_system':'manual-proof','source_reference':reference or key(),
            'request_id':request_id,'linked_event_id':linked,'distinct_payment_reason':'对照独立原件确认确系此笔本地凭据'}
        source=service.create_manual_payment(c.user,body)['record']
        result,_=applied(source,'manual')
        return SimpleNamespace(**locals())
    return SimpleNamespace(**{**vars(c),**locals()})


def test_secret_never_enters_business_source_and_account_requires_actual_independent_approval(payables):
    c=payables
    assert c.profiles.submit_secret(c.user,c.secret_body)==c.secret
    source=c.current(c.account_source)
    assert c.secret_body['account_number'] not in json.dumps(source,ensure_ascii=False)
    assert 'sealed' not in source['values']['finance_data']
    secret=c.store.get(FINANCE_SECRETS,c.secret['secret_ref'],c.user)
    assert c.secret_body['account_number'] not in secret['sealed']
    assert c.account['checker_user_id']==c.member.user_id and c.account['external_verified'] is False
    with pytest.raises(ValueError,match='独立'):
        c.profiles.create_account(c.user,{**c.account_body,'checker_user_id':c.user.user_id,'idempotency_key':key()})
    bad=c.profiles.create_account(c.user,{**c.account_body,'previous_account_id':c.account['id'],'idempotency_key':key()})['record']
    bad,material=c.approve_source(bad)  # creator approval is real, but is not independent checker approval.
    with pytest.raises(ConflictError,match='独立复核'):
        c.profiles.apply(c.user,bad['id'],{'version':bad['version'],'material_id':material['id'],'idempotency_key':key()},'account')
    assert len(c.store.list(ACCOUNTS,c.user))==1


def test_real_two_payable_request_manual_payment_partial_allocations_and_original_replay(payables):
    c=payables
    source=c.service.create_request(c.user,c.request_body())['record'];app,apply=c.applied(source,'request')
    app=app['result'];assert app['amount']=='165'
    with c.store._read_snapshot() as con:
        assert all(c.service.payable_state(con,c.user,p['id'])['reserved_amount']=='82.5' for p in c.debts)
    # Original create replay survives the new reservation, rather than applying
    # current balance checks before returning its already committed source.
    # The original normal key test is covered separately below; applications
    # replay their real original command after all local amounts have moved.
    payment=c.actual_payment(app['id']);event=payment.result['result']
    body={**c.base_body(),'payment_event_id':event['id'],'lines':[
        {'key':str(i),'payable_id':p['id'],'amount':p['amount'],'request_id':app['id']} for i,p in enumerate(c.debts)]}
    settlement=c.service.create_settlement(c.user,body)['record'];result,post=c.applied(settlement,'settlement')
    assert result['result_kind']==PAYMENT_MATCHES
    assert c.service.apply(c.user,settlement['id'],post,'settlement')['replayed']
    assert c.service.create_settlement(c.user,body)['replayed']
    with c.store._read_snapshot() as con:
        for p in c.debts:
            state=c.service.payable_state(con,c.user,p['id'])
            assert state['open_amount']==state['reserved_amount']=='0' and state['settled_amount']=='82.5'
            assert state['status']=='matched_local' and state['bank_status']=='not_connected'
            assert state['aging'] is None
        assert c.service.identity.state(con,c.user,event['id'])['available_amount']=='0'
    assert len(c.store.list(PAYMENT_EVENTS,c.user))==len(c.store.list(PAYMENT_PRINCIPAL_BASES,c.user))==1


def test_unknown_execution_blocks_release_and_does_not_claim_payment(payables):
    c=payables
    req=c.request_body();source=c.service.create_request(c.user,req)['record'];app,_=c.applied(source,'request');app=app['result']
    assert c.service.create_request(c.user,req)['replayed']
    observation=c.service.create_execution_observation(c.user,{**c.base_body(),'request_id':app['id'],'state':'outcome_unknown'})['record']
    c.applied(observation,'execution')
    correction=c.service.create_correction(c.user,{**c.base_body(),'correction_type':'reservation_release','target_ids':[app['id']]})['record']
    with pytest.raises(ConflictError,match='未知'):
        c.applied(correction,'correction')
    assert not c.store.list(PAYMENT_EVENTS,c.user) and not c.store.list(RESERVATION_RELEASES,c.user)


def test_different_transport_key_same_actual_source_never_creates_second_cash(payables):
    c=payables
    first=c.actual_payment(reference='SAME-ACTUAL-REFERENCE')
    second=c.actual_payment(reference='SAME-ACTUAL-REFERENCE')
    assert first.result['result']['id']==second.result['result']['id']
    assert len(c.store.list(PAYMENT_EVENTS,c.user))==len(c.store.list(PAYMENT_PRINCIPAL_BASES,c.user))==1


def test_explicit_installments_and_partial_settlement_preserve_current_and_historical_aging(payables):
    c=payables;p=c.debts[0]
    body={**c.base_body(),'payable_id':p['id'],'expected_epoch':0,'installments':[
        {'key':'first','amount':'40','due_date':(c.today-timedelta(days=10)).isoformat(),
         'basis_type':'invoice_date','basis_date':c.today.isoformat(),'basis_reason':'批准首期合同条款'},
        {'key':'later','amount':'42.5','due_date':(c.today+timedelta(days=20)).isoformat(),
         'basis_type':'fixed_date','basis_date':c.today.isoformat(),'basis_reason':'批准尾款条款'}]}
    source=c.service.create_schedule(c.user,body)['record'];schedule,_=c.applied(source,'schedule');schedule=schedule['result']
    cash=c.actual_payment().result['result']
    source=c.service.create_settlement(c.user,{**c.base_body(),'payment_event_id':cash['id'],'lines':[
        {'key':'first-actual','payable_id':p['id'],'amount':'40','schedule_id':schedule['id'],'installment_key':'first'}]})['record']
    c.applied(source,'settlement')
    with c.store._read_snapshot() as con:
        state=c.service.payable_state(con,c.user,p['id'])
        assert state['open_amount']=='42.5' and state['aging']['not_due']=='42.5' and state['aging']['1_30']=='0'
        prior=c.service.payable_state(con,c.user,p['id'],(c.today-timedelta(days=1)).isoformat())
        assert prior['debt_amount']==prior['settled_amount']=='0' and prior['balance_basis']=='local_recorded_events'


def test_late_same_payment_merge_requires_explicit_duplicate_allocation_reversal(payables):
    c=payables
    first=c.actual_payment(amount='82.5').result['result'];second=c.actual_payment(amount='82.5').result['result']
    lines=[]
    for index,(cash,payable) in enumerate(zip([first,second],c.debts)):
        source=c.service.create_settlement(c.user,{**c.base_body(),'payment_event_id':cash['id'],
            'lines':[{'key':str(index),'payable_id':payable['id'],'amount':'82.5'}]})['record']
        result,_=c.applied(source,'settlement');lines.append(result['result'])
    before=c.facts(PAYMENT_EVENTS,PAYMENT_MATCHES,PAYMENT_MATCH_REVERSALS)
    body={**c.base_body(),'correction_type':'payment_identity_merge','target_ids':[first['id'],second['id']],
        'canonical_event_id':first['id'],'reverse_settlement_ids':[]}
    source=c.service.create_correction(c.user,body)['record']
    with pytest.raises(ConflictError,match='多余'):
        c.applied(source,'correction')
    c.assert_frozen(before)
    source=c.service.create_correction(c.user,{**body,'idempotency_key':key(),
        'reverse_settlement_ids':[lines[1]['id']]})['record']
    result,_=c.applied(source,'correction')
    with c.store._read_snapshot() as con:
        merged=c.service.identity.state(con,c.user,second['id'])
        assert merged['id']==first['id'] and merged['amount']=='82.5' and merged['allocated_amount']=='82.5'
        assert merged['available_amount']=='0'
        assert c.service.payable_state(con,c.user,c.debts[1]['id'])['open_amount']=='82.5'


def test_second_cash_allocation_failure_rolls_back_all_matches_and_releases(payables,monkeypatch):
    c=payables
    source=c.service.create_request(c.user,c.request_body())['record'];app,_=c.applied(source,'request');app=app['result']
    cash=c.actual_payment(app['id']).result['result']
    source=c.service.create_settlement(c.user,{**c.base_body(),'payment_event_id':cash['id'],
        'lines':[{'key':str(i),'payable_id':p['id'],'amount':p['amount'],'request_id':app['id']} for i,p in enumerate(c.debts)]})['record']
    source,material=c.approve_source(source)
    request={'version':source['version'],'material_id':material['id'],'idempotency_key':key()}
    before=c.facts(PAYMENT_MATCHES,RESERVATION_RELEASES,RECORDS)
    actual=c.service.base.fact;count=0
    def second(cn,user,kind,*args,**kwargs):
        nonlocal count
        if kind==PAYMENT_MATCHES:
            count+=1
            if count==2:raise RuntimeError('actual second cash allocation insert failed')
        return actual(cn,user,kind,*args,**kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(c.service.base,'fact',second)
        with pytest.raises(RuntimeError,match='actual second'):
            c.service.apply(c.user,source['id'],request,'settlement')
    assert count==2;c.assert_frozen(before)
    assert c.service.apply(c.user,source['id'],request,'settlement')['result_kind']==PAYMENT_MATCHES


def test_actual_cash_match_commit_response_loss_recovers_same_immutable_lines(payables,monkeypatch):
    c=payables;cash=c.actual_payment().result['result']
    source=c.service.create_settlement(c.user,{**c.base_body(),'payment_event_id':cash['id'],
        'lines':[{'key':str(i),'payable_id':p['id'],'amount':p['amount']} for i,p in enumerate(c.debts)]})['record']
    source,material=c.approve_source(source)
    body={'version':source['version'],'material_id':material['id'],'idempotency_key':key()}
    actual=c.store._transaction
    @contextmanager
    def committed_then_lost():
        with actual() as connection:yield connection
        raise OSError('actual cash match COMMIT succeeded response lost')
    with monkeypatch.context() as patch:
        patch.setattr(c.store,'_transaction',committed_then_lost)
        with pytest.raises(OSError,match='COMMIT succeeded'):
            c.service.apply(c.user,source['id'],body,'settlement')
    result=c.service.apply(c.user,source['id'],body,'settlement')
    assert result['replayed'] and len(c.store.list(PAYMENT_MATCHES,c.user))==2


def test_real_unknown_case_cannot_be_closed_by_comment_and_can_be_assigned(payables):
    c=payables
    source=c.service.create_request(c.user,c.request_body())['record'];app,_=c.applied(source,'request')
    source=c.service.create_execution_observation(c.user,{**c.base_body(),'request_id':app['result']['id'],'state':'outcome_unknown'})['record']
    c.applied(source,'execution')
    cases=c.service.maintain(c.user)['cases'];assert len(cases)==2
    case=cases[0]
    with pytest.raises(ConflictError,match='实际差异'):
        c.service.case_action(c.user,case['id'],{'version':case['version'],'action':'close',
            'comment':'仅有评论不证明执行成功或未执行','idempotency_key':key()})
    assigned=c.service.case_action(c.user,case['id'],{'version':case['version'],'action':'assign',
        'responsible_user_id':c.member.user_id,'comment':'正常转派独立负责人核对实际来源','idempotency_key':key()})
    assert assigned['case']['responsible_user_id']==c.member.user_id


def test_independent_member_and_admin_requests_compete_for_only_owned_payable_without_full_lot_write(payables):
    c=payables
    owned=next(p for p in c.s.originals if p['owner_id']==c.member.user_id)
    payable=next(p for p in c.debts if p['purchase_id']==owned['id'])
    sources=[];requests=[]
    for actor in (c.user,c.member):
        body={**c.base_body(),'anchor_id':owned['id'],'version':c.current(owned)['version'],
              'account_id':c.account['id'],'lines':[{'payable_id':payable['id'],'amount':payable['amount']}]}
        source=c.service.create_request(actor,body)['record'];source,material=c.approve_source(source)
        sources.append(source);requests.append({'version':source['version'],'material_id':material['id'],'idempotency_key':key()})
    with c.store._read_snapshot() as con:
        assert c.service.source_actions(con,c.member,sources[1])['actions']['payment_request_apply']
    barrier=Barrier(2)
    def run(index):
        barrier.wait(timeout=15)
        try:return c.service.apply((c.user,c.member)[index],sources[index]['id'],requests[index],'request')
        except ConflictError:return None
    with ThreadPoolExecutor(max_workers=2) as executor:results=list(executor.map(run,[0,1]))
    assert sum(r is not None for r in results)==1
    assert len(c.store.list(PAYMENT_RESERVATIONS,c.user))==1
    with c.store._read_snapshot() as con:
        assert c.service.payable_state(con,c.user,payable['id'])['reserved_amount']=='82.5'


@pytest.mark.parametrize('paid',[False,True])
def test_actual_advance_transfer_preserves_purpose_and_converts_only_real_cash_to_settlement(payables,paid):
    c=payables;p=c.debts[0]
    body={**c.base_body(),'purchase_id':p['purchase_id'],'allocation_id':p['allocation_id'],
        'buyer_id':c.buyer['id'],'supplier_profile_id':c.supplier['id'],'account_id':c.account['id'],
        'amount':'100','currency':'CNY','due_date':c.today.isoformat(),'order_kind':'allocated',
        'issue_id':c.order['id'],'terms_evidence':'原订单真实条款允许此预付款，独立标准批准'}
    source=c.service.create_advance(c.user,body)['record'];advance,_=c.applied(source,'advance');advance=advance['result']
    event=None
    if paid:
        source=c.service.create_manual_payment(c.user,{**c.base_body(),'account_id':c.account['id'],'amount':'100',
            'paid_date':c.today.isoformat(),'source_system':'manual-advance','source_reference':key(),
            'advance_id':advance['id'],'distinct_payment_reason':'实际原预付款凭据'})['record']
        payment,_=c.applied(source,'manual');event=payment['result']['id']
    else:
        observation=c.service.create_execution_observation(c.user,{**c.base_body(),'advance_id':advance['id'],'state':'outcome_unknown'})['record']
        c.applied(observation,'execution')
        with pytest.raises(ConflictError,match='未知'):
            c.service.create_advance_transfer(c.user,{**c.base_body(),'advance_id':advance['id'],
                'payable_id':p['id'],'amount':'82.5'})
        observation=c.service.create_execution_observation(c.user,{**c.base_body(),'advance_id':advance['id'],'state':'not_executed'})['record']
        c.applied(observation,'execution')
    source=c.service.create_advance_transfer(c.user,{**c.base_body(),'advance_id':advance['id'],
        'payment_event_id':event,'payable_id':p['id'],'amount':'82.5'})['record']
    c.applied(source,'advance_transfer')
    with c.store._read_snapshot() as con:
        state=c.service.payable_state(con,c.user,p['id'])
        assert state['settled_amount']==('82.5' if paid else '0')
        assert state['reserved_amount']==('0' if paid else '82.5')
        from hive.enterprise.procurement_financial_floor import FinancialFloor
        floor=FinancialFloor(c.service.base).evaluate(con,c.user,[p['purchase_id']])
        scope=next(s for s in floor['scopes'] if s['allocation_id']==p['allocation_id'])
        assert scope['A']=='17.5' and scope['D']=='82.5' and scope['F']=='100'


def test_large_manual_principal_partial_match_and_exact_refund_preserve_final_cent(payables):
    c=payables
    principal='9'*50+'.01';refund='9'*47+'916.51'
    cash=c.actual_payment(amount=principal).result['result']
    source=c.service.create_settlement(c.user,{**c.base_body(),'payment_event_id':cash['id'],
        'lines':[{'key':'partial','payable_id':c.debts[0]['id'],'amount':'82.5'}]})['record']
    c.applied(source,'settlement')
    source=c.service.create_correction(c.user,{**c.base_body(),'correction_type':'refund','target_ids':[cash['id']],
        'amount':refund,'source_system':'actual-manual-refund','source_reference':key()})['record']
    c.applied(source,'correction')
    with c.store._read_snapshot() as con:
        state=c.service.identity.state(con,c.user,cash['id'])
        assert state['amount']==principal and state['refunded_amount']==refund
        assert state['allocated_amount']=='82.5' and state['available_amount']=='0'


def test_disabled_independent_checker_closes_account_action_and_activation_consistently(payables):
    from hive.auth import Auth
    c=payables
    source=c.profiles.create_account(c.user,{**c.account_body,'previous_account_id':c.account['id'],
        'version':c.current(c.anchor)['version'],'idempotency_key':key()})['record']
    material=c.file(source)
    process=c.processes.start(c.user,{'record_id':source['id'],'definition_id':c.independent['id'],'idempotency_key':key()})
    c.processes.act(c.member,process['id'],{'version':process['version'],'action':'approve'})
    source=c.current(source)
    auth=Auth(c.store)
    disabled=auth.set_member_status(c.user,c.member.user_id,{'version':0,'enabled':False,'reason':'正常生命周期暂停独立复核人'})
    with c.store._read_snapshot() as con:
        assert c.profiles.source_actions(con,c.user,source)['actions']['account_apply'] is False
    with pytest.raises(AccessError):
        c.profiles.apply(c.user,source['id'],{'version':source['version'],'material_id':material['id'],
            'idempotency_key':key()},'account')
    auth.set_member_status(c.user,c.member.user_id,{'version':disabled['version'],'enabled':True,'reason':'完成核查后正常启用'})
    with c.store._read_snapshot() as con:
        assert c.profiles.source_actions(con,c.user,source)['actions']['account_apply'] is True
