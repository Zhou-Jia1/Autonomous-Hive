import type { FinanceItem } from "./procurement-finance-model";
import { financeMoney } from "./procurement-finance-model";
import { FinanceValues } from "./ProcurementFinanceSourceValue";
import { purposeOperations, purposeReservationValues } from "./procurement-purpose-model";
import type { PurposeOperation, PurposePreview, PurposeReservationDescriptor } from "./procurement-purpose-model";

export function PurposePreviewValues({preview,openSource}:{preview:PurposePreview;openSource?:(id:string)=>void}) {
  return <div aria-label="完整用途更正预览">
    <h4>整批实际反转、额度恢复与重新匹配</h4>
    {preview.changes.map((change,index)=><PurposeChange key={index} change={change} index={index}/>)}
    <details className="finance-form" open><summary>更正后应付、预付与原申请保留</summary><FinanceValues value={{payables:preview.payables,advances:preview.advances,reservations:preview.reservations,reservation_descriptors:preview.reservation_descriptors,payments:preview.payments}}/><ReservationSources values={preview.reservations} descriptors={preview.reservation_descriptors} openSource={openSource}/></details>
    <details className="finance-form"><summary>整批最终金融下限</summary><FinanceValues value={preview.financial_floor}/></details>
    <p className="ent-note">原债务、成本、经济覆盖与现金用途保留。申请保留恢复只用于已有现金重新匹配，不授权再次对外付款。银行和外部账务结果仍需独立核验。</p>
  </div>;
}
function ReservationSources({values,descriptors,openSource}:{values:unknown;descriptors:unknown;openSource?:((id:string)=>void)}) {
  if(descriptors===undefined)return Object.keys((values||{}) as object).length?<p className="ent-note">此历史来源未固定逐行业务描述；保留金额按原批准快照列示，请从实际原申请核对。</p>:null;
  if(!openSource||!purposeReservationValues(values,descriptors))return null;
  return <div className="finance-values">{(descriptors as PurposeReservationDescriptor[]).map((item,index)=><div key={index}><p>{item.context_label||item.label}</p><button className="ent-button" type="button" onClick={()=>openSource(item.request_source_id)}>查看此保留的原申请、原件与审批</button></div>)}</div>;
}
function PurposeChange({change,index}:{change:FinanceItem;index:number}) {
  const operation=purposeOperations[change.operation as PurposeOperation] || "原用途更正";
  const context=typeof change.context_label==="string"?change.context_label:change.label;
  return <article className="finance-line"><h5>{operation} · {index + 1}</h5>{typeof context === "string" && <p>{context}</p>}<div className="finance-totals">{[["本次对应原消费",change.amount],["完整反转结算",change.settlement_reversal_amount],["恢复原申请保留",change.reservation_restore_amount],["恢复未核转预付",change.advance_restore_amount],["释放未执行转换保留",change.reservation_release_amount],["本批按原用途重匹配",change.rematch_amount]].filter(([,amount])=>typeof amount === "string").map(([label,amount])=><article key={String(label)}>{String(label)}<strong>{financeMoney(amount)} {change.currency}</strong></article>)}</div></article>;
}
export function ProcurementPurposeHistory({batches,disabled,openSource}:{batches:FinanceItem[];disabled:boolean;openSource:(id:string)=>void}) {
  return <details className="finance-form"><summary>用途更正与原额度恢复历史 · {batches.length}</summary>{!batches.length ? <p className="ent-muted">当前没有可完整读取的已生效用途更正。</p> : batches.map((batch,index)=>{
    const preview=batch.preview as PurposePreview | undefined;
    return <article className="finance-line" key={batch.id}><h4>已批准并生效的用途更正 · {index + 1}</h4><p className="ent-muted">实际记录时间：{typeof batch.recorded_at === "string" ? batch.recorded_at : "待核验"}</p>{preview?.changes?.map((change,changeIndex)=><PurposeChange key={changeIndex} change={change} index={changeIndex}/>)}<details className="finance-form"><summary>本批实际生效后的独立余额</summary><FinanceValues value={{final_payables:batch.final_payables,final_advances:batch.final_advances,final_reservations:batch.final_reservations,final_reservation_descriptors:batch.final_reservation_descriptors,final_payments:batch.final_payments}}/><ReservationSources values={batch.final_reservations} descriptors={batch.final_reservation_descriptors} openSource={disabled?undefined:openSource}/></details><p className="ent-note">上述金额属于该实际更正批次；原额度、消耗、恢复和当前净余额分别在原申请或预付来源核对，不能把历史反转当作新付款。</p>{batch.source_id && <button className="ent-button" type="button" disabled={disabled} onClick={()=>openSource(batch.source_id!)}>查看本批原件、审批与实际来源</button>}</article>;
  })}</details>;
}
