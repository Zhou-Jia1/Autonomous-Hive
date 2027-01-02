import { useEffect, useRef, useState } from "react";
import type { BusinessRecord, FieldDefinition } from "./api";
import { enterprise } from "./api";
import { assertSafeFinanceCommand } from "./finance-request-policy";
import { FinanceDecimal, FinanceExtraFields, FinanceSelect, FinanceText } from "./ProcurementFinanceFields";
import { FinanceValues } from "./ProcurementFinanceSourceValue";
import { PurposePreviewValues } from "./ProcurementPurposeHistory";
import { financeMoney } from "./procurement-finance-model";
import { newPurposeTarget, purposeCandidateItems, purposeInstallments, purposeOperations, purposePrefix, purposePreviewMatches, purposeTargets, validPurposePreview } from "./procurement-purpose-model";
import type { PurposeOperation, PurposeOptions, PurposePreview, PurposeTarget, PurposeTargetRow } from "./procurement-purpose-model";

interface Props {record:BusinessRecord;options:PurposeOptions;fields:FieldDefinition[];disabled:boolean;onError:(cause:unknown)=>void;onSubmit:(body:Record<string,unknown>,key:string)=>void;openSource?:(id:string)=>void}
export function ProcurementPurposeForm({record,options,fields,disabled,onError,onSubmit,openSource}:Props) {
  const [rows,setRows]=useState<PurposeTargetRow[]>(()=>[newPurposeTarget()]);
  const [reason,setReason]=useState(""),[extra,setExtra]=useState<Record<string,unknown>>({});
  const [preview,setPreview]=useState<{facts:PurposePreview;body:Record<string,unknown>;key:string}|null>(null),[busy,setBusy]=useState(false);
  const revision=useRef(0),previewRequest=useRef(0);
  const active=useRef(true);
  useEffect(()=>{active.current=true;return()=>{active.current=false;previewRequest.current++;};},[]);
  function invalidate(){revision.current++;previewRequest.current++;setPreview(null);setBusy(false);}
  function updateRows(next:PurposeTargetRow[]){invalidate();setRows(next);}
  function updateRow(key:string,change:Partial<PurposeTargetRow>){updateRows(rows.map(row=>row.key===key?{...row,...change}:row));}
  async function inspect(){
    if(disabled||busy)return;
    setPreview(null);
    let body:Record<string,unknown>;
    try { if(!reason.trim())throw new Error("须填写本批实际更正依据。");body={anchor_id:record.id,version:record.version,targets:purposeTargets(rows,options),reason,extra_values:extra};assertSafeFinanceCommand(body); }
    catch(cause){onError(cause);return;}
    const request=++previewRequest.current,current=revision.current,key=crypto.randomUUID();setBusy(true);
    try { const facts=await enterprise<PurposePreview>(`${purposePrefix}/preview`,{method:"POST",body:JSON.stringify({...body,idempotency_key:key})});if(!active.current||request!==previewRequest.current||current!==revision.current)return;if(!validPurposePreview(facts)||!purposePreviewMatches(body.targets as PurposeTarget[],facts.targets))throw new Error("服务未返回与本次原消费一致且完整通过核验的用途更正候选。");setPreview({facts,body,key}); }
    catch(cause){if(active.current&&request===previewRequest.current){setPreview(null);onError(cause);}}
    finally{if(active.current&&request===previewRequest.current)setBusy(false);}
  }
  return <details className="finance-form"><summary>专用用途更正：恢复原申请保留或预付额度</summary>
    <form onSubmit={event=>{event.preventDefault();void inspect();}}><fieldset disabled={disabled||busy}>
      <p className="ent-note">先选择真实原消费并预览整批结果。完整反转指定原结算，同时恢复原用途额度；可明确同批重匹配。更正不增加本金、不删除历史，也不授权再次对外付款。</p>
      {rows.map((row,index)=>{
        const candidates=purposeCandidateItems(options,row.operation),candidate=candidates.find(item=>item.id===row.candidate_id);
        return <article className="finance-line" key={row.key}><h4>原消费更正 {index + 1}</h4>
          <label>第{index + 1}项实际更正方式<select aria-label={`第${index + 1}项实际更正方式`} value={row.operation} onChange={event=>updateRow(row.key,{operation:event.target.value as PurposeOperation,candidate_id:"",release_ids:[],rematches:[]})}>{Object.entries(purposeOperations).map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></label>
          <FinanceSelect label={`第${index + 1}项真实原消费片段`} value={row.candidate_id} items={candidates} onChange={id=>{const selected=candidates.find(item=>item.id===id);updateRow(row.key,{candidate_id:id,release_ids:[],rematches:(selected?.default_rematches||[]).map(match=>({...match,installment_key:match.installment_key||""}))});}} empty="选择当前可核验的原结算或核转"/>
          {candidate && <><p className="purpose-context" aria-label={`第${index+1}项选中原消费的完整业务依据`}>{candidate.context_label||candidate.label}</p><div className="finance-totals">{[["原消费额度",candidate.amount],["原实际消耗",candidate.consumed_amount],["已经恢复",candidate.restored_amount],["仍可恢复净额",candidate.remaining_amount]].map(([label,value])=><article key={String(label)}>{label}<strong>{financeMoney(value)} {candidate.currency}</strong></article>)}</div>
            {candidate.requires_rematch && <p className="ent-warning">单独恢复会超过当前金融下限，须在本批明确原用途范围内的合法重新匹配，再由服务核验完整结果。</p>}
            {row.operation==="request_settlement_reverse" && <fieldset><legend>逐项核对原结算实际消费的申请释放</legend><p className="ent-note">完整反转须恢复以下全部原匹配消费，金额以服务核验为准。</p>{candidate.reservation_release_ids.map((id,releaseIndex)=>{const release=candidate.reservation_releases?.find(item=>item.id===id);return <label className="ent-checkbox" key={id}><input type="checkbox" checked={row.release_ids.includes(id)} onChange={()=>updateRow(row.key,{release_ids:row.release_ids.includes(id)?row.release_ids.filter(value=>value!==id):[...row.release_ids,id]})}/><span>{release?.label||`原申请匹配释放 ${releaseIndex + 1}`} {typeof release?.amount==="string"&&`· 原消耗 ${release.amount} ${release.currency||candidate.currency}`} {typeof release?.already_restored_amount==="string"&&`· 已恢复 ${release.already_restored_amount}`} {typeof release?.remaining_restore_amount==="string"&&`· 本次仍可恢复 ${release.remaining_restore_amount}`}</span></label>;})}</fieldset>}
            {row.operation!=="unpaid_advance_transfer_inverse" && <><h5>同批按原用途重新匹配</h5><p className="ent-note">不填表示只恢复原额度；填入的每行均是本次明确的新匹配，金额不会按比例自动分摊。</p>{row.rematches.map((match,lineIndex)=>{
              const payable=candidate.rematch_payables?.find(item=>item.id===match.payable_id),installments=payable?purposeInstallments(payable):[];
              const patch=(change:Partial<typeof match>)=>updateRow(row.key,{rematches:row.rematches.map(item=>item.key===match.key?{...item,...change}:item)});
              return <article className="finance-line" key={match.key}><h6>第{index + 1}项重匹配 {lineIndex + 1}</h6><FinanceSelect label={`第${index + 1}项重匹配${lineIndex + 1}实际同用途应付`} value={match.payable_id} items={candidate.rematch_payables||[]} onChange={id=>patch({payable_id:id,installment_key:""})}/><FinanceDecimal label={`第${index + 1}项重匹配${lineIndex + 1}明确金额`} value={match.amount} onChange={amount=>patch({amount})}/>{payable && <FinanceValues value={{debt_amount:payable.debt_amount,settled_amount:payable.settled_amount,reserved_amount:payable.reserved_amount}}/>}{installments.length>0 && <FinanceSelect label={`第${index + 1}项重匹配${lineIndex + 1}当前批准分期`} value={match.installment_key} items={installments} onChange={key=>patch({installment_key:key})}/>}<button className="ent-button" type="button" onClick={()=>updateRow(row.key,{rematches:row.rematches.filter(item=>item.key!==match.key)})}>移除此重匹配行</button></article>;
            })}<button className="ent-button" type="button" disabled={!candidate.same_batch_rematch_supported} onClick={()=>updateRow(row.key,{rematches:[...row.rematches,{key:crypto.randomUUID(),payable_id:"",amount:"",installment_key:""}]})}>增加本批明确重匹配行</button></>}
            {row.operation==="unpaid_advance_transfer_inverse" && <p className="ent-warning">须保留真实明确未执行依据。已有实际现金、已派发或执行未知时，不允许释放转换保留或恢复预付。</p>}
          </>}
          {!candidates.length && <p className="ent-muted">当前没有可办理此方式的完整原消费，不能自行录入内部标识。</p>}
          <button className="ent-button" type="button" disabled={rows.length===1} onClick={()=>updateRows(rows.filter(item=>item.key!==row.key))}>移除此更正项</button>
        </article>;
      })}
      <button className="ent-button" type="button" onClick={()=>updateRows([...rows,newPurposeTarget()])}>增加另一实际原消费</button>
      <FinanceText label="本批实际用途更正依据" value={reason} multiline onChange={value=>{invalidate();setReason(value);}}/>
      <FinanceExtraFields fields={fields} values={extra} onChange={value=>{invalidate();setExtra(value);}}/>
      <button className="ent-button" type="submit">{busy?"正在核验整批实际余额…":"预览完整反转、恢复与重匹配"}</button>
    </fieldset></form>
    {preview && <><PurposePreviewValues preview={preview.facts} openSource={openSource}/><button className="ent-button primary" type="button" disabled={disabled||busy} onClick={()=>onSubmit({...preview.body,expected_state_digest:preview.facts.state_digest},preview.key)}>按本次完整预览生成审批来源</button></>}
  </details>;
}
