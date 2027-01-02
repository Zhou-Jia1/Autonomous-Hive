import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  Activity,
  ArrowDownToLine,
  ArrowLeft,
  ArrowUpRight,
  Check,
  Circle,
  Command,
  FileCheck2,
  GitBranch,
  Hexagon,
  Pause,
  Play,
  Search,
  Settings2,
  Workflow,
} from "lucide-react";
import { api, post, date, number, finishTaskInputs, ApiRequestError } from "../api";
import type { Entity } from "../api";
import { modes } from "../config";
import { Badge, Empty, Modal } from "../components/ui";
import { ToolAccessSummary } from "../components/ToolAccess";
import { TaskInputs } from "../components/TaskInputs";
import { CitedOutput, WorkspacePanel } from "../components/WorkspacePanel";
import { mergeEvents, EventList } from "../components/events";
import { TaskReport, reportUrl } from "../report/TaskReport";
import type { ReportTask } from "../report/model";
import { beginLegacyControl, createLegacyTaskReadGate, finishLegacyControl, legacyControlMetadata, legacyReadDenied, pendingLegacyControls, readableLegacyTask } from "./legacy-task-read-state";
import type { LegacyControlAttempt, LegacyTaskReadGate, LegacyTaskReadToken } from "./legacy-task-read-state";

export function TaskList({
  tasks,
  select,
  searchable = false,
}: {
  tasks: Entity[];
  select: (id: string) => void;
  searchable?: boolean;
}) {
  const [search, setSearch] = useState("");
  const filtered = tasks.filter((task) =>
    task.title.toLowerCase().includes(search.toLowerCase()),
  );
  return (
    <>
      <div className="button-group" style={{marginBottom:12}}><a className="secondary" href={reportUrl()} target="_blank" rel="noopener"><FileCheck2 size={16}/>报告中心</a></div>
      {searchable && (
        <div className="search">
          <Search size={16} />
          <input
            aria-label="搜索任务"
            placeholder="搜索任务…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
      )}
      {!filtered.length ? (
        <Empty>创建一个任务，描述你希望达到的结果。</Empty>
      ) : (
        <div className="task-table">
          <div className="table-header">
            <span>任务</span>
            <span>状态</span>
            <span>模式</span>
            <span>更新时间</span>
          </div>
          {filtered.map((task) => (
            <button
              className="task-row"
              key={task.id}
              onClick={() => select(task.id)}
            >
              <div className="task-title">
                <span className="task-icon">
                  <Hexagon size={18} />
                </span>
                <div>
                  <strong>{task.title}</strong>
                  <small>{task.last_summary || task.goal}</small>
                </div>
              </div>
              <Badge
                value={task.status}
                reason={task.cancellation_kind || task.blocked_reason}
              />
              <span className="mode-label">
                {modes[task.mode as keyof typeof modes]}
              </span>
              <span className="muted">{date(task.updated_at)}</span>
            </button>
          ))}
        </div>
      )}
    </>
  );
}

