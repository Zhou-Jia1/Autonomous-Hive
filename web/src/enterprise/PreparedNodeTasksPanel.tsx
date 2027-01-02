import { useEffect, useRef, useState } from "react";
import { enterprise, RequestError } from "./api";
import { PreparedTaskMaterials } from "./PreparedTaskMaterials";
import { createMappingReadGate, parseMappingPage } from "./proposal-mapping-model";
import type { MappingSummary } from "./proposal-mapping-model";
import { supplierOperations } from "./supplier-governance-types";
import { emptyBindings, selected, taskState } from "./tool-bridge-model";
import type { ResourceBindings } from "./tool-bridge-model";
import { carryPreparationIntent, aggregatePreparationState, chooseRequiredPreparation, clearPreparationCommand, emptyPreparationCatalog, emptyPreparationDraft, emptyPreparedTaskSelection, labelledPreparationResources, parsePreparationCatalog, parsePreparationOptions, parsePreparedResult, parsePreparedTaskPage, pendingPreparation, preparationContextKey, preparationErrors, preparationMatches, preparationNodes, preparationNodeState, preparationOptionsQuery, prepareCommand, preparedTasksQuery, resourceFields, savePreparationCommand, updatePreparedTaskSelection } from "./proposal-execution-model";
import type { PreparationCatalog, PreparationCommand, PreparationDraft, PreparationIdentity, PreparationOptions, PreparationPanelState, PreparationResource, PreparedNodeResult, ResourceField } from "./proposal-execution-model";
export type { PreparationPanelState } from "./proposal-execution-model";

const resourceNames: Record<ResourceField, string> = { supplier_ids: "供应商", purchase_ids: "采购原需求", source_ids: "正式业务来源", scope_keys: "治理范围", unit_ids: "组织" };
type ReadGate = ReturnType<typeof createMappingReadGate>;
export interface PreparedNodeTasksPanelProps {
  owner: string; record: { id: string; version: number; scope: string; title: string; owner_id?: string };
  definition: { id: string; version: number; nodes: readonly Record<string, unknown>[] }; grantId: string; providerId: string;
  onChange: (tasks: Record<string, string>) => void;
  onStateChange?: (state: PreparationPanelState) => void;
}

export function PreparedTaskResult({ result }: { result: PreparedNodeResult }) {
  return <div className="tb-notice tb-map-control"><p>真实任务：<code>{result.id}</code></p><p>业务版本 {result.recordVersion} · 映射第 {result.mappingRevision} 版 · {taskState(result.status)}</p><p>{result.adopted ? "已经由实际流程采用，不能再次采用。" : result.usable ? "已准备为暂停任务，尚未采用或执行；发起当前流程时才会申请采用。" : "当前状态不可作为全新准备任务采用，请重新核对。"}</p></div>;
}
export function PreparationReadinessNote({ options }: { options: Pick<PreparationOptions, "requirements_complete" | "dynamic_resource_fields" | "material_gap"> }) {
  return <p className="tb-help">{options.requirements_complete ? "当前静态业务引用已核对，后续生成结果仍需实际验证。" : "当前业务引用或正式资源根尚不完整；选项不能证明未来输出的资源闭包完整。"}{!options.requirements_complete && !!options.dynamic_resource_fields.length && "包含动态业务引用，仍须在实际执行前核验。"} {options.material_gap?.code === "task_input_upload_after_prepare" ? "可先准备，再向同一任务上传真实原件；材料与SHA仍须独立核验。" : options.material_gap?.code === "fixed_material_outside_new_task" ? "当前材料固定为其他任务原件，不能用于新任务；请先修订映射。" : options.material_gap?.code === "generated_material_requires_verified_output" ? "工作区生成文件须核真实路径、字节与SHA，不代表官方证明。" : "尚未配置完整材料映射，准备不证明实际材料已存在。"}</p>;
}

function Choices({ title, rows, values, disabled, onChange }: { title: string; rows: PreparationResource[]; values: string[]; disabled: boolean; onChange: (values: string[]) => void }) {
  return <fieldset className="tb-choices" disabled={disabled}><legend>{title}<span>明确选择 {values.length} 项</span></legend><div>{rows.map(row => <label key={row.id}><input type="checkbox" checked={values.includes(row.id)} onChange={event => onChange(selected(values, row.id, event.target.checked))}/><span>{row.label} · v{row.version}</span></label>)}</div>{!rows.length && <p className="tb-help">当前没有已加载的可读候选。</p>}</fieldset>;
}

