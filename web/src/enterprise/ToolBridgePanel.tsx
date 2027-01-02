import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { CheckCheck, Pause, Play, Plus, RefreshCw, ShieldCheck, X } from "lucide-react";
import { enterprise, isActiveGrant, request, RequestError } from "./api";
import type { Grant, Provider, User } from "./api";
import { createSnapshotReadScope } from "./enterprise-refresh";
import { supplierOperations } from "./supplier-governance-types";
import type { SupplierOperation } from "./supplier-governance-types";
import { archiveSupersededCommands, blockingBridgeCommand, canResumeTask, clearBridgeCommand, closedBridgeCommands, completedControl, constrainDraft, draftFrom, emptyDraft, independentStop, isPreparedTask, pendingBridgeCommand, pendingBridgeCommands, saveBridgeCommand, selected, taskControlCommand, taskPauseLabel, taskState } from "./tool-bridge-model";
import type { BridgeOptions, BusinessTask, DelegationDraft, PendingBridgeCommand, ResourceBindings, ResourceOption, TaskControlAction } from "./tool-bridge-model";
import "./tool-bridge.css";
import { ProposalMappingsPanel } from "./ProposalMappingsPanel";
import { HandoverAcceptancePanel } from "./HandoverAcceptancePanel";

const prefix = "/enterprise/tool-bridge";
const label = (row: ResourceOption) => row.title || row.name || [row.code, row.region].filter(Boolean).join(" · ") || "业务范围";
const operationLabel = (name: string) => supplierOperations[name as SupplierOperation] ?? "业务操作";

function ResourceChoice({ title, items, values, onChange, scopeKeys = false }: { title: string; items: ResourceOption[]; values: string[]; onChange: (values: string[]) => void; scopeKeys?: boolean }) {
  return <fieldset className="tb-choices"><legend>{title}<span>已选 {values.length}</span></legend>{items.length ? <div>{items.map(row => {
    const id = scopeKeys ? row.scope_key! : row.id;
    return <label key={id}><input type="checkbox" checked={values.includes(id)} onChange={event => onChange(selected(values, id, event.target.checked))}/><span>{label(row)}{scopeKeys && <small>{row.scope_key}</small>}</span></label>;
  })}</div> : <p className="tb-empty">当前没有可选资料。请先在业务工作台建立记录或核对权限。</p>}</fieldset>;
}

export function BridgeExecutionButtons({ task, busy, locked, onControl }: { task: BusinessTask; busy: boolean; locked: boolean; onControl: (action: TaskControlAction) => void }) {
  if (["completed", "cancelled", "failed"].includes(task.status)) return null;
  return <><button className="ent-button" disabled={locked || !canResumeTask(task)} onClick={() => onControl("resume")}><Play size={14}/>继续执行</button><button className="ent-button" disabled={busy || (task.status === "paused" && !isPreparedTask(task))} onClick={() => onControl("pause")}><Pause size={14}/>{taskPauseLabel(task)}</button><button className="ent-button danger" disabled={busy} onClick={() => onControl("cancel")}><X size={14}/>取消任务</button></>;
}

