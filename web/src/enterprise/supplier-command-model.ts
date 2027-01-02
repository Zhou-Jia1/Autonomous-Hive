import type { DomainCommand } from './domain-command';
import type { BusinessRecord } from './api';
import type { SupplierCase,SupplierCreate, SupplierEnvelope, SupplierOperation } from './supplier-governance-types';
import { supplierFactMap, supplierPrefix, supplierSourceMap, supplierSources } from './supplier-governance-types';

export type SupplierCommand=DomainCommand&{supplier_operation:SupplierOperation|'case_action';status_anchor:string|null;case_id?:string};
const object=(value:unknown):value is Record<string,unknown>=>!!value&&typeof value==='object'&&!Array.isArray(value);
export function supplierPayload(record:Pick<BusinessRecord,'object_key'|'values'>):SupplierEnvelope|null {
  if(!supplierSources.has(record.object_key)||typeof record.values.supplier_data!=='string')return null;
  try {
    const value=JSON.parse(record.values.supplier_data);
    if(!object(value)||Object.keys(value).sort().join(',')!=='data,fact_refs,format_version,protocol,record_ids'||value.format_version!==1||value.protocol!=='supplier_governance_v1'||!Array.isArray(value.record_ids)||!value.record_ids.every(id=>typeof id==='string'&&!!id)||!Array.isArray(value.fact_refs)||!value.fact_refs.every(ref=>object(ref)&&typeof ref.kind==='string'&&typeof ref.id==='string')||!object(value.data)||!object(value.data.request)||!object(value.data.request.data)||!object(value.data.display))return null;
    const op=value.data.request.data.operation as SupplierOperation;
    if(supplierSourceMap[op]!==record.object_key||value.data.payload_type!==`${op}_v1`)return null;
    return value as unknown as SupplierEnvelope;
  }catch{return null;}
}
export function makeSupplierCommand(operation:SupplierOperation,storageAnchor:string,body:SupplierCreate|{version:number;material_id:string},sourceId?:string,key:string=crypto.randomUUID()):SupplierCommand {
  const action=sourceId?'supplier_governance_apply':'supplier_governance_create';
  const anchor=sourceId||('anchor_id' in body?body.anchor_id:undefined)||null;
  const query=new URLSearchParams({action,idempotency_key:key});if(anchor)query.set('anchor',anchor);
  return {record_id:sourceId||storageAnchor,action,path:sourceId?`${supplierPrefix}/sources/${encodeURIComponent(sourceId)}/apply`:`${supplierPrefix}/sources`,status_path:`${supplierPrefix}/command-status?${query}`,status_anchor:anchor,supplier_operation:operation,body:{...body,idempotency_key:key}};
}
export function makeSupplierCaseCommand(item:SupplierCase,action:'acknowledge'|'resolve',reason:string,key:string=crypto.randomUUID()):SupplierCommand {
  const query=new URLSearchParams({action:'supplier_governance_case_action',idempotency_key:key,anchor:item.source_id});
  return {record_id:`case:${item.id}`,case_id:item.id,supplier_operation:'case_action',action:'supplier_governance_case_action',path:`${supplierPrefix}/cases/${encodeURIComponent(item.id)}/actions`,status_path:`${supplierPrefix}/command-status?${query}`,status_anchor:item.source_id,body:{version:item.version,action,reason:reason.trim(),idempotency_key:key}};
}
export function restoreSupplierCommand(raw:string|null,storageAnchor:string):SupplierCommand|null {
  if(!raw)return null;
  try {
    const c=JSON.parse(raw) as SupplierCommand,body=c.body,operation=c.supplier_operation;
    if(c.record_id!==storageAnchor||operation!=='case_action'&&!supplierSourceMap[operation]||!body||typeof body.idempotency_key!=='string'||!body.idempotency_key||!['supplier_governance_create','supplier_governance_apply','supplier_governance_case_action'].includes(c.action))return null;
    if(operation!=='case_action'&&c.action==='supplier_governance_case_action')return null;
    const create=c.action==='supplier_governance_create';
    if(operation==='case_action'){if(c.action!=='supplier_governance_case_action'||!c.case_id||storageAnchor!==`case:${c.case_id}`||!Number.isInteger(body.version)||(body.version as number)<1||!['acknowledge','resolve'].includes(String(body.action))||typeof body.reason!=='string'||!body.reason.trim()||!c.status_anchor||c.path!==`${supplierPrefix}/cases/${encodeURIComponent(c.case_id)}/actions`)return null;}
    else if(create){if(!object(body.data)||body.data.operation!==operation||typeof body.reason!=='string'||!body.reason.trim()||!['team','private'].includes(String(body.scope))||!!body.anchor_id!==Number.isInteger(body.version)||body.anchor_id&&(body.version as number)<1||c.status_anchor!==(body.anchor_id||null)||c.path!==`${supplierPrefix}/sources`)return null;}
    else if(!Number.isInteger(body.version)||(body.version as number)<1||typeof body.material_id!=='string'||!body.material_id||c.status_anchor!==storageAnchor||c.path!==`${supplierPrefix}/sources/${encodeURIComponent(storageAnchor)}/apply`)return null;
    const url=new URL(c.status_path,'https://local.invalid');
    if(url.origin!=='https://local.invalid'||url.pathname!==`${supplierPrefix}/command-status`||url.searchParams.get('action')!==c.action||url.searchParams.get('idempotency_key')!==body.idempotency_key||url.searchParams.get('anchor')!==c.status_anchor||url.hash||[...url.searchParams.keys()].some(k=>!['anchor','action','idempotency_key'].includes(k)))return null;
    return c;
  }catch{return null;}
}
export function supplierResultValid(command:DomainCommand,value:unknown):boolean {
  const c=command as SupplierCommand;
  if(!object(value)||!object(value.record)||!object(value.result)||typeof value.result.id!=='string'||!value.result.id)return false;
  const record=value.record as unknown as BusinessRecord,payload=supplierPayload(record);
  if(c.supplier_operation==='case_action')return c.action==='supplier_governance_case_action'&&record.id===c.status_anchor&&value.result_kind==='enterprise_supplier_governance_case_actions'&&value.result.case_id===c.case_id&&value.result.source_id===record.id;
  if(!payload||payload.data.request.data.operation!==c.supplier_operation)return false;
  if(c.action==='supplier_governance_create')return value.result_kind==='enterprise_records'&&value.result.id===record.id;
  return c.action==='supplier_governance_apply'&&record.id===c.record_id&&value.result_kind===supplierFactMap[c.supplier_operation]&&value.result.source_id===record.id;
}
