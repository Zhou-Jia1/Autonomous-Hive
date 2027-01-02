"""Actual L/M writer gates; no approved issue/basis is inserted as a positive setup."""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from test_procurement_lot_smoke import lots as lots_fixture
from test_procurement_sourcing import decimal_case as decimal_base
from test_procurement_sourcing import decimal_pg_url, operations, project_cost  # noqa: F401
from test_procurement_sourcing import sourcing as sourcing_fixture
from test_supplier_support import attach_governance, establish_scope, key, register_supplier

from hive.enterprise.organisation import OrganisationService, UnitCreate
from hive.enterprise.procurement_sourcing import COMMANDS, HEADS, ISSUES
from hive.enterprise.records import RECORDS
from hive.enterprise.supplier_state import today
from hive.store import AccessError, ConflictError

sourcing=sourcing_fixture
lots=lots_fixture


@pytest.fixture(params=['sqlite','postgres'])
def decimal_case(request, tmp_path):
    # Use the actual isolated pytest case directory for both database adapters.
    yield from decimal_base.__wrapped__(request, tmp_path)


def governance(c,supplier,purchases,*,admit=True):
    """All sources/materials/reviews use normal services and the real selected supplier."""
    g=attach_governance(SimpleNamespace(**vars(c)))
    g.today=today();g.until=(date.fromisoformat(g.today)+timedelta(days=365)).isoformat()
    g.unit=OrganisationService(g.store).create_unit(g.user,UnitCreate(name='L/M actual governance '+key(),type='company',code=key()))
    g.supplier=supplier
    _,g.policy=establish_scope(g)
    g.mappings=[g.gov_applied({'operation':'origin_mapping','purchase_id':p['id'],'policy_id':g.policy['id']}).result['result'] for p in purchases]
    if admit:
        with g.store._read_snapshot() as connection:
            linked=g.governance.state.link(connection,g.user,supplier['id'])
        if linked is None:
            register_supplier(g)
        g.admission=g.gov_applied({'operation':'admission','supplier_id':supplier['id'],'policy_id':g.policy['id'],
            'decision':'admitted','grade':'A','rule_version':'actual_writer_review_v1','valid_from':g.today,'valid_until':g.until,
            'review_due':g.until,'reviewer_user_ids':[g.user.user_id],'qualification_ids':[],
            'review_basis':'Actual original and human review for the selected L/M commitment'}).result['result']
    return g


def pause(g):
    return g.gov_applied({'operation':'risk','supplier_id':g.supplier['id'],'policy_id':g.policy['id'],
        'decision':'suspend','category':'actual_review','evidence_date':g.today,'description':'Actual reviewed pause before next commitment',
        'valid_from':g.today,'valid_until':g.until,'reviewer_user_ids':[g.user.user_id]})


def test_legacy_order_creation_requires_actual_scoped_admission(sourcing):
    c=sourcing;old=c.setup();quote=c.quote(old)
    governance(c,quote.supplier,[old.purchase],admit=False)
    with pytest.raises(ConflictError,match='身份|准入'):
        c.create_order(old,[quote])


def test_legacy_issue_rechecks_real_pause_after_approved_draft(sourcing):
    c=sourcing;old=c.setup();order=c.ready(old)
    g=governance(c,order.quotes[0].supplier,[old.purchase]);pause(g)
    with pytest.raises(ConflictError,match='暂停'):
        c.issue(old,order)


def test_allocated_revision_creation_requires_admission_for_each_actual_origin(lots):
    c=lots;s=c.setup();supplier=s.quotes[0].supplier
    governance(c,supplier,s.originals,admit=False)
    with pytest.raises(ConflictError,match='身份|准入'):
        c.orders.create_order(c.user,{**s.order_body,'version':1,'previous_issue_id':s.issued['order']['id'],'idempotency_key':key()})


