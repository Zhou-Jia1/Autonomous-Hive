import { useEffect, useState } from "react";
import type { BusinessRecord, Member, User } from "./api";
import { enterprise } from "./api";
import { RevenueRecordPicker, AcceptancePicker } from "./RevenuePicker";
import { fulfillmentMemberId } from "./fulfillment-model";
import { activeMemberOptions } from "./member-status-model";
import type { BusinessMaterial, RevenueEntry } from "./revenue-model";
import type {
  ExecutionSummary,
  ExecutionIssue,
  ExecutionCloseout,
} from "./project-execution-model";
import {
  executionPrefix,
  executionWorkNeedsHandoff,
  workStateLabels,
} from "./project-execution-model";
import { isDecimalString } from "./decimal-model";
type Send = (
  action: string,
  path: string,
  body: Record<string, unknown>,
) => void;
type Props = {
  project: BusinessRecord;
  summary: ExecutionSummary;
  members: Member[];
  user: User;
  manage: boolean;
  disabled: boolean;
  send: Send;
  onError: (message: string) => void;
  onOpenRecord: (id: string) => void;
};
function MemberSelect({
  members,
  value,
  onChange,
  label = "负责人",
}: {
  members: Member[];
  value: string;
  onChange: (value: string) => void;
  label?: string;
}) {
  return (
    <label>
      {label}
      <select required value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">请选择成员</option>
        {activeMemberOptions(members).map((member) => (
          <option
            key={fulfillmentMemberId(member)}
            value={fulfillmentMemberId(member)}
          >
            {member.name}
          </option>
        ))}
      </select>
    </label>
  );
}
export function ProjectExecutionGovernance(props: Props) {
  const { summary } = props;
  if (!summary.governance)
    return <p className="ent-muted">项目治理事实暂不可用。</p>;
  return (
    <>
      <h3>风险、问题与批准变更</h3>
      {props.manage && (
        <>
          <IssueForm {...props} />
          <ChangeForm {...props} />
        </>
      )}
      {summary.governance.issues.map((issue) => (
        <IssueCard key={issue.id} {...props} issue={issue} />
      ))}
      {summary.governance.changes.map((change, index) => (
        <article className="execution-package" key={String(change.id || index)}>
          <strong>
            变更：
            {String(
              change.title ||
                change.reason ||
                change.source_record_id ||
                "已登记",
            )}
          </strong>
          <p>
            范围影响：{String(change.scope_impact || "—")} · 费用变化{" "}
            {String(change.cost_delta ?? "—")} {String(change.currency || "")}
          </p>
          <p>
            期限：{String(change.due_date_before || "—")} →{" "}
            {String(change.due_date_after || "—")} ·{" "}
            {workStateLabels[String(change.state || change.status || "")] || String(change.state || change.status || "待应用")}
          </p>
          {!!change.source_record_id && (
            <button
              type="button"
              className="ent-button"
              onClick={() =>
                props.onOpenRecord(String(change.source_record_id))
              }
            >
              查看变更批准来源
            </button>
          )}
        </article>
      ))}
      <h3>实际成果、剩余事项接收与经验归档</h3>
      {props.manage && <CloseoutForm {...props} />}{" "}
      {summary.governance.closeouts.map((item) => (
        <CloseoutCard key={item.id} {...props} item={item} />
      ))}
      {summary.governance.handoffs.map((item) => (
        <HandoffCard key={item.id} {...props} item={item} />
      ))}
      <p className="ent-muted">{summary.governance.boundary}</p>
    </>
  );
}
function IssueForm({ project, members, disabled, send, onError }: Props) {
  const [kind, setKind] = useState("risk"),
    [title, setTitle] = useState(""),
    [assignee, setAssignee] = useState(""),
    [due, setDue] = useState(""),
    [scope, setScope] = useState(""),
    [cost, setCost] = useState("0"),
    [currency, setCurrency] = useState("CNY"),
    [schedule, setSchedule] = useState(""),
    [evidence, setEvidence] = useState("");
  return (
    <details>
      <summary>登记风险或问题</summary>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (!isDecimalString(cost)) {
            onError("费用影响须为有符号十进制文本。");
            return;
          }
          send("issue_create", `${executionPrefix}/issues`, {
            project_id: project.id,
            version: project.version,
            kind,
            title,
            assignee_id: assignee,
            due_date: due,
            scope_impact: scope,
            cost_impact: cost,
            currency,
            schedule_impact: schedule,
            evidence,
          });
        }}
      >
        <fieldset disabled={disabled}>
          <div className="execution-grid">
            <label>
              事项类型
              <select value={kind} onChange={(e) => setKind(e.target.value)}>
                <option value="risk">风险</option>
                <option value="issue">问题</option>
              </select>
            </label>
            <label>
              事项标题
              <input
                required
                value={title}
                onChange={(e) => setTitle(e.target.value)}
              />
            </label>
            <MemberSelect
              members={members}
              value={assignee}
              onChange={setAssignee}
            />
            <label>
              处理期限
              <input
                type="date"
                required
                value={due}
                onChange={(e) => setDue(e.target.value)}
              />
            </label>
          </div>
          <label>
            范围影响
            <textarea
              required
              value={scope}
              onChange={(e) => setScope(e.target.value)}
            />
          </label>
          <div className="execution-grid">
            <label>
              费用影响
              <input
                required
                inputMode="decimal"
                value={cost}
                onChange={(e) => setCost(e.target.value)}
              />
            </label>
            <label>
              币种
              <input
                required
                value={currency}
                onChange={(e) => setCurrency(e.target.value)}
              />
            </label>
          </div>
          <label>
            排期影响
            <textarea
              required
              value={schedule}
              onChange={(e) => setSchedule(e.target.value)}
            />
          </label>
          <label>
            登记依据
            <textarea
              required
              value={evidence}
              onChange={(e) => setEvidence(e.target.value)}
            />
          </label>
          <button className="ent-button">登记事项</button>
        </fieldset>
      </form>
    </details>
  );
}
function IssueCard({
  issue,
  members,
  disabled,
  send,
}: Props & { issue: ExecutionIssue }) {
  const [evidence, setEvidence] = useState(""),
    [assignee, setAssignee] = useState(issue.assignee_id);
  return (
    <article className="execution-package">
      <h4>
        {issue.kind === "risk" ? "风险" : "问题"} · {issue.title} ·{" "}
        {workStateLabels[issue.state] || issue.state}
      </h4>
      <p>
        负责人：
        {members.find(
          (member) => fulfillmentMemberId(member) === issue.assignee_id,
        )?.name || issue.assignee_id}{" "}
        · 到期 {issue.due_date}
      </p>
      <p>
        范围：{issue.scope_impact} · 费用 {issue.cost_impact} {issue.currency} ·
        排期 {issue.schedule_impact}
      </p>
      <p>{issue.evidence}</p>
      {issue.history && (
        <details>
          <summary>处理历史</summary>
          {issue.history.map((entry, index) => (
            <p key={index}>
              {String(entry.action || "")} · {String(entry.evidence || "")}
            </p>
          ))}
        </details>
      )}
      {issue.actions && Object.values(issue.actions).some(Boolean) && (
        <fieldset disabled={disabled}>
          <label>
            处理依据
            <textarea
              value={evidence}
              onChange={(e) => setEvidence(e.target.value)}
            />
          </label>
          {issue.actions.assign && (
            <MemberSelect
              members={members}
              label="转交接收人"
              value={assignee}
              onChange={setAssignee}
            />
          )}
          <div className="execution-buttons">
            {[
              ["start", "开始处理"],
              ["comment", "补充处理记录"],
              ["assign", "转交事项"],
              ["resolve", "解决事项"],
              ["reopen", "重开事项"],
            ].map(
              ([action, label]) =>
                issue.actions?.[action] && (
                  <button
                    type="button"
                    className="ent-button"
                    key={action}
                    disabled={!evidence.trim()}
                    onClick={() =>
                      send(
                        "issue_action",
                        `${executionPrefix}/issues/${encodeURIComponent(issue.id)}/actions`,
                        {
                          version: issue.version,
                          action,
                          evidence,
                          ...(action === "assign"
                            ? { assignee_id: assignee }
                            : {}),
                        },
                      )
                    }
                  >
                    {label}
                  </button>
                ),
            )}
          </div>
        </fieldset>
      )}
    </article>
  );
}
function ChangeForm({ project, summary, disabled, send, onError }: Props) {
  const [target, setTarget] = useState<BusinessRecord | null>(null),
    [scope, setScope] = useState(""),
    [cost, setCost] = useState("0"),
    [currency, setCurrency] = useState("CNY"),
    [before, setBefore] = useState(""),
    [after, setAfter] = useState(""),
    [fromBaseline, setFromBaseline] = useState<BusinessRecord | null>(null),
    [toBaseline, setToBaseline] = useState<BusinessRecord | null>(null),
    [reason, setReason] = useState("");
  return (
    <details>
      <summary>编制范围、费用或期限变更审批来源</summary>
      <p className="ent-muted">
        批准变更来源后，在发布目标计划时显式选择该来源。批准本身不改变执行头。
      </p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (!summary.plan || !target) return;
          if (!isDecimalString(cost)) {
            onError("变更金额须为有符号十进制文本。");
            return;
          }
          send("create_change", `${executionPrefix}/changes`, {
            project_id: project.id,
            version: project.version,
            from_plan_id: summary.plan.id,
            to_plan_record_id: target.id,
            scope_impact: scope,
            cost_delta: cost,
            currency,
            due_date_before: before,
            due_date_after: after,
            ...(fromBaseline ? { baseline_from_id: fromBaseline.id } : {}),
            ...(toBaseline ? { baseline_to_id: toBaseline.id } : {}),
            reason,
          });
        }}
      >
        <fieldset disabled={disabled || !summary.plan}>
          <RevenueRecordPicker
            objectKey="project_plan"
            label="变更目标计划"
            value={target}
            onChange={setTarget}
          />
          <label>
            范围变化及影响
            <textarea
              required
              value={scope}
              onChange={(e) => setScope(e.target.value)}
            />
          </label>
          <div className="execution-grid">
            <label>
              费用变化（可负数）
              <input
                required
                value={cost}
                onChange={(e) => setCost(e.target.value)}
              />
            </label>
            <label>
              变更币种
              <input
                required
                value={currency}
                onChange={(e) => setCurrency(e.target.value)}
              />
            </label>
            <label>
              变更前期限
              <input
                required
                type="date"
                value={before}
                onChange={(e) => setBefore(e.target.value)}
              />
            </label>
            <label>
              变更后期限
              <input
                required
                type="date"
                value={after}
                onChange={(e) => setAfter(e.target.value)}
              />
            </label>
          </div>
          <RevenueRecordPicker
            objectKey="project_baseline"
            referenceOnly
            label="变更前批准成本基线"
            required={false}
            value={fromBaseline}
            onChange={setFromBaseline}
          />
          <RevenueRecordPicker
            objectKey="project_baseline"
            referenceOnly
            label="变更后批准成本基线"
            required={false}
            value={toBaseline}
            onChange={setToBaseline}
          />
          <label>
            变更理由
            <textarea
              required
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          <button className="ent-button" disabled={!target}>
            保存变更审批草稿
          </button>
        </fieldset>
      </form>
    </details>
  );
}
type Remaining = {
  kind: string;
  id: string;
  assignee_id: string;
  description: string;
  due_date: string;
};
function CloseoutForm({
  project,
  summary,
  members,
  disabled,
  send,
  onError,
}: Props) {
  const [type, setType] = useState("complete"),
    [acceptance, setAcceptance] = useState<RevenueEntry | null>(null),
    [acceptances, setAcceptances] = useState<RevenueEntry[]>([]),
    [remaining, setRemaining] = useState<Remaining[]>([]),
    [lessons, setLessons] = useState(""),
    [description, setDescription] = useState("");
  const candidates = [
    ...summary.work_items
      .filter((item) =>
        executionWorkNeedsHandoff(
          item,
          acceptances.map((acceptance) => acceptance.deliverable_id || ""),
        ),
      )
      .map((item) => ({ kind: "work", id: item.id, title: item.title })),
    ...(summary.governance?.issues || [])
      .filter((item) => item.state !== "resolved")
      .map((item) => ({ kind: "issue", id: item.id, title: item.title })),
  ];
  function update(index: number, change: Partial<Remaining>) {
    setRemaining((items) =>
      items.map((item, position) =>
        position === index ? { ...item, ...change } : item,
      ),
    );
  }
  return (
    <details>
      <summary>编制实际成果与结项交接审批来源</summary>
      <p className="ent-muted">
        选择有效实际验收成果；未完工作和问题逐项明确接收人。接收人确认后才能应用批准结项，经验与成果随结项冻结。
      </p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (!summary.plan) return;
          if (
            type === "complete" &&
            summary.work_items.some((work) =>
              executionWorkNeedsHandoff(
                work,
                acceptances.map(
                  (acceptance) => acceptance.deliverable_id || "",
                ),
              ),
            )
          ) {
            onError(
              "完成结项须加入所有未取消工作的有效验收；未完成或未验收的工作请选择交接方式并逐项明确接收人。",
            );
            return;
          }
          send("create_closeout", `${executionPrefix}/closeouts`, {
            project_id: project.id,
            version: project.version,
            plan_id: summary.plan.id,
            close_type: type,
            acceptance_ids: acceptances.map((item) => item.id),
            remaining,
            lessons,
            summary: description,
          });
        }}
      >
        <fieldset disabled={disabled || !summary.plan}>
          <label>
            结项方式
            <select value={type} onChange={(e) => setType(e.target.value)}>
              <option value="complete">完成结项</option>
              <option value="handover">保留剩余事项交接</option>
            </select>
          </label>
          <AcceptancePicker
            value={acceptance}
            onChange={setAcceptance}
            required={false}
          />
          <button
            type="button"
            className="ent-button"
            disabled={
              !acceptance ||
              acceptances.some((item) => item.id === acceptance.id)
            }
            onClick={() => {
              if (acceptance) setAcceptances((items) => [...items, acceptance]);
              setAcceptance(null);
            }}
          >
            加入实际验收成果
          </button>
          {acceptances.map((item) => (
            <p key={item.id}>
              交付 {item.deliverable_id} · 验收 {item.id}{" "}
              <button
                type="button"
                className="ent-button"
                onClick={() =>
                  setAcceptances((items) =>
                    items.filter((other) => other.id !== item.id),
                  )
                }
              >
                移除该成果
              </button>
            </p>
          ))}
          <div className="execution-buttons">
            <button
              type="button"
              className="ent-button"
              onClick={() =>
                setRemaining((items) => [
                  ...items,
                  {
                    kind: "work",
                    id: "",
                    assignee_id: "",
                    description: "",
                    due_date: "",
                  },
                ])
              }
            >
              添加剩余事项
            </button>
          </div>
          {remaining.map((item, index) => (
            <article className="execution-package" key={index}>
              <label>
                待接收的实际事项
                <select
                  required
                  value={`${item.kind}:${item.id}`}
                  onChange={(e) => {
                    const candidate = candidates.find(
                      (other) => `${other.kind}:${other.id}` === e.target.value,
                    );
                    if (candidate)
                      update(index, { kind: candidate.kind, id: candidate.id });
                  }}
                >
                  <option value="work:">选择未完工作或未解决事项</option>
                  {candidates.map((candidate) => (
                    <option
                      key={candidate.id}
                      value={`${candidate.kind}:${candidate.id}`}
                    >
                      {candidate.kind === "work" ? "工作" : "风险/问题"} ·{" "}
                      {candidate.title}
                    </option>
                  ))}
                </select>
              </label>
              <MemberSelect
                members={members}
                label="剩余事项接收人"
                value={item.assignee_id}
                onChange={(value) => update(index, { assignee_id: value })}
              />
              <label>
                接收后期限
                <input
                  required
                  type="date"
                  value={item.due_date}
                  onChange={(e) => update(index, { due_date: e.target.value })}
                />
              </label>
              <label>
                交接要求
                <textarea
                  required
                  value={item.description}
                  onChange={(e) =>
                    update(index, { description: e.target.value })
                  }
                />
              </label>
              <button
                type="button"
                className="ent-button"
                onClick={() =>
                  setRemaining((items) =>
                    items.filter((_, position) => position !== index),
                  )
                }
              >
                移除剩余事项
              </button>
            </article>
          ))}
          <label>
            实际成果与结项说明
            <textarea
              required
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </label>
          <label>
            复盘经验与改进
            <textarea
              required
              value={lessons}
              onChange={(e) => setLessons(e.target.value)}
            />
          </label>
          <button className="ent-button">保存结项审批草稿</button>
        </fieldset>
      </form>
    </details>
  );
}
function CloseoutCard({
  item,
  project,
  disabled,
  send,
  onOpenRecord,
  onError,
}: Props & { item: ExecutionCloseout }) {
  const [evidence, setEvidence] = useState("");
  const sourceId = item.source_record_id || item.id;
  function act(action: string, itemId?: string) {
    if (!item.source_record_version) {
      onError("结项来源版本未知，请先刷新当前执行事实。");
      return;
    }
    send(
      action,
      `${executionPrefix}/closeouts/${encodeURIComponent(sourceId)}/${action === "close" ? "close" : "accept"}`,
      {
        version: item.source_record_version,
        ...(action === "close" ? { project_version: project.version } : {}),
        ...(itemId ? { item_id: itemId } : {}),
        evidence,
      },
    );
  }
  return (
    <article className="execution-package">
      <h4>
        结项来源 ·{" "}
        {workStateLabels[
          item.effective_state || item.state || item.status || ""
        ] ||
          item.effective_state ||
          item.status ||
          item.state ||
          "待应用"}
      </h4>
      <p>{item.summary}</p>
      {item.resolution && (typeof item.resolution === "string" ? <p className="ent-note">{item.resolution}</p> : <div className="ent-note"><p>此旧结项归档已被批准复核替代；原冻结成果与原依据记录保留。</p><p>{item.resolution.reason}</p><button type="button" className="ent-button" onClick={() => onOpenRecord(item.resolution && typeof item.resolution !== "string" ? item.resolution.source_record_id : sourceId)}>查看替代它的批准复核来源</button></div>)}
      <p>经验：{item.lessons}</p>
      {!!item.acceptance_ids?.length && (
        <p>有效验收依据：{item.acceptance_ids.join("、")}</p>
      )}
      {item.facts && (
        <details>
          <summary>冻结的实际成果与执行记录</summary>
          {item.facts.works?.map((work) => (
            <article key={work.id} className="execution-package">
              <strong>
                {work.title} · {workStateLabels[work.state] || work.state}
              </strong>
              <p>{work.evidence}</p>
              <button
                type="button"
                className="ent-button"
                onClick={() =>
                  onOpenRecord(
                    work.actual_deliverable_id || work.deliverable_id,
                  )
                }
              >
                查看对应实际交付
              </button>
              {work.actual_material_id && (
                <p>
                  固定材料 {work.actual_material_id} ·{" "}
                  {work.material_bytes ?? "未知"} 字节
                  <br />
                  SHA-256：<code>{work.material_sha256 || "未知"}</code>
                </p>
              )}
            </article>
          ))}
          {item.facts.issues?.map((issue) => (
            <p key={issue.id}>
              {issue.title} · {workStateLabels[issue.state] || issue.state}
            </p>
          ))}
        </details>
      )}
      {item.basis_valid === false && (
        <p className="ent-error">
          实际成果或执行依据需要重新复核：{item.review_reason}
        </p>
      )}
      <button
        type="button"
        className="ent-button"
        onClick={() => onOpenRecord(sourceId)}
      >
        查看结项批准来源
      </button>
      {item.remaining?.map((remaining) => (
        <p key={remaining.id}>
          {remaining.description} · 接收人 {remaining.assignee_id} ·{" "}
          {remaining.accepted ||
          remaining.accepted_at ||
          ["accepted", "completed"].includes(remaining.state || "")
            ? "已确认接收"
            : "待接收人确认"}
          {remaining.actions?.accept && (
            <button
              type="button"
              disabled={disabled || !evidence.trim()}
              className="ent-button"
              onClick={() => void act("handoff_accept", remaining.id)}
            >
              确认接收此事项
            </button>
          )}
        </p>
      ))}
      {(item.actions?.close ||
        item.remaining?.some((remaining) => remaining.actions?.accept)) && (
        <label>
          接收或结项依据
          <textarea
            value={evidence}
            onChange={(e) => setEvidence(e.target.value)}
          />
        </label>
      )}
      {item.actions?.close && (
        <button
          type="button"
          className="ent-button"
          disabled={disabled || !evidence.trim()}
          onClick={() => void act("close")}
        >
          应用批准结项并冻结归档
        </button>
      )}
    </article>
  );
}
function HandoffCard({
  item,
  disabled,
  send,
  onOpenRecord,
}: Props & {
  item: NonNullable<ExecutionSummary["governance"]>["handoffs"][number];
}) {
  const [evidence, setEvidence] = useState("");
  const [resultSource, setResultSource] = useState<BusinessRecord | null>(null);
  const [materials, setMaterials] = useState<BusinessMaterial[]>([]);
  const [materialId, setMaterialId] = useState("");
  const [materialError, setMaterialError] = useState("");
  const sourceId = resultSource?.id || item.default_source_id;
  useEffect(() => {
    let active = true;
    setMaterials([]);
    setMaterialId("");
    setMaterialError("");
    if (!sourceId || item.item_kind !== "work") return;
    enterprise<BusinessMaterial[]>(
      `/records/${encodeURIComponent(sourceId)}/materials`,
    )
      .then((next) => {
        if (active) setMaterials(next.filter((file) => file.bytes > 0));
      })
      .catch((cause) => {
        if (active) setMaterialError(cause.message);
      });
    return () => {
      active = false;
    };
  }, [sourceId, resultSource?.version, item.version, item.item_kind]);
  return (
    <article className="execution-package">
      <h4>接收事项 · {item.title || item.description}</h4>
      <p>
        {workStateLabels[item.resolution?.state || item.effective_state || item.state] || item.state} · 到期 {item.due_date}
      </p>
      {item.resolution && <div className="ent-note"><p>原交接状态：{workStateLabels[item.state] || item.state} · 本次批准处置：{{ preserve: "保留已完成的真实交接", transfer: "转交新事项", issue: "转交真实问题", cancel: "明确取消原事项" }[item.resolution.disposition?.action || ""] || "已被批准复核替代"}</p><p>{item.resolution.disposition?.reason}</p><button type="button" className="ent-button" onClick={() => onOpenRecord(item.resolution!.source_record_id)}>查看交接处置的批准来源</button></div>}
      {item.completion_evidence && <p>完成依据：{item.completion_evidence}</p>}
      {item.actual_deliverable_id && (
        <button
          type="button"
          className="ent-button"
          onClick={() => onOpenRecord(item.actual_deliverable_id!)}
        >
          查看接收后实际成果
        </button>
      )}
      {item.material_id && (
        <p>
          固定成果材料 {item.material_id} · {item.material_bytes ?? "未知"} 字节
          <br />
          SHA-256：<code>{item.material_sha256 || "未知"}</code>
        </p>
      )}
      {item.actions?.complete && (
        <fieldset disabled={disabled}>
          <label>
            接收事项完成依据
            <textarea
              value={evidence}
              onChange={(e) => setEvidence(e.target.value)}
            />
          </label>
          {item.item_kind === "work" && (
            <>
              <RevenueRecordPicker
                objectKey="deliverable"
                referenceOnly
                label="接收事项实际成果版本（可选）"
                required={false}
                value={resultSource}
                onChange={setResultSource}
                refreshToken={item.version}
              />
              <label>
                接收事项实际成果材料
                <select
                  value={materialId}
                  onChange={(event) => setMaterialId(event.target.value)}
                >
                  <option value="">选择实际成果文件</option>
                  {materials.map((file) => (
                    <option key={file.id} value={file.id}>
                      {file.name} · {file.bytes} 字节
                    </option>
                  ))}
                </select>
              </label>
              {materialError && (
                <p className="ent-error">
                  实际成果文件无法读取：{materialError}
                </p>
              )}
            </>
          )}
          <button
            type="button"
            className="ent-button"
            disabled={
              !evidence.trim() || (item.item_kind === "work" && !materialId)
            }
            onClick={() =>
              send(
                "handoff_complete",
                `${executionPrefix}/handoffs/${encodeURIComponent(item.id)}/actions`,
                {
                  version: item.version,
                  action: "complete",
                  evidence,
                  ...(item.item_kind === "work"
                    ? {
                        material_id: materialId,
                        ...(resultSource
                          ? { result_record_id: resultSource.id }
                          : {}),
                      }
                    : {}),
                },
              )
            }
          >
            完成接收事项
          </button>
        </fieldset>
      )}
    </article>
  );
}
