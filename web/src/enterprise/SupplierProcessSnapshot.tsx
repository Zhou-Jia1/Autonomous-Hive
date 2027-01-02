import type { Member,ProcessInstance } from './api';
import { displayValue } from './api';
import { supplierPayload } from './supplier-command-model';
import { supplierSources } from './supplier-governance-types';
import { SupplierSourceValue } from './SupplierEvidence';
import { ProcessDeliveries } from './ProcessDeliveries';

/** Presentation of an already server-authorized historical process; parsing grants no access. */
function snapshotRecord(process:ProcessInstance){
  if(!supplierSources.has(process.object_key||'')||!process.snapshot||typeof process.snapshot!=='object'||Array.isArray(process.snapshot))return null;
  const record={object_key:process.object_key!,values:process.snapshot};
  return supplierPayload(record)?record:null;
}
export function SupplierProcessContext({process}:{process:ProcessInstance}) {
  if(process.restricted)return null;
  const record=snapshotRecord(process),payload=record?supplierPayload(record):null;
  const value=payload?.data.display.supplier_name;
  if(typeof value!=='string'||!value.trim()||/^(?:[a-f0-9]{32,}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/i.test(value.trim()))return null;
  const text=Array.from(value.trim());
  return <p className="ent-note supplier-process-context" style={{overflowWrap:'anywhere'}}>供应商：{text.slice(0,160).join('')}{text.length>160?'…':''}</p>;
}
const actions:Record<string,string>={approve:'本人批准',reject:'退回修改',transfer:'转交实际责任人',cancel:'取消流程',retry:'重新核验',completed:'流程完成',waiting_approval:'等待本人审批',running:'流程流转',rejected:'流程已退回',condition_true:'规则条件通过',condition_false:'规则条件未通过',blocked:'流程等待处理',ai_dispatched:'已进入执行节点',ai_verified:'执行结果已核验'};
function SupplierProcessHistory({process,members}:{process:ProcessInstance;members:Member[]}){
  return <>{(process.history||[]).map((item,index)=>{
    const actor=typeof item.actor_id==='string'?members.find(m=>(m.user_id||m.id)===item.actor_id)?.name:null;
    const at=typeof item.at==='string'?new Date(item.at):null;
    const date=at&&!Number.isNaN(at.getTime())?at.toLocaleString('zh-CN'):'未提供有效记录时间';
    return <div className="ent-history" key={index}><p>{typeof item.action==='string'&&actions[item.action]||'流程记录'} · {item.actor_id?actor||'当时流程参与人':'流程自动流转'} · {date}</p>{typeof item.comment==='string'&&item.comment.trim()&&<p>{item.comment}</p>}</div>;
  })}</>;
}

export function ProcessSnapshot({process,members,onOpenRecord}:{process:ProcessInstance;members:Member[];onOpenRecord?:(id:string)=>void}) {
  if(process.restricted)return <p className="ent-warning" role="alert">当前权限不足以读取此流程的工蜂结果；旧正文和快照保持隐藏。</p>;
  if(supplierSources.has(process.object_key||'')){
    const record=snapshotRecord(process);
    if(!record)return <p className="ent-warning" role="alert">固定供应商审批快照协议不完整，请重新核验当前关联记录；内部载荷保持隐藏。</p>;
    return <section aria-label="审批时固定的供应商治理资料"><p className="ent-note">以下是审批时固定的业务输入。当前批准版本、原件与适用条件请通过“查看关联记录的当前审批与原件”重新核验。</p><p className="ent-definition-meta">流程版本 {process.version}</p>
      <SupplierSourceValue record={record} field="supplier_data" members={members} onOpen={onOpenRecord}/>
      <ProcessDeliveries process={process}/>
      {typeof record.values.reason==='string'&&<p>办理依据：{record.values.reason}</p>}
      <SupplierProcessHistory process={process} members={members}/>
    </section>;
  }
  return <><div className="ent-definition-meta">实例 ID：<code>{process.id}</code> · 版本 {process.version}</div>
    <ProcessDeliveries process={process}/>
    {process.snapshot&&<div className="ent-snapshot">{Object.entries(process.snapshot).map(([key,value])=><div key={key}><strong>{key}</strong><pre>{displayValue(value)}</pre></div>)}</div>}
    {(process.history||[]).map((item,index)=><div className="ent-history" key={index}><pre>{JSON.stringify(item,null,2)}</pre></div>)}
  </>;
}