@pytest.mark.parametrize('damage',['missing','null'])
def test_actual_new_ungoverned_issue_cannot_become_legacy_by_removing_basis(sourcing,damage):
    import json

    c=sourcing;old=c.setup();order=c.ready(old);issued,_=c.issue(old,order)
    fact=issued['order']
    # Negative-only deliberate database corruption after a real writer succeeded.
    with c.store._transaction() as connection:
        raw=connection.execute('SELECT data FROM documents WHERE kind=? AND id=?',(ISSUES,fact['id'])).fetchone()['data']
        values=json.loads(raw) if isinstance(raw,str) else dict(raw)
        if damage=='missing':values.pop('supplier_governance_basis')
        else:values['supplier_governance_basis']=None
        connection.execute('UPDATE documents SET data=? WHERE kind=? AND id=?',(c.store._json(values),ISSUES,fact['id']))
    with pytest.raises(ConflictError,match='治理|依据|标记'):
        c.sourcing.summary(c.user,old.purchase['id'])


def test_actual_governed_legacy_issue_freezes_basis_and_replays_after_pause_with_old_fulfilment(sourcing):
    c=sourcing;old=c.setup();quote=c.quote(old)
    g=governance(c,quote.supplier,[old.purchase]);order=c.ready(old,quotes=[quote]);issued,body=c.issue(old,order)
    basis=issued['order']['supplier_governance_basis']
    assert basis['origin_mappings']==[{'purchase_id':old.purchase['id'],'mapping_id':g.mappings[0]['id'],
        'scope_key':g.policy['scope_key'],'policy_id':g.policy['id'],'admission_id':g.admission['id']}]
    marker=c.current(order.source)['domain_locks']['supplier_governance_issue_basis']
    assert marker['issue_id']==issued['order']['id'] and marker['required'] is True
    pause(g)
    assert c.sourcing.create_order(c.user,order.body)['replayed']
    assert c.sourcing.issue_order(c.user,order.source['id'],body)['replayed']
    assert c.sourcing.command_status(c.user,order.source['id'],'order_issue',body['idempotency_key'])['found']
    assert c.sourcing.summary(c.user,old.purchase['id'])['current_order']['id']==issued['order']['id']
    # The original obligation can still receive and return physical goods.
    c.receipt(c.current(old.purchase),accepted=1)
    returned=c.create_return(old,'1');assert c.confirm(old,returned)[0]['return']['quantity']=='1'


def test_null_new_basis_does_not_reassign_old_promise_after_first_mapping(sourcing):
    c=sourcing;old=c.setup();order=c.ready(old);issued,_=c.issue(old,order)
    assert all(row['scope_key'] is None for row in issued['order']['supplier_governance_basis']['origin_mappings'])
    g=governance(c,order.quotes[0].supplier,[old.purchase])
    with c.store._read_snapshot() as connection:
        raw=c.sourcing._raw(connection,c.user,ISSUES,issued['order']['id'])
        assert g.governance.state.historical_mapping(connection,c.user,old.purchase['id'],raw) is None
    assert c.sourcing.summary(c.user,old.purchase['id'])['current_order']['id']==issued['order']['id']
    with pytest.raises(ConflictError,match='承诺范围|原范围'):
        c.create_order(old,order.quotes,previous=issued['order'])


def conditional(g,limits):
    result=g.gov_applied({'operation':'admission','supplier_id':g.supplier['id'],'policy_id':g.policy['id'],
        'decision':'conditional','grade':'A','rule_version':'actual_limit_v2','valid_from':g.today,'valid_until':g.until,
        'review_due':g.until,'reviewer_user_ids':[g.user.user_id],'qualification_ids':[],'limits':limits,
        'review_basis':'Actual operation/currency amounts reviewed','previous_admission_id':g.admission['id']})
    g.admission=result.result['result'];return result


def test_legacy_gate_uses_server_quote_amount_for_conditional_limit(sourcing):
    c=sourcing;old=c.setup();quote=c.quote(old);g=governance(c,quote.supplier,[old.purchase])
    conditional(g,[{'operation':'order_create','currency':'CNY','maximum_amount':'459.99'}])
    with pytest.raises(ConflictError,match='承诺|限|条件'):
        c.create_order(old,[quote])
    assert not c.store.list(ISSUES,c.user)


