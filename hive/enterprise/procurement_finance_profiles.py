"""Approved financial counterparties and independently checked masked accounts."""
import hashlib
import hmac
import json

from fastapi import Depends

from hive.auth import SecretVault
from hive.enterprise.procurement_finance_contract import (
    ACCOUNTS, ACCOUNT_HEADS, BUYERS, FINANCE_SECRETS, PREFIX, SUPPLIER_PROFILES,
)
from hive.enterprise.procurement_payment_models import (
    AccountCreate, AccountSecret, ApplySource, BuyerCreate, SupplierProfileCreate,
)
from hive.enterprise.procurement_settlement_base import SettlementBase
from hive.enterprise.processes import PROCESSES
from hive.enterprise.records import RECORDS, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.store import AccessError, ConflictError, utc_now


class ProcurementFinanceProfiles:
    def __init__(self, store, materials=None):
        self.store, self.base = store, SettlementBase(store, materials)

    def basis(self, c, user, kind, identifier):
        self.base.context(c, user, fact_refs=[(kind, identifier)])
        row = self.base.raw(c, user, kind, identifier)
        source = self.base.record(ReadProjection(c), user, row['source_id'])
        self.base.approved(c, user, source)
        return row

    def account_basis(self, c, user, identifier, *, current=True):
        account = self.basis(c, user, ACCOUNTS, identifier)
        if current:
            heads = self.base.rows(c, user, ACCOUNT_HEADS, 'supplier_profile_id', account['supplier_profile_id'])
            replaced = {h['previous_account_id'] for h in heads if h.get('previous_account_id')}
            active = [h for h in heads if h['account_id'] not in replaced]
            if len(active) != 1 or active[0]['account_id'] != identifier:
                raise ConflictError('收款账户版本已变化，须明确重新核对申请。')
        return account

    def _independent_checker(self,c,u,source,data):
        from hive.enterprise.records import current_user
        checker=data['checker_user_id']
        current=current_user(self.store,c,self.store.principal(checker))
        if current.tenant_id!=u.tenant_id:raise AccessError('复核人不属于本团队。')
        process=self.store._get(ReadProjection(c),PROCESSES,source['last_process_id'],u)
        if checker==data['submitted_by'] or not any(h['action']=='approve' and h['actor_id']==checker for h in process['history']):
            raise ConflictError('指定独立复核人须实际在此标准流程中批准账户。')

    def source_actions(self,c,u,source):
        from hive.enterprise.procurement_finance_contract import COMMANDS
        mapping={'buyer_finance_profile':('buyer_apply',BUYERS),'supplier_finance_profile':('supplier_profile_apply',SUPPLIER_PROFILES),
                 'supplier_account_change':('account_apply',ACCOUNTS)}
        if source['object_key'] not in mapping:return {'actions':{},'reasons':{}}
        action,table=mapping[source['object_key']]
        try:
            self.base.record(ReadProjection(c),u,source['id'],write=True)
            data=self.base.approved(c,u,source,source['object_key']);self.base.verify_materials(c,u,source)
            if any(row['action']==action for row in self.base.rows(c,u,COMMANDS,'source_id',source['id'])):
                raise ConflictError('此财务来源已激活，可查看原回执。')
            if source['object_key']=='supplier_account_change':
                self._independent_checker(c,u,source,data)
                heads=self.base.rows(c,u,ACCOUNT_HEADS,'supplier_profile_id',data['supplier_profile_id'])
                replaced={h['previous_account_id'] for h in heads if h.get('previous_account_id')}
                active=[h for h in heads if h['account_id'] not in replaced]
                if len(active)>1 or (active[0]['account_id'] if active else None)!=data.get('previous_account_id'):
                    raise ConflictError('收款账户当前版本已变化。')
            return {'actions':{action:True},'reasons':{}}
        except (AccessError,ValueError) as error:
            return {'actions':{action:False},'reasons':{action:str(error)}}

    def _new(self, c, user, body, action, kind, data, records=(), facts=()):
        fingerprint = stable_id(body.model_dump())
        command_id, command = self.base.command(c, user, action, body.idempotency_key)
        replay = self.base.replay(c, user, command, fingerprint)
        if replay: return replay
        ids = self.base.context(c, user, record_ids={body.anchor_id, *records}, fact_refs=facts)
        locked = self.base.lock(c, user, ids, {body.anchor_id})
        anchor = locked[body.anchor_id]; self.base.version(anchor, body.version)
        source = self.base.make_source(c, user, kind, anchor, data, body.reason, command_id,
            record_ids=records, fact_refs=facts, extra_values=body.extra_values, fingerprint=fingerprint)
        self.base.save_command(c, user, command_id, fingerprint, action, source, RECORDS, source['id'],
            record_ids={body.anchor_id, *records}, fact_refs=facts, anchor_ids=[body.anchor_id], generated=True)
        return {'record': self.base.present(c, user, source), 'result': self.base.present(c, user, source),
                'result_kind': RECORDS, 'replayed': False}

    def create_buyer(self, user, request):
        body = request if isinstance(request, BuyerCreate) else BuyerCreate.model_validate(request)
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            data = body.model_dump(exclude={'anchor_id','version','reason','idempotency_key','extra_values'})
            return self._new(c, user, body, 'buyer_create', 'buyer_finance_profile', data)

    def create_supplier(self, user, request):
        body = request if isinstance(request, SupplierProfileCreate) else SupplierProfileCreate.model_validate(request)
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            _, command = self.base.command(c,user,'supplier_profile_create',body.idempotency_key)
            replay=self.base.replay(c,user,command,stable_id(body.model_dump()))
            if replay:return replay
            buyer = self.basis(c, user, BUYERS, body.buyer_id)
            supplier = self.base.record(ReadProjection(c), user, body.supplier_id)
            if supplier['object_key'] != 'supplier': raise ValueError('须关联真实供应商。')
            self.base.sourcing._approved(c, user, supplier, 'supplier')
            data = body.model_dump(exclude={'anchor_id','version','reason','idempotency_key','extra_values'})
            return self._new(c, user, body, 'supplier_profile_create', 'supplier_finance_profile', data,
                             [supplier['id']], [(BUYERS, buyer['id'])])

    def submit_secret(self, user, request):
        body = request if isinstance(request, AccountSecret) else AccountSecret.model_validate(request)
        vault = SecretVault(self.store.data_dir)
        secret = json.dumps({k: getattr(body,k).strip() for k in ['account_holder','account_number','bank_name']},
                            sort_keys=True, ensure_ascii=False, separators=(',',':'))
        keyed = hmac.new(vault.key_path.read_bytes(), b'procurement-account-identity-v1', hashlib.sha256).digest()
        fingerprint = hmac.new(keyed, secret.encode(), hashlib.sha256).hexdigest()
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            buyer = self.basis(c, user, BUYERS, body.buyer_id)
            profile = self.basis(c, user, SUPPLIER_PROFILES, body.supplier_profile_id)
            if profile['buyer_id'] != buyer['id']: raise ValueError('账户所属买卖主体不一致。')
            source = self.base.record(ReadProjection(c), user, profile['source_id'], write=True)
            identifier = stable_id(user.tenant_id, 'supplier-account-secret', user.user_id, body.idempotency_key)
            lock_key(self.store, c, identifier)
            rows = self.base.rows(c, user, FINANCE_SECRETS, 'nonce_id', identifier)
            if rows:
                row = rows[0]
                if any(row[k] != v for k,v in {'fingerprint':fingerprint,'buyer_id':buyer['id'],
                       'supplier_profile_id':profile['id'],'currency':body.currency}.items()):
                    raise ConflictError('此秘密提交标识已用于不同资料。')
            else:
                # The encrypted value is never a BusinessRecord field or domain
                # command request; replay only returns the opaque descriptor.
                row = self.store._create(c, FINANCE_SECRETS, {
                    'nonce_id':identifier, 'buyer_id':buyer['id'], 'supplier_profile_id':profile['id'],
                    'currency':body.currency, 'fingerprint':fingerprint, 'sealed':vault.seal(secret),
                    'mask':'•••• '+body.account_number.strip()[-4:], 'submitted_by':user.user_id,
                    'record_ids':[source['id'],buyer['source_id']], 'fact_refs':[], 'origin_ids':[],
                    'recorded_at':utc_now()}, user, source['scope'], None, identifier)
            return {k:row[k] for k in ['fingerprint','mask','currency']} | {'secret_ref':row['id']}

    def create_account(self, user, request):
        body = request if isinstance(request, AccountCreate) else AccountCreate.model_validate(request)
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            _,command=self.base.command(c,user,'account_create',body.idempotency_key)
            replay=self.base.replay(c,user,command,stable_id(body.model_dump()))
            if replay:return replay
            profile = self.basis(c, user, SUPPLIER_PROFILES, body.supplier_profile_id)
            secret = self.base.raw(c, user, FINANCE_SECRETS, body.secret_ref)
            if secret['buyer_id'] != body.buyer_id or secret['supplier_profile_id'] != profile['id'] or profile['buyer_id'] != body.buyer_id:
                raise ValueError('账户秘密必须属于此买方和供应商档案。')
            if body.checker_user_id == user.user_id: raise ValueError('收款账户必须由独立人员复核。')
            checker = self.store.principal(body.checker_user_id)
            if checker.tenant_id != user.tenant_id: raise AccessError('复核人不属于本团队。')
            from hive.enterprise.records import current_user
            current_user(self.store, c, checker)
            data = body.model_dump(exclude={'anchor_id','version','reason','idempotency_key','extra_values'})
            data.update(mask=secret['mask'],fingerprint=secret['fingerprint'],currency=secret['currency'],
                        submitted_by=user.user_id, identity_scheme='manual-exact-bank-account-v1')
            refs=[(SUPPLIER_PROFILES,profile['id']),(BUYERS,body.buyer_id),(FINANCE_SECRETS,secret['id'])]
            if body.previous_account_id:
                previous=self.account_basis(c,user,body.previous_account_id)
                if previous['supplier_profile_id']!=profile['id']:raise ValueError('原账户不属于本供应商。')
                refs.append((ACCOUNTS,previous['id']))
            return self._new(c, user, body, 'account_create', 'supplier_account_change', data,facts=refs)

    def apply(self, user, source_id, request, category):
        body = request if isinstance(request, ApplySource) else ApplySource.model_validate(request)
        table, source_kind, action = {
            'buyer':(BUYERS,'buyer_finance_profile','buyer_apply'),
            'supplier':(SUPPLIER_PROFILES,'supplier_finance_profile','supplier_profile_apply'),
            'account':(ACCOUNTS,'supplier_account_change','account_apply')}[category]
        fingerprint = stable_id(source_id,body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c,user)
            command_id,command = self.base.command(c,user,action,body.idempotency_key)
            replay=self.base.replay(c,user,command,fingerprint)
            if replay: return replay
            ids=self.base.context(c,user,record_ids=[source_id]); locked=self.base.lock(c,user,ids,{source_id})
            source=locked[source_id];self.base.version(source,body.version)
            data=self.base.approved(c,user,source,source_kind);self.base.material(c,user,source,body.material_id)
            if self.base.rows(c,user,table,'source_id',source_id): raise ConflictError('此批准来源已生效，请恢复原请求。')
            if category=='account':
                lock_key(self.store,c,stable_id(user.tenant_id,'supplier-account-current',data['supplier_profile_id']))
                self._independent_checker(c,user,source,data)
                heads=self.base.rows(c,user,ACCOUNT_HEADS,'supplier_profile_id',data['supplier_profile_id'])
                replaced={h['previous_account_id'] for h in heads if h.get('previous_account_id')}
                active=[h for h in heads if h['account_id'] not in replaced]
                if (active[0]['account_id'] if len(active)==1 else None)!=data.get('previous_account_id') or len(active)>1:
                    raise ConflictError('须明确当前账户版本后再激活变更。')
            identity = stable_id(user.tenant_id,category,data.get('buyer_id'),data.get('identity_scheme'),
                                 data.get('legal_identity'),data.get('supplier_id'))
            lock_key(self.store,c,identity)
            if category!='account' and any(stable_id(user.tenant_id,category,r.get('buyer_id'),r.get('identity_scheme'),
                    r.get('legal_identity'),r.get('supplier_id'))==identity for r in self.base.rows(c,user,table)):
                raise ConflictError('此法定财务主体或适用供应商档案已激活，不能重复建立身份。')
            record_ids=list(self.base.payload(source['values']['finance_data'])['record_ids'])
            refs=self.base.payload(source['values']['finance_data'])['fact_refs']
            result=self.base.fact(c,user,table,stable_id(user.tenant_id,category,source_id),source,
                {**data,'evidence_class':'reviewed_local','external_verified':False},record_ids=record_ids,fact_refs=refs)
            if category=='account':
                self.base.fact(c,user,ACCOUNT_HEADS,stable_id(result['id'],'head'),source,{
                    'account_id':result['id'],'supplier_profile_id':data['supplier_profile_id'],
                    'previous_account_id':data.get('previous_account_id')},fact_refs=[(ACCOUNTS,result['id'])])
            self.base.save_command(c,user,command_id,fingerprint,action,source,table,result['id'],record_ids=record_ids,fact_refs=refs)
            return {'record':self.base.present(c,user,source),'result':self.base.view(result),'result_kind':table,
                    category:self.base.view(result),'replayed':False}


