import type { Member } from "./api";
import { fulfillmentMemberId } from "./fulfillment-model";
import type { ExecutionSummary } from "./project-execution-model";
import { workStateLabels } from "./project-execution-model";

export function ProjectReviewHistory({ history, purpose, members, onOpen }: {
  history: ExecutionSummary; purpose: string; members: Member[]; onOpen: (id: string) => void;
}) {
  const memberName = (id?: string) => members.find((member) => fulfillmentMemberId(member) === id)?.name || id || "未知";
  return <section aria-label="批准补救的只读历史">
    <p className="ent-note">{purpose || "仅用于编制批准补救的可读历史；不使原依据恢复有效，不允许执行旧工作。"}</p>
    <details><summary>用于本次补救的原计划、成果与交接</summary>
      <h3>原计划：{history.plan?.title}</h3><p>原批准范围：{history.plan?.scope_statement}</p>
      {history.work_items.map((work) => <article className="execution-package" key={work.id}>
        <h4>原工作：{work.title} · {workStateLabels[work.state] || work.state}</h4>
        <p>原责任人：{memberName(work.assignee_id)} · {work.start_date} 至 {work.end_date} · 每日 {work.daily_hours} 小时</p>
        {work.completed_by && <p>原实际完成人：{memberName(work.completed_by)}</p>}
        <p>原执行依据：{work.evidence || "尚无完成依据"}</p>
        {work.actual_material_id && <p>原实际成果材料：<code>{work.actual_material_id}</code></p>}
        <button type="button" className="ent-button" onClick={() => onOpen(work.actual_deliverable_id || work.deliverable_id)}>查看此原成果来源</button>
      </article>)}
      {history.governance?.closeouts.map((closeout) => <article className="execution-package" key={closeout.id}>
        <h4>原冻结结项 · {workStateLabels[closeout.effective_state || closeout.state || ""] || "已冻结"}</h4>
        <p>{closeout.summary}</p><p>原经验：{closeout.lessons}</p>
        {closeout.basis_valid === false && <p className="ent-error">原结项依据仍然失效：{closeout.review_reason}</p>}
      </article>)}
      {history.governance?.handoffs.map((handoff) => <article className="execution-package" key={handoff.id}>
        <h4>原交接：{handoff.title || handoff.description}</h4><p>原状态：{workStateLabels[handoff.state] || handoff.state} · 原接收人：{memberName(handoff.assignee_id)} · {handoff.due_date}</p>
        {handoff.completion_evidence && <p>原真实完成依据：{handoff.completion_evidence}</p>}
      </article>)}
    </details>
  </section>;
}