def test_legacy_increase_and_supplier_change_need_their_own_conditional_operations(sourcing):
    c=sourcing;old=c.setup();supplier=c.supplier()
    first=c.quote(old,supplied_by=supplier)
    increased=c.quote(old,supplied_by=supplier,net_amount='410',tax_amount='53.3',total_amount='471.3')
    other=c.quote(old)
    g=governance(c,supplier,[old.purchase]);order=c.ready(old,quotes=[first]);issued,_=c.issue(old,order)
    conditional(g,[{'operation':'order_create','currency':'CNY','maximum_amount':'500'},
        {'operation':'order_issue','currency':'CNY','maximum_amount':'500'}])
    with pytest.raises(ConflictError,match='承诺|限|条件'):
        c.create_order(old,[increased],previous=issued['order'])
    # The proposed replacement has its own genuine registration and admission.
    register_supplier(g,other.supplier)
    g.supplier=other.supplier
    g.admission=g.gov_applied({'operation':'admission','supplier_id':other.supplier['id'],'policy_id':g.policy['id'],
        'decision':'admitted','grade':'A','rule_version':'other_v1','valid_from':g.today,'valid_until':g.until,'review_due':g.until,
        'reviewer_user_ids':[g.user.user_id],'qualification_ids':[],'review_basis':'Actual second supplier review'}).result['result']
    conditional(g,[{'operation':'order_create','currency':'CNY','maximum_amount':'500'},
        {'operation':'order_issue','currency':'CNY','maximum_amount':'500'}])
    with pytest.raises(ConflictError,match='承诺|限|条件'):
        c.create_order(old,[other],previous=issued['order'])


def allocated_draft(c,quote_changes=None,*,projects=False):
    """Normal two-origin plan, quotes and approved order; no pre-created issue."""
    originals=[]
    for actor in (c.user,c.member):
        budget=c.budget('1000')
        purchase=c.create('purchase_request',{'items':'Actual selected allocation origin','quantity':10,'unit':'台',
            'budget':'500','currency':'CNY','reason':'Actual funded origin'},approve=False,actor=actor)[0]
        c.procurement.reserve(actor,purchase['id'],{'version':purchase['version'],'budget_record_id':budget['id'],'idempotency_key':key()})
        originals.append(c.approve(c.current(purchase)))
        if projects:
            project=c.create('project',{'manager':'Actual manager','due_date':'2026-11-30','scope':'Actual assigned scope','budget':'1000'},actor=actor)[0]
            c.baseline(project,budget,'1000',absorb=[purchase['id']])
    body={'version':c.current(originals[0])['version'],'origins':[{'purchase_id':p['id'],'version':c.current(p)['version'],
        'expected_epoch':0,'retained_amount':'0','retained_reason':''} for p in originals],
        'lots':[{'key':'actual','title':'Actual selected lot'}],
        'lines':[{'key':str(i),'purchase_id':p['id'],'lot_key':'actual','quantity':'10','amount_cap':'500','item_label':'Actual line'} for i,p in enumerate(originals)],
        'releases':[],'reason':'Actual allocation for business gate probe','idempotency_key':key()}
    plan=c.planning.create_plan(c.user,body)['record'];plan=c.approve(plan)
    applied=c.planning.apply_plan(c.user,plan['id'],{'version':plan['version'],'origin_versions':{p['id']:c.current(p)['version'] for p in originals},'idempotency_key':key()})
    from hive.enterprise.procurement_allocation_effects import ALLOCATIONS
    lot_id=applied['plan']['lot_ids'][0];allocations=[a for a in c.store.list(ALLOCATIONS,c.user) if a['lot_id']==lot_id]
    supplier=c.supplier();quotes=[c.quote(SimpleNamespace(purchase=p),supplied_by=supplier,**(quote_changes or {})) for p in originals]
    quote_map={q.source['values']['purchase_id']:q for q in quotes}
    body={'version':1,'lot_id':lot_id,'lines':[{'allocation_id':a['id'],'quote_id':quote_map[a['purchase_id']].source['id']} for a in allocations],
        'selection_reason':'Actual selected originals only','single_source_reason':'Approved technical compatibility','idempotency_key':key()}
    return SimpleNamespace(**locals())


