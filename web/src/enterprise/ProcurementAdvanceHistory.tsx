import type { FinanceItem } from "./procurement-finance-model";
import { financeMoney } from "./procurement-finance-model";

export function ProcurementAdvanceHistory({ item, disabled, openSource }: { item: FinanceItem; disabled: boolean; openSource: (recordId: string) => void }) {
  const history = (Array.isArray(item.transfers) ? item.transfers : []) as FinanceItem[];
  return <>
    <div className="finance-totals">{[["原批准预付义务", item.original_amount], ["已明确核转", item.transferred_amount], ["当前未核转", item.remaining_amount]].map(([label, amount]) => <article key={String(label)}>{String(label)}<strong>{financeMoney(amount)} {item.currency}</strong></article>)}</div>
    <p className="ent-note">{item.transfer_status === "fully_transferred_local" ? "本地已全部核转；历史原值与原件保留，不再列为新的核转候选。" : item.transfer_status === "untransferred_local" ? "当前仍有未核转余额，按服务返回的实际余额办理。" : "当前单笔核转状态尚未核验，不能用资金范围 A 总额推算。"}</p>
    <h4>实际核转历史 · {history.length}</h4>
    {!history.length && <p className="ent-muted">当前没有可完整读取的核转历史。</p>}
    {history.map((transfer, index) => <article className="finance-line" key={transfer.id}><h5>核转片段 {index + 1}</h5><div className="finance-totals">{[["原实际核转消耗",transfer.amount],["已逆核转恢复",transfer.inversed_amount],["当前有效核转净额",transfer.effective_amount]].map(([label,amount])=><article key={String(label)}>{String(label)}<strong>{financeMoney(amount)} {transfer.currency}</strong></article>)}</div><p>{transfer.payment_event_id ? "有人工付款来源的本地核转与匹配；外部银行结果仍需独立核对。" : transfer.converted_request_id ? "未实付核转：已明确转换为对应真实应付的付款申请保留。" : "本次核转的后续来源尚需核验，保留原始历史。"}</p><p className="ent-muted">本地记录时间：{typeof transfer.recorded_at === "string" ? transfer.recorded_at : "待核验"}</p>{typeof transfer.source_id === "string" && transfer.source_id && <button className="ent-button" type="button" disabled={disabled} onClick={() => openSource(transfer.source_id as string)}>查看本次核转的来源、原件与审批</button>}{((transfer.inverse_history||[]) as FinanceItem[]).map((inverse,inverseIndex)=><article className="finance-line" key={inverse.id}><h6>实际逆核转恢复 {inverseIndex+1}</h6><strong>{financeMoney(inverse.amount)} {transfer.currency}</strong><p className="ent-muted">实际恢复记录：{typeof inverse.recorded_at==="string"?inverse.recorded_at:"待核验"}</p>{inverse.source_id&&<button className="ent-button" type="button" disabled={disabled} onClick={()=>openSource(inverse.source_id!)}>查看本次额度恢复的原件与审批</button>}</article>)}</article>)}
  </>;
}
