import { useCallback,useEffect,useRef,useState } from 'react';
import type { BusinessRecord,Member,User } from './api';
import { enterprise,RequestError } from './api';
import { fullDomain,fullReadable } from './revenue-model';
import type { BusinessMaterial } from './revenue-model';
import { createAccessReadGuard } from './enterprise-refresh';
import { DomainCommandStatus,useDomainCommand } from './domain-command';
import { makeSupplierCommand,supplierPayload,supplierResultValid } from './supplier-command-model';
import type { SupplierSourceView } from './supplier-governance-types';
import { supplierDomain,supplierOperations,supplierPrefix,supplierSources } from './supplier-governance-types';
import { supplierEvidenceScope } from './supplier-evidence-scope';
import { SupplierFactCard } from './SupplierEvidence';
interface Props {record:BusinessRecord;user:User;members?:Member[];installed:boolean;onRecordChanged:(record:BusinessRecord)=>void;onOpen:(id:string)=>void;onAccessLost:()=>void;onRecheck:()=>Promise<void>}
export function SupplierSourcePanel(props:Props){return supplierSources.has(props.record.object_key)&&props.installed?<Source key={`${props.user.tenant_id}:${props.user.user_id}:${props.record.id}`} {...props}/>:null;}
function Source({record,user,members=[],onRecordChanged,onOpen,onAccessLost,onRecheck}:Props){
  const [view,setView]=useState<SupplierSourceView|null>(null),[files,setFiles]=useState<BusinessMaterial[]>([]),[material,setMaterial]=useState(''),[loading,setLoading]=useState(false);
  const active=useRef(true),sequence=useRef(0),callbacks=useRef({onRecordChanged,onOpen,onAccessLost});callbacks.current={onRecordChanged,onOpen,onAccessLost};
  useEffect(()=>{active.current=true;return()=>{active.current=false;sequence.current++;};},[]);
  function clear(){setView(null);setFiles([]);setMaterial('');}
  useEffect(()=>supplierEvidenceScope.subscribe(()=>{sequence.current++;clear();}),[]);
  function denied(){sequence.current++;clear();callbacks.current.onAccessLost();}
  const load=useCallback(async()=>{
    const request=++sequence.current;clear();setLoading(true);
    const guard=createAccessReadGuard(()=>active.current&&request===sequence.current,denied);
    try {const result=await Promise.allSettled([guard.watch(enterprise<SupplierSourceView>(`${supplierPrefix}/sources/${encodeURIComponent(record.id)}`)),guard.watch(enterprise<BusinessMaterial[]>(`/records/${encodeURIComponent(record.id)}/materials`))]);if(!active.current||request!==sequence.current)return;const rejected=result.find((r):r is PromiseRejectedResult=>r.status==='rejected');if(rejected)throw rejected.reason;const next=(result[0] as PromiseFulfilledResult<SupplierSourceView>).value,list=(result[1] as PromiseFulfilledResult<BusinessMaterial[]>).value;if(next.record.id!==record.id||!fullReadable(next.record)||next.record.version<record.version||!supplierPayload(next.record)||!Array.isArray(next.applied_results)||!Array.isArray(list))throw new RequestError('当前供应商来源不能完整核对，旧资料保持隐藏。',403);setView(next);setFiles(list.filter(f=>f.bytes>0));if(next.record.version>record.version)callbacks.current.onRecordChanged(next.record);}
    catch(cause){if(active.current&&request===sequence.current){clear();if(cause instanceof RequestError&&[401,403].includes(cause.status))denied();}throw cause;}
    finally{if(active.current&&request===sequence.current)setLoading(false);}
  },[record.id,record.version]);
  const command=useDomainCommand(user,supplierDomain,record.id,supplierPrefix,onRecheck,undefined,undefined,supplierResultValid,denied);
  useEffect(()=>{void load().catch(c=>{if(active.current)command.setError(c.message);});},[load]);
  const payload=view?supplierPayload(view.record):null,disabled=loading||command.busy||!!command.pending;
  function apply(){if(!view||!payload||!files.some(f=>f.id===material)||view.actions.supplier_governance_apply!==true)return;void command.execute(makeSupplierCommand(payload.data.request.data.operation,record.id,{version:view.record.version,material_id:material},record.id));}
  return <section className="supplier-workbench ent-panel" aria-label="供应商治理来源办理"><h2>供应商治理来源办理</h2><DomainCommandStatus command={command}/><button className="ent-button" type="button" disabled={disabled} onClick={()=>void onRecheck().catch(c=>command.setError(c.message))}>重新核验当前批准版本、原件与实际动作</button>{loading&&<p>正在核验真实审批、非空原件与全部引用权限…</p>}{view&&payload&&<><h3>{supplierOperations[payload.data.request.data.operation]}</h3>{Object.values(view.reasons).map((reason,i)=><p className="ent-note" key={i}>{reason}</p>)}{view.actions.supplier_governance_apply===true&&fullDomain(view.record)&&<form onSubmit={e=>{e.preventDefault();apply();}}><fieldset disabled={disabled}><label>本来源标准审批前已固定的真实非空原件<select required value={material} onChange={e=>setMaterial(e.target.value)}><option value="">选择本来源实际批准原件</option>{files.map(f=><option key={f.id} value={f.id}>{f.name} · {f.bytes} 字节</option>)}</select></label><p className="ent-note">服务重新核验当前版本、实际评审人、物理原件与业务条件；资料预览和前端按钮不授予准入。</p><button className="ent-button primary">应用当前已批准的治理来源</button></fieldset></form>}{view.applied_results.map(({result},i)=><SupplierFactCard key={`${result.id}:${i}`} fact={result} onOpen={onOpen} members={members}/>)}</>}</section>;
}
