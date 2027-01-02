import { useEffect,useRef,useState } from 'react';
import { enterprise } from './api';
import type { SupplierCreate,SupplierFormValues,SupplierOperation,SupplierOptions,SupplierPreview,SupplierSummary,AdmissionLimit } from './supplier-governance-types';
import { commitmentOperations,supplierOperations,supplierPrefix } from './supplier-governance-types';
import { SupplierFields } from './SupplierFields';
import { buildSupplierData,supplierFields,supplierPreviewMatches } from './supplier-form-model';
import { SupplierPerformanceEvidence } from './SupplierPerformanceEvidence';
import { SupplierValues,SupplierObligationsView } from './SupplierEvidence';
import type { SupplierObligations } from './supplier-governance-types';
const groups:[string,SupplierOperation[]][]=[['治理配置',['category_define','scope_policy','origin_mapping']],['身份注册',['registration','identity_resolution']],['逐证资质与准入',['qualification','qualification_withdrawal','admission']],['能力与联系资料',['capability','contact_change']],['履约评价',['performance','performance_review']],['风险与退出',['risk','exit','exit_close']]];
export function SupplierSourceForm({options,summary,disabled,onSubmit,onError}:{options:SupplierOptions;summary:SupplierSummary|null;disabled:boolean;onSubmit:(body:SupplierCreate)=>void;onError:(cause:unknown)=>void}) {
  const [operation,setOperation]=useState<SupplierOperation>(summary?'registration':'category_define'),[values,setValues]=useState<SupplierFormValues>({enabled:false}),[reason,setReason]=useState(''),[scope,setScope]=useState<'private'|'team'>('team');
  const [preview,setPreview]=useState<SupplierPreview|null>(null),[busy,setBusy]=useState(false);
  const active=useRef(true),generation=useRef(0);
  useEffect(()=>{active.current=true;return()=>{active.current=false;generation.current++;};},[]);
  function invalidate(){generation.current++;setPreview(null);setBusy(false);}
  function update(key:string,value:string|string[]|boolean|AdmissionLimit[]){invalidate();setValues(old=>{const next={...old,[key]:value};if(key==='issue_id')delete next.order_line_id;if(key==='policy_id')delete next.grade;if(['period_start','period_end','capacity_unit','policy_ids'].includes(key))delete next.previous_capability_id;return next;});}
  const context={options,summary,values},fields=supplierFields(operation,context),limits=(values.limits||[]) as AdmissionLimit[];
  async function inspect(){
    if(disabled||busy)return;setPreview(null);
    let body:SupplierCreate;
    try {
      if(!reason.trim())throw new Error('请填写本次真实办理依据。');
      const data=buildSupplierData(operation,context);
      const anchor=operation==='origin_mapping'?options.purchases.find(r=>r.id===values.purchase_id):['category_define','scope_policy'].includes(operation)?undefined:summary?.supplier;
      body={...(anchor?{anchor_id:anchor.id,version:anchor.version}:{}),scope:operation==='contact_change'?data.operation==='contact_change'?data.visibility:scope:scope,reason:reason.trim(),data,extra_values:{},idempotency_key:crypto.randomUUID()};
      if(operation==='scope_policy'&&body.scope!=='team')throw new Error('治理启用与范围替换须使用团队来源及真实人工评审。');
    }catch(cause){onError(cause);return;}
    const request=++generation.current;setBusy(true);
    try {const next=await enterprise<SupplierPreview>(`${supplierPrefix}/preview`,{method:'POST',body:JSON.stringify(body)});if(!active.current||request!==generation.current)return;if(!supplierPreviewMatches(body,next))throw new Error('服务未返回与原完整请求一致的类型、业务引用和预览，请重新核验。');setPreview(next);}
    catch(cause){if(active.current&&request===generation.current)onError(cause);}
    finally{if(active.current&&request===generation.current)setBusy(false);}
  }
  return <section className="supplier-editor" aria-label="办理真实供应商治理来源"><h3>办理正式治理来源</h3><p className="ent-note">预览核对真实业务依据，不写入正式事实。生成来源后，上传非空原件，走标准人工流程，再以当前批准版本应用。</p>
    <form onSubmit={e=>{e.preventDefault();void inspect();}}><fieldset disabled={disabled||busy}><label>本次办理事项<select value={operation} onChange={e=>{invalidate();setOperation(e.target.value as SupplierOperation);setValues({enabled:false});}}>{groups.map(([label,ops])=><optgroup label={label} key={label}>{ops.filter(op=>options.operations.includes(op)&&!!summary||options.operations.includes(op)&&['category_define','scope_policy','origin_mapping'].includes(op)).map(op=><option key={op} value={op}>{supplierOperations[op]}</option>)}</optgroup>)}</select></label>
      {operation==='registration'&&<p className="ent-warning">内部代录。仅清理身份首尾空白，保留大小写和内部字符；没有官方登记核验。私有碰撞只提示负责人员核对。</p>}
      {operation==='risk'&&scope==='private'&&<p className="ent-warning">私有风险提案不改变公共合作状态；正式暂停或恢复须另建团队来源并由实际评审人批准。</p>}
      {operation==='contact_change'&&<p className="ent-note">联系人按实际可见范围保存，不修改法定实体或 N 独立核对账户。私有渠道只由当前资料责任人本人办理。</p>}
      <SupplierFields fields={fields} values={values} onChange={update} disabled={disabled||busy}/>
      {operation==='admission'&&values.decision==='conditional'&&<fieldset><legend>附条件准入的真实逐操作限额</legend>{limits.map((limit,index)=><div className="supplier-limit" key={index}><label>新业务操作<select value={limit.operation} onChange={e=>update('limits',limits.map((r,i)=>i===index?{...r,operation:e.target.value as AdmissionLimit['operation']}:r))}>{Object.entries(commitmentOperations).map(([op,label])=><option key={op} value={op}>{label}</option>)}</select></label><label>实际币种<input required pattern="[A-Z]{3}" value={limit.currency} onChange={e=>update('limits',limits.map((r,i)=>i===index?{...r,currency:e.target.value}:r))}/></label><label>本操作最高金额<input required inputMode="decimal" value={limit.maximum_amount} onChange={e=>update('limits',limits.map((r,i)=>i===index?{...r,maximum_amount:e.target.value}:r))}/></label><button className="ent-button" type="button" onClick={()=>update('limits',limits.filter((_,i)=>i!==index))}>移除此限额</button></div>)}<button className="ent-button" type="button" onClick={()=>update('limits',[...limits,{operation:'order_issue',currency:'',maximum_amount:''}])}>增加明确操作与币种限额</button></fieldset>}
      <label>本次真实办理依据<textarea required value={reason} onChange={e=>{invalidate();setReason(e.target.value);}}/></label>
      {operation!=='contact_change'&&<label>审批来源可见范围<select value={scope} onChange={e=>{invalidate();setScope(e.target.value as 'private'|'team');}}><option value="team">当前有权团队</option>{operation!=='scope_policy'&&<option value="private">本人私有资料</option>}</select></label>}
      <button className="ent-button" type="submit">{busy?'正在核对实际依据…':'预览本次真实治理依据'}</button>
    </fieldset></form>
    {preview&&<article className="supplier-preview"><h4>本次服务核验的实际依据</h4><SupplierValues value={preview.display}/>{Boolean(preview.display.scope)&&typeof preview.display.scope==='object'&&<SupplierValues value={preview.display.scope as Record<string,unknown>}/>}<SupplierValues value={preview.request.data as unknown as Record<string,unknown>}/><SupplierPerformanceEvidence metrics={preview.display.metrics as Record<string,unknown>||{}}/>{Boolean(preview.display.obligations)&&<SupplierObligationsView value={preview.display.obligations as SupplierObligations} moment="live_preview"/>}<p>生成审批来源不会自动准入、恢复合作、关闭未结责任或认证外部账户。</p><button type="button" className="ent-button primary" disabled={disabled||busy} onClick={()=>onSubmit(preview.request)}>按此完整预览生成真实审批来源</button></article>}
  </section>;
}
