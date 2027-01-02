import type { BusinessRecord, Member } from "./api";
import { operationLabels } from "./procurement-operations-model";
import type { OperationLedger, OperationsSummary } from "./procurement-operations-model";
import { fulfillmentMemberId } from "./fulfillment-model";

export function ProcurementOperationsHistory({ summary, purchase, members, onOpen, onReverse, disabled }: {
  summary: OperationsSummary; purchase: BusinessRecord; members: Member[]; disabled: boolean;
  onOpen: (id: string) => void; onReverse?: (entry: OperationLedger) => void;
}) {
  const effective = summary.effective;
  const name = (id?: string) => members.find((member) => fulfillmentMemberId(member) === id)?.name || id || "未知";
  return <>
    <div className="procurement-operation-comparison">
      <article><h3>原批准采购 · 历史保留</h3><p>数量 {String(purchase.values.quantity ?? "未知")} {String(purchase.values.unit ?? "")}</p><p>预算 {String(purchase.values.budget ?? "未知")} {String(purchase.values.currency ?? "")}</p><p>交期 {String(purchase.values.delivery_date || "未指定")}</p></article>
      <article><h3>当前有效采购</h3><p>数量 {effective.quantity} {effective.unit}</p><p>批准承诺 {effective.budget ?? "未知"} {effective.currency}</p><p>交期 {effective.delivery_date || "未指定"} · {operationLabels[effective.state] || effective.state}</p><p>生效变更 {effective.change_id || "原采购"}</p></article>
    </div>
    <div className="procurement-metrics">
      <div><span>原累计合格</span><strong>{summary.gross_accepted_quantity}</strong></div>
      <div><span>已实际退回</span><strong>{summary.returned_quantity}</strong></div>
      <div><span>净合格</span><strong>{summary.net_accepted_quantity}</strong></div>
    </div>
    <p className="ent-muted">拒收不重复扣减合格数量。新补货必须另建真实验收来源、审批并登记。采购、实物退回、预算承诺与成本贷项分别形成事实。</p>
    <h3>实际退回事实</h3>
    {summary.returns.length === 0 && <p>尚无已确认的实际退回。</p>}
    {summary.returns.map((entry) => <article className="procurement-operation-entry" key={entry.id}><h4>已实际退回 {entry.quantity} {entry.unit}</h4><p>{entry.returned_date} · 实际确认人 {name(entry.responsible_user_id || entry.actor_id)}</p><p>原验收登记 <code>{entry.posting_id}</code> · 退货事实 <code>{entry.id}</code></p><Evidence entry={entry}/><div className="procurement-operation-actions"><button type="button" className="ent-button" onClick={() => onOpen(entry.source_id)}>查看原退货批准来源</button>{entry.receipt_id && <button type="button" className="ent-button" onClick={() => onOpen(entry.receipt_id!)}>查看原合格验收及材料</button>}</div></article>)}
    <h3>批准变更应用历史</h3>
    {summary.changes.length === 0 && <p>尚无已应用的采购变更。</p>}
    {summary.changes.map((entry) => <article className="procurement-operation-entry" key={entry.id}><h4>{operationLabels[entry.change_type || "amend"]} · {entry.id === effective.change_id ? "当前有效" : "历史继承"}</h4><p>批准数量 {entry.quantity} {entry.unit} · 承诺 {entry.budget} {entry.currency} · 交期 {entry.delivery_date || "未指定"}</p><p>{entry.reason}</p><p>原生效头 <code>{entry.previous_change_id || "原采购"}</code></p><button type="button" className="ent-button" onClick={() => onOpen(entry.source_id)}>查看变更批准来源</button></article>)}
    <h3>原成本与明确贷项</h3>
    {summary.cost_entries.map((entry) => <p key={entry.id}>原成本 <code>{entry.id}</code> · 原金额 {entry.amount} · 当前有效 {entry.effective_amount} {entry.currency} <button type="button" className="ent-button" onClick={() => onOpen(entry.source_id)}>查看原费用批准来源</button></p>)}
    {summary.cost_adjustments.length === 0 && <p>尚无已应用的成本贷项。</p>}
    {summary.cost_adjustments.map((entry) => <article className="procurement-operation-entry" key={entry.id}><h4>成本减少 {entry.amount} {entry.currency} · {entry.active === false ? "贷项已撤销" : "有效贷项"}</h4><p>原成本 <code>{entry.cost_entry_id}</code> · 来源 {entry.source_system} / {entry.source_reference}</p><Evidence entry={entry}/><div className="procurement-operation-actions"><button type="button" className="ent-button" onClick={() => onOpen(entry.source_id)}>查看成本贷项批准来源</button>{onReverse && entry.active !== false && <button type="button" className="ent-button danger" disabled={disabled} onClick={() => onReverse(entry)}>撤销此成本贷项</button>}</div></article>)}
    {summary.adjustment_reversals.length > 0 && <details><summary>成本贷项撤销记录</summary>{summary.adjustment_reversals.map((entry) => <p key={entry.id}>撤销 <code>{entry.adjustment_id}</code> · {entry.reason} · 操作人 {name(entry.actor_id)}</p>)}</details>}
  </>;
}
function Evidence({ entry }: { entry: OperationLedger }) {
  return <><p>{entry.reason} {entry.evidence}</p>{entry.material_id && <p>冻结实际文件：{entry.material_name || entry.material_id} · {entry.material_bytes} 字节<br/><code>{entry.material_sha256}</code></p>}</>;
}