def ready_allocated(c,s,lines=None):
    body={**s.body,'lines':lines or s.body['lines'],'idempotency_key':key()}
    source=c.orders.create_order(c.user,body)['record'];material=c.file(source);source=c.approve(c.current(source))
    allocation_origins={a['id']:a['purchase_id'] for a in s.allocations}
    origins={allocation_origins[line['allocation_id']] for line in body['lines']}
    issue={'version':source['version'],'origin_versions':{p:c.current({'id':p})['version'] for p in origins},
        'order_number':'ACTUAL-'+key(),'issue_date':c.today.isoformat(),'material_id':material['id'],'idempotency_key':key()}
    return SimpleNamespace(**locals())


def test_allocated_gate_freezes_only_selected_origin_and_ignores_unselected_paused_scope(lots):
    c=lots;s=allocated_draft(c)
    chosen=s.originals[0];unselected=s.originals[1]
    g=governance(c,s.supplier,[chosen]);hidden=governance(c,s.supplier,[unselected]);pause(hidden)
    lines=[line for line in s.body['lines'] if next(a['purchase_id'] for a in s.allocations if a['id']==line['allocation_id'])==chosen['id']]
    ready=ready_allocated(c,s,lines);issued=c.orders.issue_order(c.user,ready.source['id'],ready.issue)
    assert issued['order']['origin_ids']==[chosen['id']]
    assert issued['order']['supplier_governance_basis']['origin_mappings']==[{'purchase_id':chosen['id'],
        'mapping_id':g.mappings[0]['id'],'scope_key':g.policy['scope_key'],'policy_id':g.policy['id'],'admission_id':g.admission['id']}]
    pause(g)
    assert c.orders.issue_order(c.user,ready.source['id'],ready.issue)['replayed']
    assert c.orders.create_order(c.user,ready.body)['replayed']


def test_allocated_issue_rechecks_actual_pause_and_aggregated_same_scope_limit(lots):
    c=lots;s=allocated_draft(c);g=governance(c,s.supplier,s.originals);ready=ready_allocated(c,s)
    conditional(g,[{'operation':'order_issue','currency':'CNY','maximum_amount':'919.99'}])
    with pytest.raises(ConflictError,match='承诺|限|条件'):
        c.orders.issue_order(c.user,ready.source['id'],ready.issue)
    conditional(g,[{'operation':'order_issue','currency':'CNY','maximum_amount':'920'}])
    pause(g)
    with pytest.raises(ConflictError,match='暂停'):
        c.orders.issue_order(c.user,ready.source['id'],ready.issue)


def test_private_scoped_authority_denies_other_writer_without_disclosing_its_basis(sourcing):
    c=sourcing;old=c.setup();quote=c.quote(old);g=governance(c,quote.supplier,[old.purchase])
    private=g.gov_applied({'operation':'admission','supplier_id':quote.supplier['id'],'policy_id':g.policy['id'],
        'decision':'admitted','grade':'A','rule_version':'private_review_v2','valid_from':g.today,'valid_until':g.until,'review_due':g.until,
        'reviewer_user_ids':[g.user.user_id],'qualification_ids':[],'review_basis':'PRIVATE-AUTHORITY-BASIS-72911',
        'previous_admission_id':g.admission['id']})
    other=c.second_admin()
    from hive.enterprise.permissions import AccessPolicy
    # A real current field rule restricts the decision basis to its named actor.
    AccessPolicy(c.store).save(c.user,'supplier_admission_source',{'version':0,
        'fields':{'supplier_data':{'read':[{'type':'user','id':c.user.user_id}]}}})
    with pytest.raises(AccessError) as error:
        c.create_order(old,[quote],actor=other)
    for hidden in (private.source['id'],private.result['result']['id'],g.policy['scope_key'],'PRIVATE-AUTHORITY-BASIS-72911'):
        assert hidden not in str(error.value)
    assert not c.store.list(ISSUES,c.user)


