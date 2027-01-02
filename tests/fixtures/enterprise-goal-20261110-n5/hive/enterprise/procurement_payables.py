"""Local AP schedules, canonical cash evidence and explicit settlement allocations.

Manual observations never establish bank execution or external accounting.
"""
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import Depends, Query

from hive.enterprise.procurement import exact_sum, number, rendered
from hive.enterprise.procurement_finance_contract import (
    ACCOUNTS, ADVANCES, ADVANCE_TRANSFERS, BUYERS, CASES, CASE_ACTIONS,
    INTENT_OBSERVATIONS, PAYMENT_ALIASES, PAYMENT_EVENTS, PAYMENT_IDENTITIES_CORRECTED,
    PAYMENT_MATCHES, PAYMENT_MATCH_REVERSALS, PAYMENT_OBSERVATIONS, PAYMENT_REQUESTS,
    PAYMENT_RESERVATIONS, PAYABLES, PAYABLE_ADJUSTMENTS, PREFIX, RESERVATION_RELEASES,
    SCHEDULES, SCHEDULE_HEADS, SUPPLIER_PROFILES, COMMANDS,
)
from hive.enterprise.procurement_finance_profiles import ProcurementFinanceProfiles
from hive.enterprise.procurement_payment_identity import PaymentIdentity
from hive.enterprise.procurement_payment_models import (
    AdvanceCreate, AdvanceTransferCreate, ApplySource, CaseAction, CorrectionCreate,
    ExecutionObserve, ManualPaymentCreate, PaymentRequestCreate, ScheduleCreate, SettlementCreate,
)
from hive.enterprise.procurement_settlement_base import SettlementBase
from hive.enterprise.records import RECORDS, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.read_scope import scope_reads
from hive.store import AccessError, ConflictError


def local_day(row):
    from hive.enterprise.procurement_time import local_day as recorded_day
    return recorded_day(row)


