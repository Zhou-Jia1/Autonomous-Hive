import { compareDecimals,isDecimalString } from './decimal-model';
import type { SupplierField,SupplierFormContext } from './SupplierFields';
import { supplierConfigFields } from './supplier-config-fields';
import { supplierIdentityFields } from './supplier-identity-fields';
import { supplierQualificationFields } from './supplier-qualification-fields';
import { supplierCapabilityFields } from './supplier-capability-fields';
import { supplierRiskPerformanceFields } from './supplier-risk-performance-fields';
import type { AdmissionLimit,SupplierCreate,SupplierData,SupplierOperation,SupplierPreview } from './supplier-governance-types';
import { commitmentOperations,supplierSourceMap } from './supplier-governance-types';
export function supplierFields(op:SupplierOperation,c:SupplierFormContext):SupplierField[] {
  const fields=supplierConfigFields(op,c)||supplierIdentityFields(op,c)||supplierQualificationFields(op,c)||supplierCapabilityFields(op,c)||supplierRiskPerformanceFields(op,c);
  if(!fields)throw new Error('尚未接通的供应商治理方式。');return fields;
}
export function supplierDay(value:unknown):value is string {
  if(typeof value!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(value))return false;
  const date=new Date(`${value}T00:00:00Z`);return !Number.isNaN(date.getTime())&&date.toISOString().slice(0,10)===value;
}
export function buildSupplierData(op:SupplierOperation,c:SupplierFormContext):SupplierData {
  const data:Record<string,unknown>={operation:op};
  for(const f of supplierFields(op,c)){
    const raw=c.values[f.key];let value:unknown=raw;
    if(f.type==='checkbox')value=raw===true;
    else if(f.type==='multi'||f.type==='lines'){
      if(raw!==undefined&&(!Array.isArray(raw)||raw.some(v=>typeof v!=='string')))throw new Error(`${f.label}须使用明确列表。`);
      value=(Array.isArray(raw)?raw as string[]:[]).map(v=>v.trim()).filter(Boolean);
      if(new Set(value as string[]).size!==(value as string[]).length)throw new Error(`${f.label}不能重复。`);
    }else{
      if(raw!==undefined&&typeof raw!=='string')throw new Error(`${f.label}须使用严格字符串。`);
      value=typeof raw==='string'?raw.trim():'';
    }
    if(f.required&&(value===''||Array.isArray(value)&&!value.length))throw new Error(`请选择或填写${f.label}。`);
    if(f.type==='select'&&value!==''&&!f.choices?.some(v=>v.id===value)||f.type==='multi'&&(value as string[]).some(id=>!f.choices?.some(v=>v.id===id)))throw new Error(`${f.label}须选择当前真实可读候选。`);
    if(f.type==='date'&&value&&!supplierDay(value))throw new Error(`${f.label}须为真实YYYY-MM-DD业务日期。`);
    if(f.type==='decimal'&&value&&!isDecimalString(value))throw new Error(`${f.label}须为完整十进制字符串，不能使用指数或浮点转换。`);
    data[f.key]=value===''?null:value;
  }
  if(!['category_define','scope_policy','origin_mapping','identity_resolution','qualification_withdrawal','performance_review','exit_close'].includes(op)){
    if(!c.summary?.supplier.id||!c.options.suppliers.some(r=>r.id===c.summary?.supplier.id))throw new Error('请先选当前真实可读的供应商主档。');data.supplier_id=c.summary.supplier.id;
  }
  if(typeof data.valid_from==='string'&&typeof data.valid_until==='string'&&data.valid_until<data.valid_from)throw new Error('有效截止日不能早于生效日。');
  if(op==='scope_policy')data.legacy_strategy='unreviewed_requires_review';
  if(op==='registration'){data.identity_scheme='manual_exact_v1';data.submitter_kind='internal_reentry';}
  if(op==='capability'){
    if(compareDecimals(data.capacity as string,'0')<=0)throw new Error('产能须为严格正十进制字符串。');
    if((data.period_end as string)<(data.period_start as string))throw new Error('产能期间终日不能早于起日。');
  }
  if(op==='admission'){
    if((data.review_due as string)<(data.valid_from as string)||(data.review_due as string)>(data.valid_until as string))throw new Error('复审日须位于本次准入有效期内。');
    const limits=c.values.limits||[];
    if(!Array.isArray(limits))throw new Error('逐操作限额须使用明确列表。');
    if(data.decision==='conditional'){
      if(!limits.length)throw new Error('附条件准入须明确逐操作、币种与限额。');
      const seen=new Set();for(const limit of limits as AdmissionLimit[]){if(!commitmentOperations[limit.operation]||!/^[A-Z]{3}$/.test(limit.currency)||!isDecimalString(limit.maximum_amount)||compareDecimals(limit.maximum_amount,'0')<=0||seen.has(`${limit.operation}:${limit.currency}`))throw new Error('附条件限额须为不重复的实际操作、三位币种与正十进制字符串。');seen.add(`${limit.operation}:${limit.currency}`);}data.limits=limits;
    }else data.limits=[];
  }
  if(op==='performance'){
    const order=c.options.orders.find(o=>o.issue_id===data.issue_id&&o.supplier_id===c.summary?.supplier.id);if(!order)throw new Error('须选择所选供应商实际发行的订单。');
    data.order_kind=order.order_kind;data.order_line_id=order.order_kind==='allocated'?data.order_line_id:null;data.rule_version='actual_delivery_v1';
  }
  if(op==='performance'||op==='performance_review')if(data.score!==null&&(compareDecimals(data.score as string,'0')<0||compareDecimals(data.score as string,'100')>0))throw new Error('主观评分范围为0至100。');
  if(op==='risk'&&data.decision==='restore'&&(!data.previous_risk_id||!data.restoration_basis))throw new Error('恢复须引用真实当前暂停与新的整改依据。');
  if(op==='exit')data.obligations_strategy='retain_actual_obligations';
  return data as unknown as SupplierData;
}
function canonical(value:unknown):unknown {
  if(Array.isArray(value))return value.map(canonical);
  if(value&&typeof value==='object')return Object.fromEntries(Object.entries(value).filter(([,v])=>v!==null&&v!==undefined).sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>[k,canonical(v)]));return value;
}
export function supplierPreviewMatches(expected:SupplierCreate,value:unknown):value is SupplierPreview {
  const v=value as SupplierPreview;
  return !!v&&v.operation===expected.data.operation&&v.source_key===supplierSourceMap[expected.data.operation]&&!!v.display&&typeof v.display==='object'&&!Array.isArray(v.display)&&!!v.boundary&&JSON.stringify(canonical(v.request))===JSON.stringify(canonical(expected));
}
