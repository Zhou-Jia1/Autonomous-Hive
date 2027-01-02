import type { PlanningSummary } from "./procurement-planning-model";

export function ProcurementPlanningHistory({ facts, onOpen, disabled }: { facts: PlanningSummary; onOpen: (id: string) => void; disabled: boolean }) {
  return <>
    <h3>原需求责任、资金与数量</h3><div className="planning-origins">{facts.origins.map((origin) => <article key={origin.id}>
      <h4><button type="button" className="ent-button" disabled={disabled} onClick={() => onOpen(origin.id)}>{origin.title}</button></h4>
      <dl><dt>当前批准数量</dt><dd>{origin.effective.quantity} {origin.effective.unit}</dd><dt>当前批准预算</dt><dd>{origin.effective.budget} {origin.effective.currency}</dd><dt>分配批准时原需求责任人</dt><dd>{origin.responsibility_at_apply?.name || (origin.responsibility_at_apply ? "已固定原记录责任人" : "尚未分配")}</dd><dt>当前正式交接后的责任人</dt><dd>{origin.responsibility_current?.name || "原记录当前责任人"}</dd><dt>资金预算</dt><dd>{origin.funding.budget_title || origin.funding.department || "原批准资金预算"}</dd>{origin.funding.project_id && <><dt>项目归属</dt><dd>{origin.funding.project_title || "已核验原项目"}</dd></>}<dt>历史未绑定净履约</dt><dd>{origin.balance.legacy_net_received} {origin.effective.unit}</dd><dt>总净履约 / 开放分配</dt><dd>{origin.balance.net_fulfilled} / {origin.balance.open_allocated} {origin.effective.unit}</dd><dt>真正可分配数量</dt><dd>{origin.balance.allocatable} {origin.effective.unit}</dd><dt>保留旧履约金额</dt><dd>{origin.balance.retained_amount} {origin.effective.currency}</dd><dt>已分配 / 未分配金额上限</dt><dd>{origin.balance.allocated_amount_cap} / {origin.balance.unallocated_amount_cap} {origin.effective.currency}</dd></dl>
      {origin.legacy_order && <p className="ent-note">旧订单 {origin.legacy_order.order_number} · 第 {origin.legacy_order.revision} 版 · 原待交覆盖 {origin.balance.open_legacy_coverage}。{origin.legacy_order.adoption_state === "adopted" ? "已明确接管本地执行覆盖；旧收退货与回执保留。" : "尚未明确接管，未收货不等于可重复下单。"}</p>}
      {Object.values(origin.action_reasons || {}).map((reason, index) => <p className="ent-warning" key={index}>{reason}</p>)}
    </article>)}</div>
    {!!facts.adoptions?.length && <p className="ent-note">已有 {facts.adoptions.length} 份明确的本地覆盖接管记录。接管不代表外部供应商订单已取消或已同意变更。</p>}
    {!!facts.releases?.length && <p className="ent-note">保留 {facts.releases.length} 条批准份额释放记录，原分配与已履约记录不覆盖。</p>}
  </>;
}
