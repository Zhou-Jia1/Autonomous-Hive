import { useState } from "react";
import type { BusinessRecord, Member } from "./api";
import type { ExecutionCloseout, ExecutionSummary } from "./project-execution-model";
import { workStateLabels } from "./project-execution-model";
import { RevenueRecordPicker } from "./RevenuePicker";
import { ProjectReviewCloseoutFields, ReviewMemberSelect } from "./ProjectReviewCloseoutFields";
import { dispositionLabels, reviewPlanPackages, validateReviewProposal } from "./project-review-model";
import type { HandoffDisposition, ReviewMode, ReviewProposal, WorkDisposition } from "./project-review-model";

const emptyCloseout = () => ({ close_type: "handover" as const, acceptance_ids: [], remaining: [], lessons: "", summary: "" });
export function ProjectReviewForm({ project, summary, closeout, members, disabled, onSubmit, onError }: {
  project: BusinessRecord; summary: ExecutionSummary; closeout: ExecutionCloseout; members: Member[]; disabled: boolean;
  onSubmit: (body: Record<string, unknown>) => void; onError: (message: string) => void;
}) {
  const [mode, setMode] = useState<ReviewMode>("reopen");
  const [plan, setPlan] = useState<BusinessRecord | null>(null);
  const [fromBaseline, setFromBaseline] = useState<BusinessRecord | null>(null);
  const [toBaseline, setToBaseline] = useState<BusinessRecord | null>(null);
  const [reason, setReason] = useState("");
  const [replacementWorks, setReplacementWorks] = useState<WorkDisposition[]>([]);
  const handoffs = (summary.governance?.handoffs || []).filter((item) => !item.closeout_id || item.closeout_id === closeout.id);
  const [proposal, setProposal] = useState<ReviewProposal>({
    scope_impact: "", cost_delta: "0", currency: "CNY", due_date_before: "", due_date_after: "",
    work_dispositions: summary.work_items.map((work) => ({ work_id: work.id, action: "drop", reason: "" })),
    handoff_dispositions: handoffs.map((item) => ({ handoff_id: item.id, action: item.state === "completed" ? "preserve" : "cancel", reason: "" })),
    issue_dispositions: [], closeout: undefined,
  });
  const change = (partial: Partial<ReviewProposal>) => setProposal((current) => ({ ...current, ...partial }));
  function updateWork(id: string, partial: Partial<WorkDisposition>) {
    setProposal((current) => ({ ...current, work_dispositions: current.work_dispositions.map((item) => item.work_id === id ? { ...item, ...partial } : item) }));
  }
  function updateHandoff(id: string, partial: Partial<HandoffDisposition>) {
    setProposal((current) => ({ ...current, handoff_dispositions: current.handoff_dispositions.map((item) => item.handoff_id === id ? { ...item, ...partial } : item) }));
  }
  const packages = reviewPlanPackages(plan);
  const completedHandoffs = handoffs.filter((item) => item.state === "completed");
  const effectiveExecution: ExecutionSummary = { ...summary, work_items: summary.work_items.map((work) => {
    const disposition = replacementWorks.find((item) => item.work_id === work.id);
    if (disposition?.action === "drop") return { ...work, state: "cancelled" };
    const adopted = disposition?.action === "adopt_handoff" ? completedHandoffs.find((item) => item.id === disposition.handoff_id) : null;
    return adopted ? { ...work, state: "completed", actual_deliverable_id: adopted.actual_deliverable_id } : work;
  }), governance: summary.governance ? { ...summary.governance, issues: summary.governance.issues.filter((issue) => !proposal.issue_dispositions.some((item) => item.issue_id === issue.id)) } : undefined };
  return <details className="project-review-form"><summary>编制新的闭档复核审批来源</summary>
    <p className="ent-note">原结项归档及其冻结依据保留。新来源须经正常审批；批准后还须接收人确认，再显式应用才能改变执行或结项头。</p>
    <form onSubmit={(event) => {
      event.preventDefault();
      try {
        if (!reason.trim()) throw new Error("请填写重新复核原因。");
        if (mode === "reopen" && (!plan || !packages.length)) throw new Error("请选择具备工作包的新批准计划。");
        const next: ReviewProposal = { ...proposal,
          work_dispositions: mode === "reopen" ? proposal.work_dispositions.map((item) => ({ work_id: item.work_id, action: item.action, reason: item.reason,
            ...(item.action === "drop" ? {} : { target_key: item.target_key }), ...(item.action === "adopt_handoff" ? { handoff_id: item.handoff_id } : {}) })) : replacementWorks,
          handoff_dispositions: proposal.handoff_dispositions.map((item) => ({ handoff_id: item.handoff_id, action: item.action, reason: item.reason,
            ...(item.action === "transfer" && mode === "reopen" ? { target_key: item.target_key, assignee_id: item.assignee_id } : {}),
            ...(item.action === "issue" ? { issue_id: item.issue_id, assignee_id: item.assignee_id } : {}) })),
          ...(fromBaseline ? { baseline_from_id: fromBaseline.id } : {}), ...(toBaseline ? { baseline_to_id: toBaseline.id } : {}),
          closeout: mode === "replace_closeout" ? proposal.closeout || emptyCloseout() : undefined,
        };
        validateReviewProposal(next, mode);
        onSubmit({ project_id: project.id, version: project.version, from_closeout_id: closeout.id, mode,
          ...(mode === "reopen" ? { target_plan_record_id: plan!.id } : {}), proposal: next, reason: reason.trim() });
      } catch (cause) { onError((cause as Error).message); }
    }}><fieldset disabled={disabled}>
      <label>复核补救方式<select value={mode} onChange={(event) => {
        const next = event.target.value as ReviewMode; setMode(next);
        setProposal((current) => ({ ...current, closeout: next === "replace_closeout" ? current.closeout || emptyCloseout() : undefined,
          handoff_dispositions: current.handoff_dispositions.map((item) => ({ handoff_id: item.handoff_id, action: handoffs.find((handoff) => handoff.id === item.handoff_id)?.state === "completed" ? "preserve" : next === "reopen" ? "cancel" : "transfer", reason: "" })) }));
      }}><option value="reopen">批准重开并取得新资源</option><option value="replace_closeout">批准新结项替代原结项</option></select></label>
      <p>本次原结项：<code>{closeout.id}</code> · {workStateLabels[closeout.effective_state || closeout.state || ""] || "已冻结"}</p>
      {mode === "reopen" && <>
        <RevenueRecordPicker objectKey="project_plan" label="重开目标批准计划" value={plan} onChange={setPlan} refreshToken={summary}/>
        {packages.length > 0 && <div className="project-review-comparison"><h4>新计划工作包</h4>{packages.map((item) => <p key={item.key}>{item.title} · {item.start_date} 至 {item.end_date} · 每日 {item.daily_hours} 小时 · 受派人 {members.find((member) => (member.user_id || member.id) === item.assignee_id)?.name || item.assignee_id}</p>)}</div>}
      </>}
      <label>范围影响<textarea required value={proposal.scope_impact} onChange={(event) => change({ scope_impact: event.target.value })}/></label>
      <div className="execution-grid">
        <label>费用变化（可负数）<input required inputMode="decimal" value={proposal.cost_delta} onChange={(event) => change({ cost_delta: event.target.value })}/></label>
        <label>币种<input required value={proposal.currency} onChange={(event) => change({ currency: event.target.value })}/></label>
        <label>原期限<input required type="date" value={proposal.due_date_before} onChange={(event) => change({ due_date_before: event.target.value })}/></label>
        <label>新期限<input required type="date" value={proposal.due_date_after} onChange={(event) => change({ due_date_after: event.target.value })}/></label>
      </div>
      <RevenueRecordPicker objectKey="project_baseline" referenceOnly required={false} label="复核前批准成本基线" value={fromBaseline} onChange={setFromBaseline}/>
      <RevenueRecordPicker objectKey="project_baseline" referenceOnly required={false} label="复核后批准成本基线" value={toBaseline} onChange={setToBaseline}/>
      {mode === "reopen" && <><h4>逐项处理原工作及成果</h4>{proposal.work_dispositions.map((item) => {
        const work = summary.work_items.find((work) => work.id === item.work_id);
        return <article className="execution-package" key={item.work_id}><strong>旧工作：{work?.title || item.work_id} · {workStateLabels[work?.state || ""] || "未知"}</strong>
          <label>旧工作处置<select value={item.action} onChange={(event) => updateWork(item.work_id, { action: event.target.value as WorkDisposition["action"], target_key: undefined, handoff_id: undefined })}>{["carry", "redo", "drop", "adopt_handoff"].map((action) => <option key={action} value={action}>{dispositionLabels[action]}</option>)}</select></label>
          {item.action !== "drop" && <label>对应新工作包<select required value={item.target_key || ""} onChange={(event) => updateWork(item.work_id, { target_key: event.target.value })}><option value="">选择新计划中的真实工作包</option>{packages.map((pack) => <option key={pack.key} value={pack.key}>{pack.title}</option>)}</select></label>}
          {item.action === "adopt_handoff" && <label>真实已完成交接<select required value={item.handoff_id || ""} onChange={(event) => updateWork(item.work_id, { handoff_id: event.target.value })}><option value="">选择已完成并有实际成果的交接</option>{completedHandoffs.filter((handoff) => handoff.item_id === item.work_id).map((handoff) => <option key={handoff.id} value={handoff.id}>{handoff.title || handoff.description || handoff.id} · {handoff.actual_deliverable_id || "成果待核验"}</option>)}</select></label>}
          <label>旧工作处置依据<textarea required value={item.reason} onChange={(event) => updateWork(item.work_id, { reason: event.target.value })}/></label>
        </article>;
      })}</>}
      {mode === "replace_closeout" && <><h4>新结项采用的工作事实</h4>{summary.work_items.map((work) => {
        const disposition = replacementWorks.find((item) => item.work_id === work.id);
        const update = (partial: Partial<WorkDisposition>) => setReplacementWorks((items) => items.map((item) => item.work_id === work.id ? { ...item, ...partial } : item));
        return <article className="execution-package" key={work.id}><strong>旧工作：{work.title} · {workStateLabels[work.state] || work.state}</strong>
          <label>新结项工作处置<select value={disposition?.action || "unchanged"} onChange={(event) => {
            const action = event.target.value; setReplacementWorks((items) => [...items.filter((item) => item.work_id !== work.id), ...(action === "unchanged" ? [] : [{ work_id: work.id, action: action as WorkDisposition["action"], reason: "", ...(action === "adopt_handoff" ? { target_key: work.key } : {}) }])]);
          }}><option value="unchanged">沿用原工作事实，以新验收或新剩余交接覆盖</option><option value="drop">批准停止此工作</option>{completedHandoffs.some((item) => item.item_id === work.id) && <option value="adopt_handoff">采用本工作已完成交接的实际成果</option>}</select></label>
          {disposition?.action === "adopt_handoff" && <label>本工作已完成交接<select required value={disposition.handoff_id || ""} onChange={(event) => update({ handoff_id: event.target.value })}><option value="">选择真实已完成的交接</option>{completedHandoffs.filter((item) => item.item_id === work.id).map((item) => <option key={item.id} value={item.id}>{item.description || item.id} · {item.actual_deliverable_id}</option>)}</select></label>}
          {disposition && <label>本次工作处置依据<textarea required value={disposition.reason} onChange={(event) => update({ reason: event.target.value })}/></label>}
        </article>;
      })}</>}
      {(summary.governance?.issues || []).filter((issue) => !["resolved", "cancelled"].includes(issue.state)).map((issue) => {
        const disposition = proposal.issue_dispositions.find((item) => item.issue_id === issue.id);
        return <article className="execution-package" key={issue.id}><label className="project-review-checkbox"><input type="checkbox" checked={!!disposition} onChange={(event) => change({ issue_dispositions: event.target.checked ? [...proposal.issue_dispositions, { issue_id: issue.id, action: "cancel", reason: "" }] : proposal.issue_dispositions.filter((item) => item.issue_id !== issue.id) })}/>批准取消原问题：{issue.title}</label>
          {disposition && <label>取消原问题的依据<textarea required value={disposition.reason} onChange={(event) => change({ issue_dispositions: proposal.issue_dispositions.map((item) => item.issue_id === issue.id ? { ...item, reason: event.target.value } : item) })}/></label>}
        </article>;
      })}
      <h4>逐项处理原开放交接</h4>
      {!proposal.handoff_dispositions.length && <p className="ent-muted">没有需要重新处置的原开放交接。</p>}
      {proposal.handoff_dispositions.map((item) => {
        const handoff = handoffs.find((other) => other.id === item.handoff_id);
        return <article key={item.handoff_id} className="execution-package"><strong>旧交接：{handoff?.title || handoff?.description || item.handoff_id}</strong><p>原接收人 {handoff?.assignee_id} · 原状态 {workStateLabels[handoff?.state || ""] || handoff?.state}</p>
          <label>旧交接处置<select value={item.action} onChange={(event) => updateHandoff(item.handoff_id, { action: event.target.value as HandoffDisposition["action"] })}>{(handoff?.state === "completed" ? ["preserve"] : mode === "reopen" ? handoff?.item_kind === "issue" ? ["issue", "cancel"] : ["transfer", "cancel"] : ["transfer", "cancel"]).map((action) => <option key={action} value={action}>{action === "transfer" && mode === "replace_closeout" ? "转入新结项的同一剩余事项（重新确认）" : dispositionLabels[action]}</option>)}</select></label>
          {item.action === "transfer" && mode === "replace_closeout" && <p className="ent-note">请在下方新剩余事项中加入此交接对应的{handoff?.item_kind === "work" ? "工作" : "问题"} {handoff?.item_id}，并明确新的接收人和要求。</p>}
          {item.action === "transfer" && mode === "reopen" && <label>转入新工作包<select required value={item.target_key || ""} onChange={(event) => updateHandoff(item.handoff_id, { target_key: event.target.value })}><option value="">选择新工作包</option>{packages.map((pack) => <option key={pack.key} value={pack.key}>{pack.title}</option>)}</select></label>}
          {item.action === "issue" && <label>转入真实问题<select required value={item.issue_id || ""} onChange={(event) => updateHandoff(item.handoff_id, { issue_id: event.target.value })}><option value="">选择项目问题</option>{summary.governance?.issues.map((issue) => <option key={issue.id} value={issue.id}>{issue.title}</option>)}</select></label>}
          {mode === "reopen" && ["transfer", "issue"].includes(item.action) && <ReviewMemberSelect members={members} value={item.assignee_id || ""} onChange={(assignee_id) => updateHandoff(item.handoff_id, { assignee_id })}/>}
          <label>旧交接处置依据<textarea required value={item.reason} onChange={(event) => updateHandoff(item.handoff_id, { reason: event.target.value })}/></label>
        </article>;
      })}
      {mode === "replace_closeout" && <ProjectReviewCloseoutFields value={proposal.closeout || emptyCloseout()} onChange={(closeout) => change({ closeout })} summary={effectiveExecution} members={members}/>}
      <label>重新复核原因<textarea required value={reason} onChange={(event) => setReason(event.target.value)}/></label>
      <button className="ent-button ent-primary" disabled={mode === "reopen" && !plan}>保存闭档复核草稿并进入审批来源</button>
    </fieldset></form>
  </details>;
}
