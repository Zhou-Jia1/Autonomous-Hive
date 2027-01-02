import type { BusinessRecord, Member } from "./api";
import { displayValue } from "./api";
import { ProjectExecutionSourceValue } from "./ProjectExecutionSourceValue";
import { fulfillmentMemberId } from "./fulfillment-model";
import { dispositionLabels, reviewModeLabels } from "./project-review-model";
import type { ReviewProposal } from "./project-review-model";

export function ProjectReviewProposalValue({ proposal, members }: { proposal: ReviewProposal; members: Member[] }) {
  const memberName = (id?: string) => members.find((member) => fulfillmentMemberId(member) === id)?.name || id || "—";
  return <div className="project-review-proposal">
    <p>范围影响：{proposal.scope_impact}</p>
    <p>费用变化：{proposal.cost_delta} {proposal.currency}</p>
    <p>期限：{proposal.due_date_before} → {proposal.due_date_after}</p>
    {(proposal.baseline_from_id || proposal.baseline_to_id) && <p>批准基线：{proposal.baseline_from_id || "—"} → {proposal.baseline_to_id || "—"}</p>}
    {!!proposal.work_dispositions?.length && <><h4>原工作与新计划的对应处置</h4>{proposal.work_dispositions.map((item) => <article className="execution-package" key={item.work_id}>
      <strong>旧工作 {item.work_id} · {dispositionLabels[item.action]}</strong>
      {item.target_key && <p>新工作包 {item.target_key}</p>}{item.handoff_id && <p>继承的已完成交接 {item.handoff_id}</p>}<p>依据：{item.reason}</p>
    </article>)}</>}
    {!!proposal.handoff_dispositions?.length && <><h4>原开放交接的明确处置</h4>{proposal.handoff_dispositions.map((item) => <article className="execution-package" key={item.handoff_id}>
      <strong>旧交接 {item.handoff_id} · {dispositionLabels[item.action]}</strong>
      {item.target_key && <p>新工作包 {item.target_key}</p>}{item.issue_id && <p>接收问题 {item.issue_id}</p>}{item.assignee_id && <p>新接收人：{memberName(item.assignee_id)}</p>}<p>依据：{item.reason}</p>
    </article>)}</>}
    {!!proposal.issue_dispositions?.length && <><h4>取消的问题</h4>{proposal.issue_dispositions.map((item) => <p key={item.issue_id}>{item.issue_id} · 明确取消 · {item.reason}</p>)}</>}
    {proposal.closeout && <section className="project-review-comparison"><h4>拟替代的新结项</h4>
      <p>{proposal.closeout.close_type === "complete" ? "完成结项" : "保留剩余事项交接"} · {proposal.closeout.summary}</p>
      <p>新有效验收：{proposal.closeout.acceptance_ids.join("、") || "无（须由剩余交接完整覆盖）"}</p>
      {proposal.closeout.remaining.map((item) => <p key={`${item.kind}:${item.id}`}>{item.kind === "work" ? "工作" : "问题"} {item.id} · 接收人 {memberName(item.assignee_id)} · {item.due_date} · {item.description}</p>)}
      <p>新经验：{proposal.closeout.lessons}</p>
    </section>}
  </div>;
}
export function ProjectReviewSourceValue({ record, field, members }: { record: BusinessRecord; field: string; members: Member[] }) {
  if (record.object_key !== "project_review") return <ProjectExecutionSourceValue record={record} field={field} members={members}/>;
  if (field === "mode") return <>{reviewModeLabels[record.values[field] as keyof typeof reviewModeLabels] || "复核方式未知"}</>;
  if (field !== "proposal") return <>{displayValue(record.values[field])}</>;
  try {
    const value = record.values[field];
    const proposal = (typeof value === "string" ? JSON.parse(value) : value) as ReviewProposal;
    if (!proposal || !Array.isArray(proposal.work_dispositions) || !Array.isArray(proposal.handoff_dispositions) || typeof proposal.scope_impact !== "string") throw new Error();
    return <ProjectReviewProposalValue proposal={proposal} members={members}/>;
  } catch {
    return <span className="ent-error">结构化复核来源无法读取，请回到项目核对审批来源。</span>;
  }
}
