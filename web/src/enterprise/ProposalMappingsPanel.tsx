import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { enterprise, RequestError } from "./api";
import { pendingBridgeCommands } from "./tool-bridge-model";
import type { PendingBridgeCommand } from "./tool-bridge-model";
import { supplierOperations } from "./supplier-governance-types";
import type { SupplierOperation } from "./supplier-governance-types";
import { createMappingReadGate, draftFromMapping, emptyMappingDraft, mappingInputsChanged, mappingTargets, outputPointers, parseDefinitions, parseMappingControl, parseMappingDetail, parseMappingPage, parseTemplate, publishMappingCommand, revokeMappingCommand, validateMappingDraft } from "./proposal-mapping-model";
import type { MappingControl, MappingDefinition, MappingDetail, MappingDraft, MappingRule, MappingSummary, MappingTemplate, MaterialBinding } from "./proposal-mapping-model";

const prefix = "/proposal-mappings";
const conversionNames = { identity: "保留原JSON类型", iso_date: "严格日期 YYYY-MM-DD", decimal_string: "严格十进制字符串" };
const materialTargets = (kind: MaterialBinding["kind"]) => [kind === "task_input" ? "/material_id" : "/relative_path", "/expected_sha256", "/expected_bytes", "/display_name"];
const denied = (cause: unknown) => cause instanceof RequestError && [401, 403].includes(cause.status);
const controlLabel = (row: MappingSummary) => `${row.can_read && row.target_operation ? supplierOperations[row.target_operation] : "受保护映射"} · 第${row.revision}版${row.revoked ? " · 已撤销" : ""}`;

