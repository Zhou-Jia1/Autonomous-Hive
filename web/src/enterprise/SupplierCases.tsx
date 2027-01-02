import { useState } from 'react';
import type { User } from './api';
import { DomainCommandStatus,useDomainCommand } from './domain-command';
import { makeSupplierCaseCommand,supplierResultValid } from './supplier-command-model';
import type { SupplierCase } from './supplier-governance-types';
import { supplierDomain,supplierPrefix } from './supplier-governance-types';
import { SupplierValues } from './SupplierEvidence';
export function SupplierCases({cases,user,reload,onOpen,onAccessLost}:{cases:SupplierCase[];user:User;reload:()=>Promise<void>;onOpen:(id:string)=>void;onAccessLost:()=>void}){
  return <section className="supplier-cases"><h3>到期、复审与退出待办</h3><p className="ent-note">按实际当前资料责任人办理；后台提醒不替代实时准入核验，也不代停用人员处理。</p>{!cases.length&&<p className="ent-muted">当前没有有权读取的治理事项。</p>}{cases.map(item=><Case key={`${item.id}:${item.version}`} item={item} user={user} reload={reload} onOpen={onOpen} onAccessLost={onAccessLost}/>)}</section>;
}
function Case({item,user,reload,onOpen,onAccessLost}:{item:SupplierCase;user:User;reload:()=>Promise<void>;onOpen:(id:string)=>void;onAccessLost:()=>void}){
  const [action,setAction]=useState<'acknowledge'|'resolve'>('acknowledge'),[reason,setReason]=useState('');
  const command=useDomainCommand(user,supplierDomain,`case:${item.id}`,supplierPrefix,reload,undefined,undefined,supplierResultValid,onAccessLost);
  const allowed=['acknowledge','resolve'].filter(k=>item.actions[k]===true),disabled=command.busy||!!command.pending;
  return <article className="supplier-fact"><h4>{item.current_reason||item.reason}</h4><p>{item.active_condition?'实际触发条件仍存在。':'本次实际条件已消除，仍须按服务动作核验闭合。'}</p><DomainCommandStatus command={command}/>{allowed.length>0&&<form onSubmit={e=>{e.preventDefault();const selected=allowed.includes(action)?action:allowed[0] as 'acknowledge'|'resolve';if(reason.trim())void command.execute(makeSupplierCaseCommand(item,selected,reason));}}><fieldset disabled={disabled}><label>本次实际处置<select value={allowed.includes(action)?action:allowed[0]} onChange={e=>setAction(e.target.value as 'acknowledge'|'resolve')}>{allowed.map(k=><option key={k} value={k}>{k==='acknowledge'?'本人确认接收':'按真实条件核验闭合'}</option>)}</select></label><label>实际接收或处置依据<textarea required value={reason} onChange={e=>setReason(e.target.value)}/></label><button className="ent-button">保存本次实际处置</button></fieldset></form>}<button className="ent-button" type="button" onClick={()=>onOpen(item.source_id)}>查看该事项的原资料与审批</button>{item.actions_history.map((row,i)=><article key={row.id||i}><SupplierValues value={row}/></article>)}</article>;
}