def test_same_supplier_scope_change_is_rejected_without_reassigning_old_issue(sourcing):
    c=sourcing;old=c.setup();quote=c.quote(old);g=governance(c,quote.supplier,[old.purchase])
    order=c.ready(old,quotes=[quote]);issued,_=c.issue(old,order)
    _,other_policy=establish_scope(g)
    g.gov_applied({'operation':'admission','supplier_id':quote.supplier['id'],'policy_id':other_policy['id'],
        'decision':'admitted','grade':'A','rule_version':'other_scope_v1','valid_from':g.today,'valid_until':g.until,'review_due':g.until,
        'reviewer_user_ids':[g.user.user_id],'qualification_ids':[],'review_basis':'Actual second independent scope'})
    g.gov_applied({'operation':'origin_mapping','purchase_id':old.purchase['id'],'policy_id':other_policy['id'],
        'previous_mapping_id':g.mappings[0]['id']})
    frozen=c.facts(ISSUES,HEADS,COMMANDS)
    with pytest.raises(ConflictError,match='承诺范围'):
        c.create_order(old,[quote],previous=issued['order'])
    c.assert_frozen(frozen)
    assert c.sourcing.summary(c.user,old.purchase['id'])['current_order']['id']==issued['order']['id']


def test_same_scope_policy_admission_and_mapping_versions_update_only_new_issue_stamp(sourcing):
    c=sourcing;old=c.setup();quote=c.quote(old);g=governance(c,quote.supplier,[old.purchase])
    first=c.ready(old,quotes=[quote]);issued,_=c.issue(old,first)
    fields=('organization_unit_id','category_id','region','enabled','enforcement','required_qualification_types','allowed_grades','valid_from','valid_until','reviewer_user_ids')
    policy=g.gov_applied({**{k:g.policy[k] for k in fields},'operation':'scope_policy','policy_version':'actual_scope_v2',
        'previous_policy_id':g.policy['id']}).result['result']
    admission=g.gov_applied({'operation':'admission','supplier_id':quote.supplier['id'],'policy_id':policy['id'],
        'decision':'admitted','grade':'A','rule_version':'actual_same_scope_v2','valid_from':g.today,'valid_until':g.until,'review_due':g.until,
        'reviewer_user_ids':[g.user.user_id],'qualification_ids':[],'review_basis':'Actual same-scope review',
        'previous_admission_id':g.admission['id']}).result['result']
    mapping=g.gov_applied({'operation':'origin_mapping','purchase_id':old.purchase['id'],'policy_id':policy['id'],
        'previous_mapping_id':g.mappings[0]['id']}).result['result']
    revised=c.ready(old,quotes=[quote],previous=issued['order']);latest,_=c.issue(old,revised)
    assert latest['order']['supplier_governance_basis']['origin_mappings']==[{'purchase_id':old.purchase['id'],
        'mapping_id':mapping['id'],'scope_key':g.policy['scope_key'],'policy_id':policy['id'],'admission_id':admission['id']}]
    with c.store._read_snapshot() as connection:
        actual=c.sourcing._raw(connection,c.user,ISSUES,latest['order']['id'])
        assert g.governance.state.historical_mapping(connection,c.user,old.purchase['id'],actual)['id']==g.mappings[0]['id']


def test_issue_marker_last_metadata_failure_rolls_back_entire_actual_issue_and_retries_original_request(sourcing,monkeypatch):
    c=sourcing;old=c.setup();order=c.ready(old)
    body={'version':c.current(order.source)['version'],'purchase_version':c.current(old.purchase)['version'],
        'order_number':'ATOMIC-'+key(),'issue_date':c.today.isoformat(),'material_id':order.material['id'],'idempotency_key':key()}
    frozen=c.facts(RECORDS,ISSUES,HEADS,COMMANDS);update=c.store._update
    def fail_after_marker(connection,record,actor,changes,expected_version=None):
        result=update(connection,record,actor,changes,expected_version)
        if record['id']==order.source['id'] and 'supplier_governance_issue_basis' in changes.get('domain_locks',{}):
            raise RuntimeError('Injected final actual issue marker failure')
        return result
    monkeypatch.setattr(c.store,'_update',fail_after_marker)
    with pytest.raises(RuntimeError,match='marker failure'):
        c.sourcing.issue_order(c.user,order.source['id'],body)
    c.assert_frozen(frozen)
    monkeypatch.setattr(c.store,'_update',update)
    assert c.sourcing.issue_order(c.user,order.source['id'],body)['order']['source_id']==order.source['id']


