import { useEffect,useState } from 'react';
import type { BusinessRecord,User } from './api';
import { DomainCommandStatus,domainCommandChanged,useDomainCommand } from './domain-command';
import { restoreSupplierCommand,supplierResultValid } from './supplier-command-model';
import type { SupplierCommand } from './supplier-command-model';
import { supplierDomain,supplierPrefix } from './supplier-governance-types';
export function pendingSupplier(storage:Pick<Storage,'length'|'key'|'getItem'>,user:User):SupplierCommand[]{
  const prefix=`hive:${supplierDomain}:${user.tenant_id}:${user.user_id}:`,rows:SupplierCommand[]=[];
  for(let i=0;i<storage.length;i++){const key=storage.key(i);if(!key?.startsWith(prefix))continue;const value=restoreSupplierCommand(storage.getItem(key),key.slice(prefix.length));if(value)rows.push(value);}return rows;
}
function Pending({item,user,onChanged,onOpen,onAccessLost}:{item:SupplierCommand;user:User;onChanged:()=>void;onOpen:(id:string)=>void;onAccessLost:()=>void}){
  const command=useDomainCommand(user,supplierDomain,item.record_id,supplierPrefix,async()=>onChanged(),value=>{const v=value as {record?:BusinessRecord;id?:string;object_key?:string},record=v.record||(v.object_key?v as BusinessRecord:undefined);if(record?.id)onOpen(record.id);},undefined,supplierResultValid,onAccessLost);
  return command.pending?<article className="ent-note"><p>供应商治理原请求尚需核对；原资料、版本及传输标识完整保留。不要重新注册、重复批准或重新应用。</p><DomainCommandStatus command={command}/></article>:null;
}
export function SupplierPendingTray(props:{user:User;onChanged:()=>void;onOpen:(id:string)=>void;onAccessLost:()=>void}){
  const [items,setItems]=useState<SupplierCommand[]>([]);
  useEffect(()=>{const sync=()=>{try{setItems(pendingSupplier(sessionStorage,props.user));}catch{/* Preserve unknown original requests. */}};sync();window.addEventListener(domainCommandChanged,sync);return()=>window.removeEventListener(domainCommandChanged,sync);},[props.user.user_id,props.user.tenant_id]);
  return items.length?<aside aria-label="供应商治理原请求恢复"><h3>待核对的供应商治理原请求</h3>{items.map(item=><Pending key={`${item.record_id}:${item.body.idempotency_key}`} item={item} {...props}/>)}</aside>:null;
}
