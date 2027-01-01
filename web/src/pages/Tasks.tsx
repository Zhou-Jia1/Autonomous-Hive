import { countLabel } from '../count';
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
      <div className="button-group task-report-actions"><a className="secondary" href={reportUrl()} target="_blank" rel="noopener"><FileCheck2 size={16}/>Reports</a></div>
      {searchable && (
        <div className="search">
          <Search size={16} />
          <input
            aria-label="Search tasks"
            placeholder="Search tasks…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
      )}
      {!filtered.length ? (
        <Empty>Create a task and describe the result you want.</Empty>
      ) : (
        <div className="task-table">
          <div className="table-header">
            <span>Task</span>
            <span>Status</span>
            <span>Mode</span>
            <span>Updated</span>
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

function SpendLimit({task}: {task?: Entity}) {
  const budget = task?.cost_budget;
  if (task?.parent_id || task?.execution_engine || (!budget && task?.total_steps_used)) return null;
  return <div className="form-grid">
    <label>Run spend limit
      <input name="run_amount" type="text" inputMode="decimal" maxLength={28} required={!!budget}
        pattern="(?:0|[1-9][0-9]{0,11})(?:[.][0-9]{1,15})?" defaultValue={budget?.amount ?? ''} placeholder="Optional"/>
      <span className="field-hint">{budget ? 'Used ' + (task?.cost_used ?? '0') + ', held ' + (task?.cost_reserved ?? '0') + '.' :
        'Covers all workers and reviews at configured prices.'}</span>
    </label>
    <label>Currency
      <input name="run_currency" maxLength={3} pattern="[A-Za-z]{3}" required readOnly={!!budget} defaultValue={budget?.currency ?? 'USD'}/>
      <span className="field-hint">Unpriced models and other currencies are excluded when a limit is set.</span>
    </label>
  </div>;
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
    const {run_amount, run_currency, ...form} = Object.fromEntries(new FormData(event.currentTarget));
    const body = {
      ...form,
      mode,
      ...(run_amount ? {cost_budget:{amount:String(run_amount), currency:String(run_currency).toUpperCase()}} : {}),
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
    <Modal title="Give the colony a goal" close={close} busy={busy}>
      <form onSubmit={submit} aria-busy={busy}>
        <label>
          Task name
          <input
            name="title"
            placeholder="What would you like to accomplish?"
            required
            maxLength={200}
            autoFocus
          />
        </label>
        <label>
          Objective and context
          <textarea
            name="goal"
            rows={4}
            required
            placeholder="Describe the outcome, available materials and constraints."
          />
        </label>
        <label>Execution mode</label>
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
            Model provider
            <select name="provider_id" required defaultValue="auto">
              <option value="auto">Choose an available model</option>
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
            Grants
            <select
              name="grant_id"
              required
              value={grantId}
              onChange={(event) => setGrantId(event.target.value)}
            >
              <option value="">Select an execution grant</option>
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
          Reuse a workflow
          <select name="workflow_id">
            <option value="">Plan from the objective</option>
            {workflows.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Acceptance criteria <small>One per line</small>
          <textarea
            name="acceptance"
            rows={2}
            placeholder="What must the result demonstrate?"
          />
        </label>
        <div className="form-grid">
          <label>
            Token budget
            <input
              name="token_budget"
              type="number"
              min={100}
              max={100000000}
              placeholder="no cap"
            />
            <span className="field-hint">Leave blank for unlimited tokens.</span>
          </label>
          <label>
            Model call budget (including subtasks)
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
        <SpendLimit/>
        <TaskInputs
          files={files}
          setFiles={setFiles}
          sources={knowledge}
          selected={knowledgeSources}
          setSelected={setKnowledgeSources}
        />
        <label>
          Visibility
          <select name="scope">
            <option value="private">Only me</option>
            <option value="team">Team</option>
          </select>
        </label>
        {(!providers.length || !grants.length) && (
          <p className="notice">Set up a model connection and a grant first.</p>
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
          {busy ? "Creating…" : "Run"}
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
      setError((cause as Error).message || "Cannot read this task. Previous content has been hidden.");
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
        if (!Array.isArray(incoming)||incoming.some(value=>!value||typeof value !== "object"||!Number.isFinite(Number(value.id)))) throw new ApiRequestError("Incomplete task activity response.",200);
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
      !window.confirm(task ? `Cancel “${task.title}”? Execution will stop.` : "Cancel this task and stop execution?")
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
  const attemptNotice = pendingControls.length > 0 && <p className="notice" role="status">Pending control requests: {pendingControls.length}. If a read fails, Hive keeps the original requests and does not resend them automatically. You can still pause or cancel the task.</p>;
  const stopButtons = <><button className="secondary" disabled={busy || feedbackBusy || activeControls.some(value=>value.action === "pause")} onClick={()=>void control("pause")}>Pause task</button><button className="secondary danger" disabled={busy || feedbackBusy || activeControls.some(value=>value.action === "cancel")} onClick={()=>void control("cancel")}>Cancel task</button></>;
  if (!task) return <section aria-label="Task access status"><button className="text-button back" onClick={back}><ArrowLeft size={15}/>Back to task</button><h1>Task data</h1><p role={error ? "alert" : "status"}>{error || "Loading task…"}</p><p>No task content is available. Read access denied does not mean execution failed. You can still pause or cancel your task.</p>{controlValue && <p>Last confirmed status: <Badge value={controlValue.status}/></p>}{attemptNotice}<div className="button-group"><button className="secondary" onClick={readAgain} disabled={reading}>Check access</button>{stopButtons}</div></section>;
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
        Back to task
      </button>
      <div className="page-heading">
        <div>
          <div className="detail-meta">
            <Badge
              value={task.status}
              reason={task.cancellation_kind || task.blocked_reason}
            />
            <span>{task.scope === "private" ? "Private task" : "Team task"}</span>
            <span>Priority {task.priority ?? 0}</span>
            <span>Policy v{task.policy_version}</span>
          </div>
          <h1>{task.title}</h1>
          <p>{task.goal}</p>
        </div>
        <div className="button-group">
          {!task.parent_id && !task.execution_engine && task.chat_phase !== 'dialog' &&
            <a className="secondary" href={reportUrl() + "?replay=" + encodeURIComponent(id)} target="_blank" rel="noopener"><Play size={16}/>{task.mode === "colony" ? 'Mission replay' : 'Evaluate run'}</a>}
          {task.artifacts?.length > 0 && <a className="primary" href={reportUrl(id)} target="_blank" rel="noopener"><FileCheck2 size={16}/>View report</a>}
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
            Save as template
          </button>
          <button className="secondary" onClick={() => observe(id)}>
            <GitBranch size={15} />
            View activity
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
            Task settings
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
                  ? "Processing…"
                  : task.status === "paused" || task.status === "blocked"
                    ? "Resume"
                    : "Pause"}
              </button>
              <button
                className="secondary danger"
                disabled={busy || feedbackBusy || activeControls.some(value=>value.action === "cancel")}
                onClick={() => control("cancel")}
              >
                Cancel task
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
      {reading && <p className="muted" role="status">Checking task data…</p>}
      {attemptNotice}
      {settingsSaved && (
        <p className="success" role="status">
          Task settings saved.
        </p>
      )}
      {templateSaved && (
        <p className="success" role="status">
          Saved as a private template. Find it under Templates to edit and reuse it.
        </p>
      )}
      {task.error && <p className="notice">{task.error}</p>}
      {task.status === "cancelled" &&
        task.cancellation_kind === "replanned" && (
          <div className="notice">
            <p>
              Branch superseded by a new plan: {task.cancellation_reason}{" "}
              Previous evidence and execution history remain available.
            </p>
            {task.superseded_by?.task_id && (
              <button
                className="text-button"
                onClick={() => select(task.superseded_by.task_id)}
              >
                View replacement · v{task.superseded_by.goal_version}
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
            <h2>Execution status</h2>
            <span className="muted">{date(task.updated_at)}</span>
          </div>
          <div className="detail-stats">
            <div>
              <small>Tokens</small>
              <strong>
                {number(task.tokens_used)}{" "}
                <span>
                  /{" "}
                  {task.token_budget == null
                    ? "no cap"
                    : number(task.token_budget)}
                </span>
              </strong>
            </div>
            <div>
              <small>
                {task.parent_id ? "Rounds" : "Model calls (including subtasks)"}
              </small>
              <strong>
                {task.parent_id
                  ? task.step
                  : (task.total_steps_used ?? task.step)}{" "}
                <span>/ {task.max_steps}</span>
              </strong>
            </div>
            <div>
              <small>Current subtasks</small>
              <strong>
                {currentChildren.length}
                <span> · History {historicalChildren.length}</span>
              </strong>
            </div>
          </div>
          <div className="mode-strip">
            <span>Execution policy</span>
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
              At the next safe checkpoint, switch to {modes[task.pending_mode as keyof typeof modes]} mode.
            </p>
          )}
          <div className="worker-map">
            <h3>Current plan · v{task.goal_version ?? 1}</h3>
            {task.plan_revision && (
              <p className="field-hint">
                Plan change: {task.plan_revision.reason}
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
                  ? "This version has no subtasks."
                  : "The worker is handling this task directly."}
              </p>
            )}
            {(task.progress?.summary || task.last_summary) && (
              <p className="inspector-prose">
                Latest progress: {task.progress?.summary || task.last_summary}
              </p>
            )}
            {task.progress?.next_step && (
              <p className="field-hint">Next: {task.progress.next_step}</p>
            )}
            {!!historicalChildren.length && (
              <details className="worker-history">
                <summary>
                  Earlier plans ({countLabel(historicalChildren.length, 'branch', 'branches')})
                </summary>
                <p className="field-hint">
                  Branches from earlier versions retain their evidence and activity logs.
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
                        · Plan v{child.parent_goal_version ?? 1}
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
              <h3>Acceptance criteria</h3>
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
            <h2>Run history</h2>
            <Activity size={17} />
          </div>
          <EventList events={events.slice(-15).reverse()} />
        </section>
      </div>
      <WorkspacePanel key={`${scope}:${frame!.generation}`} task={task} revision={revision} refresh={refresh} readGate={gate}/>
      <section className="panel artifacts">
        <div className="section-heading">
          <h2>Artifacts and receipts</h2>
          <span className="muted">{countLabel(task.artifacts?.length || 0, 'artifact')}</span>
        </div>
        {!task.artifacts?.length && !task.operations?.length ? (
          <Empty>Verified artifacts and tool receipts will appear here.</Empty>
        ) : (
          <>
            {task.artifacts?.map((artifact: Entity) => (
              <article className="artifact" key={artifact.id}>
                <FileCheck2 size={20} />
                <div>
                  <h3>{artifact.summary}</h3>
                  <details><summary>View raw data</summary><CitedOutput value={artifact.output} readGate={gate}/></details>
                  <small>
                    Artifact ID <code>{artifact.id}</code> · {artifact.status === 'verified' ? 'Verified' : artifact.status === 'schema_validated' ? 'Awaiting independent review' : artifact.status === 'rejected' ? 'Verification failed' : artifact.status} · Evidence{" "}
                    {countLabel(artifact.evidence?.length || 0, 'item')}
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
                    Original receipt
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
        aria-label={terminal ? "Create follow-up" : "Update requirements"}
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
          aria-label="Additional requirements"
          disabled={feedbackBusy}
          placeholder={
            terminal
              ? "Start a follow-up based on these results…"
              : "Add context, correct the approach or update the requirements…"
          }
          value={feedback}
          onChange={(event) => setFeedback(event.target.value)}
          required
        />
        <button
          className="primary"
          disabled={feedbackBusy || busy || !feedback.trim()}
        >
          {feedbackBusy ? "Sending…" : terminal ? "Create follow-up" : "Send"}
          <ArrowUpRight size={16} />
        </button>
      </form>
      {!!tasks.length && <small className="muted task-detail-id">Task {id}</small>}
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
      ...(form.run_amount && String(form.run_amount) !== task.cost_budget?.amount ?
        {cost_budget:{amount:String(form.run_amount),currency:String(form.run_currency).toUpperCase()}} : {}),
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
    <Modal title="Task settings" close={close} busy={busy}>
      <form onSubmit={submit} aria-busy={busy}>
        <label>
          Priority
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
            From −10 to 10. Higher values move ahead in the queue.
          </span>
        </label>
        <label>
          Token budget
          <input
            name="token_budget"
            type="number"
            min={minimumTokens}
            max={100000000}
            step={1}
            defaultValue={task.token_budget ?? ""}
            placeholder="no cap"
          />
          <span className="field-hint">
            Used {number(task.tokens_used)}, reserved{" "}
            {number(task.tokens_reserved)}. Leave blank for unlimited use. The minimum limit is {" "}
            {minimumTokens.toLocaleString("en-US")}.
          </span>
        </label>
        <SpendLimit task={task}/>
        <label>
          Model call budget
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
            The root budget covers this task and all subtasks. Minimum {minimumSteps}
            . Cannot be lower than calls already made.
          </span>
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button className="primary" disabled={busy}>
          {busy ? "Saving…" : "Save settings"}
          <Check size={16} />
        </button>
      </form>
    </Modal>
  );
}