function RulesEditor({ title, fields, targets, outputs, onChange, id, maximum }: { title: string; fields: MappingRule[]; targets: string[]; outputs: string[]; onChange: (rows: MappingRule[]) => void; id: string; maximum: number }) {
  function change(index: number, key: keyof MappingRule, value: string) { onChange(fields.map((row, n) => n === index ? { ...row, [key]: value } as MappingRule : row)); }
  return <fieldset className="tb-map-rules"><legend>{title}</legend><p className="tb-help">输出路径使用JSON Pointer；空路径表示整个输出值。目标须为明确可写字段，数组下标可用0至99。字段缺失或格式错误留给后续办理核对。</p>
    <datalist id={`${id}-outputs`}>{outputs.map(path => <option key={path} value={path}/>)}</datalist><datalist id={`${id}-targets`}>{targets.map(path => <option key={path} value={path}/>)}</datalist>
    {fields.map((row, index) => <div className="tb-map-rule" key={index}><div className="tb-form-grid"><label>输出路径 · 第{index + 1}行<input aria-label={`${title}输出路径${index + 1}`} value={row.output_json_pointer} maxLength={2000} list={`${id}-outputs`} onChange={event => change(index, "output_json_pointer", event.target.value)} placeholder="/business/legal_name"/></label><label>目标字段<input aria-label={`${title}目标字段${index + 1}`} value={row.target_dto_field} required maxLength={2000} list={`${id}-targets`} onChange={event => change(index, "target_dto_field", event.target.value)} placeholder={targets[0]}/></label><label>转换方式<select value={row.conversion_id} onChange={event => change(index, "conversion_id", event.target.value)}>{Object.entries(conversionNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label><button className="ent-button" type="button" onClick={() => onChange(fields.filter((_, n) => n !== index))}>移除此行</button></div></div>)}
    <button className="ent-button" type="button" disabled={fields.length >= maximum} onClick={() => onChange([...fields, { output_json_pointer: "", target_dto_field: "", conversion_id: "identity" }])}>添加映射字段</button><p className="tb-help">已配置 {fields.length} 行</p>
  </fieldset>;
}

/** Render only the parsed, currently readable config, including immutable historical material rules. */
export function PublishedMappingSnapshot({ detail }: { detail: MappingDetail }) {
  if (!detail.can_read || !detail.spec) return null;
  const spec = detail.spec, material = spec.material_output_binding;
  const rules = (items: MappingRule[]) => items.map((row, index) => <p key={index}><code>{row.output_json_pointer || "（整个输出值）"}</code> → <code>{row.target_dto_field}</code> · {conversionNames[row.conversion_id]}</p>);
  return <div className="tb-map-snapshot"><p>{detail.definition_name} · 模板版本 {detail.definition_version} · {detail.current_template_matches ? "当前模板仍匹配" : "当前模板已经变化"}</p><p>发布原因：{detail.reason}</p><p>动态字段 {spec.field_map.length} 项 · 固定字段 {Object.keys(spec.fixed_fields).length} 项 · {material ? "有独立材料映射" : "未配置材料映射"}</p>
    <details><summary>查看此版明确字段</summary>{rules(spec.field_map)}<label>此版固定字段（只读）<textarea readOnly rows={5} value={JSON.stringify(spec.fixed_fields, null, 2)}/></label>
      {material && <details><summary>查看此版材料字段</summary><p>材料类型：{material.kind === "task_input" ? "同根任务输入原件" : "工作区生成文件（非官方证明）"}。这份配置不证明文件已存在；实际文件、字节、SHA与路径仍须在后续办理独立核验。</p><p>材料动态字段 {material.field_map.length} 项</p>{rules(material.field_map)}<label>材料固定字段（只读）<textarea readOnly rows={4} value={JSON.stringify(material.fixed_fields, null, 2)}/></label></details>}
    </details>
  </div>;
}

export function ProposalMappingsPanel({ owner, revision, busy, onCommand }: { owner: string; revision: number; busy: boolean; onCommand: (command: PendingBridgeCommand) => void }) {
  const [rows, setRows] = useState<MappingSummary[]>([]), [cursor, setCursor] = useState<string | null>(null);
  const [definitions, setDefinitions] = useState<MappingDefinition[]>([]);
  const [selectedId, setSelectedId] = useState(""), [detail, setDetail] = useState<MappingDetail | null>(null), [control, setControl] = useState<MappingControl | null>(null);
  const [head, setHead] = useState<MappingControl | null>(null), [template, setTemplate] = useState<MappingTemplate | null>(null);
  const [draft, setDraft] = useState<MappingDraft>(emptyMappingDraft), [editing, setEditing] = useState(false);
  const [loading, setLoading] = useState(false), [loadingList, setLoadingList] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [validating, setValidating] = useState(false), [validationBlocked, setValidationBlocked] = useState(false);
  const [revokeReason, setRevokeReason] = useState("");
  const ownerRef = useRef(owner); ownerRef.current = owner;
  const selectedRef = useRef(selectedId); selectedRef.current = selectedId;
  const editingRef = useRef(editing); editingRef.current = editing;
  const draftRef = useRef(draft); draftRef.current = draft;
  const detailRef = useRef(detail); detailRef.current = detail;
  const templateRef = useRef(template); templateRef.current = template;
  const publishKey = useRef("");
  const [reads] = useState(() => createMappingReadGate(() => {
    setRows([]); setCursor(null); setDefinitions([]); setDetail(null); setControl(null); setHead(null); setTemplate(null);
    setDraft(emptyMappingDraft()); setEditing(false); setRevokeReason(""); setLoading(false); setLoadingList(false); setValidating(false); setValidationBlocked(true);
    setNotice("当前读取权限或资料可见性已变化，旧配置内容已清除。原写请求仍由上方保留，可单独核对或撤销。");
  }));
  const backgroundRead = useRef<ReturnType<typeof reads.begin> | null>(null);

  async function loadControl(id: string) {
    const read = reads.begin("control"), capturedOwner = owner;
    try { const current = parseMappingControl(await reads.watch(read, enterprise<unknown>(`${prefix}/${encodeURIComponent(id)}/control`, { signal: read.signal }))); if (read.isCurrent() && ownerRef.current === capturedOwner && selectedRef.current === id) setControl(current); }
    catch (cause) { if (read.isCurrent() && ownerRef.current === capturedOwner) { setControl(null); setError((cause as Error).message); } }
  }
  async function loadList(after: string | null = null) {
    const read = reads.begin("list"), capturedOwner = owner; setLoadingList(true); setError("");
    try {
      const params = new URLSearchParams({ limit: "100" }); if (after) params.set("after_id", after);
      const result = parseMappingPage(await reads.watch(read, enterprise<unknown>(`${prefix}?${params}`, { signal: read.signal })));
      if (!read.isCurrent() || ownerRef.current !== capturedOwner) return;
      const selected = result.items.find(row => row.id === selectedRef.current);
      if (selected && !selected.can_read) { reads.clear(); setControl(selected); }
      setRows(previous => after && !selected?.can_read && selected ? result.items : after ? [...new Map([...previous, ...result.items].map(row => [row.id, row])).values()] : result.items); setCursor(result.next_cursor);
    } catch (cause) { if (read.isCurrent() && ownerRef.current === capturedOwner) { setRows([]); setCursor(null); setError((cause as Error).message); } }
    finally { if (read.isCurrent() && ownerRef.current === capturedOwner) setLoadingList(false); }
  }
  async function loadDefinitions() {
    const read = reads.begin("definitions"), capturedOwner = owner;
    try { const current = parseDefinitions(await reads.watch(read, enterprise<unknown>("/process-definitions", { signal: read.signal }))); if (read.isCurrent() && ownerRef.current === capturedOwner) setDefinitions(current); }
    catch (cause) { if (read.isCurrent() && ownerRef.current === capturedOwner) { setDefinitions([]); setTemplate(null); setError((cause as Error).message); } }
  }
  async function familyHead(current: MappingDetail, read: ReturnType<typeof reads.begin>) {
    const family: MappingSummary[] = []; let after: string | null = null; const seen = new Set<string>();
    do {
      const params = new URLSearchParams({ family_id: current.family_id, limit: "100" }); if (after) params.set("after_id", after);
      const page = parseMappingPage(await reads.watch(read, enterprise<unknown>(`${prefix}?${params}`, { signal: read.signal })));
      if (!read.isCurrent()) return null;
      if (page.items.some(row => row.family_id !== current.family_id)) throw new Error("映射版本链响应不一致，请重新核验。");
      const own = page.items.find(row => row.id === current.id); if (own && !own.can_read) { reads.clear(); setControl(own); return null; }
      family.push(...page.items); after = page.next_cursor;
      if (after && seen.has(after)) throw new Error("版本链分页重复，请重新核验。"); if (after) seen.add(after);
    } while (after);
    family.sort((a, b) => b.revision - a.revision);
    if (!family.length || (family[1] && family[0].revision === family[1].revision)) throw new Error("当前发布头不能完整确认，请重新核验。");
    return family[0];
  }
  async function loadDetail(id: string) {
    const read = reads.begin("detail"), capturedOwner = owner; setLoading(true); setDetail(null); setControl(null); setHead(null); setTemplate(null); setEditing(false); setDraft(emptyMappingDraft());
    try {
      const current = parseMappingDetail(await reads.watch(read, enterprise<unknown>(`${prefix}/${encodeURIComponent(id)}`, { signal: read.signal })));
      if (!read.isCurrent() || ownerRef.current !== capturedOwner || selectedRef.current !== id) return;
      if (!current.can_read) { reads.clear(); setControl(current); return; }
      setDetail(current); setControl(current);
      // A global page is not proof that it contains this family's latest head.
      const currentHead = await familyHead(current, read);
      if (read.isCurrent() && ownerRef.current === capturedOwner && selectedRef.current === id) setHead(currentHead);
    } catch (cause) {
      if (ownerRef.current !== capturedOwner || selectedRef.current !== id) return;
      if (denied(cause)) { setError("当前不能读取此配置正文，旧内容已清除。可核对本人控制状态。"); if ((cause as RequestError).status !== 401) void loadControl(id); }
      else if (read.isCurrent()) { setDetail(null); setHead(null); setError((cause as Error).message); void loadControl(id); }
    } finally { if (read.isCurrent() && ownerRef.current === capturedOwner) setLoading(false); }
  }
  function refresh() {
    reads.invalidate(); setRows([]); setCursor(null); setDefinitions([]); setDetail(null); setControl(null); setHead(null); setTemplate(null); setDraft(emptyMappingDraft()); setEditing(false); setError(""); setNotice(""); setValidating(false); setValidationBlocked(false); publishKey.current = "";
    void loadList(); void loadDefinitions(); if (selectedRef.current) void loadDetail(selectedRef.current);
  }
  async function revalidate() {
    if (backgroundRead.current?.isCurrent()) return;
    const read = reads.begin("background"), capturedOwner = owner, id = selectedRef.current;
    backgroundRead.current = read;
    const before = templateRef.current, previous = detailRef.current, editingBefore = editingRef.current;
    const identity = { definitionId: draftRef.current.definitionId, nodeId: draftRef.current.nodeId };
    setValidating(true);
    try {
      const pagePromise = reads.watch(read, enterprise<unknown>(`${prefix}?limit=100`, { signal: read.signal })).then(parseMappingPage).then(page => {
        if (read.isCurrent() && page.items.some(row => row.id === id && !row.can_read)) { const current = page.items.find(row => row.id === id)!; reads.clear(); setControl(current); }
        return page;
      });
      const definitionsPromise = reads.watch(read, enterprise<unknown>("/process-definitions", { signal: read.signal })).then(parseDefinitions);
      const detailPromise = id ? reads.watch(read, enterprise<unknown>(`${prefix}/${encodeURIComponent(id)}`, { signal: read.signal })).then(parseMappingDetail).then(async current => {
        if (!read.isCurrent()) return null;
        if (!current.can_read) { reads.clear(); setControl(current); return null; }
        return { current, currentHead: await familyHead(current, read) };
      }) : Promise.resolve(null);
      const templatePromise = editingBefore && identity.definitionId && identity.nodeId ? reads.watch(read, enterprise<unknown>(`${prefix}/templates/${encodeURIComponent(identity.definitionId)}/nodes/${encodeURIComponent(identity.nodeId)}`, { signal: read.signal })).then(parseTemplate) : Promise.resolve(null);
      const [page, nextDefinitions, selected, nextTemplate] = await Promise.all([pagePromise, definitionsPromise, detailPromise, templatePromise]);
      if (!read.isCurrent() || ownerRef.current !== capturedOwner) return;
      setRows(page.items); setCursor(page.next_cursor); setDefinitions(nextDefinitions);
      if (selectedRef.current === id && selected) { setDetail(selected.current); setControl(selected.current); setHead(selected.currentHead); }
      const sameEditor = editingBefore && editingRef.current && draftRef.current.definitionId === identity.definitionId && draftRef.current.nodeId === identity.nodeId && selectedRef.current === id;
      if (sameEditor) {
        if (mappingInputsChanged(previous, selected?.current ?? null, before, nextTemplate, selected?.currentHead?.id)) {
          setEditing(false); setDraft(emptyMappingDraft()); setTemplate(null); setNotice("实际模板、配置版本或当前发布头已经变化，旧编辑依据已失效。请重新选择当前版本修订；原写请求保持不变。");
        } else if (nextTemplate) setTemplate(nextTemplate);
      }
      setValidationBlocked(false);
    } catch (cause) { if (read.isCurrent() && ownerRef.current === capturedOwner) { setValidationBlocked(true); setError("当前依据尚未重新核验，草稿保留但暂不能发布。请重新核对。"); } }
    finally { if (backgroundRead.current === read) backgroundRead.current = null; if (read.isCurrent() && ownerRef.current === capturedOwner) setValidating(false); }
  }
  useEffect(() => {
    selectedRef.current = ""; setSelectedId(""); setRevokeReason(""); refresh(); return () => reads.invalidate();
  }, [owner]);
  const seenRevision = useRef({ owner, revision });
  useEffect(() => { const previous = seenRevision.current; seenRevision.current = { owner, revision }; if (previous.owner === owner && previous.revision !== revision) void revalidate(); }, [revision, owner]);
  useEffect(() => {
    if (!editing || !draft.definitionId || !draft.nodeId) { reads.begin("template"); setTemplate(null); return; }
    const read = reads.begin("template"), capturedOwner = owner, definitionId = draft.definitionId, nodeId = draft.nodeId; setTemplate(null);
    void (async () => {
      try {
        const current = parseTemplate(await reads.watch(read, enterprise<unknown>(`${prefix}/templates/${encodeURIComponent(definitionId)}/nodes/${encodeURIComponent(nodeId)}`, { signal: read.signal })));
        if (!read.isCurrent() || ownerRef.current !== capturedOwner) return;
        if (current.definition_id !== definitionId || current.source_node_id !== nodeId) throw new Error("实际AI节点响应不一致，请重新选择。");
        setTemplate(current);
      } catch (cause) { if (read.isCurrent() && ownerRef.current === capturedOwner) { setTemplate(null); setError((cause as Error).message); } }
    })();
    return () => { reads.begin("template"); };
  }, [draft.definitionId, draft.nodeId, editing, owner]);

  const pending = pendingBridgeCommands(owner);
  const unknownInitial = pending.some(command => {
    if (command.kind !== "mapping_publish") return false;
    try { return JSON.parse(command.body).previous_id == null; } catch { return true; }
  });
  const family = control?.family_id ?? publishKey.current;
  const locked = busy || pending.some(command => command.taskId === `mapping-family:${family}`) || (!control && unknownInitial);
  const stopPending = !!control && pending.some(command => command.kind === "mapping_revoke" && command.path === `/enterprise/proposal-mappings/${encodeURIComponent(control.id)}/revoke`);
  function choose(id: string) { reads.begin("background"); setValidating(false); setValidationBlocked(false); reads.begin("control"); reads.begin("template"); selectedRef.current = id; setSelectedId(id); setError(""); setNotice(""); setRevokeReason(""); publishKey.current = ""; void loadDetail(id); }
  function createNew() {
    if (busy || unknownInitial) return;
    reads.begin("background"); setValidating(false); setValidationBlocked(false); reads.begin("detail"); reads.begin("control"); reads.begin("template"); selectedRef.current = ""; setSelectedId(""); setControl(null); setDetail(null); setHead(null); setTemplate(null); setDraft(emptyMappingDraft()); setEditing(true); setError(""); setNotice(""); publishKey.current = crypto.randomUUID();
  }
  function revise() {
    if (!detail?.can_read || !detail.spec || !control || control.revoked || head?.id !== control.id || locked || validating || validationBlocked) return;
    setDraft(draftFromMapping(detail)); setTemplate(null); setEditing(true); setError(""); setNotice("发布将新增一版，不覆写旧版或已有流程的固定快照。请核对当前模板与字段。"); publishKey.current = crypto.randomUUID();
  }
  function publish(event: FormEvent) {
    event.preventDefault(); if (locked || validating || validationBlocked || !template) return;
    const errors = validateMappingDraft(draft); if (errors.length) { setError(errors.join(" ")); return; }
    try { onCommand(publishMappingCommand(owner, draft, template, publishKey.current, control ?? undefined, head?.id)); setEditing(false); setDraft(emptyMappingDraft()); setTemplate(null); }
    catch (cause) { setError((cause as Error).message); }
  }
  function revoke() { if (!control || busy || stopPending) return; try { onCommand(revokeMappingCommand(owner, control, revokeReason)); } catch (cause) { setError((cause as Error).message); } }
  function update<K extends keyof MappingDraft>(key: K, value: MappingDraft[K]) { setDraft(previous => ({ ...previous, [key]: value })); }
  const definition = definitions.find(row => row.id === draft.definitionId), outputs = template ? outputPointers(template.output_schema) : [];
  return <section className="tb-proposal-mappings" aria-label="产物到业务的映射配置">
    <header className="tb-detail-heading"><div><h3>映射版本管理</h3><p>只管理映射配置。发布配置不证明产物已验证、材料真实存在或业务已接续运行，正式办理仍须当前委托与人工审批。</p></div><div className="tb-actions"><button type="button" className="ent-button" disabled={busy} onClick={refresh}>重新核对</button><button type="button" className="ent-button primary" disabled={busy || unknownInitial} onClick={createNew}>新建映射</button></div></header>
    {validating && <p role="status">正在重新核验当前依据；未变的编辑草稿保留，核验完成前暂不发布。</p>}{error && <p className="ent-error" role="alert">{error}</p>}{notice && <p className="tb-notice" role="status">{notice}</p>}
    {unknownInitial && <p className="tb-pending">初版发布结果待核对。请在上方核对或重试同一原请求，不能另换发布键重复创建。</p>}
    <div className="tb-map-layout"><aside className="tb-map-list"><h4>我的发布版本</h4><p className="tb-help">已加载 {rows.length} 份配置；列表不代表全部总数。</p>{rows.map(row => <button type="button" key={row.id} className={`tb-task ${selectedId === row.id ? "selected" : ""}`} onClick={() => choose(row.id)}><strong>{controlLabel(row)}</strong>{row.can_read && <span>{definitions.find(item => item.id === row.definition_id)?.name ?? "已发布模板"} · 模板版本 {row.definition_version}</span>}</button>)}{!rows.length && !loadingList && <p className="tb-empty">尚未加载可见配置。可新建初版或重新核对当前权限。</p>}{loadingList && <p role="status">正在读取配置摘要…</p>}{cursor && <button type="button" className="ent-button" disabled={loadingList} onClick={() => void loadList(cursor)}>加载下一页</button>}</aside>
      <div className="tb-map-detail" aria-busy={loading}>{loading && <p role="status">正在核对当前正文与版本链…</p>}
        {control && <div className="tb-map-control"><h4>{detail?.can_read ? controlLabel(detail) : "受保护配置"}</h4><p>第 {control.revision} 版 · {control.revoked ? "已撤销，不能准备新执行" : "尚未撤销"}</p>{head && head.id !== control.id && <p className="tb-help">此版为历史版本。已有流程保留固定快照，新修订须从当前发布头开始。<button type="button" className="ent-button" onClick={() => choose(head.id)}>查看当前发布头</button></p>}{detail?.can_read && !editing && <button type="button" className="ent-button" disabled={locked || validating || validationBlocked || control.revoked || head?.id !== control.id} onClick={revise}>沿当前发布头修订</button>}{!control.revoked && <div className="tb-form-grid"><label>撤销此版的原因<input value={revokeReason} onChange={event => setRevokeReason(event.target.value)} maxLength={2000}/></label><button className="ent-button danger" type="button" disabled={busy || stopPending || !revokeReason.trim()} onClick={revoke}>撤销此版映射</button></div>}<p className="tb-help">撤销单独办理，即使发布结果未知也可停止已知版本；撤销不等同取消已有业务或删除历史。</p></div>}
        {!editing && detail && <PublishedMappingSnapshot detail={detail}/>}
        {!editing && !control && !loading && <p className="tb-empty">选择已发布版本，或新建映射。仅实际AI节点可作为产物来源。</p>}
        {editing && <form className="tb-map-form" onSubmit={publish}><fieldset disabled={locked}><legend>{control ? `发布第${control.revision + 1}版` : "发布初版配置"}</legend>
          <div className="tb-form-grid"><label>实际流程模板<select required value={draft.definitionId} onChange={event => { setTemplate(null); setDraft(previous => ({ ...previous, definitionId: event.target.value, nodeId: "" })); }}><option value="">选择含AI节点的实际模板</option>{definitions.map(row => <option key={row.id} value={row.id}>{row.name} · 版本 {row.version}</option>)}</select></label><label>实际AI节点<select required value={draft.nodeId} onChange={event => { setTemplate(null); update("nodeId", event.target.value); }}><option value="">选择实际AI节点</option>{definition?.nodes.map((node, index) => <option key={node.id} value={node.id}>节点 {index + 1} · {node.goal.slice(0, 100)}</option>)}</select></label><label>供应商工作台操作<select value={draft.operation} onChange={event => { update("operation", event.target.value as SupplierOperation); }} >{Object.entries(supplierOperations).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label></div>
          <p className="tb-help">{template ? `已从服务器读取本节点实际Schema与版本 ${template.definition_version} 的摘要；发布采用该固定值。` : "选择节点后读取服务器实际Schema，未读取前不能发布。"} 审核人仅由正式委托绑定；业务责任人与联系人可见性仅允许本人在固定字段中明确指定。</p>
          {template && <details><summary>实际输出路径提示（不保证每次产物都含该字段）</summary>{outputs.length ? <ul className="tb-map-pointers">{outputs.map(path => <li key={path}><code>{path}</code></li>)}</ul> : <p className="tb-help">此Schema没有直接属性提示。可按其实际结构输入规范Pointer；本地提示不解析所有Schema引用。</p>}</details>}
          <RulesEditor title="业务动态映射" id="proposal-business" maximum={200} fields={draft.fields} targets={mappingTargets(draft.operation, true)} outputs={outputs} onChange={value => update("fields", value)}/>
          <details className="tb-map-fixed"><summary>固定业务字段 · JSON高级编辑</summary><p className="tb-help">键须为明确目标Pointer，例如 /reason、/data/legal_name。金额与数量使用字符串；实际引用仍由服务器核对。不能固定操作、审核人、租户、授权或整包请求。</p><label>固定字段JSON<textarea rows={7} spellCheck={false} value={draft.fixedFields} onChange={event => update("fixedFields", event.target.value)}/></label><details><summary>本操作可固定的字段路径</summary><ul className="tb-map-pointers">{mappingTargets(draft.operation).map(path => <li key={path}><code>{path}</code></li>)}</ul></details></details>
          <fieldset className="tb-choices"><legend>独立材料映射</legend><label>材料来源类型<select value={draft.materialKind} onChange={event => { update("materialKind", event.target.value as MappingDraft["materialKind"]); update("materialFields", []); update("materialFixedFields", "{}"); }}><option value="none">暂不配置，后续明确需要原件</option><option value="task_input">同根任务输入原件</option><option value="workspace_generated">工作区生成文件（非官方证明）</option></select></label><p className="tb-help">这里仅配置引用和校验字段，不上传文件，也不证明文件真实存在。生成文件不能冒充官方证明，正式上传仍须受控材料通道。</p>{draft.materialKind !== "none" && <><RulesEditor title="材料动态映射" id="proposal-material" maximum={20} fields={draft.materialFields} targets={materialTargets(draft.materialKind)} outputs={outputs} onChange={value => update("materialFields", value)}/><label>材料固定字段JSON<textarea rows={4} spellCheck={false} value={draft.materialFixedFields} onChange={event => update("materialFixedFields", event.target.value)}/></label></>}</fieldset>
          <label>本次发布或修订原因<textarea required rows={2} maxLength={2000} value={draft.reason} onChange={event => update("reason", event.target.value)}/></label><div className="tb-actions"><button className="ent-button primary" disabled={locked || validating || validationBlocked || !template}>{control ? "发布新修订版" : "发布初版映射"}</button><button className="ent-button" type="button" disabled={busy} onClick={() => { setEditing(false); setDraft(emptyMappingDraft()); setTemplate(null); }}>收起编辑</button></div><p className="tb-help">相同发布键只允许同一原请求。未知结果请在上方核对；此处不会自动创建正式来源或开始执行。</p>
        </fieldset></form>}
      </div>
    </div>
  </section>;
}
