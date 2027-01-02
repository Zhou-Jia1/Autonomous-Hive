import type { BusinessRecord,Member } from './api';
import type { SupplierFact,SupplierObligations,SupplierSummary } from './supplier-governance-types';
import { supplierOperations } from './supplier-governance-types';
import { factLabel } from './SupplierFields';
import { SupplierPerformanceEvidence,SupplierSubjectiveEvidence } from './SupplierPerformanceEvidence';
import { SupplierExitObligations } from './SupplierExitObligations';
import { SupplierValues,SupplierReviewers } from './SupplierValues';
import { SupplierObligationsView } from './SupplierObligationsView';
export { SupplierValues,SupplierReviewers } from './SupplierValues';
export { SupplierObligationsView } from './SupplierObligationsView';
import { supplierPayload } from './supplier-command-model';

export function SupplierFactCard({fact,onOpen,members=[]}:{fact:SupplierFact;onOpen:(id:string)=>void;members?:Member[]}) {
  const fields={...fact.display,...fact};if(fact.subjective_assessment){delete fields.score;delete fields.opinion;delete fields.dimension;}
  return <article className="supplier-fact"><h4>{factLabel(fact)}</h4><SupplierValues value={fields}/><SupplierReviewers value={fact} members={members}/>{Boolean(fact.display?.scope)&&typeof fact.display?.scope==='object'&&<SupplierValues value={fact.display?.scope as Record<string,unknown>}/>}<SupplierPerformanceEvidence metrics={fact.display?.metrics as Record<string,unknown>||fact.metrics as Record<string,unknown>||{}} onOpen={onOpen}/>{Boolean(fact.subjective_assessment)&&<SupplierSubjectiveEvidence value={fact.subjective_assessment as Record<string,unknown>} members={members}/>}<SupplierExitObligations fact={fact} onOpen={onOpen}/>{fact.source_id&&<button type="button" className="ent-button" onClick={()=>onOpen(fact.source_id)}>查看实际来源、原件与审批</button>}</article>;
}
export function SupplierHistory({summary,onOpen,members=[]}:{summary:SupplierSummary;onOpen:(id:string)=>void;members?:Member[]}) {
  const sections:[string,SupplierFact[]][]=[['注册与实体对应',summary.registrations],['有权核对的身份裁决',summary.identity_resolutions],['逐证资料及历史',summary.qualifications],['资质撤回',summary.qualification_withdrawals],['准入、分级与复审',summary.admissions],['能力资料与信息日期',summary.capabilities],['当前有权读取的正式联系人',summary.contacts],['真实订单事实与主观评价',summary.performances],['异议、复核和追加更正',summary.performance_reviews],['风险、暂停与恢复',summary.risks],['退出决定',summary.exits],['真实未结事项闭合',summary.exit_closures]];
  return <div className="supplier-history"><p className="ent-note">以下仅列当前获完整授权的资料；未返回的行不表示业务从未发生。资料当前版本、当下生效与统计期间分别按服务实际值列示。</p>{sections.map(([label,rows])=><details key={label}><summary>{label} · {rows.length}</summary>{rows.length?rows.map(row=><SupplierFactCard key={row.id} fact={row} onOpen={onOpen} members={members}/>):<p className="ent-muted">当前没有可完整读取的对应事实。</p>}</details>)}<SupplierObligationsView value={summary.obligations}/></div>;
}
export function SupplierSourceValue({record,field,members=[],onOpen}:{record:Pick<BusinessRecord,'object_key'|'values'>;field:string;members?:Member[];onOpen?:(id:string)=>void}) {
  if(field==='request_digest')return <span>原完整请求已固定，可核对实际来源与审批。</span>;
  if(field!=='supplier_data')return <span>{field==='reason'?String(record.values.reason||''):''}</span>;
  const payload=supplierPayload(record);if(!payload)return <span>来源协议不完整，请重新核验真实资料；内部载荷保持隐藏。</span>;
  return <section><h4>{supplierOperations[payload.data.request.data.operation]}</h4><SupplierReviewers value={payload.data.request.data as unknown as Record<string,unknown>} members={members} requested/><SupplierValues value={payload.data.request.data as unknown as Record<string,unknown>}/><SupplierValues value={payload.data.display}/>{Boolean(payload.data.display.scope)&&typeof payload.data.display.scope==='object'&&<SupplierValues value={payload.data.display.scope as Record<string,unknown>}/>}<SupplierPerformanceEvidence metrics={payload.data.display.metrics as Record<string,unknown>||{}} onOpen={onOpen}/><>{Boolean(payload.data.display.obligations)&&<SupplierObligationsView value={payload.data.display.obligations as SupplierObligations} moment="source_preview"/>}</><p className="ent-note">人工资料及真实原件不代表官方登记、资质平台或银行认证。</p></section>;
}