class ProcurementPayableService:
    def __init__(self,store,materials=None):
        self.store,self.base=store,SettlementBase(store,materials)
        self.profiles=ProcurementFinanceProfiles(store,materials)
        self.identity=PaymentIdentity(self.base)

    def _debt(self,c,u,identifier):
        from hive.enterprise.procurement_invoices import ProcurementInvoiceService
        return ProcurementInvoiceService(self.store,self.base.materials).debt_state(c,u,identifier)

    def _active_matches(self,c,u,payable_id,as_of=None):
        reversals=self.base.rows(c,u,PAYMENT_MATCH_REVERSALS)
        reversed_ids={r['settlement_line_id'] for r in reversals if not as_of or local_day(r)<=as_of}
        rows=self.base.rows(c,u,PAYMENT_MATCHES,'payable_id',payable_id)
        related=[r for r in reversals if r['settlement_line_id'] in {x['id'] for x in rows}]
        self.base.context(c,u,fact_refs=[(PAYMENT_MATCHES,r['id']) for r in rows]+
                         [(PAYMENT_MATCH_REVERSALS,r['id']) for r in related])
        return [r for r in rows if r['id'] not in reversed_ids and (not as_of or local_day(r)<=as_of)]

    def reservation_remaining(self,c,u,reservation,as_of=None):
        from hive.enterprise.procurement_purpose_state import PurposeState
        return PurposeState(self.base).reservation_remaining(c,u,reservation,as_of)

    def _schedule(self,c,u,payable_id,as_of=None):
        heads=[r for r in self.base.rows(c,u,SCHEDULE_HEADS,'payable_id',payable_id)
               if not as_of or local_day(r)<=as_of]
        replaced={r['previous_schedule_id'] for r in heads if r.get('previous_schedule_id')}
        current=[r for r in heads if r['schedule_id'] not in replaced]
        if len(current)>1:raise ConflictError('应付分期存在多个当前版本。')
        if not current:return None
        result=self.base.raw(c,u,SCHEDULES,current[0]['schedule_id'])
        self.base.context(c,u,fact_refs=[(SCHEDULES,result['id'])])
        return result

    def payable_state(self,c,u,identifier,as_of=None):
        c=scope_reads(c)
        from hive.enterprise.procurement_time import validate_as_of
        validate_as_of(as_of)
        debt=self._debt(c,u,identifier)
        amount=Decimal(debt['debt_amount'])
        if as_of:
            original=self.base.raw(c,u,PAYABLES,identifier)
            amount=Decimal(original['amount']) if local_day(original)<=as_of else Decimal(0)
            adjustments=self.base.rows(c,u,PAYABLE_ADJUSTMENTS,'payable_id',identifier)
            amount=exact_sum([amount,*[Decimal(a['amount']).copy_negate() if a['direction']=='credit' else Decimal(a['amount'])
                            for a in adjustments if local_day(a)<=as_of]])
        matches=self._active_matches(c,u,identifier,as_of)
        settled=exact_sum(Decimal(r['amount']) for r in matches)
        reservations=[r for r in self.base.rows(c,u,PAYMENT_RESERVATIONS,'payable_id',identifier)
                      if not as_of or local_day(r)<=as_of]
        remaining=[(r,self.reservation_remaining(c,u,r,as_of)) for r in reservations]
        reserved=exact_sum(value for _,value in remaining)
        opened=max(Decimal(0),exact_sum([amount,settled.copy_negate()]))
        credit=max(Decimal(0),exact_sum([settled,amount.copy_negate()]))
        schedule=self._schedule(c,u,identifier,as_of)
        buckets={'not_due':'0','1_30':'0','31_60':'0','61_90':'0','over_90':'0'}
        unknown=not schedule or any(not m.get('installment_key') for m in matches)
        today=date.fromisoformat(as_of) if as_of else datetime.now(ZoneInfo('Asia/Shanghai')).date()
        installments=[]
        if schedule:
            for item in schedule['installments']:
                paid=exact_sum(Decimal(m['amount']) for m in matches if m.get('installment_key')==item['key'])
                held=exact_sum(value for r,value in remaining if r.get('installment_key')==item['key'])
                balance=max(Decimal(0),exact_sum([Decimal(item['amount']),paid.copy_negate()]))
                days=(today-date.fromisoformat(item['due_date'])).days
                bucket='not_due' if days<=0 else '1_30' if days<=30 else '31_60' if days<=60 else '61_90' if days<=90 else 'over_90'
                buckets[bucket]=rendered(exact_sum([Decimal(buckets[bucket]),balance]))
                installments.append({**item,'settled_amount':rendered(paid),'reserved_amount':rendered(held),'open_amount':rendered(balance)})
        return {**debt,'debt_amount':rendered(amount),'settled_amount':rendered(settled),
            'open_amount':rendered(opened),'credit_amount':rendered(credit),'reserved_amount':rendered(reserved),
            'available_to_request':rendered(max(Decimal(0),exact_sum([opened,reserved.copy_negate()]))),
            'schedule':self.base.view(schedule) if schedule else None,'installments':installments,
            'aging':None if unknown else buckets,'aging_reason':'尚无明确分期或结算分期归属，不能猜测账龄。' if unknown else '',
            'as_of':as_of,'balance_basis':'local_recorded_events','bank_status':'not_connected',
            'accounting_status':'not_connected','status':'credit_local' if credit else 'matched_local' if amount and not opened else 'recognized_local'}

    def _refs_for_payables(self,c,u,ids):
        states=[self.payable_state(c,u,i) for i in sorted(set(ids))]
        origins={s['purchase_id'] for s in states}
        return states,origins,[(PAYABLES,s['id']) for s in states]

    def advance_state(self,c,u,identifier):
        """Current obligation remainder, derived from actual immutable transfers."""
        from hive.enterprise.procurement_purpose_state import PurposeState
        c=scope_reads(c)
        advance=self.base.raw(c,u,ADVANCES,identifier)
        state=PurposeState(self.base)
        remaining=state.advance_remaining(c,u,advance)
        history=state.transfer_history(c,u,advance)
        transferred=exact_sum([Decimal(advance['amount']),remaining.copy_negate()])
        return {**self.base.view(advance),'original_amount':advance['amount'],
            'transferred_amount':rendered(transferred),'remaining_amount':rendered(remaining),
            'transfers':history,'transfer_status':'fully_transferred_local' if not remaining else 'untransferred_local',
            'bank_status':'not_connected','accounting_status':'not_connected'}

    def _source(self,c,u,body,action,kind,data,records=(),facts=(),origins=()):
        fingerprint=stable_id(body.model_dump())
        command_id,command=self.base.command(c,u,action,body.idempotency_key)
        replay=self.base.replay(c,u,command,fingerprint)
        if replay:return replay
        ids=self.base.context(c,u,record_ids={body.anchor_id,*records},fact_refs=facts,origin_ids=origins)
        locked=self.base.lock(c,u,ids,{body.anchor_id,*origins},origins)
        anchor=locked[body.anchor_id];self.base.version(anchor,body.version)
        source=self.base.make_source(c,u,kind,anchor,data,body.reason,command_id,record_ids=records,
            fact_refs=facts,extra_values=body.extra_values,fingerprint=fingerprint)
        self.base.save_command(c,u,command_id,fingerprint,action,source,RECORDS,source['id'],
            record_ids={body.anchor_id,*records},fact_refs=facts,origin_ids=origins,anchor_ids=[body.anchor_id],generated=True)
        return {'record':self.base.present(c,u,source),'result':self.base.present(c,u,source),'result_kind':RECORDS,'replayed':False}

    def _replay_create(self,c,u,body,action):
        _,command=self.base.command(c,u,action,body.idempotency_key)
        return self.base.replay(c,u,command,stable_id(body.model_dump()))

    def create_schedule(self,user,request):
        body=request if isinstance(request,ScheduleCreate) else ScheduleCreate.model_validate(request)
        with self.store._transaction() as c:
            user=self.base.admit(c,user)
            replay=self._replay_create(c,user,body,'schedule_create')
            if replay:return replay
            state=self.payable_state(c,user,body.payable_id)
            for item in body.installments:number(item.amount,'分期本金',currency=state['currency'])
            if state['epoch']!=body.expected_epoch:raise ConflictError('应付已更正，须重新核对分期。')
            if exact_sum(Decimal(i.amount) for i in body.installments)!=Decimal(state['debt_amount']):
                raise ValueError('分期本金之和须等于实际有效应付，不隐式补差。')
            current=state['schedule']
            if (current['id'] if current else None)!=body.previous_schedule_id:raise ConflictError('须指定当前分期版本。')
            data=body.model_dump(exclude={'anchor_id','version','reason','idempotency_key','extra_values'})
            return self._source(c,user,body,'schedule_create','payable_payment_plan_source',data,
                facts=[(PAYABLES,body.payable_id)],origins=[state['purchase_id']])

    def _request_check(self,c,u,data):
        account=self.profiles.account_basis(c,u,data['account_id'])
        states,origins,refs=self._refs_for_payables(c,u,[l['payable_id'] for l in data['lines']])
        by_id={s['id']:s for s in states}
        for line in data['lines']:
            state=by_id[line['payable_id']]
            number(line['amount'],'付款申请',currency=account['currency'])
            if bool(line.get('schedule_id'))!=bool(line.get('installment_key')):
                raise ValueError('付款申请须同时明确批准分期版本与分期标识。')
            if any(state.get(k)!=account[k] for k in ['buyer_id','supplier_profile_id','currency']):
                raise ValueError('合并付款须为同一买方、供应商、账户及币种。')
            if Decimal(line['amount'])<=0 or Decimal(line['amount'])>Decimal(state['available_to_request']):
                raise ConflictError('申请金额超过扣除已结算和已有保留后的应付余额。')
            if line.get('schedule_id'):
                if not state['schedule'] or state['schedule']['id']!=line['schedule_id']:raise ConflictError('须使用当前批准分期。')
                item=next((i for i in state['installments'] if i['key']==line.get('installment_key')),None)
                if not item or Decimal(line['amount'])>exact_sum([Decimal(item['open_amount']),Decimal(item['reserved_amount']).copy_negate()]):
                    raise ConflictError('付款申请超过此批准分期的可用金额。')
        return account,states,origins,refs

    def create_request(self,user,request):
        body=request if isinstance(request,PaymentRequestCreate) else PaymentRequestCreate.model_validate(request)
        data=body.model_dump(exclude={'anchor_id','version','reason','idempotency_key','extra_values'})
        with self.store._transaction() as c:
            user=self.base.admit(c,user)
            replay=self._replay_create(c,user,body,'payment_request_create')
            if replay:return replay
            account,states,origins,refs=self._request_check(c,user,data)
            return self._source(c,user,body,'payment_request_create','purchase_payment_request_source',data,
                facts=[*refs,(ACCOUNTS,account['id'])],origins=origins)

    def create_manual_payment(self,user,request):
        body=request if isinstance(request,ManualPaymentCreate) else ManualPaymentCreate.model_validate(request)
        data=body.model_dump(exclude={'anchor_id','version','reason','idempotency_key','extra_values'})
        with self.store._transaction() as c:
            user=self.base.admit(c,user)
            replay=self._replay_create(c,user,body,'manual_payment_create')
            if replay:return replay
            account=self.profiles.account_basis(c,user,body.account_id,current=False)
            self._manual_purpose(c,user,data,account)
            number(body.amount,'实际付款本金',currency=account['currency'])
            if Decimal(body.amount)<=0:raise ValueError('实际付款本金须为正数。')
            if date.fromisoformat(body.paid_date)>datetime.now(ZoneInfo('Asia/Shanghai')).date():raise ValueError('实际付款日期不能在未来。')
            refs=[(ACCOUNTS,account['id'])];origins=[]
            if body.request_id:
                app=self.base.raw(c,user,PAYMENT_REQUESTS,body.request_id)
                if app['account_id']!=account['id']:raise ValueError('实际凭据账户与原批准申请不一致。')
                refs.append((PAYMENT_REQUESTS,app['id']));origins=app['origin_ids']
            if body.linked_event_id:refs.append((PAYMENT_EVENTS,body.linked_event_id))
            if body.advance_id:
                advance=self.base.raw(c,user,ADVANCES,body.advance_id)
                if advance['account_id']!=account['id'] or Decimal(body.amount)>Decimal(advance['amount']):
                    raise ValueError('实际预付凭据与原批准预付款账户或本金不一致。')
                refs.append((ADVANCES,advance['id']));origins=advance['origin_ids']
            return self._source(c,user,body,'manual_payment_create','purchase_payment_evidence_source',data,facts=refs,origins=origins)

    def _manual_purpose(self,c,u,data,account):
        self.identity.check_purpose(data)
        alias=self.identity.alias_key(u,account,data['source_system'],data['source_reference'])
        aliases=self.base.rows(c,u,PAYMENT_ALIASES,'alias_key',alias)
        self.base.context(c,u,fact_refs=[(PAYMENT_ALIASES,r['id']) for r in aliases])
        events={r['payment_event_id'] for r in aliases}
        if data.get('linked_event_id'):events.add(data['linked_event_id'])
        for identifier in events:self.identity.check_purpose(data,self.identity.state(c,u,identifier))

    def _merge_purpose(self,states):
        for state in states:self.identity.check_purpose(state,states[0])

    def _advance_check(self,c,u,data):
        from hive.enterprise.procurement_financial_floor import FinancialFloor
        from hive.enterprise.procurement_sourcing import ISSUES
        from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES
        account=self.profiles.account_basis(c,u,data['account_id'])
        if any(account[k]!=data[k] for k in ['buyer_id','supplier_profile_id','currency']):raise ValueError('预付款账户主体或币种不一致。')
        purchase=self.base.record(ReadProjection(c),u,data['purchase_id'])
        if purchase['object_key']!='purchase_request':raise ValueError('预付款须引用真实采购。')
        _,funding=self.base.sourcing._basis(c,u,purchase,funded=True)
        number(data['amount'],'批准预付款',currency=data['currency'],positive=True)
        if data['order_kind']=='allocated':
            from hive.enterprise.procurement_lot_orders import ProcurementLotService
            issue=self.base.raw(c,u,ORDER_ISSUES,data['issue_id'])
            ProcurementLotService(self.store,self.base.materials).check_issue(c,u,issue)
            line=next((l for l in issue['lines'] if l['allocation_id']==data.get('allocation_id') and l['purchase_id']==purchase['id']),None)
            if not line:raise ValueError('预付款须属于所选真实批次订单行。')
            if line['supplier_id']!=self.profiles.basis(c,u,SUPPLIER_PROFILES,data['supplier_profile_id'])['supplier_id']:
                raise ValueError('预付款供应商与订单不一致。')
            amount_cap=line['total_amount'];refs=[(ORDER_ISSUES,issue['id'])]
        else:
            if data.get('allocation_id'):raise ValueError('旧整单预付不能伪造分配份额。')
            issue=self.base.raw(c,u,ISSUES,data['issue_id'])
            self.base.sourcing._check_fact(c,u,issue,ISSUES)
            if issue['purchase_id']!=purchase['id'] or issue['supplier_id']!=self.profiles.basis(c,u,SUPPLIER_PROFILES,data['supplier_profile_id'])['supplier_id']:
                raise ValueError('旧采购订单和预付款主体不一致。')
            amount_cap=issue['total_amount'];refs=[(ISSUES,issue['id'])]
        if Decimal(data['amount'])>Decimal(amount_cap):raise ConflictError('预付款超过真实订单金额授权。')
        return account,purchase,funding,refs

    def create_advance(self,user,request):
        body=request if isinstance(request,AdvanceCreate) else AdvanceCreate.model_validate(request)
        data=body.model_dump(exclude={'anchor_id','version','reason','idempotency_key','extra_values'})
        with self.store._transaction() as c:
            user=self.base.admit(c,user);replay=self._replay_create(c,user,body,'advance_create')
            if replay:return replay
            account,purchase,funding,refs=self._advance_check(c,user,data)
            return self._source(c,user,body,'advance_create','purchase_advance_source',data,
                facts=[*refs,(ACCOUNTS,account['id'])],origins=[purchase['id']])

    def _transfer_check(self,c,u,advance_id,payable_id,amount,payment_event_id=None):
        advance=self.base.raw(c,u,ADVANCES,advance_id);payable=self.payable_state(c,u,payable_id)
        if any(advance.get(k)!=payable.get(k) for k in ['purchase_id','allocation_id','buyer_id','supplier_profile_id','currency']):
            raise ValueError('预付核转须为同一真实资金份额、买卖方和币种。')
        from hive.enterprise.procurement_purpose_state import PurposeState
        remaining=PurposeState(self.base).advance_remaining(c,u,advance)
        if amount<=0 or amount>remaining or amount>Decimal(payable['open_amount']):
            raise ConflictError('核转超过原预付款未核转金额或应付实际未核对金额。')
        if amount>Decimal(payable['available_to_request']):
            raise ConflictError('核转超过扣除已有付款申请保留后的应付可用金额。')
        if payment_event_id:
            cash=self.identity.state(c,u,payment_event_id)
            if cash.get('advance_id')!=advance_id or cash['account_id']!=advance['account_id'] or amount>Decimal(cash['available_amount']):
                raise ConflictError('须使用此预付款真实凭据的未分配本金，未知状态不能当付款。')
        else:
            if self.base.rows(c,u,PAYMENT_EVENTS,'advance_id',advance_id):raise ConflictError('已有实际预付凭据，须明确原现金事件。')
            observations=self.base.rows(c,u,INTENT_OBSERVATIONS,'advance_id',advance_id)
            if observations and sorted(observations,key=lambda r:r['recorded_at'])[-1]['state']=='outcome_unknown':
                raise ConflictError('预付款执行结果未知，不能核转成未执行申请。')
        return advance,payable

    def transfer_advance_locked(self,c,u,source,advance_id,payable_id,amount,payment_event_id=None,*,defer_floor=False):
        amount=Decimal(amount)
        advance,payable=self._transfer_check(c,u,advance_id,payable_id,amount,payment_event_id)
        refs=[(ADVANCES,advance_id),(PAYABLES,payable_id)]
        if payment_event_id:
            cash=self.identity.state(c,u,payment_event_id)
            match=self.base.fact(c,u,PAYMENT_MATCHES,stable_id(source['id'],advance_id,payable_id,'advance-match'),source,
                {'key':'advance-transfer','payment_event_id':cash['id'],'payable_id':payable_id,
                 'amount':rendered(amount),'currency':advance['currency'],'purchase_id':advance['purchase_id'],
                 'advance_id':advance_id,'evidence_class':'manual_evidence','status':'matched_local'},
                 fact_refs=refs+[(PAYMENT_EVENTS,cash['id'])],origin_ids=[advance['purchase_id']])
            refs.append((PAYMENT_MATCHES,match['id']))
        else:
            # Conversion of an unexecuted advance preserves a reservation, not S.
            if self.base.rows(c,u,PAYMENT_EVENTS,'advance_id',advance_id):
                raise ConflictError('已有实际预付凭据，核转须明确该现金事件。')
            observations=self.base.rows(c,u,INTENT_OBSERVATIONS,'advance_id',advance_id)
            if observations and sorted(observations,key=lambda r:r['recorded_at'])[-1]['state']=='outcome_unknown':
                raise ConflictError('预付款执行结果未知，不能改作未执行申请或已结算本金。')
            app=self.base.fact(c,u,PAYMENT_REQUESTS,stable_id(source['id'],advance_id,payable_id,'converted-request'),source,
                {'account_id':advance['account_id'],'buyer_id':advance['buyer_id'],'supplier_profile_id':advance['supplier_profile_id'],
                 'currency':advance['currency'],'amount':rendered(amount),'lines':[{'payable_id':payable_id,'amount':rendered(amount)}],
                 'converted_advance_id':advance_id,'execution_state':'not_dispatched'},fact_refs=refs,origin_ids=[advance['purchase_id']])
            self.base.fact(c,u,PAYMENT_RESERVATIONS,stable_id(app['id'],payable_id),source,
                {'request_id':app['id'],'payable_id':payable_id,'amount':rendered(amount)},
                fact_refs=[(PAYMENT_REQUESTS,app['id']),(PAYABLES,payable_id)],origin_ids=[advance['purchase_id']])
            refs.append((PAYMENT_REQUESTS,app['id']))
        result=self.base.fact(c,u,ADVANCE_TRANSFERS,stable_id(source['id'],advance_id,payable_id,'transfer'),source,
            {'advance_id':advance_id,'payable_id':payable_id,'amount':rendered(amount),'payment_event_id':payment_event_id,
             'purchase_id':advance['purchase_id'],'allocation_id':advance.get('allocation_id'),'currency':advance['currency']},
            fact_refs=refs,origin_ids=[advance['purchase_id']])
        if not defer_floor:
            from hive.enterprise.procurement_financial_floor import FinancialFloor
            FinancialFloor(self.base).evaluate(c,u,[advance['purchase_id']])
        return result

    def create_advance_transfer(self,user,request):
        body=request if isinstance(request,AdvanceTransferCreate) else AdvanceTransferCreate.model_validate(request)
        data=body.model_dump(exclude={'anchor_id','version','reason','idempotency_key','extra_values'})
        with self.store._transaction() as c:
            user=self.base.admit(c,user);replay=self._replay_create(c,user,body,'advance_transfer_create')
            if replay:return replay
            advance,payable=self._transfer_check(c,user,body.advance_id,body.payable_id,Decimal(body.amount),body.payment_event_id)
            refs=[(ADVANCES,body.advance_id),(PAYABLES,body.payable_id)]
            if body.payment_event_id:refs.append((PAYMENT_EVENTS,body.payment_event_id))
            return self._source(c,user,body,'advance_transfer_create','purchase_settlement_match_source',
                {**data,'operation':'advance_transfer'},facts=refs,origins=[advance['purchase_id']])

    def _settlement_check(self,c,u,data):
        cash=self.identity.state(c,u,data['payment_event_id'])
        if cash.get('advance_id'):
            raise ConflictError('凭据仍绑定原预付款，不能默默改为转换申请用途。正确预付现金须走专用核转；转换申请到账须明确绑定该申请。')
        total=exact_sum(Decimal(l['amount']) for l in data['lines'])
        if total<=0 or total>Decimal(cash['available_amount']):raise ConflictError('结算超过唯一付款来源未分配本金。')
        states,origins,refs=self._refs_for_payables(c,u,[l['payable_id'] for l in data['lines']])
        by_id={s['id']:s for s in states};claims={};reservation_claims={};reservations_used={}
        installment_claims={};installment_releases={}
        for line in data['lines']:
            state=by_id[line['payable_id']];amount=Decimal(line['amount'])
            number(line['amount'],'实际结算',currency=cash['currency'])
            if bool(line.get('schedule_id'))!=bool(line.get('installment_key')):
                raise ValueError('结算须同时明确批准分期版本与分期标识。')
            if cash.get('request_id') and line.get('request_id')!=cash['request_id']:
                raise ConflictError('实际付款已有固定申请用途，结算不能省略或改用其他申请。')
            if any(state.get(k)!=cash[k] for k in ['buyer_id','supplier_profile_id','currency']):raise ValueError('付款与应付主体或币种不一致。')
            claims.setdefault(state['id'],[]);claims[state['id']].append(amount)
            if amount<=0:raise ValueError('结算分配金额须为正数。')
            if line.get('request_id'):
                app=self.base.raw(c,u,PAYMENT_REQUESTS,line['request_id'])
                if app['account_id']!=cash['account_id'] or cash.get('request_id') and cash['request_id']!=app['id']:
                    raise ConflictError('结算与实际付款所依据的批准申请不一致。')
                reservations=self.base.rows(c,u,PAYMENT_RESERVATIONS,'request_id',app['id'])
                mine=[r for r in reservations if r.get('payable_id')==state['id']]
                if len(mine)!=1:raise ConflictError('结算须明确原申请唯一真实应付保留行。')
                reservation=mine[0];reservation_id=reservation['id']
                reservation_claims.setdefault(reservation_id,[]);reservation_claims[reservation_id].append(amount)
                reservations_used[reservation_id]=reservation
                if reservation.get('installment_key'):
                    if line.get('installment_key')!=reservation['installment_key']:
                        raise ConflictError('结算须保留原批准申请的稳定分期用途，不能省略或改为其他分期。')
                    slice_key=(state['id'],reservation['installment_key'])
                    installment_releases.setdefault(slice_key,[]);installment_releases[slice_key].append(amount)
                refs.append((PAYMENT_REQUESTS,app['id']))
            if line.get('installment_key'):
                schedule=state['schedule']
                if not schedule or line.get('schedule_id')!=schedule['id']:raise ConflictError('结算须明确当前分期版本。')
                item=next((i for i in state['installments'] if i['key']==line['installment_key']),None)
                if not item:raise ConflictError('结算分期不属于当前批准方案。')
                slice_key=(state['id'],line['installment_key'])
                installment_claims.setdefault(slice_key,[]);installment_claims[slice_key].append(amount)
                refs.append((SCHEDULES,schedule['id']))
        for identifier,amounts in reservation_claims.items():
            if exact_sum(amounts)>self.reservation_remaining(c,u,reservations_used[identifier]):
                raise ConflictError('同一原申请保留行多项累计结算超过尚保留金额。')
        for identifier,amounts in claims.items():
            claimed=exact_sum(amounts);state=by_id[identifier]
            if claimed>Decimal(state['open_amount']):raise ConflictError('同一应付多行累计结算超过实际债务。')
            released=exact_sum(amount for reservation_id,values in reservation_claims.items()
                if reservations_used[reservation_id]['payable_id']==identifier for amount in values)
            if claimed>exact_sum([Decimal(state['available_to_request']),released]):
                raise ConflictError('结算占用了其他付款申请的保留金额，须明确原申请用途。')
        for slice_key,amounts in installment_claims.items():
            state=by_id[slice_key[0]];item=next(i for i in state['installments'] if i['key']==slice_key[1])
            claimed=exact_sum(amounts)
            available=max(Decimal(0),exact_sum([Decimal(item['open_amount']),Decimal(item['reserved_amount']).copy_negate()]))
            released=exact_sum(installment_releases.get(slice_key,[]))
            if claimed>Decimal(item['open_amount']) or claimed>exact_sum([available,released]):
                raise ConflictError('同一批准分期累计结算超过扣除其他申请保留后的可用金额。')
        return cash,states,origins,refs

    def create_settlement(self,user,request):
        body=request if isinstance(request,SettlementCreate) else SettlementCreate.model_validate(request)
        data=body.model_dump(exclude={'anchor_id','version','reason','idempotency_key','extra_values'})
        with self.store._transaction() as c:
            user=self.base.admit(c,user)
            replay=self._replay_create(c,user,body,'settlement_create')
            if replay:return replay
            cash,states,origins,refs=self._settlement_check(c,user,data)
            return self._source(c,user,body,'settlement_create','purchase_settlement_match_source',data,
                facts=[*refs,(PAYMENT_EVENTS,cash['id'])],origins=origins)

    def create_correction(self,user,request):
        body=request if isinstance(request,CorrectionCreate) else CorrectionCreate.model_validate(request)
        table={'settlement_reverse':PAYMENT_MATCHES,'reservation_release':PAYMENT_REQUESTS,
               'payment_identity_merge':PAYMENT_EVENTS,'refund':PAYMENT_EVENTS}[body.correction_type]
        with self.store._transaction() as c:
            user=self.base.admit(c,user)
            replay=self._replay_create(c,user,body,'payment_correction_create')
            if replay:return replay
            if body.correction_type=='payment_identity_merge':
                self._merge_purpose([self.identity.state(c,user,i) for i in body.target_ids])
            rows=[self.base.raw(c,user,table,i) for i in body.target_ids]
            origins={o for r in rows for o in r.get('origin_ids',[])}
            data=body.model_dump(exclude={'anchor_id','version','reason','idempotency_key','extra_values'})
            self._check_correction_reversals(c,user,data)
            return self._source(c,user,body,'payment_correction_create',
                'payment_identity_correction_source' if body.correction_type=='payment_identity_merge' else 'purchase_settlement_correction_source',
                data,facts=[(table,i) for i in body.target_ids]+[(PAYMENT_MATCHES,i) for i in body.reverse_settlement_ids],origins=origins)

    def create_execution_observation(self,user,request):
        body=request if isinstance(request,ExecutionObserve) else ExecutionObserve.model_validate(request)
        with self.store._transaction() as c:
            user=self.base.admit(c,user)
            replay=self._replay_create(c,user,body,'execution_observation_create')
            if replay:return replay
            table,identifier=(PAYMENT_REQUESTS,body.request_id) if body.request_id else (ADVANCES,body.advance_id)
            app=self.base.raw(c,user,table,identifier)
            return self._source(c,user,body,'execution_observation_create','purchase_settlement_correction_source',
                {'observation_type':'manual_execution_incident','request_id':body.request_id,'advance_id':body.advance_id,'state':body.state},
                facts=[(table,app['id'])],origins=app['origin_ids'])

    def _release(self,c,u,source,reservation,amount,reason,refs=()):
        if amount<0 or amount>self.reservation_remaining(c,u,reservation):raise ConflictError('释放超过此申请实际保留。')
        return self.base.fact(c,u,RESERVATION_RELEASES,stable_id(source['id'],reservation['id'],reason),source,
            {'reservation_id':reservation['id'],'request_id':reservation['request_id'],'payable_id':reservation['payable_id'],
             'amount':rendered(amount),'release_reason':reason},fact_refs=[(PAYMENT_RESERVATIONS,reservation['id']),*refs],
            origin_ids=reservation['origin_ids'])

    def _affected_origins(self,c,u,source):
        generated=[row for row in self.base.rows(c,u,COMMANDS,'source_id',source['id']) if row.get('generated')]
        if len(generated)!=1:raise ConflictError('须使用服务生成的真实财务来源。')
        origins=set(generated[0]['origin_ids'])
        data=self.base.payload(source['values']['finance_data'])['data']
        if data.get('correction_type')=='settlement_reverse':
            for identifier in data['target_ids']:origins.update(self.base.raw(c,u,PAYMENT_MATCHES,identifier)['origin_ids'])
        elif data.get('correction_type') in {'payment_identity_merge','refund'}:
            members={i for identifier in data['target_ids'] for i in self.identity.members(c,u,identifier)}
            for match in self.base.rows(c,u,PAYMENT_MATCHES):
                if match['payment_event_id'] in members:origins.update(match['origin_ids'])
        return origins

    def apply(self,user,source_id,request,category):
        body=request if isinstance(request,ApplySource) else ApplySource.model_validate(request)
        action={'schedule':'schedule_apply','request':'payment_request_apply','manual':'manual_payment_apply',
                'settlement':'settlement_apply','correction':'payment_correction_apply','execution':'execution_observation_apply',
                'advance':'advance_apply','advance_transfer':'advance_transfer_apply'}[category]
        fingerprint=stable_id(source_id,body.model_dump())
        with self.store._transaction() as c:
            user=self.base.admit(c,user);command_id,command=self.base.command(c,user,action,body.idempotency_key)
            replay=self.base.replay(c,user,command,fingerprint)
            if replay:return replay
            ids=self.base.context(c,user,record_ids=[source_id])
            source=self.base.record(ReadProjection(c),user,source_id)
            origins=self._affected_origins(c,user,source)
            locked=self.base.lock(c,user,ids,{source_id,*origins},origins)
            source=locked[source_id];self.base.version(source,body.version)
            expected={'schedule':'payable_payment_plan_source','request':'purchase_payment_request_source',
                      'manual':'purchase_payment_evidence_source','settlement':'purchase_settlement_match_source',
                      'execution':'purchase_settlement_correction_source','advance':'purchase_advance_source',
                      'advance_transfer':'purchase_settlement_match_source'}
            if category=='correction' and source['object_key'] not in {'purchase_settlement_correction_source','payment_identity_correction_source'}:
                raise ValueError('不是付款纠正来源。')
            data=self.base.approved(c,user,source,expected.get(category));self.base.material(c,user,source,body.material_id)
            if category=='correction' and 'correction_type' not in data:raise ValueError('此来源不是付款纠正。')
            if category=='correction':self._check_correction_reversals(c,user,data)
            if category=='execution' and data.get('observation_type')!='manual_execution_incident':raise ValueError('此来源不是执行状态核对。')
            if category=='settlement' and data.get('operation')=='advance_transfer':raise ValueError('须从预付核转入口应用此来源。')
            if category=='schedule':
                state=self.payable_state(c,user,data['payable_id'])
                if state['epoch']!=data['expected_epoch'] or (state['schedule']['id'] if state['schedule'] else None)!=data['previous_schedule_id']:
                    raise ConflictError('应付或分期版本已变化。')
                if exact_sum(Decimal(i['amount']) for i in data['installments'])!=Decimal(state['debt_amount']):raise ConflictError('分期本金与当前实际债务不一致。')
                for item in state['installments']:
                    new=next((i for i in data['installments'] if i['key']==item['key']),None)
                    used=exact_sum([Decimal(item['settled_amount']),Decimal(item['reserved_amount'])])
                    if used and (not new or Decimal(new['amount'])<used):raise ConflictError('分期修订必须明确保留已有结算和在途申请。')
                result=self.base.fact(c,user,SCHEDULES,stable_id(source_id,'schedule'),source,data,fact_refs=[(PAYABLES,data['payable_id'])],origin_ids=origins)
                self.base.fact(c,user,SCHEDULE_HEADS,stable_id(result['id'],'head'),source,{'payable_id':data['payable_id'],
                    'schedule_id':result['id'],'previous_schedule_id':data['previous_schedule_id']},fact_refs=[(SCHEDULES,result['id'])],origin_ids=origins)
                table=SCHEDULES
            elif category=='request':
                account,states,origins,refs=self._request_check(c,user,data)
                result=self.base.fact(c,user,PAYMENT_REQUESTS,stable_id(source_id,'request'),source,{
                    **data,'amount':rendered(exact_sum(Decimal(l['amount']) for l in data['lines'])),
                    'buyer_id':account['buyer_id'],'supplier_profile_id':account['supplier_profile_id'],
                    'currency':account['currency'],'execution_state':'not_dispatched'},fact_refs=refs+[(ACCOUNTS,account['id'])],origin_ids=origins)
                for line in data['lines']:
                    state=next(s for s in states if s['id']==line['payable_id'])
                    self.base.fact(c,user,PAYMENT_RESERVATIONS,stable_id(result['id'],line['payable_id']),source,
                        {**line,'request_id':result['id']},fact_refs=[(PAYMENT_REQUESTS,result['id']),(PAYABLES,line['payable_id'])],origin_ids=[state['purchase_id']])
                table=PAYMENT_REQUESTS
            elif category=='manual':
                account=self.profiles.account_basis(c,user,data['account_id'],current=False)
                result=self.identity.register(c,user,source,data,account);table=PAYMENT_EVENTS
            elif category=='settlement':
                cash,states,origins,refs=self._settlement_check(c,user,data)
                result=None
                for line in data['lines']:
                    state=next(s for s in states if s['id']==line['payable_id'])
                    result=self.base.fact(c,user,PAYMENT_MATCHES,stable_id(source_id,line['key']),source,{
                        **line,'payment_event_id':cash['id'],'purchase_id':state['purchase_id'],
                        'currency':state['currency'],'evidence_class':'manual_evidence','status':'matched_local'},
                        fact_refs=[(PAYMENT_EVENTS,cash['id']),(PAYABLES,state['id'])],origin_ids=[state['purchase_id']])
                    if line.get('request_id'):
                        reservation=next(r for r in self.base.rows(c,user,PAYMENT_RESERVATIONS,'request_id',line['request_id']) if r['payable_id']==state['id'])
                        self._release(c,user,source,reservation,Decimal(line['amount']),'matched:'+line['key'],[(PAYMENT_MATCHES,result['id'])])
                table=PAYMENT_MATCHES
            elif category=='advance':
                from hive.enterprise.procurement_financial_floor import FinancialFloor
                account,purchase,funding,refs=self._advance_check(c,user,data)
                identifier=stable_id(source_id,'advance')
                FinancialFloor(self.base).evaluate(c,user,[purchase['id']],advance_deltas=[{
                    'advance_id':identifier,'purchase_id':purchase['id'],'allocation_id':data.get('allocation_id'),'amount':data['amount']}])
                head=self.base.allocation.head(c,user,purchase['id'])
                result=self.base.fact(c,user,ADVANCES,identifier,source,{**data,
                    'coverage_kind':'allocated' if data.get('allocation_id') else 'legacy_retained' if head else 'legacy_unmanaged',
                    'reservation_id':funding.get('reservation_id'),'budget_id':funding['budget_id'],
                    'project_id':funding.get('parent_project_id'),'baseline_id':funding.get('baseline_source_id'),
                    'evidence_class':'approved_advance_obligation','status':'reserved'},
                    fact_refs=refs+[(ACCOUNTS,account['id'])],origin_ids=[purchase['id']])
                table=ADVANCES
            elif category=='advance_transfer':
                from hive.enterprise.procurement_financial_floor import FinancialFloor
                advance,payable=self._transfer_check(c,user,data['advance_id'],data['payable_id'],Decimal(data['amount']),data.get('payment_event_id'))
                FinancialFloor(self.base).evaluate(c,user,[advance['purchase_id']],advance_deltas=[{
                    'advance_id':advance['id'],'purchase_id':advance['purchase_id'],'allocation_id':advance.get('allocation_id'),
                    'amount':rendered(Decimal(data['amount']).copy_negate())}])
                result=self.transfer_advance_locked(c,user,source,advance['id'],payable['id'],data['amount'],data.get('payment_event_id'))
                table=ADVANCE_TRANSFERS
            elif category=='execution':
                table,identifier=(PAYMENT_REQUESTS,data['request_id']) if data.get('request_id') else (ADVANCES,data['advance_id'])
                app=self.base.raw(c,user,table,identifier)
                result=self.base.fact(c,user,INTENT_OBSERVATIONS,stable_id(source_id,'execution-incident'),source,
                    {**data,'evidence_class':'manual_incident','external_verified':False},fact_refs=[(table,app['id'])],origin_ids=app['origin_ids'])
                table=INTENT_OBSERVATIONS
            else:
                table,result=self._correct_locked(c,user,source,data,origins)
            self.base.save_command(c,user,command_id,fingerprint,action,source,table,result['id'],record_ids=[source_id],origin_ids=origins)
            return {'record':self.base.present(c,user,source),'result':self.base.view(result),'result_kind':table,'replayed':False}

    def _check_match_reversal_purpose(self,c,u,line):
        cash=self.identity.state(c,u,line['payment_event_id'])
        if line.get('advance_id') or cash.get('advance_id'):
            raise ConflictError('预付核转结算不能按普通结算撤销或合流撤销；须使用同时恢复预付义务与原用途的专用逆核转协议，当前尚未提供。')
        if line.get('request_id') or cash.get('request_id'):
            raise ConflictError('付款申请关联结算不能按普通结算撤销或合流撤销；须使用同时恢复原申请占用并保留用途的专用纠正协议，当前尚未提供。')

    def _check_correction_reversals(self,c,u,data):
        kind=data.get('correction_type')
        ids=data['target_ids'] if kind=='settlement_reverse' else data.get('reverse_settlement_ids',[]) if kind=='payment_identity_merge' else []
        for identifier in ids:
            self._check_match_reversal_purpose(c,u,self.base.raw(c,u,PAYMENT_MATCHES,identifier))

    def _check_match_reversible(self,c,u,line):
        self._check_match_reversal_purpose(c,u,line)
        if self.base.rows(c,u,PAYMENT_MATCH_REVERSALS,'settlement_line_id',line['id']):raise ConflictError('结算行已撤销，请恢复原请求。')
        if line.get('request_id'):
            obs=self.base.rows(c,u,INTENT_OBSERVATIONS,'request_id',line['request_id'])
            if obs and sorted(obs,key=lambda x:x['recorded_at'])[-1]['state']=='outcome_unknown':
                raise ConflictError('关联执行结果未知，须先核清；不能撤销匹配释放再次付款。')

    def _settlement_line_state(self,c,u,line):
        reason=''
        try:self._check_match_reversible(c,u,line)
        except ConflictError as error:reason=str(error)
        return {**line,'reversed':bool(self.base.rows(c,u,PAYMENT_MATCH_REVERSALS,'settlement_line_id',line['id'])),
                'ordinary_reversal_supported':not bool(reason),'ordinary_reversal_reason':reason}

    def _reverse_match(self,c,u,source,line,reason):
        self._check_match_reversible(c,u,line)
        return self.base.fact(c,u,PAYMENT_MATCH_REVERSALS,stable_id(source['id'],line['id'],'reverse'),source,
            {'settlement_line_id':line['id'],'payment_event_id':line['payment_event_id'],
             'payable_id':line['payable_id'],'amount':line['amount'],'reason':reason},fact_refs=[(PAYMENT_MATCHES,line['id'])],origin_ids=line['origin_ids'])

    def _correct_locked(self,c,u,source,data,origins):
        kind=data['correction_type'];result=None
        if kind=='settlement_reverse':
            for identifier in data['target_ids']:
                result=self._reverse_match(c,u,source,self.base.raw(c,u,PAYMENT_MATCHES,identifier),source['values']['reason'])
            return PAYMENT_MATCH_REVERSALS,result
        if kind=='reservation_release':
            for identifier in data['target_ids']:
                observations=self.base.rows(c,u,INTENT_OBSERVATIONS,'request_id',identifier)
                if observations and sorted(observations,key=lambda r:r['recorded_at'])[-1]['state']!='not_executed':
                    raise ConflictError('执行结果未知；须先取得并批准明确未执行依据。')
                if self.base.rows(c,u,PAYMENT_EVENTS,'request_id',identifier):raise ConflictError('已有实际付款凭据，不能按未执行释放。')
                for reservation in self.base.rows(c,u,PAYMENT_RESERVATIONS,'request_id',identifier):
                    amount=self.reservation_remaining(c,u,reservation)
                    if amount:result=self._release(c,u,source,reservation,amount,'cancelled_before_dispatch')
            if result is None:raise ConflictError('已无可释放保留额。')
            return RESERVATION_RELEASES,result
        if kind=='payment_identity_merge':
            canonical=data.get('canonical_event_id')
            if not canonical or canonical not in data['target_ids']:raise ValueError('须明确本次原事件集合中的主事件。')
            states=[self.identity.state(c,u,i) for i in data['target_ids']]
            self._merge_purpose(states)
            main=next(s for s in states if s['id']==canonical)
            if len({s['id'] for s in states})!=len(states):raise ConflictError('待合流来源已属于同一事件。')
            for state in states:
                if any(state[k]!=main[k] for k in ['amount','buyer_id','supplier_profile_id','currency','account_fingerprint']):
                    raise ConflictError('不同本金、主体或账户不能当作同笔合流。')
            member_ids={i for s in states for i in self.identity.members(c,u,s['id'])}
            for identifier in data['reverse_settlement_ids']:
                line=self.base.raw(c,u,PAYMENT_MATCHES,identifier)
                if line['payment_event_id'] not in member_ids:raise ValueError('纠正撤销行不属于本次同笔来源。')
                self._reverse_match(c,u,source,line,'同笔事件合流，明确撤销重复分配')
            used=exact_sum(Decimal(self.identity.state(c,u,s['id'])['allocated_amount']) for s in states)
            refunded=exact_sum(Decimal(self.identity.state(c,u,s['id'])['refunded_amount']) for s in states)
            if exact_sum([used,refunded])>Decimal(main['amount']):raise ConflictError('须在批准纠正中明确撤销多余分配/退款后才能合流。')
            result=self.base.fact(c,u,PAYMENT_IDENTITIES_CORRECTED,stable_id(source['id'],'merge'),source,{
                'event_ids':sorted(member_ids),'canonical_event_id':canonical,'amount':main['amount'],
                'reversed_settlement_ids':data['reverse_settlement_ids'],'evidence_class':'manual_evidence'},
                fact_refs=[(PAYMENT_EVENTS,i) for i in member_ids],origin_ids=origins)
            return PAYMENT_IDENTITIES_CORRECTED,result
        if len(data['target_ids'])!=1 or not data.get('amount') or not data.get('source_system') or not data.get('source_reference'):
            raise ValueError('退款须明确一笔原付款、实际来源身份和本金金额。')
        event=self.identity.state(c,u,data['target_ids'][0]);amount=Decimal(data['amount'])
        if amount<=0 or amount>Decimal(event['available_amount']):raise ConflictError('实际退款超过原付款尚可返还本金，先明确撤销相应匹配。')
        key=stable_id(u.tenant_id,'procurement-refund-identity',event['buyer_id'],data['source_system'],data['source_reference'])
        lock_key(self.store,c,key)
        if self.base.rows(c,u,PAYMENT_OBSERVATIONS,'refund_identity',key):raise ConflictError('此实际退款来源已登记。')
        result=self.base.fact(c,u,PAYMENT_OBSERVATIONS,key,source,{'payment_event_id':event['id'],'observation_type':'refund',
            'refund_identity':key,'amount':data['amount'],'currency':event['currency'],
            'source_system':data['source_system'],'source_reference':data['source_reference'],'evidence_class':'manual_evidence'},
            fact_refs=[(PAYMENT_EVENTS,event['id'])],origin_ids=origins)
        return PAYMENT_OBSERVATIONS,result

    def source_actions(self,c,u,source):
        key=source['object_key']
        mapping={'payable_payment_plan_source':'schedule_apply','purchase_payment_request_source':'payment_request_apply',
            'purchase_payment_evidence_source':'manual_payment_apply','purchase_settlement_match_source':'settlement_apply',
            'purchase_settlement_correction_source':'payment_correction_apply',
            'payment_identity_correction_source':'payment_correction_apply','purchase_advance_source':'advance_apply'}
        if key not in mapping:return {'actions':{},'reasons':{}}
        action=mapping[key]
        try:
            if key=='purchase_settlement_correction_source' and self.base.payload(source['values']['finance_data'])['data'].get('type')=='invoice_match_correction':
                return {'actions':{},'reasons':{}}
            ids=self.base.context(c,u,record_ids=[source['id']])
            self.base.record(ReadProjection(c),u,source['id'],write=True)
            data=self.base.approved(c,u,source,key)
            for identifier in self._affected_origins(c,u,source):
                self.base.record(ReadProjection(c),u,identifier,write=True)
            self.base.verify_materials(c,u,source)
            if data.get('operation')=='advance_transfer':action='advance_transfer_apply'
            elif data.get('observation_type')=='manual_execution_incident':action='execution_observation_apply'
            if any(cmd['action']==action for cmd in self.base.rows(c,u,COMMANDS,'source_id',source['id'])):
                raise ConflictError('此来源已应用，可恢复原请求。')
            if action=='schedule_apply':
                state=self.payable_state(c,u,data['payable_id'])
                if state['epoch']!=data['expected_epoch'] or (state['schedule']['id'] if state['schedule'] else None)!=data['previous_schedule_id']:
                    raise ConflictError('应付或分期版本已变化。')
                if exact_sum(Decimal(i['amount']) for i in data['installments'])!=Decimal(state['debt_amount']):raise ConflictError('分期本金不再等于实际债务。')
            elif action=='payment_request_apply':self._request_check(c,u,data)
            elif action=='settlement_apply':self._settlement_check(c,u,data)
            elif action=='manual_payment_apply':
                account=self.profiles.account_basis(c,u,data['account_id'],current=False)
                self._manual_purpose(c,u,data,account)
                alias=self.identity.alias_key(u,account,data['source_system'],data['source_reference'])
                existing=self.base.rows(c,u,'enterprise_payable_payment_alias_bindings','alias_key',alias)
                if existing and self.identity.state(c,u,existing[0]['payment_event_id'])['amount']!=data['amount']:
                    raise ConflictError('相同实际付款来源的本金不一致。')
            elif action=='advance_apply':
                from hive.enterprise.procurement_financial_floor import FinancialFloor
                account,purchase,_,_=self._advance_check(c,u,data)
                FinancialFloor(self.base).evaluate(c,u,[purchase['id']],advance_deltas=[{
                    'advance_id':stable_id(source['id'],'advance'),'purchase_id':purchase['id'],
                    'allocation_id':data.get('allocation_id'),'amount':data['amount']}])
            elif action=='advance_transfer_apply':self._transfer_check(c,u,data['advance_id'],data['payable_id'],Decimal(data['amount']),data.get('payment_event_id'))
            elif action=='payment_correction_apply':self._check_correction(c,u,data)
            elif action=='execution_observation_apply':
                table,identifier=(PAYMENT_REQUESTS,data['request_id']) if data.get('request_id') else (ADVANCES,data['advance_id'])
                self.base.raw(c,u,table,identifier)
            return {'actions':{action:True},'reasons':{}}
        except (AccessError,ValueError) as error:
            return {'actions':{action:False},'reasons':{action:str(error)}}

    def _check_correction(self,c,u,data):
        self._check_correction_reversals(c,u,data)
        kind=data['correction_type']
        if kind=='settlement_reverse':
            for identifier in data['target_ids']:
                line=self.base.raw(c,u,PAYMENT_MATCHES,identifier)
                self._check_match_reversible(c,u,line)
        elif kind=='reservation_release':
            available=Decimal(0)
            for identifier in data['target_ids']:
                observations=self.base.rows(c,u,INTENT_OBSERVATIONS,'request_id',identifier)
                if observations and sorted(observations,key=lambda r:r['recorded_at'])[-1]['state']!='not_executed':raise ConflictError('执行结果未知，须先明确未执行依据。')
                if self.base.rows(c,u,PAYMENT_EVENTS,'request_id',identifier):raise ConflictError('已有实际付款凭据。')
                available=exact_sum([available,*[self.reservation_remaining(c,u,r) for r in self.base.rows(c,u,PAYMENT_RESERVATIONS,'request_id',identifier)]])
            if not available:raise ConflictError('已无可释放保留额。')
        elif kind=='payment_identity_merge':
            canonical=data.get('canonical_event_id')
            states=[self.identity.state(c,u,i) for i in data['target_ids']]
            self._merge_purpose(states)
            if not canonical or canonical not in {s['id'] for s in states} or len({s['id'] for s in states})!=len(states):raise ConflictError('须指定不同实际事件及其中的主事件。')
            main=next(s for s in states if s['id']==canonical)
            if any(any(s[k]!=main[k] for k in ['amount','buyer_id','supplier_profile_id','currency','account_fingerprint']) for s in states):raise ConflictError('待合流的本金或实际主体不同。')
            reverse=Decimal(0);members={i for s in states for i in self.identity.members(c,u,s['id'])}
            for identifier in data['reverse_settlement_ids']:
                line=self.base.raw(c,u,PAYMENT_MATCHES,identifier)
                if line['payment_event_id'] not in members or self.base.rows(c,u,PAYMENT_MATCH_REVERSALS,'settlement_line_id',identifier):raise ConflictError('合流纠正行不属于当前有效来源。')
                reverse=exact_sum([reverse,Decimal(line['amount'])])
            net=exact_sum([*[exact_sum([Decimal(s['allocated_amount']),Decimal(s['refunded_amount'])]) for s in states],reverse.copy_negate()])
            if net>Decimal(main['amount']):raise ConflictError('须明确撤销多余分配后再合流。')
        elif kind=='refund':
            if len(data['target_ids'])!=1 or not data.get('amount') or not data.get('source_system') or not data.get('source_reference'):raise ValueError('退款须有原来源、实际退款身份和金额。')
            state=self.identity.state(c,u,data['target_ids'][0]);amount=Decimal(data['amount'])
            if amount<=0 or amount>Decimal(state['available_amount']):raise ConflictError('退款超过原来源未分配本金。')
        else:raise ValueError('未知付款纠正类型。')

    def _case_conditions(self,c,u,payable_id):
        c=scope_reads(c)
        state=self.payable_state(c,u,payable_id)
        conditions={}
        if Decimal(state['credit_amount'])>0:conditions['supplier_credit']='本地结算超过正式净债务，须核对退款或后续批准抵用。'
        if Decimal(state['reserved_amount'])>Decimal(state['open_amount']):conditions['reservation_difference']='正式债务变化后已有申请超过当前本地未核对余额，不能用备注消除。'
        if state['aging'] and any(Decimal(value)>0 for key,value in state['aging'].items() if key!='not_due'):
            conditions['overdue']='按批准分期与本地记录口径已到期，来源财务最终结果仍需独立核对。'
        reservations=self.base.rows(c,u,PAYMENT_RESERVATIONS,'payable_id',payable_id)
        for request_id in {r['request_id'] for r in reservations}:
            observations=self.base.rows(c,u,INTENT_OBSERVATIONS,'request_id',request_id)
            if observations and sorted(observations,key=lambda r:r['recorded_at'])[-1]['state']=='outcome_unknown':
                conditions['execution_unknown']='相关付款执行结果未知，保留原申请并核查实际来源。'
        signature=stable_id(state['debt_amount'],state['settled_amount'],state['reserved_amount'],
                            state['schedule'],conditions)
        return state,conditions,signature

    def case_state(self,c,u,case):
        self.base.context(c,u,fact_refs=[(CASES,case['id'])])
        actions=sorted(self.base.rows(c,u,CASE_ACTIONS,'case_id',case['id']),key=lambda r:r['recorded_at'])
        self.base.context(c,u,fact_refs=[(CASE_ACTIONS,a['id']) for a in actions])
        last=next((a for a in reversed(actions) if a['action'] in {'close','reopen','resolved_by_facts'}),None)
        assigned=next((a['responsible_user_id'] for a in reversed(actions) if a.get('responsible_user_id')),case['responsible_user_id'])
        state,conditions,signature=self._case_conditions(c,u,case['payable_id'])
        status='closed' if last and last['action']=='close' else 'resolved' if last and last['action']=='resolved_by_facts' else 'open'
        if case['case_type'] in conditions and (not last or last.get('fact_signature')!=signature):status='open'
        allowed=u.role=='admin' or u.user_id==assigned
        return {**self.base.view(case),'version':len(actions)+1,'status':status,'responsible_user_id':assigned,
            'active_condition':case['case_type'] in conditions,'current_fact_signature':signature,
            'current_reason':conditions.get(case['case_type'],''),'actions_history':[self.base.view(a) for a in actions],
            'actions':{'assign':allowed,'close':allowed and case['case_type'] not in conditions,'reopen':allowed}}

    def sync_cases_locked(self,c,u,payable_ids):
        result=[]
        for identifier in sorted(set(payable_ids)):
            state,conditions,signature=self._case_conditions(c,u,identifier)
            payable=self.base.raw(c,u,PAYABLES,identifier)
            source=self.base.record(ReadProjection(c),u,payable['source_id'])
            for kind,reason in conditions.items():
                case_id=stable_id(u.tenant_id,'procurement-settlement-case',identifier,kind)
                lock_key(self.store,c,case_id)
                rows=self.base.rows(c,u,CASES,'case_key',case_id)
                if rows:case=rows[0]
                else:
                    case=self.base.fact(c,u,CASES,case_id,source,{'case_key':case_id,'payable_id':identifier,
                        'case_type':kind,'reason':reason,'fact_signature':signature,'responsible_user_id':source['owner_id']},
                        fact_refs=[(PAYABLES,identifier)],origin_ids=[payable['purchase_id']])
                result.append(self.case_state(c,u,case))
        return result

    def maintain(self,user,payable_ids=None):
        selected=None if payable_ids is None else set(payable_ids)
        with self.store._transaction() as c:
            user=self.base.admit(c,user)
            visible=[]
            for payable in self.base.rows(c,user,PAYABLES):
                if selected is not None and payable['id'] not in selected:continue
                try:
                    source=self.base.record(ReadProjection(c),user,payable['source_id'])
                    if source['owner_id']!=user.user_id:continue
                    self.base.context(c,user,fact_refs=[(PAYABLES,payable['id'])])
                    self.base.record(ReadProjection(c),user,payable['source_id'],write=True)
                except (AccessError,ValueError):continue
                visible.append(payable['id'])
            return {'cases':self.sync_cases_locked(c,user,visible),'payables_checked':len(visible)}

    def case_action(self,user,case_id,request):
        body=request if isinstance(request,CaseAction) else CaseAction.model_validate(request)
        with self.store._transaction() as c:
            user=self.base.admit(c,user);action='payment_case_'+body.action
            command_id,command=self.base.command(c,user,action,body.idempotency_key)
            fingerprint=stable_id(case_id,body.model_dump());replay=self.base.replay(c,user,command,fingerprint)
            if replay:return replay
            case=self.base.raw(c,user,CASES,case_id);lock_key(self.store,c,case_id)
            current=self.case_state(c,user,case)
            if user.role!='admin' and user.user_id!=current['responsible_user_id']:raise AccessError('仅当前负责人或管理员可处理此核对事项。')
            if current['version']!=body.version:raise ConflictError('核对事项已变化，请重新读取。')
            if body.action=='close' and current['active_condition']:raise ConflictError('实际差异仍存在，备注或关闭动作不能改变金额。')
            target=body.responsible_user_id
            if body.action=='assign':
                if not target:raise ValueError('转派须明确负责人。')
                from hive.enterprise.records import current_user
                other=current_user(self.store,c,self.store.principal(target))
                if other.tenant_id!=user.tenant_id:raise AccessError('负责人须为本团队成员。')
                self.base.context(c,other,fact_refs=[(CASES,case_id)])
            source=self.base.record(ReadProjection(c),user,case['source_id'])
            result=self.base.fact(c,user,CASE_ACTIONS,command_id,source,{
                'case_id':case_id,'action':body.action,'comment':body.comment,'responsible_user_id':target,
                'fact_signature':current['current_fact_signature']},fact_refs=[(CASES,case_id)],origin_ids=case['origin_ids'])
            self.base.save_command(c,user,command_id,fingerprint,action,source,CASE_ACTIONS,result['id'],
                fact_refs=[(CASES,case_id)],origin_ids=case['origin_ids'],anchor_ids=[case_id])
            return {'record':self.base.present(c,user,source),'result':self.base.view(result),'result_kind':CASE_ACTIONS,
                    'case':self.case_state(c,user,case),'replayed':False}

    def summary(self,user,anchor):
        with self.store._read_snapshot() as c:
            user=self.base.admit(c,user);c=scope_reads(c)
            record,resolved=self.base.resolve(c,user,anchor)
            self.base.context(c,user,record_ids=[record['id']])
            writable=True
            try:self.base.record(ReadProjection(c),user,record['id'],write=True)
            except AccessError:writable=False
            def entries(kind):
                output=[]
                for row in self.base.rows(c,user,kind):
                    try:self.base.context(c,user,fact_refs=[(kind,row['id'])])
                    except (AccessError,ConflictError):continue
                    output.append({**self.base.view(row),'title':self.base.record(ReadProjection(c),user,row['source_id'])['title']})
                return output
            payables=[{**self.payable_state(c,user,p['id']),'title':p['title']} for p in entries(PAYABLES)]
            return {'record':self.base.present(c,user,record),'anchor':resolved,
                'buyers':entries(BUYERS),'supplier_profiles':entries(SUPPLIER_PROFILES),'accounts':entries(ACCOUNTS),
                'payables':payables,'schedules':entries(SCHEDULES),'requests':entries(PAYMENT_REQUESTS),
                'payments':[self.identity.state(c,user,p['id']) for p in entries(PAYMENT_EVENTS)
                            if self.identity.canonical(c,user,p['id'])==p['id']],
                'advances':[{**self.advance_state(c,user,r['id']),'title':r['title']} for r in entries(ADVANCES)],
                'cases':[self.case_state(c,user,r) for r in entries(CASES)],
                'settlement_lines':[self._settlement_line_state(c,user,m) for m in entries(PAYMENT_MATCHES)],
                'execution_observations':entries(INTENT_OBSERVATIONS),
                'actions':{k:writable for k in ['buyer_create','supplier_profile_create','account_create','schedule_create',
                    'payment_request_create','manual_payment_create','settlement_create','payment_correction_create',
                    'execution_observation_create','advance_create','advance_transfer_create']},
                'action_reasons':{},'totals_visibility':'not_aggregated','bank_status':'not_connected','accounting_status':'not_connected'}


