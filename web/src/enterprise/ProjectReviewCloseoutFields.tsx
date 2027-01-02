import { useState } from "react";
import type { Member } from "./api";
import type { RevenueEntry } from "./revenue-model";
import type { ExecutionSummary } from "./project-execution-model";
import { executionWorkNeedsHandoff } from "./project-execution-model";
import { AcceptancePicker } from "./RevenuePicker";
import { activeMemberOptions } from "./member-status-model";
import { fulfillmentMemberId } from "./fulfillment-model";
import type { ReviewCloseout, ReviewRemaining } from "./project-review-model";

export function ReviewMemberSelect({ members, value, onChange, label = "新接收人" }: {
  members: Member[]; value: string; onChange: (value: string) => void; label?: string;
}) {
  return <label>{label}<select required value={value} onChange={(event) => onChange(event.target.value)}>
    <option value="">请选择成员</option>
    {activeMemberOptions(members).map((member) => <option key={fulfillmentMemberId(member)} value={fulfillmentMemberId(member)}>{member.name}</option>)}
  </select></label>;
}
export function ProjectReviewCloseoutFields({ value, onChange, summary, members }: {
  value: ReviewCloseout; onChange: (value: ReviewCloseout) => void; summary: ExecutionSummary; members: Member[];
}) {
  const [selected, setSelected] = useState<RevenueEntry | null>(null);
  const [accepted, setAccepted] = useState<RevenueEntry[]>([]);
  const candidates = [
    ...summary.work_items.filter((work) => executionWorkNeedsHandoff(work, accepted.map((item) => item.deliverable_id || ""))).map((work) => ({ kind: "work" as const, id: work.id, title: work.title })),
    ...(summary.governance?.issues || []).filter((issue) => issue.state !== "resolved").map((issue) => ({ kind: "issue" as const, id: issue.id, title: issue.title })),
  ];
  const change = (partial: Partial<ReviewCloseout>) => onChange({ ...value, ...partial });
  function update(index: number, partial: Partial<ReviewRemaining>) {
    change({ remaining: value.remaining.map((item, position) => position === index ? { ...item, ...partial } : item) });
  }
  return <section aria-label="新的结项来源">
    <h4>新的验收、交接与经验</h4>
    <p className="ent-note">每个新剩余事项都需接收人本人重新确认。旧接收记录不会代替本次确认。</p>
    <label>新结项方式<select value={value.close_type} onChange={(event) => change({ close_type: event.target.value as ReviewCloseout["close_type"] })}>
      <option value="complete">完成结项</option><option value="handover">保留剩余事项交接</option>
    </select></label>
    <AcceptancePicker required={false} value={selected} onChange={setSelected}/>
    <button type="button" className="ent-button" disabled={!selected || value.acceptance_ids.includes(selected.id)} onClick={() => {
      if (!selected) return;
      setAccepted((items) => [...items, selected]); change({ acceptance_ids: [...value.acceptance_ids, selected.id] }); setSelected(null);
    }}>加入新结项的有效验收</button>
    {accepted.map((item) => <p key={item.id}>交付 {item.deliverable_id} · 验收 {item.id} <button type="button" className="ent-button" onClick={() => {
      setAccepted((items) => items.filter((other) => other.id !== item.id)); change({ acceptance_ids: value.acceptance_ids.filter((id) => id !== item.id) });
    }}>移除此验收</button></p>)}
    <div className="execution-buttons"><button type="button" className="ent-button" onClick={() => change({ remaining: [...value.remaining, { kind: "work", id: "", assignee_id: "", due_date: "", description: "" }] })}>添加新剩余事项</button></div>
    {value.remaining.map((item, index) => <article key={index} className="execution-package">
      <label>新待接收事项<select required value={`${item.kind}:${item.id}`} onChange={(event) => {
        const candidate = candidates.find((other) => `${other.kind}:${other.id}` === event.target.value);
        if (candidate) update(index, { kind: candidate.kind, id: candidate.id });
      }}><option value="work:">请选择未完或未验收工作、未解决问题</option>{candidates.map((candidate) => <option key={`${candidate.kind}:${candidate.id}`} value={`${candidate.kind}:${candidate.id}`}>{candidate.kind === "work" ? "工作" : "问题"} · {candidate.title}</option>)}</select></label>
      <ReviewMemberSelect members={members} value={item.assignee_id} onChange={(assignee_id) => update(index, { assignee_id })}/>
      <label>新的接收期限<input required type="date" value={item.due_date} onChange={(event) => update(index, { due_date: event.target.value })}/></label>
      <label>新的交接要求<textarea required value={item.description} onChange={(event) => update(index, { description: event.target.value })}/></label>
      <button type="button" className="ent-button" onClick={() => change({ remaining: value.remaining.filter((_, position) => position !== index) })}>移除新剩余事项</button>
    </article>)}
    <label>新结项说明<textarea required value={value.summary} onChange={(event) => change({ summary: event.target.value })}/></label>
    <label>本次复核经验<textarea required value={value.lessons} onChange={(event) => change({ lessons: event.target.value })}/></label>
  </section>;
}