export function ToolBridgePanel({ user, grants, providers, revision = 0 }: { user: User; grants: Grant[]; providers: Provider[]; revision?: number }) {
  const owner = `${user.tenant_id}:${user.user_id}`;
  const ownerRef = useRef(owner); ownerRef.current = owner;
  const previousOwner = useRef(owner);
  const [tasks, setTasks] = useState<BusinessTask[]>([]);
  const [taskId, setTaskId] = useState(() => decodeURIComponent(location.hash.split("tool-bridge/")[1] ?? ""));
  const taskRef = useRef(taskId); taskRef.current = taskId;
  const [options, setOptions] = useState<BridgeOptions | null>(null);
  const [control, setControl] = useState<BusinessTask | null>(null);
  const [draft, setDraft] = useState<DelegationDraft>(emptyDraft);
  const [listReads] = useState(createSnapshotReadScope);
  const [detailReads] = useState(createSnapshotReadScope);
  const hydrated = useRef("");
  const [error, setError] = useState(""); const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(false); const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState(() => pendingBridgeCommand(owner));
  const [newTask, setNewTask] = useState(false);
  const [mappingRevision, setMappingRevision] = useState(0);
  const [mappingPermissionEpoch, setMappingPermissionEpoch] = useState(0);
  const mounted = useRef(true); const sending = useRef<string | null>(null);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; listReads.invalidate(); detailReads.invalidate(); }; }, [listReads, detailReads]);

  function clearDetail() { detailReads.invalidate(); hydrated.current = ""; setOptions(null); setControl(null); setDraft(emptyDraft()); }
  useEffect(() => {
    if (previousOwner.current !== owner) clearBridgeCommand(previousOwner.current);
    previousOwner.current = owner;
    clearDetail(); setTasks([]); setPending(pendingBridgeCommand(owner)); setNewTask(false); setBusy(false); setError(""); setNotice("");
  }, [owner]);
  function choose(id: string) { clearDetail(); setTaskId(id); taskRef.current = id; setError(""); setNotice(""); location.hash = id ? `tool-bridge/${encodeURIComponent(id)}` : "tool-bridge"; }
  async function loadList() {
    const read = listReads.begin();
    try { const result = await enterprise<{ tasks: BusinessTask[] }>("/tool-bridge/tasks", { signal: read.signal }); if (read.isCurrent()) setTasks(result.tasks); }
    catch (cause) { if (!read.isCurrent()) return; if (cause instanceof RequestError && [401, 403].includes(cause.status)) { setTasks([]); clearDetail(); if (cause.status === 401) { clearBridgeCommand(owner); setPending(null); setMappingPermissionEpoch(value => value + 1); } } setError((cause as Error).message); }
  }
  async function loadDetail(id: string) {
    if (!id) return;
    const read = detailReads.begin(); setLoading(true);
    try {
      const result = await enterprise<BridgeOptions>(`/tool-bridge/tasks/${encodeURIComponent(id)}/options`, { signal: read.signal });
      if (!read.isCurrent() || taskRef.current !== id) return;
      setControl(result.task);
      if (!result.task.can_read || !result.grant_active || result.task.delegation?.revoked) { setOptions(null); setDraft(emptyDraft()); hydrated.current = ""; setTasks(rows => rows.map(row => row.id === id ? { ...row, can_read: false, title: "受保护业务任务" } : row)); setNotice(result.message ?? "当前业务读取权限已变化，可保留暂停或撤销委托。"); return; }
      const key = `${id}:${result.task.delegation?.id ?? "unbound"}:${result.task.delegation?.version ?? 0}`;
      const replaceDraft = key !== hydrated.current;
      setOptions(result); setDraft(previous => replaceDraft ? draftFrom(result) : constrainDraft(previous, result)); hydrated.current = key;
    } catch (cause) {
      if (!read.isCurrent()) return;
      setOptions(null); setDraft(emptyDraft()); hydrated.current = ""; setTasks(rows => rows.map(row => row.id === id ? { ...row, can_read: false, title: "受保护业务任务" } : row)); setError((cause as Error).message);
      // Read-only metadata controls remain available even when business access is withdrawn.
      try { const current = await enterprise<BusinessTask>(`/tool-bridge/tasks/${encodeURIComponent(id)}/control`, { signal: read.signal }); if (read.isCurrent()) setControl(current); }
      catch { if (read.isCurrent()) setControl(null); }
      if (cause instanceof RequestError && cause.status === 401) { clearBridgeCommand(owner); setPending(null); setMappingPermissionEpoch(value => value + 1); }
      void loadList();
    } finally { if (read.isCurrent()) setLoading(false); }
  }
  useEffect(() => { void loadList(); const timer = setInterval(() => void loadList(), 10000); return () => { clearInterval(timer); listReads.invalidate(); }; }, [owner, revision]);
  useEffect(() => { clearDetail(); void loadDetail(taskId); const timer = setInterval(() => void loadDetail(taskId), 10000); return () => { clearInterval(timer); detailReads.invalidate(); }; }, [taskId, owner, revision]);

  async function send(command: PendingBridgeCommand, retry = false) {
    if (command.owner !== owner || ownerRef.current !== owner || sending.current === owner) return;
    if (!retry && blockingBridgeCommand(command)) { setError("请先核对此任务已保留的原请求。"); return; }
    sending.current = owner;
    if (!retry) { saveBridgeCommand(command); setPending(command); }
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await request<Record<string, unknown>>(command.path, { method: command.method, body: command.body });
      clearBridgeCommand(owner, command);
      const overridden = independentStop(command) && result.id === command.taskId ? archiveSupersededCommands(owner, result as unknown as BusinessTask) : 0;
      if (!mounted.current || ownerRef.current !== owner) return; setPending(pendingBridgeCommand(owner)); setNotice(`${command.label}已确认。${overridden ? "其他原请求已标记为被后续停止覆盖，未将其冒充成功。" : ""}`);
      if (command.kind === "task") { setNewTask(false); choose(String(result.task_id)); }
      if (command.kind.startsWith("mapping_")) { setMappingRevision(value => value + 1); return; }
      void loadList(); if (command.taskId === taskRef.current) void loadDetail(command.taskId);
    } catch (cause) {
      if (!mounted.current || ownerRef.current !== owner) return;
      // 4xx can also follow an already committed retry. Keep the exact original request until reconciled.
      setError(`${(cause as Error).message}。原请求已保留，请核对结果或重试原请求。`);
      if (cause instanceof RequestError && cause.status === 422) { clearBridgeCommand(owner, command); setPending(pendingBridgeCommand(owner)); setError(`请求校验未通过，尚未执行。${cause.message}`); }
      if (cause instanceof RequestError && cause.status === 401) { clearBridgeCommand(owner); setPending(null); setOptions(null); setControl(null); setTasks([]); setDraft(emptyDraft()); setMappingPermissionEpoch(value => value + 1); }
      else if (cause instanceof RequestError && cause.status === 403 && !command.kind.startsWith("mapping_")) { setOptions(null); setDraft(emptyDraft()); setControl(current => current ? { ...current, can_read: false } : null); }
      if (command.kind.startsWith("mapping_")) {
        if (cause instanceof RequestError && cause.status === 403) setMappingPermissionEpoch(value => value + 1);
        else if (cause instanceof RequestError && cause.status === 401) { /* Cleared all read state above. */ }
        else setMappingRevision(value => value + 1);
        return;
      }
      if (command.taskId) { void loadDetail(command.taskId); void loadList(); }
    } finally { if (sending.current === owner) sending.current = null; if (mounted.current && ownerRef.current === owner) setBusy(false); }
  }
  async function reconcile() {
    if (!pending || pending.owner !== owner || busy) return;
    if (["task", "bind", "mapping_publish"].includes(pending.kind)) { await send(pending, true); return; }
    setBusy(true); setError("");
    try {
      if (pending.kind === "mapping_revoke") {
        const id = pending.path.split("/").at(-2)!;
        const current = await enterprise<{ id: string; version: number; revoked: boolean }>(`/proposal-mappings/${id}/control`);
        if (!mounted.current || ownerRef.current !== owner) return;
        if (current.revoked && current.version > JSON.parse(pending.body).version) {
          clearBridgeCommand(owner, pending); setPending(pendingBridgeCommand(owner)); setMappingRevision(value => value + 1);
          setNotice("映射已撤销，当前结果已核对；没有再次执行。");
        } else setError("尚不能确认映射撤销结果。请保留原请求并核对当前版本。");
        return;
      }
      const current = await enterprise<BusinessTask>(`/tool-bridge/tasks/${encodeURIComponent(pending.taskId!)}/control`);
      if (!mounted.current || ownerRef.current !== owner) return;
      if (completedControl(pending, current)) { clearBridgeCommand(owner, pending); setPending(pendingBridgeCommand(owner)); setNotice("原请求的结果已核对；没有再次执行。"); void loadList(); if (taskRef.current === current.id) void loadDetail(current.id); }
      else if (archiveSupersededCommands(owner, current)) { setPending(pendingBridgeCommand(owner)); setNotice("原请求已被后续停止或撤销覆盖，记录已保留；没有将其标记为执行成功。"); }
      else setError("尚不能确认原请求已完成。请保留原请求，并核对当前版本；不要重新填写重复操作。");
    } catch (cause) {
      if (!mounted.current || ownerRef.current !== owner) return;
      setError((cause as Error).message);
      if (cause instanceof RequestError && cause.status === 401) {
        clearBridgeCommand(owner); setPending(null); setTasks([]); clearDetail(); setMappingPermissionEpoch(value => value + 1);
      } else if (cause instanceof RequestError && cause.status === 403) {
        if (pending.kind === "mapping_revoke") setMappingPermissionEpoch(value => value + 1);
        else { setOptions(null); setDraft(emptyDraft()); setControl(current => current ? { ...current, can_read: false } : null); }
      }
    }
    finally { if (mounted.current && ownerRef.current === owner) setBusy(false); }
  }
  function write(kind: PendingBridgeCommand["kind"], path: string, method: "POST" | "PATCH", body: unknown, title: string, id?: string) { void send({ owner, kind, path, method, body: JSON.stringify(body), label: title, taskId: id }); }
  function controlTask(action: TaskControlAction) {
    if (!control || control.id !== taskRef.current || (action === "resume" && !canResumeTask(control))) return;
    void send(taskControlCommand(owner, control, action));
  }
  function submit(event: FormEvent) {
    event.preventDefault(); if (!options || !control) return;
    const common = { tool_names: draft.tool_names, supplier_operations: draft.supplier_operations, resource_bindings: draft.resource_bindings, allow_descendants: draft.allow_descendants,
      expires_at: draft.expires_at ? new Date(draft.expires_at).getTime() / 1000 : null, reason: draft.reason.trim() };
    const old = control.delegation;
    if (old) write("narrow", `${prefix}/delegations/${encodeURIComponent(old.id)}`, "PATCH", { ...common, version: old.version }, "收窄委托", taskId);
    else write("bind", `${prefix}/delegations`, "POST", { ...common, root_task_id: taskId, source_scope: draft.source_scope, review_definition_id: draft.review_definition_id || null, idempotency_key: crypto.randomUUID() }, "绑定业务委托", taskId);
  }
  function createTask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const form = new FormData(event.currentTarget);
    write("task", `${prefix}/tasks`, "POST", { title: form.get("title"), goal: form.get("goal"), mode: form.get("mode"), grant_id: form.get("grant_id"), provider_id: form.get("provider_id"), idempotency_key: crypto.randomUUID() }, "创建私有任务");
  }
  const old = control?.delegation;
  const locked = busy || pendingBridgeCommands(owner).some(command => !command.taskId || command.taskId === taskId);
  const taskCreationLocked = busy || pendingBridgeCommands(owner).some(command => !command.taskId);
  function updateBinding(field: keyof ResourceBindings, values: string[]) { setDraft(previous => ({ ...previous, resource_bindings: { ...previous.resource_bindings, [field]: values } })); }
  return <section className="tb-workbench" aria-label="AI业务工作台">
    <div className="tb-intro"><div><p className="ent-kicker">目标 → 业务委托 → 工蜂执行 → 人工审批</p><h2>让工蜂进入具体业务。</h2><p>选择任务可处理的资料与操作。审批仍由固定流程中的授权人员办理，正式结果随时核对。</p></div><button className="ent-button primary" disabled={busy || pendingBridgeCommands(owner).some(command => !command.taskId)} onClick={() => setNewTask(value => !value)}><Plus size={16}/>新建业务任务</button></div>
    {error && <div className="ent-error" role="alert">{error}</div>}{notice && <p className="tb-notice" role="status">{notice}</p>}
    {closedBridgeCommands(owner).length > 0 && <details className="tb-notice"><summary>已被后续停止覆盖的原请求（{closedBridgeCommands(owner).length}）</summary>{closedBridgeCommands(owner).map((row,index) => <p key={index}>{row.command.label}：{row.resolution}</p>)}</details>}
    {pending && <div className="tb-pending" role="status"><strong>{pending.label}：等待核对</strong>{pendingBridgeCommands(owner).length > 1 && <label>其他待核对请求<select value={pendingBridgeCommands(owner).indexOf(pending)} onChange={event => setPending(pendingBridgeCommands(owner)[Number(event.target.value)])}>{pendingBridgeCommands(owner).map((row,index)=><option key={index} value={index}>{row.label} · {index+1}</option>)}</select></label>}<p>系统保留了本次原请求。核对期间不会创建另一份委托或自动重复执行。</p><div><button className="ent-button" disabled={busy} onClick={() => void reconcile()}><CheckCheck size={15}/>核对原请求</button><button className="ent-button" disabled={busy} onClick={() => void send(pending, true)}>重试原请求</button></div></div>}
    {newTask && <form className="tb-new" onSubmit={createTask}><fieldset disabled={taskCreationLocked}><legend>新任务先暂停，完成业务绑定后再执行</legend><div className="tb-form-grid"><label>任务名称<input name="title" maxLength={200} required/></label><label>执行模式<select name="mode" defaultValue="hybrid"><option value="hybrid">混合模式</option><option value="hive">自治蜂巢</option><option value="orchestrated">确定性编排</option><option value="colony">群落协作</option></select></label><label>执行授权<select name="grant_id" required defaultValue=""><option value="" disabled>选择当前有效授权</option>{grants.filter(isActiveGrant).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label><label>模型连接<select name="provider_id" required defaultValue=""><option value="" disabled>选择已启用模型</option>{providers.filter(row => row.enabled !== false).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label></div><label>业务目标<textarea name="goal" rows={4} maxLength={30000} required placeholder="说明希望完成的业务、交付内容和验收要求"/></label><div className="tb-actions"><button className="ent-button primary">创建暂停的私有任务</button><button type="button" className="ent-button" onClick={() => setNewTask(false)}>收起</button></div></fieldset></form>}
    <details className="tb-mappings"><summary>产物到业务的映射</summary><ProposalMappingsPanel key={`${owner}:${mappingPermissionEpoch}`} owner={owner} revision={revision + mappingRevision} busy={busy} onCommand={command => void send(command)}/></details>
    <div className="tb-layout"><aside className="tb-task-list"><header><h3>我的私有主任务</h3><button className="ent-button" aria-label="刷新任务列表" onClick={() => void loadList()}><RefreshCw size={14}/></button></header>{tasks.length ? tasks.map(task => <button key={task.id} type="button" className={`tb-task ${task.id === taskId ? "selected" : ""}`} onClick={() => choose(task.id)}><strong>{task.title}</strong><span>{taskState(task.status)} · {task.enterprise_delegation_id ? "已绑定业务" : "待绑定"}</span></button>) : <p className="tb-empty">尚无可配置的私有任务。新建业务任务后，在右侧选择业务范围。</p>}</aside>
      <div className="tb-detail" aria-busy={loading}>{!taskId ? <div className="tb-start"><ShieldCheck size={30}/><h3>从一个具体目标开始</h3><p>选择左侧任务，或新建暂停的私有任务。业务权限按本次目标明确授予。</p></div> : <>
        <header className="tb-detail-heading"><div><h3>{control?.can_read ? tasks.find(task => task.id === taskId)?.title ?? "业务任务" : "受保护业务任务"}</h3><p>{control ? taskState(control.status) : "正在核对当前状态"}{old && ` · 委托版本 ${old.version}`}</p></div><button className="ent-button" onClick={() => void loadDetail(taskId)} disabled={busy}><RefreshCw size={14}/>核对权限</button></header>
        {control && <div className="tb-controls"><BridgeExecutionButtons task={control} busy={busy} locked={locked} onControl={controlTask}/><a className="ent-button" href={`/legacy/?task=${encodeURIComponent(taskId)}`} target="_blank" rel="noreferrer">查看执行与报告</a>{old && !old.revoked && <button className="ent-button danger" disabled={busy} onClick={() => write("revoke", `${prefix}/delegations/${encodeURIComponent(old.id)}/revoke`, "POST", { version: old.version, reason: "本人在业务工作台撤销此任务委托" }, "撤销业务委托", taskId)}><X size={14}/>撤销委托</button>}</div>}
        {control && isPreparedTask(control) && control.status === "paused" && <p className="tb-help">保持暂停会保留你的停止选择，后续AI步骤也不会自动开始。只有流程已采用此任务且当前AI步骤需要执行时，才能继续。</p>}
        {options && control?.can_read && isPreparedTask(control) && <HandoverAcceptancePanel owner={owner} taskId={taskId} disabled={locked} onChanged={() => { void loadList(); void loadDetail(taskId); }}/>}
        {loading && <p role="status">正在读取当前权限与可选资料…</p>}
        {!options ? <p className="tb-empty">{old?.revoked ? "业务委托已撤销，历史资料继续受保护。新工作请建立新私有任务。" : "当前业务资料不可读取。请核对有效授权、业务权限或任务状态；可在此撤销已有委托。"}</p> : <form onSubmit={submit}><fieldset disabled={locked || !!old?.revoked}><legend>{old ? "收窄此任务的业务委托" : "为本次目标明确授予业务权限"}</legend><p className="tb-help">选择范围将同时限制查询、写入与后续回执读取。已有委托只能收窄；扩大业务范围请新建私有任务。</p>
          <fieldset className="tb-choices"><legend>允许使用的工具<span>已选 {draft.tool_names.length}</span></legend><div>{options.tools.map(tool => <label key={tool.name}><input type="checkbox" checked={draft.tool_names.includes(tool.name)} onChange={event => setDraft(previous => ({ ...previous, tool_names: selected(previous.tool_names, tool.name, event.target.checked) }))}/><span>{tool.title}<small>{tool.summary.replaceAll("intent_id", "原请求标识")}</small></span></label>)}</div>{!options.tools.length && <p className="tb-empty">此执行授权尚未包含企业业务工具，请在授权管理中选择需要的工具。</p>}</fieldset>
          <fieldset className="tb-choices"><legend>允许处理的业务</legend><div>{options.operations.map(op => <label key={op}><input type="checkbox" checked={draft.supplier_operations.includes(op)} onChange={event => setDraft(previous => ({ ...previous, supplier_operations: selected(previous.supplier_operations, op, event.target.checked) }))}/>{operationLabel(op)}</label>)}</div></fieldset>
          <div className="tb-resource-grid"><ResourceChoice title="供应商" items={options.resources.suppliers ?? []} values={draft.resource_bindings.supplier_ids} onChange={values => updateBinding("supplier_ids", values)}/><ResourceChoice title="采购需求" items={options.resources.purchases ?? []} values={draft.resource_bindings.purchase_ids} onChange={values => updateBinding("purchase_ids", values)}/><ResourceChoice title="治理范围" scopeKeys items={options.resources.scopes ?? []} values={draft.resource_bindings.scope_keys} onChange={values => updateBinding("scope_keys", values)}/><ResourceChoice title="已有业务来源" items={options.resources.sources ?? []} values={draft.resource_bindings.source_ids} onChange={values => updateBinding("source_ids", values)}/><ResourceChoice title="组织单位" items={options.resources.units ?? []} values={draft.resource_bindings.unit_ids} onChange={values => updateBinding("unit_ids", values)}/><fieldset className="tb-choices"><legend>组织层级管理操作</legend><p className="tb-help">仅选择组织单位不会自动授予管理操作。修改已有范围规则还需选中对应治理范围。</p><div>{options.operations.filter(op => ["category_define", "scope_policy"].includes(op)).map(op => <label key={op}><input type="checkbox" disabled={!draft.resource_bindings.unit_ids.length || !draft.supplier_operations.includes(op)} checked={draft.resource_bindings.unit_root_operations.includes(op)} onChange={event => updateBinding("unit_root_operations", selected(draft.resource_bindings.unit_root_operations, op, event.target.checked))}/>{operationLabel(op)}</label>)}</div></fieldset></div>
          <div className="tb-form-grid"><label>业务来源可见范围<select disabled={!!old} value={draft.source_scope} onChange={event => setDraft(previous => ({ ...previous, source_scope: event.target.value as "private" | "team" }))}><option value="private">本人私有</option><option value="team">团队共享，按业务权限访问</option></select></label><label>固定人工审批流程<select disabled={!!old} required={draft.tool_names.includes("enterprise.review.submit")} value={draft.review_definition_id} onChange={event => setDraft(previous => ({ ...previous, review_definition_id: event.target.value }))}><option value="">不提交人工审批</option>{options.review_definitions.map(row => <option key={row.id} value={row.id}>{row.name} · 版本 {row.version}</option>)}</select></label><label>委托到期时间<input type="datetime-local" value={draft.expires_at} onChange={event => setDraft(previous => ({ ...previous, expires_at: event.target.value }))}/></label><label className="tb-check"><input type="checkbox" disabled={!!old && !old.allow_descendants} checked={draft.allow_descendants} onChange={event => setDraft(previous => ({ ...previous, allow_descendants: event.target.checked }))}/>允许本任务派生的子工蜂沿用此范围</label></div>
          <label>授权或收窄原因<textarea required maxLength={2000} rows={2} value={draft.reason} onChange={event => setDraft(previous => ({ ...previous, reason: event.target.value }))}/></label><div className="tb-actions"><button className="ent-button primary" disabled={locked || !draft.tool_names.length || (!old && !["paused", "queued"].includes(control!.status))}><ShieldCheck size={15}/>{old ? "保存收窄后的委托" : "绑定业务委托"}</button><small>保存委托不会自动继续任务。</small></div>
        </fieldset></form>}
      </>}</div></div>
  </section>;
}