def install_procurement_payable_routes(app,store,principal,materials=None):
    service=ProcurementPayableService(store,materials)
    @app.get(PREFIX+'/payment-options')
    def options(anchor:str,user=Depends(principal)):return service.summary(user,anchor)
    @app.get(PREFIX+'/payables/{payable_id}')
    def payable(payable_id:str,as_of:str|None=None,user=Depends(principal)):
        with store._read_snapshot() as c:return service.payable_state(c,service.base.admit(c,user),payable_id,as_of)
    @app.get(PREFIX+'/payments/{event_id}')
    def payment(event_id:str,user=Depends(principal)):
        with store._read_snapshot() as c:return service.identity.state(c,service.base.admit(c,user),event_id)
    @app.get(PREFIX+'/advances/{advance_id}')
    def advance_state(advance_id:str,user=Depends(principal)):
        with store._read_snapshot() as c:return service.advance_state(c,service.base.admit(c,user),advance_id)
    @app.post(PREFIX+'/schedules')
    def schedule(body:ScheduleCreate,user=Depends(principal)):return service.create_schedule(user,body)
    @app.post(PREFIX+'/payment-requests')
    def request(body:PaymentRequestCreate,user=Depends(principal)):return service.create_request(user,body)
    @app.post(PREFIX+'/manual-payments')
    def manual(body:ManualPaymentCreate,user=Depends(principal)):return service.create_manual_payment(user,body)
    @app.post(PREFIX+'/settlements')
    def settlement(body:SettlementCreate,user=Depends(principal)):return service.create_settlement(user,body)
    @app.post(PREFIX+'/corrections')
    def correction(body:CorrectionCreate,user=Depends(principal)):return service.create_correction(user,body)
    @app.post(PREFIX+'/execution-observations')
    def observation(body:ExecutionObserve,user=Depends(principal)):return service.create_execution_observation(user,body)
    @app.post(PREFIX+'/advances')
    def advance(body:AdvanceCreate,user=Depends(principal)):return service.create_advance(user,body)
    @app.post(PREFIX+'/advance-transfers')
    def transfer(body:AdvanceTransferCreate,user=Depends(principal)):return service.create_advance_transfer(user,body)
    @app.post(PREFIX+'/payment-cases/{case_id}/actions')
    def case_action(case_id:str,body:CaseAction,user=Depends(principal)):return service.case_action(user,case_id,body)
    for path,category in [('schedules','schedule'),('payment-requests','request'),('manual-payments','manual'),
                          ('settlements','settlement'),('corrections','correction'),('execution-observations','execution'),
                          ('advances','advance'),('advance-transfers','advance_transfer')]:
        def make_endpoint(category):
            def apply(source_id:str,body:ApplySource,user=Depends(principal)):
                return service.apply(user,source_id,body,category)
            return apply
        app.post(PREFIX+'/'+path+'/{source_id}/apply')(make_endpoint(category))
    return service
