import { useCallback, useEffect, useRef, useState } from "react";
import type { BusinessRecord, Member, User } from "./api";
import { enterprise, RequestError } from "./api";
import { fullDomain, fullReadable } from "./revenue-model";
import { DomainCommandStatus, makeDomainCommand, useDomainCommand } from "./domain-command";
import { ProjectExecutionPlanForm } from "./ProjectExecutionPlanForm";
import type { ExecutionSummary } from "./project-execution-model";
import { executionPrefix, executionResultValid } from "./project-execution-model";
import { ProjectReviewForm } from "./ProjectReviewForm";
import { ProjectReviewHistory } from "./ProjectReviewHistory";
import { ProjectReviewProposalValue } from "./ProjectReviewSourceValue";
import { reviewHistoryExecution, reviewModeLabels, reviewPrefix, reviewResultValid, reviewStateLabels } from "./project-review-model";
import type { ProjectReview, ProjectReviewSummary } from "./project-review-model";
import "./project-review.css";

type Props = {
  record: BusinessRecord; user: User; members: Member[]; installed: boolean;
  onRecordChanged: (record: BusinessRecord) => void; onOpenRecord: (record: BusinessRecord) => void;
  onAccessLost?: () => void;
};
export function ProjectReviewPanel(props: Props) {
  if (!["project", "project_review"].includes(props.record.object_key)) return null;
  return <ReviewDetail key={`${props.user.tenant_id}:${props.user.user_id}:${props.record.id}`} {...props}/>;
}
function ReviewDetail({ record, user, members, installed, onRecordChanged, onOpenRecord, onAccessLost }: Props) {
  const [project, setProject] = useState<BusinessRecord | null>(null);
  const [facts, setFacts] = useState<ProjectReviewSummary | null>(null);
  const [execution, setExecution] = useState<ExecutionSummary | null>(null);
  const [loading, setLoading] = useState(false);
  const [preparing, setPreparing] = useState(false);
  const generation = useRef(0), active = useRef(true), navigation = useRef(0);
  const callbacks = useRef({ onRecordChanged, onOpenRecord, onAccessLost }); callbacks.current = { onRecordChanged, onOpenRecord, onAccessLost };
  useEffect(() => { active.current = true; return () => { active.current = false; generation.current++; navigation.current++; }; }, []);
  const load = useCallback(async () => {
    const request = ++generation.current;
    setLoading(true); setFacts(null); setExecution(null); setProject(null);
    try {
      const [source, summary] = await Promise.all([
        enterprise<BusinessRecord>(`/records/${encodeURIComponent(record.id)}`),
        enterprise<ProjectReviewSummary>(`${reviewPrefix}/summary?record_id=${encodeURIComponent(record.id)}`),
      ]);
      if (!active.current || request !== generation.current) return;
      const parent = source.object_key === "project" ? source : await enterprise<BusinessRecord>(`/records/${encodeURIComponent(summary.project_id)}`);
      const executionFacts = summary.visibility === "full" && summary.context === undefined && !summary.context_error
        ? await enterprise<ExecutionSummary>(`${executionPrefix}/summary?record_id=${encodeURIComponent(parent.id)}`) : null;
      if (!active.current || request !== generation.current) return;
      setProject(parent); setFacts(summary); setExecution(executionFacts);
      if (source.version !== record.version) callbacks.current.onRecordChanged(source);
    } catch (cause) {
      if (active.current && request === generation.current && cause instanceof RequestError && [401, 403].includes(cause.status)) callbacks.current.onAccessLost?.();
      throw cause;
    } finally { if (active.current && request === generation.current) setLoading(false); }
  }, [record.id, record.version]);
  const projectId = project?.id || (record.object_key === "project" ? record.id : String(record.values.project_id || ""));
  const command = useDomainCommand(user, "project-review", projectId, reviewPrefix, load, (result) => {
    const source = result && typeof result === "object" ? ("record" in result ? (result as { record: BusinessRecord }).record : "object_key" in result ? result as BusinessRecord : null) : null;
    if (source?.object_key === "project_review") void open(source.id);
  }, projectId, reviewResultValid);
  const planCommand = useDomainCommand(user, "project-execution", projectId, executionPrefix, load, (result) => {
    const source = result && typeof result === "object" ? ("record" in result ? (result as { record: BusinessRecord }).record : "object_key" in result ? result as BusinessRecord : null) : null;
    if (source?.id) void open(source.id);
  }, projectId, executionResultValid);
  useEffect(() => {
    if (installed) void load().catch((cause) => { if (active.current) command.setError(cause.message); });
    return () => { generation.current++; };
  }, [installed, load]);
  async function open(id: string) {
    const request = ++navigation.current;
    try {
      const next = await enterprise<BusinessRecord>(`/records/${encodeURIComponent(id)}`);
      if (active.current && request === navigation.current) callbacks.current.onOpenRecord(next);
    } catch (cause) { if (active.current && request === navigation.current) command.setError((cause as Error).message); }
  }
  function send(action: string, path: string, body: Record<string, unknown>) {
    return command.execute(makeDomainCommand(reviewPrefix, projectId, action, path, body));
  }
  async function apply(review: ProjectReview) {
    if (!project || preparing || command.busy || command.pending) return;
    const request = generation.current; setPreparing(true);
    try {
      const target = review.target_plan_record_id ? await enterprise<BusinessRecord>(`/records/${encodeURIComponent(review.target_plan_record_id)}`) : null;
      if (!active.current || request !== generation.current) return;
      await send("review_apply", `${reviewPrefix}/${encodeURIComponent(review.source_record_id)}/apply`, {
        version: review.source_record_version, project_version: project.version, ...(target ? { plan_version: target.version } : {}),
      });
    } catch (cause) { if (active.current && request === generation.current) command.setError((cause as Error).message); }
    finally { if (active.current) setPreparing(false); }
  }
  const disabled = loading || preparing || command.busy || !!command.pending || planCommand.busy || !!planCommand.pending || !facts;
  const historyExecution = reviewHistoryExecution(facts, execution);
  const canCreate = record.object_key === "project" && project && fullDomain(project) && project.status === "approved" && !project.active_process_id && !!historyExecution;
  const closeouts = historyExecution?.governance?.closeouts || [];
  const fromCloseout = closeouts.find((item) => item.id === historyExecution?.head?.closeout_id) || closeouts.at(-1);
  return <section className="ent-panel execution-panel project-review-panel" aria-label="项目闭档复核">
    <h2>闭档后的批准复核</h2>
    <DomainCommandStatus command={command}/>
    {record.object_key === "project" && <DomainCommandStatus command={planCommand}/>}
    {!installed ? <p className="ent-note">请先到业务应用安装“项目闭档复核”。</p> : !fullReadable(record) ? <p className="ent-note">完整读取权限不足，复核事实保持未知。</p> : <>
      <button type="button" className="ent-button" disabled={loading || command.busy || preparing} onClick={() => void load().catch((cause) => command.setError(cause.message))}>刷新复核、接收与权限</button>
      {loading && <p>正在读取当前复核事实…</p>}
      {record.object_key === "project_review" && project && <div className="ent-note"><p>此处展示复核批准来源。接收确认及应用统一回到项目办理；审批批准与实际生效分别记录。</p><button className="ent-button" onClick={() => void open(project.id)}>前往项目办理：{project.title}</button></div>}
      {facts?.visibility === "restricted" && <p className="ent-note">部分依据不可读取，复核详情与汇总保持未知。</p>}
      {facts?.context_error && facts.visibility === "full" && <p className="ent-error">历史补救依据暂不可读取：{facts.context_error}</p>}
      {historyExecution && <ProjectReviewHistory history={historyExecution} purpose={facts?.context?.purpose || ""} members={members} onOpen={(id) => void open(id)}/>}
      {canCreate && historyExecution && fromCloseout && <>
        <details><summary>为批准重开编制新的计划来源</summary><p className="ent-muted">新计划先走正常审批。闭档复核批准并应用时，系统重新核验容量与资源并原子取得；任一冲突均保留原闭档状态。</p>
          <ProjectExecutionPlanForm project={project} plan={historyExecution.plan} members={members} disabled={disabled} onError={planCommand.setError} onSubmit={(body) => void planCommand.execute(makeDomainCommand(executionPrefix, projectId, "create_plan", `${executionPrefix}/plans`, body))}/>
        </details>
        <ProjectReviewForm key={`${project.version}:${fromCloseout.id}`} project={project} summary={historyExecution} closeout={fromCloseout} members={members} disabled={disabled} onError={command.setError} onSubmit={(body) => void send("review_create", reviewPrefix, body)}/>
      </>}
      {facts?.reviews.map((review) => <ReviewCard key={review.id} review={review} members={members} user={user} disabled={disabled} editable={record.object_key === "project"} onOpen={(id) => void open(id)} onApply={() => void apply(review)} onAcknowledge={(target_id, evidence) => void send("review_ack", `${reviewPrefix}/${encodeURIComponent(review.source_record_id)}/acknowledgements`, { version: review.source_record_version, target_id, evidence })}/>)}
      {facts && !facts.reviews.length && <p className="ent-muted">尚无闭档复核来源。原归档事实保持可追溯。</p>}
      {facts?.boundary && <p className="ent-muted">{facts.boundary}</p>}
    </>}
  </section>;
}
function ReviewCard({ review, members, user, editable, disabled, onOpen, onApply, onAcknowledge }: {
  review: ProjectReview; members: Member[]; user: User; editable: boolean; disabled: boolean;
  onOpen: (id: string) => void; onApply: () => void; onAcknowledge: (id: string, evidence: string) => void;
}) {
  const [evidence, setEvidence] = useState("");
  const approved = review.source_status === "approved";
  return <article className="execution-package project-review-card">
    <h3>{reviewModeLabels[review.mode]} · {reviewStateLabels[review.state] || review.state}</h3>
    <p>来源审批：{approved ? "已批准" : reviewStateLabels[review.source_status] || review.source_status} · 实际生效：{review.state === "applied" ? "已生效" : "尚未生效"}</p>
    <p>复核原因：{review.reason}</p>
    <p>原结项归档：<code>{review.from_closeout_id}</code></p>
    {(review.old_scope || review.new_scope) && <div className="project-review-comparison"><p>原计划范围：{review.old_scope || "未知"} · 原计划 {review.old_plan_id || "未知"}</p><p>新批准范围：{review.new_scope || "未知"}</p></div>}
    {!review.basis_valid && <p className="ent-error">当前复核依据失效：{review.review_reason || "请读取最新事实并重新编制复核。"}</p>}
    <div className="execution-buttons"><button className="ent-button" onClick={() => onOpen(review.source_record_id)}>查看复核审批来源</button>{review.target_plan_record_id && <button className="ent-button" onClick={() => onOpen(review.target_plan_record_id!)}>查看新的批准计划</button>}</div>
    {review.proposal && <details><summary>原工作、交接与新结项的批准处置</summary><ProjectReviewProposalValue proposal={review.proposal} members={members}/></details>}
    {review.targets?.map((target) => <div className="project-review-target" key={target.target_id}>
      <p>{target.description} · 接收人 {members.find((member) => (member.user_id || member.id) === target.assignee_id)?.name || target.assignee_id} · {target.due_date || "按新批准计划"}</p>
      <p>{target.confirmed ? "本人已确认本次接收" : "等待本人确认本次接收"}</p>
      {editable && approved && target.assignee_id === user.user_id && target.actions?.acknowledge && <button type="button" className="ent-button" disabled={disabled || !evidence.trim()} onClick={() => onAcknowledge(target.target_id, evidence.trim())}>本人确认此项新接收</button>}
    </div>)}
    {editable && approved && review.targets?.some((target) => target.assignee_id === user.user_id && target.actions?.acknowledge) && <label>本次接收确认依据<textarea value={evidence} onChange={(event) => setEvidence(event.target.value)}/></label>}
    {review.resolution && <div className="ent-note"><strong>已应用的后续事实</strong><p>{review.resolution}</p>{review.plan_id && <p>新执行计划：<code>{review.plan_id}</code></p>}{review.closeout_id && <p>新结项：<code>{review.closeout_id}</code></p>}<p>旧归档及原成果冻结记录保留；当前执行、实际成果和取消状态可在项目工作包与交接区分别核对。</p></div>}
    {editable && approved && review.actions?.apply && <button type="button" className="ent-button ent-primary" disabled={disabled || !review.basis_valid} onClick={onApply}>{review.mode === "reopen" ? "应用批准复核并原子取得新资源" : "应用批准复核并生成替代结项"}</button>}
  </article>;
}