function PreparedNodeEditor({ identity, title, mappings, catalog, reads, canLoad, onAccessLost, onSelected, onStateChange }: { identity: PreparationIdentity; title: string; mappings: MappingSummary[]; catalog: PreparationCatalog; reads: ReadGate; canLoad: boolean; onAccessLost: () => void; onSelected: (id: string) => void; onStateChange: (state: PreparationPanelState) => void }) {
  const context = preparationContextKey(identity), current = useRef(context); current.current = context;
  const mounted = useRef(true), sending = useRef(false);
  const [mappingId, setMappingId] = useState("");
  const [options, setOptions] = useState<PreparationOptions | null>(null), [draft, setDraft] = useState<PreparationDraft>(emptyPreparationDraft);
  const [selectors, setSelectors] = useState<ResourceBindings>(emptyBindings), [results, setResults] = useState<PreparedNodeResult[]>([]), [chosen, setChosen] = useState("");
  const [pending, setPending] = useState(() => pendingPreparation(identity));
  const [materialBusy, setMaterialBusy] = useState(false);
  const [busy, setBusy] = useState(false), [loading, setLoading] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [taskCursor, setTaskCursor] = useState<string | null>(null), [loadingTasks, setLoadingTasks] = useState(false);
  const [reuseIntent, setReuseIntent] = useState(false);
  const incomplete = preparationNodeState(busy || materialBusy, !!pending, mappingId, reuseIntent, chosen).incomplete;
  useEffect(() => { onStateChange({ busy: busy || materialBusy, pending: !!pending, incomplete }); }, [busy, materialBusy, pending, incomplete]);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const candidates = mappings.filter(row => row.can_read && !!row.target_operation && !row.revoked && row.current_template_matches === true && row.definition_id === identity.definitionId && row.definition_version === identity.definitionVersion && row.source_node_id === identity.nodeId);
  async function loadPrepared(cursor?: string) {
    if (!canLoad) return;
    reads.begin(`prepare-task:${identity.nodeId}`);
    const read = reads.begin(`prepare-list:${identity.nodeId}`), captured = context; setLoadingTasks(true);
    setChosen(""); onSelected(""); if (!cursor) setResults([]);
    try {
      const page = parsePreparedTaskPage(await reads.watch(read, enterprise<unknown>(preparedTasksQuery(identity, cursor), { signal: read.signal })), identity);
      if (!read.isCurrent() || !mounted.current || current.current !== captured) return;
      if (cursor && page.next_cursor === cursor) throw new Error("准备列表分页重复，请重新核对。");
      setResults(old => cursor ? [...new Map([...old, ...page.items].map(row => [row.id, row])).values()] : page.items); setTaskCursor(page.next_cursor);
    } catch (cause) { if (read.isCurrent() && mounted.current && current.current === captured) { setResults([]); setTaskCursor(null); setError((cause as Error).message); } }
    finally { if (read.isCurrent() && mounted.current && current.current === captured) setLoadingTasks(false); }
  }
  useEffect(() => { if (canLoad) void loadPrepared(); else { setOptions(null); setDraft(emptyPreparationDraft()); setResults([]); setTaskCursor(null); setChosen(""); onSelected(""); } }, [canLoad]);
  async function choosePrepared(id: string) {
    const read = reads.begin(`prepare-task:${identity.nodeId}`), captured = context;
    setChosen(""); setReuseIntent(!!id); setLoadingTasks(false); onSelected(""); if (!id) return;
    const row = results.find(item => item.id === id); if (!row?.usable || !canLoad) return;
    setLoadingTasks(true);
    try {
      const result = parsePreparedResult(await reads.watch(read, enterprise<unknown>(`/proposal-tasks/${encodeURIComponent(id)}`, { signal: read.signal })), { identity, mappingId: row.mappingId });
      if (!read.isCurrent() || !mounted.current || current.current !== captured) return;
      if (result.id !== id) throw new Error("实际准备任务与所选任务不一致。");
      setResults(old => old.map(item => item.id === id ? result : item)); setMaterialBusy(result.usable); setChosen(result.usable ? id : ""); onSelected(result.usable ? id : "");
    } catch (cause) { if (read.isCurrent() && mounted.current && current.current === captured) { setResults([]); setError((cause as Error).message); } }
    finally { if (read.isCurrent() && mounted.current && current.current === captured) setLoadingTasks(false); }
  }
  async function loadOptions(cursor?: string) {
    if (!mappingId) return;
    const read = reads.begin(`prepare-options:${identity.nodeId}`), captured = context; setLoading(true); setError("");
    if (!cursor) { reads.begin(`prepare-task:${identity.nodeId}`); setOptions(null); setChosen(""); onSelected(""); }
    try {
      const result = parsePreparationOptions(await reads.watch(read, enterprise<unknown>(preparationOptionsQuery(identity, mappingId, selectors, cursor), { signal: read.signal })), identity, mappingId);
      if (!read.isCurrent() || !mounted.current || current.current !== captured) return;
      if (cursor) setOptions(old => {
        if (!old || old.mapping.mapping_digest !== result.mapping.mapping_digest || old.grant.version !== result.grant.version || old.provider.version !== result.provider.version) { setDraft(emptyPreparationDraft()); return result; }
        return { ...result, review_definitions: [...new Map([...old.review_definitions, ...result.review_definitions].map(row => [row.id, row])).values()] };
      });
      else { setOptions(result); setDraft(emptyPreparationDraft()); }
    } catch (cause) { if (read.isCurrent() && mounted.current && current.current === captured) { setOptions(null); setDraft(emptyPreparationDraft()); setError((cause as Error).message); } }
    finally { if (read.isCurrent() && mounted.current && current.current === captured) setLoading(false); }
  }
  function invalidateOptions() { reads.begin(`prepare-options:${identity.nodeId}`); reads.begin(`prepare-task:${identity.nodeId}`); setLoading(false); setLoadingTasks(false); setOptions(null); setDraft(emptyPreparationDraft()); setChosen(""); onSelected(""); }
  function selectMapping(id: string) { invalidateOptions(); setMappingId(id); setReuseIntent(false); setError(""); }
  async function send(command: PreparationCommand) {
    if (sending.current) return; sending.current = true; setBusy(true); setError(""); setNotice("");
    const captured = context;
    try {
      const result = parsePreparedResult(await enterprise<unknown>("/proposal-tasks/prepare", { method: "POST", body: command.body }), command);
      clearPreparationCommand(command);
      if (!mounted.current || current.current !== captured) return;
      if (!preparationMatches(command, identity)) { setPending(pendingPreparation(identity)); setNotice("旧输入的原请求已核对，没有加入当前采用选择。"); return; }
      setPending(null); setResults(rows => [...rows.filter(row => row.id !== result.id), result]); setMaterialBusy(result.usable); setChosen(result.usable ? result.id : ""); onSelected(result.usable ? result.id : "");
      setNotice("原准备请求已由服务端确认；没有自动继续任务或调用模型。");
    } catch (cause) {
      if (!mounted.current || current.current !== captured) return;
      if (cause instanceof RequestError && [401, 403].includes(cause.status)) { onAccessLost(); return; }
      if (cause instanceof RequestError && cause.status === 422) { clearPreparationCommand(command); setPending(null); setError("准备请求校验未通过，尚未创建；请重新核对后再提交。"); }
      else { setPending(pendingPreparation(identity)); setError(`${(cause as Error).message}。原请求正文与原键已保留，只能重试原请求核对。`); }
    } finally { sending.current = false; if (mounted.current && current.current === captured) setBusy(false); }
  }
  function prepare() {
    if (!options || pendingPreparation(identity)) return;
    try { const command = prepareCommand(identity, options, draft, crypto.randomUUID()); reads.begin(`prepare-task:${identity.nodeId}`); savePreparationCommand(command); setPending(command); setChosen(""); onSelected(""); void send(command); }
    catch (cause) { setError((cause as Error).message); }
  }
  const disabled = busy || materialBusy || !!pending || !canLoad;
  return <section className="tb-map-detail"><h4>{title}</h4><p className="tb-help">目标、输出契约与角色由当前模板固定，不能在这里编辑。准备只创建暂停任务，实际采用及后续执行仍需当前授权。</p>
    {pending && <div className="tb-pending"><p>此节点有原准备请求待核对，正文与原请求键保存在当前页面内存，不显示敏感内容。</p>{!preparationMatches(pending, identity) && <p>业务版本、模板或授权已变化；核对旧请求不会把旧任务带入当前采用选择。</p>}<button type="button" className="ent-button" disabled={busy} onClick={() => void send(pending)}>按原正文与原键核对准备结果</button></div>}
    <fieldset disabled={disabled}><label>当前节点的业务映射<select aria-label={`${title}业务映射`} value={mappingId} onChange={event => selectMapping(event.target.value)}><option value="">请选择实际已发布映射</option>{candidates.map(row => <option key={row.id} value={row.id}>{supplierOperations[row.target_operation!]} · 第{row.revision}版</option>)}</select></label><p className="tb-help">这里只列已加载且匹配当前模板的候选；是否为当前发布头由服务端再次核验。</p>
      <details><summary>明确选择要核验的业务候选</summary><p className="tb-help">候选展示不是执行授权。动态字段及材料仍可能需要后续实际办理核验。</p>{resourceFields.filter(key => key !== "source_ids").map(key => <Choices key={key} title={resourceNames[key]} rows={catalog[key]} values={selectors[key]} disabled={disabled} onChange={values => { invalidateOptions(); setSelectors(old => ({ ...old, [key]: values })); }}/>)}</details>
      <button type="button" className="ent-button" disabled={!mappingId || loading} onClick={() => void loadOptions()}>{loading ? "正在核验…" : "核验所选映射与候选范围"}</button>
      {options && <><p>映射第 {options.mapping.revision} 版 · {supplierOperations[options.target_operation]} · {options.provider.label}</p><PreparationReadinessNote options={options}/>
        {!!options.missing_tools.length && <p className="ent-error">当前授权缺少提案必需工具，请调整明确授权后重新核验。</p>}
        <button type="button" className="ent-button" disabled={!!options.missing_tools.length} onClick={() => setDraft(old => chooseRequiredPreparation(options, old))}>明确选择此提案的必要工具与范围</button>
        <fieldset className="tb-choices"><legend>明确授权工具</legend><div>{options.tools.map(tool => <label key={tool.name}><input type="checkbox" checked={draft.tool_names.includes(tool.name)} onChange={event => setDraft(old => ({ ...old, tool_names: selected(old.tool_names, tool.name, event.target.checked) }))}/><span>{tool.title}{tool.required ? " · 必需" : ""}<small>{tool.summary}</small></span></label>)}</div></fieldset>
        <label className="tb-check"><input type="checkbox" checked={draft.include_operation} onChange={event => setDraft(old => ({ ...old, include_operation: event.target.checked }))}/>明确允许：{supplierOperations[options.target_operation]}</label>
        {resourceFields.map(key => <Choices key={key} title={`本任务明确允许的${resourceNames[key]}`} rows={key === "scope_keys" ? labelledPreparationResources(options.resources[key], catalog[key]) : options.resources[key]} values={draft.resource_bindings[key]} disabled={disabled} onChange={values => setDraft(old => ({ ...old, resource_bindings: { ...old.resource_bindings, [key]: values, ...(key === "unit_ids" && !values.length ? { unit_root_operations: [] } : {}) } }))}/>)}
        {["category_define", "scope_policy"].includes(options.target_operation) && <label className="tb-check"><input type="checkbox" checked={draft.resource_bindings.unit_root_operations.includes(options.target_operation)} onChange={event => setDraft(old => ({ ...old, resource_bindings: { ...old.resource_bindings, unit_root_operations: event.target.checked ? [options.target_operation] : [] } }))}/>明确允许所选组织的{supplierOperations[options.target_operation]}操作</label>}
        <label>正式人工审核定义<select value={draft.review_definition_id} onChange={event => setDraft(old => ({ ...old, review_definition_id: event.target.value }))}><option value="">请选择真实纯人工流程</option>{options.review_definitions.map(row => <option key={row.id} value={row.id}>{row.name} · v{row.version} · {row.reviewer_user_ids.length}名明确审核人</option>)}</select></label>
        {options.next_review_cursor && <button type="button" className="ent-button" disabled={loading} onClick={() => void loadOptions(options.next_review_cursor!)}>加载更多可用人工流程</button>}
        <label className="tb-check"><input type="checkbox" checked={draft.allow_descendants} onChange={event => setDraft(old => ({ ...old, allow_descendants: event.target.checked }))}/>明确允许独立核验与编排子任务{options.requires_descendants ? "（此节点必需）" : "（按实际需要选择）"}</label>
        <p className="tb-help">业务来源范围固定为本人私有；准备不会授予审批、转交或外部核验权限。</p><label>本次明确授权原因<textarea value={draft.reason} maxLength={2000} rows={3} onChange={event => setDraft(old => ({ ...old, reason: event.target.value }))}/></label>
        <button type="button" className="ent-button primary" disabled={!!preparationErrors(identity, options, draft).length || loading} onClick={prepare}>准备当前节点的暂停任务</button>
      </>}
    </fieldset>
    {error && <p className="ent-error" role="alert">{error}</p>}{notice && <p className="tb-notice">{notice}</p>}
    <button type="button" className="ent-button" disabled={busy || materialBusy || loadingTasks || !canLoad} onClick={() => void loadPrepared()}>重新核对真实准备任务</button>{taskCursor && <button type="button" className="ent-button" disabled={busy || materialBusy || loadingTasks || !canLoad} onClick={() => void loadPrepared(taskCursor)}>加载更多准备任务</button>}
    {!!results.length && <><label>选择当前输入的真实准备任务<select disabled={busy || materialBusy || !!pending || loadingTasks || !canLoad} value={chosen} onChange={event => void choosePrepared(event.target.value)}><option value="">此节点不采用准备任务</option>{results.map(row => <option key={row.id} value={row.id} disabled={!row.usable}>映射第{row.mappingRevision}版 · 业务版本{row.recordVersion} · {row.usable ? "暂停、尚未采用" : "当前不可再次采用"}</option>)}</select></label><p className="tb-help">仅显示已加载且当前可读的任务；选择时重新读取实际任务，发起流程仍会重新核验采用条件。</p>{results.map(row => <PreparedTaskResult key={row.id} result={row}/>)}{chosen && <PreparedTaskMaterials owner={identity.owner} taskId={chosen} disabled={busy || !!pending || !canLoad} onBusyChange={setMaterialBusy}/>}</>}
  </section>;
}

