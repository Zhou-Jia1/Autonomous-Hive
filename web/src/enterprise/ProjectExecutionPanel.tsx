import { useCallback, useEffect, useRef, useState } from "react";
import { enterprise } from "./api";
import type { BusinessRecord, Member, User } from "./api";
import { fullDomain, fullReadable } from "./revenue-model";
import { RevenueRecordPicker } from "./RevenuePicker";
import {
  DomainCommandStatus,
  makeDomainCommand,
  useDomainCommand,
} from "./domain-command";
import { ProjectExecutionPlanForm } from "./ProjectExecutionPlanForm";
import { ProjectExecutionCapacity } from "./ProjectExecutionCapacity";
import { ProjectExecutionWork } from "./ProjectExecutionWork";
import { ProjectExecutionGovernance } from "./ProjectExecutionGovernance";
import {
  executionPrefix,
  executionResultValid,
  workStateLabels,
} from "./project-execution-model";
import type { ExecutionSummary } from "./project-execution-model";
import "./project-execution.css";
type Props = {
  record: BusinessRecord;
  user: User;
  members: Member[];
  installed: boolean;
  onRecordChanged: (record: BusinessRecord) => void;
  onOpenRecord: (record: BusinessRecord) => void;
};
export function ProjectExecutionPanel(props: Props) {
  if (
    !["project", "project_plan", "project_change", "project_closeout"].includes(
      props.record.object_key,
    )
  )
    return null;
  return (
    <ExecutionDetail
      key={`${props.user.tenant_id}:${props.user.user_id}:${props.record.id}`}
      {...props}
    />
  );
}
function ExecutionDetail({
  record,
  user,
  members,
  installed,
  onRecordChanged,
  onOpenRecord,
}: Props) {
  const [current, setCurrent] = useState(record),
    [summary, setSummary] = useState<ExecutionSummary | null>(null),
    [project, setProject] = useState<BusinessRecord | null>(
      record.object_key === "project" ? record : null,
    ),
    [planSource, setPlanSource] = useState<BusinessRecord | null>(null),
    [changeSource, setChangeSource] = useState<BusinessRecord | null>(null),
    [filter, setFilter] = useState("all"),
    [loading, setLoading] = useState(false);
  const sequence = useRef(0);
  const navigation = useRef(0);
  const active = useRef(true);
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
      navigation.current++;
    };
  }, []);
  const callbacks = useRef({ onRecordChanged, onOpenRecord });
  callbacks.current = { onRecordChanged, onOpenRecord };
  const load = useCallback(async () => {
    if (!active.current) return;
    const request = ++sequence.current;
    setLoading(true);
    setSummary(null);
    try {
      const [next, facts] = await Promise.all([
        enterprise<BusinessRecord>(`/records/${encodeURIComponent(record.id)}`),
        enterprise<ExecutionSummary>(
          `${executionPrefix}/summary?record_id=${encodeURIComponent(record.id)}`,
        ),
      ]);
      const parent =
        next.object_key === "project"
          ? next
          : await enterprise<BusinessRecord>(
              `/records/${encodeURIComponent(facts.project_id)}`,
            );
      if (!active.current || request !== sequence.current) return;
      setCurrent(next);
      setProject(parent);
      setSummary(facts);
      if (next.version !== record.version)
        callbacks.current.onRecordChanged(next);
    } catch (cause) {
      if (!active.current || request !== sequence.current) return;
      setSummary(null);
      setProject(null);
      setPlanSource(null);
      setChangeSource(null);
      throw cause;
    } finally {
      if (request === sequence.current) setLoading(false);
    }
  }, [record.id, record.version]);
  const command = useDomainCommand(
    user,
    "project-execution",
    record.id,
    executionPrefix,
    load,
    (result) => {
      if (
        result &&
        typeof result === "object" &&
        "id" in result &&
        "object_key" in result
      ) {
        const next = result as BusinessRecord;
        if (next.id !== record.id) void open(next.id);
      }
    },
    project?.id,
    executionResultValid,
  );
  useEffect(() => {
    if (installed)
      void load().catch((cause) => command.setError(cause.message));
    return () => {
      sequence.current++;
    };
  }, [load, installed]);
  async function open(id: string) {
    const request = ++navigation.current;
    try {
      const next = await enterprise<BusinessRecord>(
        `/records/${encodeURIComponent(id)}`,
      );
      if (active.current && request === navigation.current)
        callbacks.current.onOpenRecord(next);
    } catch (cause) {
      if (active.current && request === navigation.current)
        command.setError((cause as Error).message);
    }
  }
  async function send(
    action: string,
    path: string,
    body: Record<string, unknown>,
  ) {
    const result = await command.execute(
      makeDomainCommand(executionPrefix, record.id, action, path, body),
    );
    if (result && typeof result === "object" && "record" in result) {
      const next = (result as { record: BusinessRecord }).record;
      if (active.current && next?.id && next.id !== record.id)
        void open(next.id);
    }
  }
  const manage =
    current.object_key === "project" &&
    !!project &&
    fullDomain(project) &&
    project.status === "approved" &&
    !project.active_process_id &&
    summary?.actions?.create_plan !== false &&
    summary?.head?.state !== "closed";
  const disabled = loading || command.busy || !!command.pending || !summary;
  const visible =
    summary?.work_items.filter(
      (item) => filter === "all" || item.state === filter,
    ) || [];
  return (
    <section className="ent-panel execution-panel">
      <h2>项目工作包、排期与结项交接</h2>
      <DomainCommandStatus command={command} />
      {!installed ? (
        <p className="ent-note">
          请先到“业务应用”安装“项目执行与交接”，再编制工作包与结项来源。
        </p>
      ) : !fullReadable(current) ? (
        <p className="ent-note">读取权限不足，执行与容量事实未知。</p>
      ) : (
        <>
          {loading && <p>正在重新读取执行事实…</p>}
          <button
            type="button"
            className="ent-button"
            disabled={loading || command.busy}
            onClick={() =>
              void load().catch((cause) => command.setError(cause.message))
            }
          >
            刷新执行与权限
          </button>
          {summary && project && (
            <>
              {current.object_key !== "project" && (
                <div className="ent-note">
                  <p>
                    执行、费用及交接统一在关联项目处理。来源批准后仍须回到项目显式发布或应用。
                  </p>
                  <button
                    type="button"
                    className="ent-button"
                    onClick={() => onOpenRecord(project)}
                  >
                    前往项目：{project.title}
                  </button>
                </div>
              )}
              <p>
                执行状态：
                {summary.head
                  ? workStateLabels[summary.head.state] || summary.head.state
                  : "尚未发布计划"}{" "}
                · 当前计划：{summary.plan?.title || "—"}
              </p>
              <div className="execution-metrics">
                {[
                  ["work_items", "工作包"],
                  ["completed", "工作完成"],
                  ["in_progress", "进行中"],
                  ["pending", "待开始"],
                  ["cancelled", "已取消"],
                ].map(([key, label]) => (
                  <p key={key}>
                    {label}：
                    {summary.totals_visibility === "full"
                      ? (summary.totals[key] ?? "未知")
                      : "未知"}
                  </p>
                ))}
              </div>
              {summary.totals_visibility === "restricted" && (
                <p className="ent-note">
                  部分来源无权读取，进度与汇总保持未知。
                </p>
              )}
              {summary.plan && (
                <p className="ent-muted">
                  批准范围：{summary.plan.scope_statement} · 时区{" "}
                  {summary.plan.timezone}{" "}
                  <button
                    type="button"
                    className="ent-button"
                    onClick={() => void open(summary.plan!.source_record_id)}
                  >
                    查看当前计划批准来源
                  </button>
                </p>
              )}
              {summary.plans.length > 1 && <details><summary>原计划与新计划分别追溯</summary>{summary.plans.map((plan) => <article className="execution-package" key={plan.id}><h4>{plan.id === summary.plan?.id ? "当前执行计划" : "历史执行计划"} · {plan.title}</h4><p>{plan.scope_statement}</p>{plan.packages.map((pack) => <p key={pack.key}>{pack.title} · {pack.start_date} 至 {pack.end_date} · 每日 {pack.daily_hours} 小时 · 交付 {pack.deliverable_id}</p>)}<button type="button" className="ent-button" onClick={() => void open(plan.source_record_id)}>查看此计划的批准来源</button></article>)}</details>}
              {manage && (
                <>
                  <ProjectExecutionPlanForm
                    project={project}
                    members={members}
                    plan={summary.plan}
                    disabled={disabled}
                    onError={command.setError}
                    onSubmit={(body) =>
                      void send("create_plan", `${executionPrefix}/plans`, body)
                    }
                  />
                  <details>
                    <summary>发布已批准的工作包计划</summary>
                    <form
                      onSubmit={(event) => {
                        event.preventDefault();
                        if (!planSource) return;
                        void send(
                          "publish",
                          `${executionPrefix}/plans/${encodeURIComponent(planSource.id)}/publish`,
                          {
                            version: planSource.version,
                            project_version: project.version,
                            expected_plan_id: summary.plan?.id || null,
                            ...(changeSource
                              ? { change_id: changeSource.id }
                              : {}),
                          },
                        );
                      }}
                    >
                      <fieldset disabled={disabled}>
                        <RevenueRecordPicker
                          objectKey="project_plan"
                          label="待发布计划"
                          value={planSource}
                          refreshToken={summary}
                          onChange={setPlanSource}
                        />
                        {summary.plan && (
                          <RevenueRecordPicker
                            objectKey="project_change"
                            label="批准项目变更"
                            value={changeSource}
                            refreshToken={summary}
                            onChange={setChangeSource}
                          />
                        )}
                        <p className="ent-muted">
                          发布重新校验真实交付、依赖、成员容量、批准变更及当前项目版本；有冲突时保留现有执行头。
                        </p>
                        <button
                          className="ent-button"
                          disabled={
                            !planSource || (!!summary.plan && !changeSource)
                          }
                        >
                          发布批准计划并生效
                        </button>
                      </fieldset>
                    </form>
                  </details>
                </>
              )}
              {current.object_key === "project" && (
                <ProjectExecutionCapacity
                  members={members}
                  user={user}
                  disabled={disabled}
                  refreshToken={summary}
                  onError={command.setError}
                  onSubmit={(body) =>
                    void send("capacity", `${executionPrefix}/capacity`, body)
                  }
                  onOpenRecord={(id) => void open(id)}
                />
              )}
              <h3>当前工作包与依赖</h3>
              <label>
                筛选工作状态
                <select
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                >
                  <option value="all">全部工作包</option>
                  {[
                    "pending",
                    "in_progress",
                    "completed",
                    "cancelled",
                    "invalidated",
                  ].map((value) => (
                    <option value={value} key={value}>
                      {workStateLabels[value]}
                    </option>
                  ))}
                </select>
              </label>
              {visible.length ? (
                visible.map((work) => (
                  <ProjectExecutionWork
                    key={`${summary.plan?.id}:${work.id}`}
                    work={
                      current.object_key === "project"
                        ? work
                        : { ...work, actions: {} }
                    }
                    all={summary.work_items}
                    members={members}
                    disabled={disabled}
                    onAction={(id, body) =>
                      void send(
                        "work",
                        `${executionPrefix}/work-items/${encodeURIComponent(id)}/actions`,
                        body,
                      )
                    }
                    onOpenRecord={(id) => void open(id)}
                  />
                ))
              ) : (
                <p className="ent-muted">当前筛选无可读取工作包。</p>
              )}
              {current.object_key === "project" && (
                <ProjectExecutionGovernance
                  project={project}
                  summary={summary}
                  user={user}
                  members={members}
                  manage={!!manage}
                  disabled={disabled}
                  send={(action, path, body) => void send(action, path, body)}
                  onError={command.setError}
                  onOpenRecord={(id) => void open(id)}
                />
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