export function CreateTask({
  close,
  done,
}: {
  close: () => void;
  done: (task: Entity) => void;
}) {
  const [providers, setProviders] = useState<Entity[]>([]);
  const [grants, setGrants] = useState<Entity[]>([]);
  const [workflows, setWorkflows] = useState<Entity[]>([]);
  const [knowledge, setKnowledge] = useState<Entity[]>([]);
  const [files, setFiles] = useState<File[]>([]);
  const [knowledgeSources, setKnowledgeSources] = useState<string[] | null>(
    null,
  );
  const [grantId, setGrantId] = useState("");
  const [mode, setMode] = useState("hybrid");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    Promise.all([
      api<Entity[]>("/providers"),
      api<Entity[]>("/grants"),
      api<Entity[]>("/workflows"),
      api<Entity[]>("/knowledge/sources"),
    ])
      .then(([p, g, w, knowledge]) => {
        setProviders(p);
        setGrants(
          g.filter(
            (item) =>
              !item.revoked &&
              (!item.expires_at || item.expires_at > Date.now() / 1000),
          ),
        );
        setWorkflows(w);
        setKnowledge(knowledge);
      })
      .catch((error) => setError(error.message));
  }, []);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    const form = Object.fromEntries(new FormData(event.currentTarget));
    const body = {
      ...form,
      mode,
      token_budget: form.token_budget === "" ? null : Number(form.token_budget),
      max_steps: Number(form.max_steps),
      acceptance: String(form.acceptance).split("\n").filter(Boolean),
      workflow_id: form.workflow_id || null,
      provider_id: form.provider_id === "auto" ? null : form.provider_id,
      knowledge_source_ids: knowledgeSources,
      start_paused: files.length > 0,
    };
    try {
      done(await finishTaskInputs(await post("/tasks", body), files));
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal title="交给蜂巢一个目标" close={close} busy={busy}>
      <form onSubmit={submit} aria-busy={busy}>
        <label>
          任务名称
          <input
            name="title"
            placeholder="这次希望完成什么？"
            required
            maxLength={200}
            autoFocus
          />
        </label>
        <label>
          目标与背景
          <textarea
            name="goal"
            rows={4}
            required
            placeholder="描述期望结果、已有材料和需要注意的条件。"
          />
        </label>
        <label>执行模式</label>
        <div className="mode-picker">
          {Object.entries(modes).map(([key, label]) => (
            <button
              type="button"
              key={key}
              className={mode === key ? "active" : ""}
              onClick={() => setMode(key)}
            >
              {key === "orchestrated" ? (
                <Workflow size={17} />
              ) : key === "hive" ? (
                <Hexagon size={17} />
              ) : (
                <GitBranch size={17} />
              )}
              {label}
            </button>
          ))}
        </div>
        <div className="form-grid">
          <label>
            模型服务
            <select name="provider_id" required defaultValue="auto">
              <option value="auto">自动选择可用模型</option>
              {providers
                .filter((item) => item.enabled !== false)
                .map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name} · {item.model}
                  </option>
                ))}
            </select>
          </label>
          <label>
            长期授权
            <select
              name="grant_id"
              required
              value={grantId}
              onChange={(event) => setGrantId(event.target.value)}
            >
              <option value="">选择执行授权</option>
              {grants.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>
        </div>
        {grantId && (
          <ToolAccessSummary
            tools={grants.find((grant) => grant.id === grantId)?.tools || []}
          />
        )}
        <label>
          复用流程
          <select name="workflow_id">
            <option value="">根据目标形成执行方法</option>
            {workflows.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          验收条件 <small>每行一项</small>
          <textarea
            name="acceptance"
            rows={2}
            placeholder="交付物应满足哪些可验证条件？"
          />
        </label>
        <div className="form-grid">
          <label>
            Token 预算
            <input
              name="token_budget"
              type="number"
              min={100}
              max={100000000}
              placeholder="不限额"
            />
            <span className="field-hint">留空表示不设 Token 上限。</span>
          </label>
          <label>
            模型调用预算（含子任务）
            <input
              name="max_steps"
              type="number"
              min={1}
              max={100000}
              defaultValue={60}
              required
            />
          </label>
        </div>
        <TaskInputs
          files={files}
          setFiles={setFiles}
          sources={knowledge}
          selected={knowledgeSources}
          setSelected={setKnowledgeSources}
        />
        <label>
          可见范围
          <select name="scope">
            <option value="private">仅自己</option>
            <option value="team">团队共享</option>
          </select>
        </label>
        {(!providers.length || !grants.length) && (
          <p className="notice">请先在模型连接和长期授权中完成配置。</p>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button
          className="primary"
          disabled={busy || !providers.length || !grants.length}
        >
          {busy ? "正在创建…" : "开始执行"}
          <ArrowUpRight size={16} />
        </button>
      </form>
    </Modal>
  );
}

export function TaskDetail({
  owner,
  id,
  revision,
  tasks,
  back,
  refresh,
  select,
  observe,
  onReadDenied,
  onReadAllowed,
}: {
  owner: string;
  id: string;
  revision: number;
  tasks: Entity[];
  back: () => void;
  refresh: () => void;
  select: (id: string) => void;
  observe: (id: string) => void;
  onReadDenied?: (rootId: string) => void;
  onReadAllowed?: (rootId: string) => void;
}) {
  const scope = JSON.stringify([owner,id]);
  const currentScope = useRef(scope); currentScope.current = scope;
  const [frame, setFrame] = useState<{ scope: string; generation: number; task: Entity; events: Entity[] } | null>(null);
  const [controlFrame,setControlFrame] = useState<{ scope: string; value: Entity } | null>(null);
  const [errorFrame,setErrorFrame] = useState<{ scope: string; text: string } | null>(null);
  const error = errorFrame?.scope === scope ? errorFrame.text : "";
  const setError = (text: string) => setErrorFrame(text ? { scope, text } : null);
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [controls,setControls] = useState<LegacyControlAttempt[]>([]);
  const [,updateAttempts] = useState(0);
  const [feedbackBusy, setFeedbackBusy] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsSaved, setSettingsSaved] = useState(false);
  const [templateSaved, setTemplateSaved] = useState(false);
  const [readRevision,setReadRevision] = useState(0);
  const [reading,setReading] = useState(false);
  const eventCursor = useRef(0);
  const rootRead=useRef<LegacyTaskReadToken | null>(null);
  const deniedCallback=useRef(onReadDenied);deniedCallback.current=onReadDenied;
  const allowedCallback=useRef(onReadAllowed);allowedCallback.current=onReadAllowed;
  const hostRoot=useRef({scope,identifier:id});
  const gates = useRef<{ scope: string; gate: LegacyTaskReadGate; clear: (cause: unknown) => void } | null>(null);
  if (gates.current?.scope !== scope) {
    gates.current?.gate.invalidate(); eventCursor.current = 0;
    hostRoot.current={scope,identifier:id};
    const clear=(cause:unknown) => {
      if (currentScope.current !== scope) return;
      eventCursor.current = 0; setFrame(null);setControlFrame(null);setSettingsOpen(false); setFeedback("");
      setError((cause as Error).message || "当前任务资料不可读取，旧正文已隐藏。");
      deniedCallback.current?.(hostRoot.current.scope === scope ? hostRoot.current.identifier : id);
    };
    gates.current = { scope, gate: createLegacyTaskReadGate(clear),clear };
  }
  const gate = gates.current.gate;
  const task = frame?.scope === scope && frame.generation === gate.generation ? frame.task : null;
  const events = task ? frame!.events : [];
  const controlValue = controlFrame?.scope === scope ? controlFrame.value : null;
  const activeControls = controls.filter(value => value.owner === owner && value.taskId === id);
  const pendingControls = pendingLegacyControls(owner,id);
  const readAgain = () => setReadRevision(value => value + 1);
  useEffect(() => {
    return () => gate.invalidate();
  },[gate]);
  useEffect(() => {
    setFeedback(""); setSettingsOpen(false); setSettingsSaved(false); setTemplateSaved(false);
    setBusy(false); setFeedbackBusy(false);
  },[scope]);
  useEffect(() => {
    const token = gate.begin("task"); rootRead.current=token;setReading(true);
    gate.watch(token,Promise.all([
      api(`/tasks/${encodeURIComponent(id)}`,{signal:token.signal}),
      api<Entity[]>(
        `/events?task_id=${encodeURIComponent(id)}&after=${eventCursor.current}`,
        {signal:token.signal},
      ),
    ]),{rootMissing:true})
      .then(([value, incoming]) => {
        if (!token.isCurrent() || currentScope.current !== scope) return;
        const task = readableLegacyTask(value,id);
        if (!Array.isArray(incoming)||incoming.some(value=>!value||typeof value !== "object"||!Number.isFinite(Number(value.id)))) throw new ApiRequestError("任务运行记录返回格式不完整。",200);
        hostRoot.current={scope,identifier:typeof task.root_id === "string" && task.root_id.trim() ? task.root_id : id};
        setFrame(previous => token.isCurrent() && currentScope.current === scope ? {scope,generation:token.generation,task,
          events:mergeEvents(previous?.scope === scope && previous.generation === token.generation ? previous.events : [],incoming)} : previous);
        setControlFrame({scope,value:legacyControlMetadata(task,id)});setError("");
        eventCursor.current = Math.max(
          eventCursor.current,
          ...incoming.map((event) => Number(event.id)),
        );
        if(token.isCurrent() && currentScope.current === scope)allowedCallback.current?.(hostRoot.current.identifier);
      })
      .catch((cause) => {
        if (!token.isCurrent() || currentScope.current !== scope) return;
        if(legacyReadDenied(cause,true)){gate.invalidate();gates.current?.clear(cause);}
        else setError((cause as Error).message);
      })
      .finally(() => {
        if (currentScope.current === scope && rootRead.current === token) setReading(false);
        token.finish();
      });
    return () => {
      // Abort only this readonly generation. Control attempts have their own lifetime.
      token.cancel();
    };
  }, [scope, gate, id, revision, readRevision]);
  async function control(action: string, mode?: string) {
    if (
      action === "cancel" &&
      !window.confirm(task ? `取消任务「${task.title}」？执行将停止。` : "取消此任务？执行将停止。")
    )
      return;
    const generation = gate.generation;
    const attempt = beginLegacyControl(owner,id,{action,...(mode ? {mode} : {})});
    setControls(previous=>[...previous,attempt]);updateAttempts(value=>value+1);
    setError("");
    try {
      const result = await api(`/tasks/${encodeURIComponent(id)}/control`, {method:"POST",body:attempt.body});
      const metadata = legacyControlMetadata(result,id);
      finishLegacyControl(attempt);
      if (currentScope.current !== scope) return;
      setControlFrame(previous=>previous?.scope === scope && previous.value.version > metadata.version ? previous : {scope,value:metadata});
      if (task && gate.generation === generation) {
        // A control acknowledgement is not authority to retain/restore business bytes.
        gate.invalidate();eventCursor.current=0;setFrame(null);setSettingsOpen(false);
        readAgain();refresh();
      }
    } catch (cause) {
      // A lost/postcommit response is unknown, not a failed task. Keep its original body.
      if (cause && typeof cause === "object" && "status" in cause && [400,422].includes(Number(cause.status))) finishLegacyControl(attempt);
      if (currentScope.current === scope) { setError((cause as Error).message); if (task && gate.generation === generation) readAgain(); }
    } finally {
      setControls(previous=>previous.filter(value=>value.serial !== attempt.serial));
      updateAttempts(value=>value+1);
    }
  }
  const attemptNotice = pendingControls.length > 0 && <p className="notice" role="status">有 {pendingControls.length} 个控制请求正在提交或等待核对。系统保留原请求，不会因读取失败自动重发；暂停和取消仍可单独办理。</p>;
  const stopButtons = <><button className="secondary" disabled={busy || feedbackBusy || activeControls.some(value=>value.action === "pause")} onClick={()=>void control("pause")}>暂停任务</button><button className="secondary danger" disabled={busy || feedbackBusy || activeControls.some(value=>value.action === "cancel")} onClick={()=>void control("cancel")}>取消任务</button></>;
  if (!task) return <section aria-label="当前任务读取状态"><button className="text-button back" onClick={back}><ArrowLeft size={15}/>返回任务</button><h1>任务资料</h1><p role={error ? "alert" : "status"}>{error || "正在读取任务…"}</p><p>当前没有可展示的任务正文。读取被拒绝不代表任务执行失败；本人仍可发出暂停或取消。</p>{controlValue && <p>最近核对的控制状态：<Badge value={controlValue.status}/></p>}{attemptNotice}<div className="button-group"><button className="secondary" onClick={readAgain} disabled={reading}>核对读取权限</button>{stopButtons}</div></section>;
  const terminal = ["completed", "cancelled", "failed"].includes(task.status);
  const currentChildren: Entity[] =
    task.current_children ??
    (task.children || []).filter(
      (child: Entity) =>
        (child.parent_goal_version ?? 1) === (task.goal_version ?? 1),
    );
  const historicalChildren: Entity[] =
    task.historical_children ??
    (task.children || []).filter(
      (child: Entity) =>
        (child.parent_goal_version ?? 1) !== (task.goal_version ?? 1),
    );
  return (
    <>
      <button className="text-button back" onClick={back}>
        <ArrowLeft size={15} />
        返回任务
      </button>
      <div className="page-heading">
        <div>
          <div className="detail-meta">
            <Badge
              value={task.status}
              reason={task.cancellation_kind || task.blocked_reason}
            />
            <span>{task.scope === "private" ? "私有任务" : "团队任务"}</span>
            <span>优先级 {task.priority ?? 0}</span>
            <span>策略 v{task.policy_version}</span>
          </div>
          <h1>{task.title}</h1>
          <p>{task.goal}</p>
        </div>
        <div className="button-group">
          {task.mode === "colony" && <a className="secondary" href={reportUrl() + "?replay=" + encodeURIComponent(id)} target="_blank" rel="noopener"><Play size={16}/>任务复盘</a>}
          {task.artifacts?.length > 0 && <a className="primary" href={reportUrl(id)} target="_blank" rel="noopener"><FileCheck2 size={16}/>查看报告</a>}
          <button
            className="secondary"
            disabled={busy}
            onClick={async () => {
              const generation=gate.generation;
              setBusy(true);
              setError("");
              try {
                await post(`/tasks/${id}/template`, { name: task.title });
                if(currentScope.current !== scope || gate.generation !== generation)return;
                refresh();
                setSettingsSaved(false);
                setTemplateSaved(true);
              } catch (error) {
                if(currentScope.current === scope && gate.generation === generation)setError((error as Error).message);
              } finally {
                if(currentScope.current === scope)setBusy(false);
              }
            }}
          >
            保存为模板
          </button>
          <button className="secondary" onClick={() => observe(id)}>
            <GitBranch size={15} />
            查看蜂巢工作
          </button>
          <button
            className="secondary"
            disabled={busy || feedbackBusy}
            onClick={() => {
              setSettingsSaved(false);
              setSettingsOpen(true);
            }}
          >
            <Settings2 size={15} />
            任务设置
          </button>
          {!terminal && (
            <>
              <button
                className="secondary"
                disabled={busy || feedbackBusy || activeControls.some(value=>value.action === (task.status === "paused" || task.status === "blocked" ? "resume" : "pause")) || (["paused","blocked"].includes(task.status) && activeControls.length > 0)}
                onClick={() =>
                  control(
                    task.status === "paused" || task.status === "blocked"
                      ? "resume"
                      : "pause",
                  )
                }
              >
                {task.status === "paused" || task.status === "blocked" ? (
                  <Play size={15} />
                ) : (
                  <Pause size={15} />
                )}
                {busy || activeControls.length > 0
                  ? "处理中…"
                  : task.status === "paused" || task.status === "blocked"
                    ? "继续执行"
                    : "暂停"}
              </button>
              <button
                className="secondary danger"
                disabled={busy || feedbackBusy || activeControls.some(value=>value.action === "cancel")}
                onClick={() => control("cancel")}
              >
                取消任务
              </button>
            </>
          )}
        </div>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {reading && <p className="muted" role="status">正在核对当前任务资料…</p>}
      {attemptNotice}
      {settingsSaved && (
        <p className="success" role="status">
          任务设置已保存。
        </p>
      )}
      {templateSaved && (
        <p className="success" role="status">
          已保存为私有任务模板，可在左侧“任务模板”中编辑和复用。
        </p>
      )}
      {task.error && <p className="notice">{task.error}</p>}
      {task.status === "cancelled" &&
        task.cancellation_kind === "replanned" && (
          <div className="notice">
            <p>
              此分支已由新方案接替：{task.cancellation_reason}{" "}
              原有证据和执行记录仍可查阅。
            </p>
            {task.superseded_by?.task_id && (
              <button
                className="text-button"
                onClick={() => select(task.superseded_by.task_id)}
              >
                查看接替方案 · v{task.superseded_by.goal_version}
              </button>
            )}
          </div>
        )}
      {Array.isArray(task.available_tools) && (
        <ToolAccessSummary
          tools={task.available_tools.map((tool: Entity) => tool.name)}
        />
      )}
      <TaskReport task={task as ReportTask} />
      <div className="task-detail-grid">
        <section className="panel">
          <div className="section-heading">
            <h2>执行状态</h2>
            <span className="muted">{date(task.updated_at)}</span>
          </div>
          <div className="detail-stats">
            <div>
              <small>Token</small>
              <strong>
                {number(task.tokens_used)}{" "}
                <span>
                  /{" "}
                  {task.token_budget == null
                    ? "不限额"
                    : number(task.token_budget)}
                </span>
              </strong>
            </div>
            <div>
              <small>
                {task.parent_id ? "执行轮次" : "模型调用（含子任务）"}
              </small>
              <strong>
                {task.parent_id
                  ? task.step
                  : (task.total_steps_used ?? task.step)}{" "}
                <span>/ {task.max_steps}</span>
              </strong>
            </div>
            <div>
              <small>当前方案子任务</small>
              <strong>
                {currentChildren.length}
                <span> · 历史 {historicalChildren.length}</span>
              </strong>
            </div>
          </div>
          <div className="mode-strip">
            <span>执行策略</span>
            <div className="mode-picker">
              {Object.entries(modes).map(([value, label]) => (
                <button
                  key={value}
                  disabled={
                    terminal || busy || feedbackBusy || activeControls.length > 0 || task.mode === value || ((task.mode === "colony") !== (value === "colony"))
                  }
                  aria-pressed={task.mode === value}
                  className={task.mode === value ? "active" : ""}
                  onClick={() => control("mode", value)}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
          {task.pending_mode && (
            <p className="notice">
              将在下一个安全检查点切换为
              {modes[task.pending_mode as keyof typeof modes]}模式。
            </p>
          )}
          <div className="worker-map">
            <h3>当前执行方案 · v{task.goal_version ?? 1}</h3>
            {task.plan_revision && (
              <p className="field-hint">
                方案调整：{task.plan_revision.reason}
              </p>
            )}
            <div className="worker-root">
              <Hexagon size={20} />
              <span>{task.title}</span>
              <Badge
                value={task.status}
                reason={task.cancellation_kind || task.blocked_reason}
              />
            </div>
            {currentChildren.map((child: Entity) => (
              <button
                className="worker-child"
                key={child.id}
                onClick={() => select(child.id)}
              >
                <GitBranch size={16} />
                <span>{child.title}</span>
                <Badge
                  value={child.status}
                  reason={child.cancellation_kind || child.blocked_reason}
                />
              </button>
            ))}
            {!currentChildren.length && (
              <p className="muted">
                {terminal
                  ? "此版本没有派生子任务。"
                  : "当前由本工蜂直接执行，未派生子任务。"}
              </p>
            )}
            {(task.progress?.summary || task.last_summary) && (
              <p className="inspector-prose">
                最近进展：{task.progress?.summary || task.last_summary}
              </p>
            )}
            {task.progress?.next_step && (
              <p className="field-hint">下一步：{task.progress.next_step}</p>
            )}
            {!!historicalChildren.length && (
              <details className="worker-history">
                <summary>
                  历史方案（{historicalChildren.length} 个分支）
                </summary>
                <p className="field-hint">
                  以下分支属于先前版本，保留其证据与执行记录，供追溯。
                </p>
                {historicalChildren.map((child: Entity) => (
                  <button
                    className="worker-child"
                    key={child.id}
                    onClick={() => select(child.id)}
                  >
                    <GitBranch size={16} />
                    <span>
                      {child.title}
                      <small className="muted">
                        {" "}
                        · 方案 v{child.parent_goal_version ?? 1}
                      </small>
                    </span>
                    <Badge
                      value={child.status}
                      reason={child.cancellation_kind || child.blocked_reason}
                    />
                  </button>
                ))}
              </details>
            )}
          </div>
          {!!task.acceptance?.length && (
            <div className="acceptance">
              <h3>验收条件</h3>
              {task.acceptance.map((text: string, i: number) => (
                <p key={i}>
                  <Circle size={13} />
                  {text}
                </p>
              ))}
            </div>
          )}
        </section>
        <section className="panel">
          <div className="section-heading">
            <h2>运行记录</h2>
            <Activity size={17} />
          </div>
          <EventList events={events.slice(-15).reverse()} />
        </section>
      </div>
      <WorkspacePanel key={`${scope}:${frame!.generation}`} task={task} revision={revision} refresh={refresh} readGate={gate}/>
      <section className="panel artifacts">
        <div className="section-heading">
          <h2>产物与工具回执</h2>
          <span className="muted">{task.artifacts?.length || 0} 个产物</span>
        </div>
        {!task.artifacts?.length && !task.operations?.length ? (
          <Empty>通过验证的产物与工具执行回执将保存在这里。</Empty>
        ) : (
          <>
            {task.artifacts?.map((artifact: Entity) => (
              <article className="artifact" key={artifact.id}>
                <FileCheck2 size={20} />
                <div>
                  <h3>{artifact.summary}</h3>
                  <details><summary>查看原始结构化数据</summary><CitedOutput value={artifact.output} readGate={gate}/></details>
                  <small>
                    产物 ID <code>{artifact.id}</code> · {artifact.status === 'verified' ? '验证通过' : artifact.status === 'schema_validated' ? '待独立验证' : artifact.status === 'rejected' ? '未通过验证' : artifact.status} · 证据{" "}
                    {artifact.evidence?.length || 0} 项
                  </small>
                </div>
              </article>
            ))}
            {task.operations?.map((operation: Entity) => (
              <article className="operation" key={operation.id}>
                <Command size={16} />
                <strong>{operation.name}</strong>
                <Badge value={operation.status} />
                {operation.receipt?.pointer && (
                  <a
                    href={`/api/tasks/${id}/files/${operation.receipt.pointer}`}
                    download
                  >
                    <ArrowDownToLine size={15} />
                    原始回执
                  </a>
                )}
                <small>
                  {operation.error || operation.receipt?.summary?.slice(0, 180)}
                </small>
              </article>
            ))}
          </>
        )}
      </section>
      <form
        className="feedback"
        aria-label={terminal ? "创建后续任务" : "补充任务要求"}
        aria-busy={feedbackBusy}
        onSubmit={async (event) => {
          event.preventDefault();
          const generation=gate.generation;
          setFeedbackBusy(true);
          setError("");
          try {
            const result = await post(`/tasks/${id}/feedback`, {
              message: feedback.trim(),
            });
            if(currentScope.current !== scope || gate.generation !== generation)return;
            setFeedback("");
            refresh();
            if (result.id !== id) select(result.id);
          } catch (error) {
            if(currentScope.current === scope && gate.generation === generation)setError((error as Error).message);
          } finally {
            if(currentScope.current === scope)setFeedbackBusy(false);
          }
        }}
      >
        <input
          aria-label="补充要求"
          disabled={feedbackBusy}
          placeholder={
            terminal
              ? "基于当前成果发起后续任务…"
              : "补充材料、纠正方向或提出新的要求…"
          }
          value={feedback}
          onChange={(event) => setFeedback(event.target.value)}
          required
        />
        <button
          className="primary"
          disabled={feedbackBusy || busy || !feedback.trim()}
        >
          {feedbackBusy ? "发送中…" : terminal ? "创建后续任务" : "发送"}
          <ArrowUpRight size={16} />
        </button>
      </form>
      {!!tasks.length && <small className="muted task-detail-id">任务 {id}</small>}
      {settingsOpen && (
        <TaskSettings
          task={task}
          close={() => setSettingsOpen(false)}
          done={(result) => {
            if(currentScope.current !== scope || frame?.generation !== gate.generation)return;
            // Settings acknowledgements also need a new full GET before showing business data.
            void result;
            setSettingsOpen(false);
            setSettingsSaved(true);
            refresh();
          }}
        />
      )}
    </>
  );
}

function TaskSettings({
  task,
  close,
  done,
}: {
  task: Entity;
  close: () => void;
  done: (result: Entity) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const minimumTokens = Math.max(
    100,
    (task.tokens_used || 0) + (task.tokens_reserved || 0),
  );
  const minimumSteps = Math.max(1, task.step || 0, task.total_steps_used || 0);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    const form = Object.fromEntries(new FormData(event.currentTarget));
    const body = {
      priority: Number(form.priority),
      token_budget: form.token_budget === "" ? null : Number(form.token_budget),
      max_steps: Number(form.max_steps),
    };
    try {
      done(
        await api(`/tasks/${task.id}`, {
          method: "PATCH",
          body: JSON.stringify(body),
        }),
      );
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal title="任务设置" close={close} busy={busy}>
      {!task.parent_id && task.scope === "private" && <p><a href={`/enterprise#tool-bridge/${encodeURIComponent(task.id)}`}>配置业务范围与工蜂工具委托</a></p>}
      <form onSubmit={submit} aria-busy={busy}>
        <label>
          优先级
          <input
            name="priority"
            type="number"
            min={-10}
            max={10}
            step={1}
            defaultValue={task.priority ?? 0}
            required
          />
          <span className="field-hint">
            范围 -10 到 10，数值越大，等待执行时越优先。
          </span>
        </label>
        <label>
          Token 预算
          <input
            name="token_budget"
            type="number"
            min={minimumTokens}
            max={100000000}
            step={1}
            defaultValue={task.token_budget ?? ""}
            placeholder="不限额"
          />
          <span className="field-hint">
            已消耗 {number(task.tokens_used)}，已预留{" "}
            {number(task.tokens_reserved)}。留空表示不限额；填写限额时至少为{" "}
            {minimumTokens.toLocaleString("zh-CN")}。
          </span>
        </label>
        <label>
          模型调用预算
          <input
            name="max_steps"
            type="number"
            min={minimumSteps}
            max={100000}
            step={1}
            defaultValue={task.max_steps}
            required
          />
          <span className="field-hint">
            根任务预算覆盖自身与所有子任务的模型调用；预算至少为 {minimumSteps}
            ， 不能低于已执行次数。
          </span>
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button className="primary" disabled={busy}>
          {busy ? "正在保存…" : "保存设置"}
          <Check size={16} />
        </button>
      </form>
    </Modal>
  );
}
