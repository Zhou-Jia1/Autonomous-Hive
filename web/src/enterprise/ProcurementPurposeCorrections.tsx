import { useCallback, useEffect, useRef, useState } from "react";
import type { BusinessRecord, FieldDefinition, User } from "./api";
import { enterprise, RequestError } from "./api";
import { DomainCommandStatus, makeDomainCommand, useDomainCommand } from "./domain-command";
import type { FinanceOptions } from "./procurement-finance-model";
import { financeMoney } from "./procurement-finance-model";
import { fullDomain, fullReadable } from "./revenue-model";
import type { BusinessMaterial } from "./revenue-model";
import { normalizePurposeOptions, purposeDomain, purposeOperations, purposePrefix, purposeResultValid, purposeSource } from "./procurement-purpose-model";
import type { PurposeHistory, PurposeOptions } from "./procurement-purpose-model";
import { ProcurementPurposeForm } from "./ProcurementPurposeForm";
import { ProcurementPurposeHistory } from "./ProcurementPurposeHistory";
import { createAccessReadGuard } from "./enterprise-refresh";

interface Props {record:BusinessRecord;facts:FinanceOptions;user:User;fields:FieldDefinition[];files:BusinessMaterial[];disabled:boolean;reload:()=>Promise<void>;onError:(cause:unknown)=>void;openSource:(id:string)=>void}
export function ProcurementPurposeCorrections({record,facts,user,fields,files,disabled,reload,onError,openSource}:Props) {
  const [options,setOptions]=useState<PurposeOptions|null>(null),[history,setHistory]=useState<PurposeHistory|null>(null),[loading,setLoading]=useState(false),[error,setError]=useState("");
  const [material,setMaterial]=useState("");
  const active=useRef(true),sequence=useRef(0),callbacks=useRef({onError,openSource,reload});callbacks.current={onError,openSource,reload};
  useEffect(()=>{active.current=true;return()=>{active.current=false;sequence.current++;};},[]);
  const load=useCallback(async()=>{
    const request=++sequence.current;setOptions(null);setHistory(null);setLoading(true);setError("");
    const access=createAccessReadGuard(()=>active.current&&request===sequence.current,cause=>{sequence.current++;setOptions(null);setHistory(null);setError(cause.message);callbacks.current.onError(cause);});
    try {
      const query=`?anchor=${encodeURIComponent(record.id)}`;
      const results=await Promise.allSettled([access.watch(enterprise<PurposeOptions>(`${purposePrefix}/options${query}`)),access.watch(enterprise<PurposeHistory>(`${purposePrefix}/history${query}`))]);
      if(!active.current||request!==sequence.current)return;
      const denied=results.find((item):item is PromiseRejectedResult=>item.status==="rejected");if(denied)throw denied.reason;
      const next=normalizePurposeOptions((results[0] as PromiseFulfilledResult<PurposeOptions>).value),past=(results[1] as PromiseFulfilledResult<PurposeHistory>).value;
      if(next.record.id!==record.id||!fullReadable(next.record)||past?.record?.id!==record.id||!fullReadable(past.record)||!Array.isArray(past.batches))throw new RequestError("用途更正的当前来源不能完整读取，旧内容已清除。",403);
      setOptions(next);setHistory(past);
    } catch(cause) {if(active.current&&request===sequence.current){setOptions(null);setHistory(null);setError((cause as Error).message);if(cause instanceof RequestError&&[401,403].includes(cause.status))callbacks.current.onError(cause);}throw cause;}
    finally{if(active.current&&request===sequence.current)setLoading(false);}
  },[record.id,record.version]);
  const command=useDomainCommand(user,purposeDomain,record.id,purposePrefix,load,value=>{const result=value as {record?:BusinessRecord;object_key?:string;id?:string};const next=result.record||(result.object_key?result as BusinessRecord:undefined);if(next?.id&&next.id!==record.id)callbacks.current.openSource(next.id);else void callbacks.current.reload().catch(cause=>callbacks.current.onError(cause));},undefined,purposeResultValid,cause=>{sequence.current++;setOptions(null);setHistory(null);callbacks.current.onError(cause);});
  useEffect(()=>{void load().catch(()=>undefined);return()=>{sequence.current++;};},[load]);
  function fail(cause:unknown){setOptions(null);setHistory(null);setError((cause as Error).message);callbacks.current.onError(cause);}
  const locked=disabled||loading||command.busy||!!command.pending;
  function create(body:Record<string,unknown>,key:string){try{void command.execute(makeDomainCommand(purposePrefix,record.id,"purpose_correction_create",purposePrefix,body,key));}catch(cause){fail(cause);}}
  function apply(){if(!material)return;try{void command.execute(makeDomainCommand(purposePrefix,record.id,"purpose_correction_apply",`${purposePrefix}/${encodeURIComponent(record.id)}/apply`,{version:record.version,material_id:material}));}catch(cause){fail(cause);}}
  return <section aria-label="付款用途更正与原额度恢复"><h3>付款用途更正与原额度恢复</h3><DomainCommandStatus command={command}/>{error&&<p className="ent-error" role="alert">{error}</p>}<button className="ent-button" type="button" disabled={locked} onClick={()=>void load().catch(()=>undefined)}>重新核验用途更正候选与历史</button>{loading&&<p>正在核验真实原消费、用途和已恢复净额…</p>}
    {options&&history&&<>{Object.values(options.action_reasons||{}).filter(Boolean).map((reason,index)=><p className="ent-warning" key={index}>{reason}</p>)}
      {record.object_key===purposeSource&&facts.actions.purpose_correction_apply===true&&fullDomain(record)&&<form className="finance-form" onSubmit={event=>{event.preventDefault();apply();}}><h4>应用已批准的完整用途更正</h4><fieldset disabled={locked}><label>标准审批前已固定的真实非空原件<select required aria-label="用途更正实际批准原件" value={material} onChange={event=>setMaterial(event.target.value)}><option value="">选择本来源真实批准原件</option>{files.filter(file=>file.bytes>0).map(file=><option key={file.id} value={file.id}>{file.name} · {file.bytes} 字节</option>)}</select></label><p className="ent-note">服务重新核验当前成员、原件、标准人工批准、原消费、用途和整批余额；全部反转、额度恢复与重匹配共同生效。</p><button className="ent-button primary">应用已批准的完整用途更正</button></fieldset></form>}
      {options.actions.purpose_correction_create===true&&fullDomain(record)&&<ProcurementPurposeForm key={`${record.id}:${record.version}`} record={record} options={options} fields={fields} disabled={locked} openSource={openSource} onError={cause=>{if(cause instanceof RequestError&&[401,403].includes(cause.status))fail(cause);else command.setError((cause as Error).message);}} onSubmit={create}/>}
      <details className="finance-form"><summary>原消费额度、恢复与当前净额 · {options.targets.length}</summary>{!options.targets.length&&<p className="ent-muted">当前没有可完整读取的用途消费。</p>}{options.targets.map((target,index)=><article className="finance-line" key={`${target.operation}:${target.id}`}><h4>{purposeOperations[target.operation]} · {index+1}</h4><p className="purpose-context">{target.context_label||target.label}</p><div className="finance-totals">{[["原消费额度",target.original_amount||target.amount],["原实际消耗",target.consumed_amount],["已明确恢复",target.restored_amount],["当前净可恢复额",target.remaining_amount]].map(([label,amount])=><article key={String(label)}>{label}<strong>{financeMoney(amount)} {target.currency}</strong></article>)}</div>{target.reason&&<p className="ent-note">当前办理条件：{target.reason}</p>}{target.source_id&&<button className="ent-button" type="button" disabled={locked} onClick={()=>openSource(target.source_id!)}>查看此原消费的原件、审批与来源</button>}</article>)}</details>
      <ProcurementPurposeHistory batches={history.batches} disabled={locked} openSource={openSource}/>
      <p className="ent-muted">银行执行：未接入外部来源；外部账务：未接入外部来源。本地额度恢复和匹配不代替真实外部回执。</p>
    </>}
  </section>;
}