export function PreparedNodeTasksPanel({ owner, record, definition, grantId, providerId, onChange, onStateChange }: PreparedNodeTasksPanelProps) {
  const nodes = preparationNodes(definition.nodes);
  const key = JSON.stringify([owner, record.id, record.version, record.scope, record.owner_id, definition.id, definition.version, grantId, providerId]);
  const current = useRef(key); current.current = key;
  const callback = useRef(onChange); callback.current = onChange;
  const stateCallback = useRef(onStateChange); stateCallback.current = onStateChange;
  const selection = useRef<Record<string, string>>(emptyPreparedTaskSelection());
  const nodeStates = useRef(new Map<string, PreparationPanelState>()), lostIntent = useRef(new Set<string>()), notified = useRef("");
  const intentScope = JSON.stringify([owner, record.id]);
  const previousContext = useRef({ key, scope: intentScope });
  if (previousContext.current.key !== key) {
    lostIntent.current = carryPreparationIntent(previousContext.current.scope, intentScope, selection.current, nodeStates.current, lostIntent.current);
    previousContext.current = { key, scope: intentScope };
  }
  const accessLost = useRef<() => void>(() => {});
  const [executionState, setExecutionState] = useState<PreparationPanelState>({ busy: false, pending: false, incomplete: false });
  const [catalog, setCatalog] = useState<PreparationCatalog>(emptyPreparationCatalog), [mappings, setMappings] = useState<MappingSummary[]>([]), [cursor, setCursor] = useState<string | null>(null);
  const [loadedKey, setLoadedKey] = useState(""), [epoch, setEpoch] = useState(0), [error, setError] = useState(""), [loading, setLoading] = useState(false);
  const [reads] = useState(() => createMappingReadGate(() => accessLost.current()));
  accessLost.current = () => { for (const node of nodes) if (selection.current[node.id] || nodeStates.current.get(node.id)?.incomplete || nodeStates.current.get(node.id)?.pending) lostIntent.current.add(node.id); setCatalog(emptyPreparationCatalog()); setMappings([]); setCursor(null); setLoadedKey(""); setEpoch(value => value + 1); setLoading(false); selection.current = emptyPreparedTaskSelection(); callback.current({}); notifyState(); setError("当前权限或可读依据已变化，旧业务选项和采用选择已清除；原准备请求仍在内存中保留。"); };
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; reads.invalidate(); }; }, [reads]);
  const allowed = record.scope === "private" && !!grantId && !!providerId && !!nodes.length;
  async function load(after?: string) {
    if (!allowed) return;
    const captured = key, read = reads.begin("preparation-catalog"); setLoading(true); setError("");
    try {
      const query = new URLSearchParams({ limit: "100" }); if (after) query.set("after_id", after);
      const [page, resources] = await Promise.all([reads.watch(read, enterprise<unknown>(`/proposal-mappings?${query}`, { signal: read.signal })).then(parseMappingPage), after ? Promise.resolve(null) : reads.watch(read, enterprise<unknown>("/supplier-governance/options", { signal: read.signal })).then(parsePreparationCatalog)]);
      if (!read.isCurrent() || !mounted.current || current.current !== captured) return;
      setMappings(old => after ? [...new Map([...old, ...page.items].map(row => [row.id, row])).values()] : page.items); setCursor(page.next_cursor); if (resources) setCatalog(resources); setLoadedKey(captured);
    } catch (cause) { if (read.isCurrent() && mounted.current && current.current === captured) { setCatalog(emptyPreparationCatalog()); setMappings([]); setLoadedKey(""); setError((cause as Error).message); } }
    finally { if (read.isCurrent() && mounted.current && current.current === captured) setLoading(false); }
  }
  function notifyState() {
    const states = nodes.map(node => ({ ...(nodeStates.current.get(node.id) ?? { busy: false, pending: false, incomplete: false }), pending: !!nodeStates.current.get(node.id)?.pending || !!pendingPreparation({ owner, recordId: record.id, recordVersion: record.version, recordScope: record.scope, recordOwnerId: record.owner_id, definitionId: definition.id, definitionVersion: definition.version, nodeId: node.id, grantId, providerId }) }));
    const value = aggregatePreparationState(states, !!lostIntent.current.size), stamp = key + JSON.stringify(value);
    if (notified.current === stamp) return; notified.current = stamp; setExecutionState(value); stateCallback.current?.(value);
  }
  useEffect(() => { reads.invalidate(); selection.current = emptyPreparedTaskSelection(); nodeStates.current.clear(); callback.current({}); notifyState(); setCatalog(emptyPreparationCatalog()); setMappings([]); setCursor(null); setLoadedKey(""); setEpoch(value => value + 1); void load(); return () => reads.invalidate(); }, [key]);
  function chosen(nodeId: string, id: string, captured: string) { if (!mounted.current || current.current !== captured) return; selection.current = updatePreparedTaskSelection(selection.current, nodeId, id); if (id) lostIntent.current.delete(nodeId); callback.current({ ...selection.current }); notifyState(); }
  function nodeState(nodeId: string, value: PreparationPanelState, captured: string) { if (!mounted.current || current.current !== captured) return; nodeStates.current.set(nodeId, value); notifyState(); }
  function cancelIntent() { if (executionState.busy || executionState.pending || nodes.some(node => pendingPreparation({ owner, recordId: record.id, recordVersion: record.version, recordScope: record.scope, recordOwnerId: record.owner_id, definitionId: definition.id, definitionVersion: definition.version, nodeId: node.id, grantId, providerId }))) return; reads.invalidate(); nodeStates.current.clear(); lostIntent.current.clear(); selection.current = emptyPreparedTaskSelection(); callback.current({}); setEpoch(value => value + 1); notifyState(); }
  return <section className="tb-workbench tb-proposal-mappings"><h3>按当前业务记录准备 AI 节点</h3><p className="tb-help">准备是可选步骤。所有任务保持暂停；本面板不会采用、继续任务或验证模型输出。仅发起流程时提交明确选择的真实任务。</p>
    <button type="button" className="ent-button" disabled={executionState.busy || executionState.pending} onClick={cancelIntent}>取消本次准备选择</button>
    {!allowed ? <p className="tb-help">请选择本人私有记录、实际 AI 模板、有效授权与明确模型连接后准备。</p> : <>
      <button type="button" className="ent-button" disabled={loading} onClick={() => { reads.clear(); void load(); }}>重新核对当前候选</button><p className="tb-help">仅显示已加载的配置与治理候选，可能受原服务页界限制，不代表全库遍历。</p>
      {executionState.incomplete && <p className="tb-help">准备意图尚未完成，发起流程前须选中真实准备任务，或明确取消本次准备选择；不会静默改走普通 AI。</p>}
      {cursor && <button type="button" className="ent-button" disabled={loading} onClick={() => void load(cursor)}>加载更多映射配置</button>}
      {nodes.map(node => <PreparedNodeEditor key={`${key}:${epoch}:${node.id}`} identity={{ owner, recordId: record.id, recordVersion: record.version, recordScope: record.scope, recordOwnerId: record.owner_id, definitionId: definition.id, definitionVersion: definition.version, nodeId: node.id, grantId, providerId }} title={node.title} mappings={loadedKey === key ? mappings : []} catalog={loadedKey === key ? catalog : emptyPreparationCatalog()} reads={reads} canLoad={loadedKey === key} onAccessLost={() => reads.clear()} onSelected={id => chosen(node.id, id, key)} onStateChange={value => nodeState(node.id, value, key)}/>)}
    </>}{error && <p className="ent-error" role="alert">{error}</p>}
  </section>;
}