def install_procurement_finance_profile_routes(app,store,principal,materials=None):
    service=ProcurementFinanceProfiles(store,materials)
    @app.post(PREFIX+'/buyer-profiles')
    def buyer(body:BuyerCreate,user=Depends(principal)):return service.create_buyer(user,body)
    @app.post(PREFIX+'/supplier-profiles')
    def supplier(body:SupplierProfileCreate,user=Depends(principal)):return service.create_supplier(user,body)
    @app.post(PREFIX+'/accounts/secrets')
    def secret(body:AccountSecret,user=Depends(principal)):return service.submit_secret(user,body)
    @app.post(PREFIX+'/accounts')
    def account(body:AccountCreate,user=Depends(principal)):return service.create_account(user,body)
    @app.post(PREFIX+'/buyer-profiles/{source_id}/apply')
    def buyer_apply(source_id:str,body:ApplySource,user=Depends(principal)):return service.apply(user,source_id,body,'buyer')
    @app.post(PREFIX+'/supplier-profiles/{source_id}/apply')
    def supplier_apply(source_id:str,body:ApplySource,user=Depends(principal)):return service.apply(user,source_id,body,'supplier')
    @app.post(PREFIX+'/accounts/{source_id}/apply')
    def account_apply(source_id:str,body:ApplySource,user=Depends(principal)):return service.apply(user,source_id,body,'account')
    return service
