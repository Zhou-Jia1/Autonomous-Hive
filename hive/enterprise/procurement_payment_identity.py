"""Canonical local cash evidence: aliases never grant a second principal."""
from decimal import Decimal

from hive.enterprise.procurement import exact_sum, rendered
from hive.enterprise.procurement_finance_contract import (
    PAYMENT_ALIASES, PAYMENT_EVENTS, PAYMENT_IDENTITIES_CORRECTED, PAYMENT_MATCHES,
    PAYMENT_MATCH_REVERSALS, PAYMENT_OBSERVATIONS, PAYMENT_PRINCIPAL_BASES,
)
from hive.enterprise.records import lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.store import ConflictError


class PaymentIdentity:
    def __init__(self, base): self.base,self.store=base,base.store

    @staticmethod
    def check_purpose(data,existing=None):
        if data.get('request_id') and data.get('advance_id'):
            raise ConflictError('同一实际付款不能同时声明付款申请与原预付用途。')
        if existing is not None and any(data.get(key)!=existing.get(key) for key in ['request_id','advance_id']):
            raise ConflictError('实际付款用途不一致，不能通过新别名或同笔合流省略、改写原申请或原预付用途。')

    def _component(self,c,u,identifier,as_of=None):
        from hive.enterprise.procurement_time import local_day, validate_as_of
        validate_as_of(as_of)
        members={identifier};changes={}
        rows=[row for row in self.base.rows(c,u,PAYMENT_IDENTITIES_CORRECTED)
              if as_of is None or local_day(row)<=as_of]
        while True:
            before=(len(members),len(changes))
            for row in rows:
                related={*row['event_ids'],row['canonical_event_id']}
                if related & members:
                    members.update(related);changes[row['id']]=row
            if before==(len(members),len(changes)):break
        # The merge is authority for choosing one principal. Its first schema,
        # current references, original events and actual approved files must all
        # remain authorized; raw routing rows alone never grant that authority.
        self.base.context(c,u,fact_refs=[(PAYMENT_EVENTS,i) for i in members]+
            [(PAYMENT_IDENTITIES_CORRECTED,i) for i in changes])
        for row in changes.values():
            source=self.base.record(ReadProjection(c),u,row['source_id'])
            data=self.base.approved(c,u,source,'payment_identity_correction_source')
            self.base.verify_materials(c,u,source)
            if (data.get('correction_type')!='payment_identity_merge'
                    or data.get('canonical_event_id')!=row['canonical_event_id']
                    or row['canonical_event_id'] not in row['event_ids']
                    or not set(data['target_ids'])<=set(row['event_ids'])):
                raise ConflictError('付款合流事实缺少一致的实际批准纠正来源。')
        return members,list(changes.values())

    @staticmethod
    def _canonical(identifier,rows):
        outgoing={}
        for row in rows:
            for event in row['event_ids']:
                if event!=row['canonical_event_id']:
                    outgoing.setdefault(event,set()).add(row['canonical_event_id'])
        reachable=set();pending=[identifier]
        while pending:
            event=pending.pop()
            if event in reachable:continue
            reachable.add(event);pending.extend(outgoing.get(event,()))
        degrees={event:0 for event in reachable}
        for event in reachable:
            for target in outgoing.get(event,()):degrees[target]+=1
        ready=[event for event,degree in degrees.items() if degree==0];visited=0
        while ready:
            event=ready.pop();visited+=1
            for target in outgoing.get(event,()):
                degrees[target]-=1
                if degrees[target]==0:ready.append(target)
        if visited!=len(reachable):raise ConflictError('付款身份纠正形成循环。')
        targets={event for event in reachable if not outgoing.get(event)}
        if len(targets)!=1:raise ConflictError('付款身份存在冲突的合流。')
        return next(iter(targets))

    def canonical(self,c,u,identifier):
        _,changes=self._component(c,u,identifier)
        return self._canonical(identifier,changes)

    def members(self,c,u,identifier):
        members,changes=self._component(c,u,identifier)
        canonical=self._canonical(identifier,changes)
        return {i for i in members if self._canonical(i,changes)==canonical}

    def state(self,c,u,identifier,as_of=None):
        from hive.enterprise.procurement_time import local_day, validate_as_of
        validate_as_of(as_of)
        members,changes=self._component(c,u,identifier,as_of)
        canonical=self._canonical(identifier,changes)
        event=self.base.raw(c,u,PAYMENT_EVENTS,canonical)
        members={i for i in members if self._canonical(i,changes)==canonical}
        self.base.context(c,u,fact_refs=[(PAYMENT_EVENTS,i) for i in members])
        bases=self.base.rows(c,u,PAYMENT_PRINCIPAL_BASES,'payment_event_id',canonical)
        if len(bases)!=1:raise ConflictError('付款本金依据不唯一。')
        recorded_as_of=as_of is None or (local_day(event)<=as_of and local_day(bases[0])<=as_of)
        principal=Decimal(bases[0]['amount']) if recorded_as_of else Decimal(0)
        reversals=self.base.rows(c,u,PAYMENT_MATCH_REVERSALS)
        reversed_ids={r['settlement_line_id'] for r in reversals if not as_of or local_day(r)<=as_of}
        matches=[r for r in self.base.rows(c,u,PAYMENT_MATCHES)
                 if r['payment_event_id'] in members and r['id'] not in reversed_ids
                 and (not as_of or local_day(r)<=as_of)]
        used=exact_sum(Decimal(r['amount']) for r in matches)
        refunds=[r for r in self.base.rows(c,u,PAYMENT_OBSERVATIONS)
                 if r.get('observation_type')=='refund' and r['payment_event_id'] in members
                 and (not as_of or local_day(r)<=as_of)]
        all_matches=[r for r in self.base.rows(c,u,PAYMENT_MATCHES) if r['payment_event_id'] in members]
        related_reversals=[r for r in reversals if r['settlement_line_id'] in {m['id'] for m in all_matches}]
        self.base.context(c,u,fact_refs=[(PAYMENT_PRINCIPAL_BASES,b['id']) for b in bases]+
            [(PAYMENT_MATCHES,m['id']) for m in all_matches]+[(PAYMENT_MATCH_REVERSALS,r['id']) for r in related_reversals]+
            [(PAYMENT_OBSERVATIONS,r['id']) for r in refunds])
        refunded=exact_sum(Decimal(r['amount']) for r in refunds)
        if exact_sum([used,refunded])>principal:raise ConflictError('付款分配和实际退款超过唯一原本金。')
        return {**self.base.view(event),'id':canonical,'canonical_event_id':canonical,
            'amount':rendered(principal),'allocated_amount':rendered(used),'refunded_amount':rendered(refunded),
            'available_amount':rendered(exact_sum([principal,used.copy_negate(),refunded.copy_negate()])),
            'matches':[self.base.view(m) for m in matches],'evidence_class':'manual_evidence',
            'bank_status':'not_connected','accounting_status':'not_connected',
            'as_of':as_of,'balance_basis':'local_recorded_events',
            'recorded_as_of':recorded_as_of,'business_timezone':'Asia/Shanghai'}

    def alias_key(self,u,account,system,reference):
        return stable_id(u.tenant_id,'procurement-payment-alias',account['buyer_id'],
                         account['fingerprint'],system,reference)

    def register(self,c,u,source,data,account):
        self.check_purpose(data)
        alias=self.alias_key(u,account,data['source_system'],data['source_reference'])
        lock_key(self.store,c,alias)
        occupied=self.base.rows(c,u,PAYMENT_ALIASES,'alias_key',alias)
        self.base.context(c,u,fact_refs=[(PAYMENT_ALIASES,r['id']) for r in occupied])
        linked=data.get('linked_event_id')
        if occupied:
            if len(occupied)!=1:raise ConflictError('付款来源身份占位不唯一。')
            existing=self.state(c,u,occupied[0]['payment_event_id'])
            self.check_purpose(data,existing)
            if existing['amount']!=data['amount'] or existing['account_fingerprint']!=account['fingerprint']:
                raise ConflictError('相同实际付款来源存在金额或账户差异，不能新建本金。')
            if linked and self.canonical(c,u,linked)!=existing['id']:
                raise ConflictError('此来源已属于另一付款事件，须批准合流纠正。')
            return self.base.raw(c,u,PAYMENT_EVENTS,existing['id'])
        if linked:
            existing=self.state(c,u,linked)
            self.check_purpose(data,existing)
            if any(existing[k]!=v for k,v in {'amount':data['amount'],'buyer_id':account['buyer_id'],
                'supplier_profile_id':account['supplier_profile_id'],'currency':account['currency'],
                'account_fingerprint':account['fingerprint']}.items()):
                raise ConflictError('新来源与声明的同笔付款本金或主体不一致。')
            event=self.base.raw(c,u,PAYMENT_EVENTS,existing['id'])
        else:
            if not data.get('distinct_payment_reason','').strip() and self.base.rows(c,u,PAYMENT_EVENTS,'supplier_profile_id',account['supplier_profile_id']):
                raise ConflictError('已有付款来源；须明确同笔事件或填写实际不同笔依据。')
            event_id=stable_id(u.tenant_id,'procurement-payment-event',source['id'])
            event=self.base.fact(c,u,PAYMENT_EVENTS,event_id,source,{
                'buyer_id':account['buyer_id'],'supplier_profile_id':account['supplier_profile_id'],
                'account_id':account['id'],'account_fingerprint':account['fingerprint'],
                'currency':account['currency'],'paid_date':data['paid_date'],
                'request_id':data.get('request_id'),'evidence_class':'manual_evidence',
                'advance_id':data.get('advance_id'),
                'bank_status':'not_connected','accounting_status':'not_connected'},fact_refs=[('enterprise_supplier_account_activations',account['id'])])
            self.base.fact(c,u,PAYMENT_PRINCIPAL_BASES,stable_id(event_id,'principal'),source,{
                'payment_event_id':event_id,'amount':data['amount'],'currency':account['currency'],
                'evidence_class':'manual_evidence'},fact_refs=[(PAYMENT_EVENTS,event_id)])
        self.base.fact(c,u,PAYMENT_ALIASES,alias,source,{'alias_key':alias,'payment_event_id':event['id'],
            'source_system':data['source_system'],'source_reference':data['source_reference'],
            'buyer_id':account['buyer_id'],'account_fingerprint':account['fingerprint']},fact_refs=[(PAYMENT_EVENTS,event['id'])])
        self.base.fact(c,u,PAYMENT_OBSERVATIONS,stable_id(source['id'],'observation'),source,{
            'payment_event_id':event['id'],'observation_type':'manual_evidence',
            'source_system':data['source_system'],'source_reference':data['source_reference'],
            'amount':data['amount'],'currency':account['currency'],'evidence_class':'manual_evidence'},
            fact_refs=[(PAYMENT_EVENTS,event['id']),(PAYMENT_ALIASES,alias)])
        return event
