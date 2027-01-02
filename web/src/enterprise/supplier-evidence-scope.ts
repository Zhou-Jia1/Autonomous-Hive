import { RequestError } from './api';
import type { BusinessRecord } from './api';
import { readCurrentBusinessRecord } from './enterprise-refresh';
import { fullReadable } from './revenue-model';
import { supplierSources } from './supplier-governance-types';

/** Invalidates read evidence only. Commands, request bodies and storage are independent. */
export function createSupplierEvidenceScope(){
  let generation=0;const listeners=new Set<()=>void>();
  return {current:()=>generation,invalidate:()=>{generation++;listeners.forEach(listener=>listener());},subscribe:(listener:()=>void)=>{listeners.add(listener);return()=>{listeners.delete(listener);};}};
}
export const supplierEvidenceScope=createSupplierEvidenceScope();
export async function readSupplierAwareBusinessRecord(id:string,signal:AbortSignal,scope=supplierEvidenceScope):Promise<BusinessRecord>{
  const generation=scope.current(),record=await readCurrentBusinessRecord(id,signal);
  if(supplierSources.has(record.object_key)&&generation!==scope.current())throw new Error('供应商可见依据已刷新，旧来源与附件不再使用，请重新打开当前来源。');
  if(supplierSources.has(record.object_key)&&!fullReadable(record))throw new RequestError('当前供应商来源不能完整读取，正文及附件保持隐藏。',403);
  return record;
}
