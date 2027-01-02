import { useCallback,useEffect,useRef,useState } from 'react';
import type { BusinessRecord,User } from './api';
import { enterprise,RequestError } from './api';
import { fullDomain,fullReadable } from './revenue-model';
import { DomainCommandStatus,useDomainCommand } from './domain-command';
import { makeSupplierCommand,supplierResultValid } from './supplier-command-model';
import type { SupplierCreate,SupplierOptions } from './supplier-governance-types';
import { supplierDomain,supplierPrefix } from './supplier-governance-types';
import { SupplierSourceForm } from './SupplierSourceForm';
import { SupplierHistory,SupplierFactCard } from './SupplierEvidence';
import { SupplierCases } from "./SupplierCases";
import { SupplierFinanceLinks } from './SupplierFinanceLinks';
import { SupplierEligibility } from './SupplierEligibility';
import { supplierEvidenceScope } from './supplier-evidence-scope';
import './supplier-governance.css';

export function validSupplierOptions(value:unknown):value is SupplierOptions {
  const v=value as SupplierOptions;
  return !!v&&['suppliers','organizations','categories','policies','origin_mappings','capacity_units','buyers','reviewers','purchases','orders','cases','operations'].every(k=>Array.isArray(v[k as keyof SupplierOptions]))&&v.suppliers.every(fullReadable)&&!!v.boundary&&(v.selected_supplier===null||!!v.selected_supplier&&fullReadable(v.selected_supplier.supplier)&&['registrations','identity_candidates','identity_resolutions','entity_links','qualifications','qualification_withdrawals','admissions','capabilities','contacts','performances','performance_reviews','risks','exits','exit_closures','cases','finance_profiles'].every(k=>Array.isArray(v.selected_supplier![k as keyof typeof v.selected_supplier]))&&v.selected_supplier.visibility_basis==='currently_authorized_sources'&&!!v.selected_supplier.obligations&&typeof v.selected_supplier.obligations.authority_complete==='boolean'&&typeof v.selected_supplier.obligations.locally_closed==='boolean'&&(v.selected_supplier.obligations.authority_complete||v.selected_supplier.obligations.locally_closed===false)&&Array.isArray(v.selected_supplier.obligations.items)&&Array.isArray(v.selected_supplier.obligations.local_financial_balances));
}
export function SupplierWorkbench({user,installed,onOpen,onAccessLost}:{user:User;installed:boolean;onOpen:(id:string)=>void;onAccessLost:()=>void}) {
  const [supplier,setSupplier]=useState('');
  return <div className="supplier-workbench"><header className="supplier-heading"><div><p className="ent-muted">供应商治理</p><h2>供应商工作台</h2></div><p>身份与证件有依据，准入有范围；暂停和退出保留已发生的履约及资金责任。</p></header>{!installed?<p className="ent-note">请先在业务应用中正常安装“供应商工作台”。安装只提供治理来源，不自动准入，也不启用全企业新承诺门槛。</p>:<Workspace key={`${user.tenant_id}:${user.user_id}:${supplier}`} supplierId={supplier} onSelect={setSupplier} user={user} onOpen={onOpen} onAccessLost={onAccessLost}/>}</div>;
}
function Workspace({supplierId,onSelect,user,onOpen,onAccessLost}:{supplierId:string;onSelect:(id:string)=>void;user:User;onOpen:(id:string)=>void;onAccessLost:()=>void}) {
  const [options,setOptions]=useState<SupplierOptions|null>(null),[loading,setLoading]=useState(false),[error,setError]=useState('');
  const sequence=useRef(0),active=useRef(true),callbacks=useRef({onOpen,onAccessLost});callbacks.current={onOpen,onAccessLost};
  useEffect(()=>{active.current=true;return()=>{active.current=false;sequence.current++;};},[]);
  function fail(cause:unknown){if(!active.current)return;setError((cause as Error).message);if(cause instanceof RequestError&&[401,403].includes(cause.status)){sequence.current++;setOptions(null);callbacks.current.onAccessLost();}}
  const load=useCallback(async()=>{
    const request=++sequence.current;supplierEvidenceScope.invalidate();setOptions(null);setLoading(true);setError('');
    try {const next=await enterprise<SupplierOptions>(`${supplierPrefix}/options${supplierId?`?supplier_id=${encodeURIComponent(supplierId)}`:''}`);if(!active.current||request!==sequence.current)return;if(!validSupplierOptions(next)||supplierId&&next.selected_supplier?.supplier.id!==supplierId)throw new RequestError('供应商依据未完整返回，旧内容保持隐藏，请重新核验。',403);setOptions(next);}
    catch(cause){if(active.current&&request===sequence.current)fail(cause);throw cause;}
    finally{if(active.current&&request===sequence.current)setLoading(false);}
  },[supplierId]);
  const command=useDomainCommand(user,supplierDomain,supplierId||'workspace',supplierPrefix,load,value=>{const result=value as {record?:BusinessRecord;id?:string;object_key?:string};const record=result.record||(result.object_key?result as BusinessRecord:undefined);if(record?.id)callbacks.current.onOpen(record.id);},undefined,supplierResultValid,()=>{sequence.current++;setOptions(null);callbacks.current.onAccessLost();});
  useEffect(()=>{void load().catch(()=>undefined);},[load]);
  function authorityUnavailable(message:string){sequence.current++;supplierEvidenceScope.invalidate();setOptions(null);setLoading(false);setError(message||'当前不能完整核对本次新增业务依据，旧证据已隐藏。');}
  const disabled=loading||command.busy||!!command.pending;
  function create(body:SupplierCreate){void command.execute(makeSupplierCommand(body.data.operation,supplierId||'workspace',body,undefined,body.idempotency_key));}
  const summary=options?.selected_supplier||null;
  return <><DomainCommandStatus command={command}/>{error&&<p className="ent-error" role="alert">{error}</p>}<button type="button" className="ent-button" disabled={disabled} onClick={()=>void load().catch(()=>undefined)}>重新核验当前权限与业务依据</button>{loading&&<p role="status">正在读取真实供应商、治理范围与独立业务依据…</p>}{options&&<><label className="supplier-picker">当前真实供应商<select value={supplierId} disabled={disabled} onChange={e=>{if(e.target.value===supplierId)return;sequence.current++;setOptions(null);onSelect(e.target.value);}}><option value="">治理配置／先选择实际供应商</option>{options.suppliers.map(s=><option key={s.id} value={s.id}>{s.title}</option>)}</select></label>
    <div className="supplier-boundary"><strong>当前资料核验边界</strong><p>身份与逐证资料按明确人工规则核对。官方登记、资质查询及外部供应商登录未接入；收款账户继续使用 N 的独立核对与受限可见范围。</p></div>
    {summary&&<section className="supplier-current"><h3>{summary.supplier.title}</h3><p>实际判定业务日：{summary.as_of}（Asia/Shanghai）</p><p className="ent-note">{summary.legacy_status==='legacy_unreviewed'?'旧主档尚未完成正式治理评审，原批准不自动成为准入。':'已存在实际身份连接；是否可新增承诺仍按当前范围、资质、准入、风险和退出事实分别核对。'}</p><button className="ent-button" type="button" onClick={()=>onOpen(summary.supplier.id)}>打开当前主档与 N 独立账户办理</button>{summary.identity_candidates.length>0&&<p className="ent-warning">有资料需要负责人员核对；该提示不授予其他主档读取权限。</p>}</section>}
    {(!summary||fullDomain(summary.supplier))&&<SupplierSourceForm key={`${supplierId}:${summary?.supplier.version||'unit'}`} options={options} summary={summary} disabled={disabled} onSubmit={create} onError={fail}/>}
    {!summary&&<section className="supplier-config-history"><h3>已批准的品类与治理范围</h3><p>每个实际采购需求须通过明确映射纳入规则；安装应用不会代办此步骤。</p>{[...options.categories,...options.policies].map(fact=><SupplierFactCard key={fact.id} fact={fact} onOpen={onOpen}/>)}</section>}
    <SupplierCases cases={summary?.cases||options.cases} user={user} reload={load} onOpen={onOpen} onAccessLost={()=>{sequence.current++;setOptions(null);callbacks.current.onAccessLost();}}/>
    {summary&&<><SupplierFinanceLinks profiles={summary.finance_profiles} onOpen={onOpen}/><SupplierEligibility supplierId={summary.supplier.id} options={options} onError={fail} onAuthorityUnavailable={authorityUnavailable}/><SupplierHistory summary={summary} onOpen={onOpen} members={options.reviewers}/></>}
  </>}</>;
}