@pytest.mark.parametrize('damage',['missing','null','scope'])
def test_actual_allocated_basis_corruption_closes_history_and_original_replay(lots,damage):
    import json

    from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES

    c=lots;s=allocated_draft(c);governance(c,s.supplier,s.originals);ready=ready_allocated(c,s)
    issued=c.orders.issue_order(c.user,ready.source['id'],ready.issue)['order']
    # Negative-only corruption, after the actual writer/file/approval transaction.
    with c.store._transaction() as connection:
        raw=connection.execute('SELECT data FROM documents WHERE kind=? AND id=?',(ORDER_ISSUES,issued['id'])).fetchone()['data']
        values=json.loads(raw) if isinstance(raw,str) else dict(raw)
        if damage=='missing':values.pop('supplier_governance_basis')
        elif damage=='null':values['supplier_governance_basis']=None
        else:
            for row in values['supplier_governance_basis']['origin_mappings']:row['scope_key']='deliberately-corrupt-scope'
            values['supplier_governance_basis']['scopes'][0]['scope_key']='deliberately-corrupt-scope'
        connection.execute('UPDATE documents SET data=? WHERE kind=? AND id=?',(c.store._json(values),ORDER_ISSUES,issued['id']))
    with c.store._read_snapshot() as connection,pytest.raises(ConflictError,match='范围|依据|标记'):
        c.orders.check_issue(connection,c.user,c.orders._raw(connection,c.user,ORDER_ISSUES,issued['id']))
    with pytest.raises(ConflictError,match='范围|依据|标记'):
        c.orders.issue_order(c.user,ready.source['id'],ready.issue)


def test_governed_allocated_order_pause_preserves_actual_invoice_AP_and_exact_refund(lots):
    from test_procurement_invoices import invoices as invoice_factory
    from test_procurement_payables import payables as payable_factory

    c=lots;s=allocated_draft(c,{'net_amount':'375','tax_amount':'37.5','freight_amount':'12.5','total_amount':'425'})
    g=governance(c,s.supplier,s.originals);ready=ready_allocated(c,s)
    issued=c.orders.issue_order(c.user,ready.source['id'],ready.issue)
    pause(g)
    # Compose existing real-service fixtures around this actual governed issue.
    # No issue, posting, AP or approval is inserted or relabelled by the adapter.
    actual=SimpleNamespace(originals=s.originals,supplier=s.supplier,issued=issued)
    invoice_context=invoice_factory.__wrapped__(SimpleNamespace(**{**vars(c),'setup':lambda:actual}))
    finance=payable_factory.__wrapped__(invoice_context)
    assert len(finance.debts)==2 and all(p['amount']=='82.5' for p in finance.debts)
    cash=finance.actual_payment(amount='100').result['result']
    source=finance.service.create_settlement(finance.user,{**finance.base_body(),'payment_event_id':cash['id'],
        'lines':[{'key':'actual-after-pause','payable_id':finance.debts[0]['id'],'amount':'82.5'}]})['record']
    finance.applied(source,'settlement')
    source=finance.service.create_correction(finance.user,{**finance.base_body(),'correction_type':'refund',
        'target_ids':[cash['id']],'amount':'17.5','source_system':'actual-manual-refund','source_reference':key()})['record']
    finance.applied(source,'correction')
    with finance.store._read_snapshot() as connection:
        state=finance.service.identity.state(connection,finance.user,cash['id'])
        assert state['allocated_amount']=='82.5' and state['refunded_amount']=='17.5' and state['available_amount']=='0'
        assert finance.service.payable_state(connection,finance.user,finance.debts[1]['id'])['open_amount']=='82.5'
