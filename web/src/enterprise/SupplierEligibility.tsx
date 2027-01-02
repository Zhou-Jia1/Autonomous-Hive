import { useEffect,useRef,useState } from 'react';
import { enterprise } from './api';
import { commitmentOperations,supplierPrefix } from './supplier-governance-types';
import type { SupplierOptions } from './supplier-governance-types';
import { SupplierValues } from './SupplierEvidence';
interface Eligibility {eligible:boolean;status:string;reasons:{code:string;message:string}[];scopes:Record<string,unknown>[];boundary:unknown}
export function SupplierEligibility({supplierId,options,onError,onAuthorityUnavailable}:{supplierId:string;options:SupplierOptions;onError:(cause:unknown)=>void;onAuthorityUnavailable:(message:string)=>void}){
  const [purchase,setPurchase]=useState(''),[operation,setOperation]=useState('order_issue'),[result,setResult]=useState<Eligibility|null>(null),[busy,setBusy]=useState(false);
  const active=useRef(true),generation=useRef(0);
  useEffect(()=>{active.current=true;return()=>{active.current=false;generation.current++;};},[]);
  function invalidate(){generation.current++;setResult(null);setBusy(false);}
  async function inspect(){if(busy||!options.purchases.some(p=>p.id===purchase))return;const request=++generation.current;setBusy(true);setResult(null);
    try{const query=new URLSearchParams({supplier_id:supplierId,purchase_id:purchase,operation});const next=await enterprise<Eligibility>(`${supplierPrefix}/eligibility?${query}`);if(!active.current||request!==generation.current)return;if(typeof next.eligible!=='boolean'||!Array.isArray(next.reasons)||!next.reasons.every(r=>typeof r.message==='string')||!Array.isArray(next.scopes))throw new Error('当前新承诺判定不完整，请重新核验。');if(next.status==='authority_unavailable'){generation.current++;setResult(null);setBusy(false);onAuthorityUnavailable(next.reasons.map(r=>r.message).join('；')||'当前不能完整核对实际新增业务依据。');return;}setResult(next);}
    catch(cause){if(active.current&&request===generation.current)onError(cause);}
    finally{if(active.current&&request===generation.current)setBusy(false);}
  }
  return <section className="supplier-editor"><h3>按实际原需求核对新业务承诺</h3><p>每个原采购需求分别核对治理范围、当前资质、准入、附条件限额及暂停/退出；历史履约不由此查询取消。</p><form onSubmit={e=>{e.preventDefault();void inspect();}}><fieldset disabled={busy}><div className="supplier-fields"><label>实际原采购需求<select required value={purchase} onChange={e=>{invalidate();setPurchase(e.target.value);}}><option value="">选择实际可读的原需求</option>{options.purchases.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label><label>本次拟新增承诺<select value={operation} onChange={e=>{invalidate();setOperation(e.target.value);}}>{Object.entries(commitmentOperations).map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label></div><button className="ent-button" type="submit">{busy?'正在核对实际治理条件…':'核对当前新增业务条件'}</button></fieldset></form>{result&&<article aria-live="polite"><p className={result.eligible?'ent-note':'ent-warning'}>{result.eligible?'本次服务只读核验允许继续按实际业务条件办理。':'当前不能按所选条件新增承诺。'}</p>{result.reasons.map((r,i)=><p key={i}>{r.message}</p>)}{result.scopes.map((scope,i)=><SupplierValues key={i} value={scope}/>)}<p className="ent-muted">只读结果不授予订单或金额授权；实际报价/订单提交仍由服务在事务内重新核验。</p></article>}</section>;
}
