import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { BookOpen, Braces, CalendarClock, Check, ChevronRight, Copy, FileCode2, History, KeyRound, Monitor, Pause, Pencil, Play, Plus, RefreshCw, ShieldCheck, Trash2 } from "lucide-react";
import { ApiRequestError, workspaceFetch } from "../zh/api";
import { errorText, id, label, mutate, request, timestamp } from "./api";
import type { Row } from "./api";
import { Content, Empty, Modal, Status } from "./components";
import { LearningPanel } from "./LearningPanel";

export type Feature = "memories" | "skills" | "routines" | "canvases" | "devices";
export const featureInfo: Record<Feature, { title: string; singular: string; description: string; icon: typeof BookOpen }> = {
  memories: { title: "长期记忆", singular: "记忆", description: "保留有效经验，也随时纠正不再适用的内容。", icon: BookOpen },
  skills: { title: "技能版本", singular: "技能", description: "将经过验证的方法保存为技能，按版本发布和回退。", icon: Braces },
  routines: { title: "例行任务", singular: "例行任务", description: "在指定时间推进工作，查看每次实际执行的结果。", icon: CalendarClock },
  canvases: { title: "交互画布", singular: "画布", description: "把结果做成可查看的图表、页面和小工具。", icon: FileCode2 },
  devices: { title: "执行设备", singular: "设备", description: "管理本人设备、执行能力和人工控制租约。", icon: Monitor },
};

export function Features({ feature, assistantId, sessionId, assignmentId, failure }: { feature: Feature; assistantId: string; sessionId: string; assignmentId?: string; failure: (error: unknown) => void }) {
  const [items, setItems] = useState<Row[]>([]), [loading, setLoading] = useState(true), [busy, setBusy] = useState(false);
  const [error, setError] = useState(""), [editor, setEditor] = useState<Row | null>(null), [selected, setSelected] = useState<Row | null>(null);
  const [preview, setPreview] = useState<{ title: string; html: string } | null>(null), [secret, setSecret] = useState<Row | null>(null);
  const [runs, setRuns] = useState<Row[] | null>(null), [versionEditor, setVersionEditor] = useState(false), [teamVersion, setTeamVersion] = useState<Row | null>(null);
  const generation = useRef(0);
  const saveAttempt = useRef<{ fingerprint: string; key: string } | null>(null);
  const routineAttempt = useRef<{ routineId: string; eventId: string; key: string } | null>(null);
  const info = featureInfo[feature], Icon = info.icon;
  const query = feature === "devices" ? "" : `?assistant_id=${id(assistantId)}${feature === "routines" && sessionId ? `&session_id=${id(sessionId)}` : ""}`;
  const load = useCallback(async (signal?: AbortSignal) => {
    const current = generation.current;
    const data = await request<{ items: Row[] }>(`/${feature}${query}`, { signal });
    if (current !== generation.current || signal?.aborted) return;
    setItems(data.items || []);
    setSelected(previous => previous ? (data.items || []).find(item => item.id === previous.id) || null : null);
  }, [feature, query]);
  useEffect(() => {
    generation.current += 1;
    const controller = new AbortController();
    setLoading(true); setItems([]); setSelected(null); setEditor(null); setError(""); setRuns(null);
    void load(controller.signal).catch(fault => { if (!controller.signal.aborted) { setError((fault as Error).message); failure(fault); } }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => { controller.abort(); generation.current += 1; };
  }, [load, failure]);

  async function execute(action: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true); setError("");
    try { await action(); await load(); }
    catch (fault) { if (fault instanceof ApiRequestError && [401, 403].includes(fault.status)) { setItems([]); setSelected(null); setEditor(null); setPreview(null); setSecret(null); setRuns(null); } setError((fault as Error).message); failure(fault); }
    finally { setBusy(false); }
  }
  async function save(body: Row) {
    const creating = !editor?.id;
    const scope = feature === "devices" ? {} : feature === "routines" ? { session_id: sessionId } : feature === "skills" ? { assistant_id: assistantId } : { assistant_id: assistantId, ...(sessionId ? { session_id: sessionId } : {}) };
    const path = `/${feature}${creating ? "" : `/${id(editor?.id)}`}`, command = { ...body, ...(creating ? scope : { version: editor?.version }) };
    const fingerprint = JSON.stringify([path, command]);
    if (!saveAttempt.current || saveAttempt.current.fingerprint !== fingerprint) saveAttempt.current = { fingerprint, key: crypto.randomUUID() };
    const result = await mutate(path, command, creating ? "POST" : "PATCH", saveAttempt.current.key);
    saveAttempt.current = null;
    if (feature === "devices" && result.token) setSecret(result);
    setEditor(null);
  }
  async function runRoutine(item: Row) {
    if (!routineAttempt.current || routineAttempt.current.routineId !== item.id) routineAttempt.current = { routineId: item.id, eventId: crypto.randomUUID(), key: crypto.randomUUID() };
    await mutate(`/routines/${id(item.id)}/run`, { event_id: routineAttempt.current.eventId }, "POST", routineAttempt.current.key);
    routineAttempt.current = null;
  }
  async function openPreview(item: Row) {
    const response = await workspaceFetch(`/platform/v1/ai/canvases/${id(item.id)}/preview`);
    if (!response.ok) throw new ApiRequestError(response.status === 401 ? "登录已过期，请重新登录。" : `无法打开画布 (${response.status})`, response.status);
    const html = await response.text(); setPreview({ title: item.title || "画布预览", html });
  }

  return <section className="as-features" aria-label={info.title}>
    <div className="as-feature-heading"><div><span className="as-eyebrow">助理的工作方式</span><h1><Icon size={25} />{info.title}</h1><p>{info.description}</p></div><div className="as-row"><button className="as-icon" title="刷新" aria-label="刷新列表" onClick={() => { void execute(() => load()); }} disabled={busy}><RefreshCw size={17} /></button><button className="as-primary" disabled={busy || (!assistantId && feature !== "devices") || (["routines", "canvases"].includes(feature) && !sessionId)} onClick={() => setEditor({})}><Plus size={16} />新建{info.singular}</button></div></div>
    {error && <div className="as-notice as-notice-error" role="alert">{error}</div>}
    {feature === "routines" && !sessionId && <div className="as-notice">先选择一个会话，让例行任务沿用该会话的身份与授权。</div>}
    {feature === "memories" && <LearningPanel assistantId={assistantId} failure={failure} />}
    {loading ? <div className="as-loading" role="status">正在读取{info.title}…</div> : !items.length ? <Empty icon={<Icon size={28} />} title={`还没有${info.singular}`}>{feature === "devices" ? "创建设备凭据后，由自己的设备代理连接。" : `点击“新建${info.singular}”开始，记录会保存在当前助理下。`}</Empty> : <div className={`as-resource-layout${selected ? " as-has-detail" : ""}`}>
      <div className="as-resource-list">{items.map(item => <article className={`as-resource-card${selected?.id === item.id ? " selected" : ""}`} key={item.id}>
        <button className="as-resource-select" onClick={() => { setSelected(item); setRuns(null); }}><span className="as-resource-symbol"><Icon size={18} /></span><span><strong>{item.name || item.title || (feature === "memories" ? String(item.content || "记忆").slice(0, 40) : item.id)}</strong><small>{feature === "routines" ? `${item.cron} · ${item.timezone}` : feature === "devices" ? (item.online ? item.capabilities || [] : item.allowed_capabilities || []).join(" · ") || (item.online ? "未声明执行能力" : "等待设备连接") : timestamp(item.updated_at || item.created_at)}</small></span><ChevronRight size={16} /></button>
        {feature === "memories" && <p className="as-clamp">{item.content}</p>}
        <div className="as-resource-footer">{feature === "devices" ? <Status value={item.revoked_at ? "revoked" : item.online ? "online" : item.status || "offline"} /> : feature === "routines" ? <Status value={item.enabled ? "active" : "disabled"} /> : <span>版本 {item.version || 1}{item.scope ? ` · ${label(item.scope)}` : ""}</span>}<span>{feature === "skills" ? `${item.versions?.length || 1} 个版本` : feature === "routines" ? item.last_error ? "最近运行异常" : item.next_run_at ? `下次 ${timestamp(item.next_run_at)}` : "尚未安排" : ""}</span></div>
      </article>)}</div>
      {selected && <aside className="as-resource-detail"><div className="as-section-heading"><h2>{selected.name || selected.title || info.singular}</h2><button className="as-icon" aria-label="关闭详情" onClick={() => setSelected(null)}>×</button></div>
        <div className="as-resource-actions">
          {!["skills", "devices"].includes(feature) && <button disabled={busy} onClick={() => setEditor(selected)}><Pencil size={14} />编辑</button>}
          {feature === "memories" && <button disabled={busy} className="as-danger" onClick={() => { if (confirm("删除这条记忆？后续任务将不再使用它。")) void execute(async () => { await mutate(`/memories/${id(selected.id)}?version=${id(selected.version)}`, { version: selected.version }, "DELETE"); setSelected(null); }); }}><Trash2 size={14} />删除</button>}
          {feature === "canvases" && <button disabled={busy} onClick={() => { void execute(() => openPreview(selected)); }}><Play size={14} />安全预览</button>}
          {feature === "skills" && <button disabled={busy} onClick={() => setVersionEditor(true)}><Plus size={14} />新建版本</button>}
          {feature === "routines" && <><button disabled={busy} onClick={() => { void execute(() => mutate(`/routines/${id(selected.id)}`, { version: selected.version, enabled: !selected.enabled }, "PATCH")); }}>{selected.enabled ? <Pause size={14} /> : <Play size={14} />}{selected.enabled ? "暂停" : "启用"}</button><button disabled={busy} onClick={() => { void execute(() => runRoutine(selected)); }}><Play size={14} />立即运行</button><button disabled={busy} onClick={() => { void execute(async () => setRuns((await request(`/routines/${id(selected.id)}/runs`)).items || [])); }}><History size={14} />运行记录</button><button disabled={busy} onClick={() => { void execute(async () => setSecret(await mutate(`/routines/${id(selected.id)}/webhook-token`, { version: selected.version }))); }}><KeyRound size={14} />触发凭据</button></>}
          {feature === "devices" && !selected.revoked_at && <><button disabled={busy || !selected.online} onClick={() => { void execute(async () => setSecret({ lease: await mutate(`/devices/${id(selected.id)}/lease`, { holder: "human", ttl_seconds: 60, version: selected.version }), device_id: selected.id })); }}><Monitor size={14} />人工控制 60 秒</button>{selected.lease && <button disabled={busy} onClick={() => { void execute(() => mutate(`/devices/${id(selected.id)}/lease/release`, { lease_id: selected.lease.id })); }}>释放控制权</button>}<button disabled={busy} className="as-danger" onClick={() => { if (confirm("撤销此设备的连接与控制权限？")) void execute(() => mutate(`/devices/${id(selected.id)}/revoke`, { version: selected.version })); }}><ShieldCheck size={14} />撤销设备</button></>}
        </div>
        {feature === "memories" && <><Content text={selected.content || ""} /><dl className="as-metadata"><dt>来源</dt><dd>{typeof selected.source === "string" ? selected.source : selected.source?.kind || "手动记录"}</dd><dt>可信度</dt><dd>{selected.confidence === undefined ? "未标注" : `${Math.round(selected.confidence * 100)}%`}</dd><dt>有效期</dt><dd>{selected.expires_at ? timestamp(selected.expires_at) : "未设置"}</dd></dl></>}
        {feature === "skills" && <><p className="as-muted">当前发布版本 {selected.published_version_id || "尚未发布"}</p><div className="as-version-list">{(selected.versions || []).map((version: Row) => <section key={version.id}><div className="as-row"><strong>版本 {version.number}</strong>{version.id === selected.active_version_id && <span className="as-badge">当前</span>}{version.id === selected.published_version_id && <Check size={14} />}</div><small className="as-muted">{timestamp(version.created_at)}</small><Content text={version.content || ""} />{version.evaluation && <p className="as-notice">评测：{version.evaluation.passed ? "已通过" : "未通过"} · {version.evaluation.evidence}</p>}<div className="as-resource-actions"><button disabled={busy || !version.evaluation?.passed || version.id === selected.published_version_id} onClick={() => { void execute(() => mutate(`/skills/${id(selected.id)}/publish`, { version: selected.version, target_version_id: version.id, scope: "private" })); }}>发布供自己使用</button>{assignmentId && <button disabled={busy || !version.evaluation?.passed} onClick={() => setTeamVersion(version)}>发布给团队</button>}{version.id !== selected.active_version_id && <button disabled={busy} onClick={() => { void execute(() => mutate(`/skills/${id(selected.id)}/rollback`, { version: selected.version, target_version_id: version.id })); }}>回退到此版本</button>}</div></section>)}</div></>}
        {feature === "routines" && <><Content text={selected.content || ""} /><dl className="as-metadata"><dt>触发时间</dt><dd>{selected.cron}</dd><dt>时区</dt><dd>{selected.timezone}</dd><dt>最近运行</dt><dd>{timestamp(selected.last_run_at) || "尚未运行"}</dd><dt>下次运行</dt><dd>{timestamp(selected.next_run_at) || "尚未安排"}</dd></dl>{selected.last_error && <p className="as-notice as-notice-error">{errorText(selected.last_error)}</p>}{runs && <div className="as-run-history"><h3>运行记录</h3>{runs.length ? runs.map(run => <article key={run.id}><Status value={run.turn_status || run.status} /><small>{timestamp(run.created_at)}</small>{run.error && <p>{typeof run.error === "string" ? run.error : JSON.stringify(run.error)}</p>}{run.turn_id && <span className="as-muted">轮次 {run.turn_id}</span>}</article>) : <p className="as-muted">尚无运行记录。</p>}</div>}</>}
        {feature === "canvases" && <><p className="as-muted">预览在隔离沙箱内运行。</p><pre className="as-code-preview">{selected.html}</pre></>}
        {feature === "devices" && <><dl className="as-metadata"><dt>设备状态</dt><dd>{label(selected.status || (selected.online ? "online" : "offline"))}</dd><dt>最近连接</dt><dd>{timestamp(selected.last_seen_at || selected.last_seen) || "尚未连接"}</dd><dt>可用能力</dt><dd>{(selected.capabilities || []).join("、") || "未声明"}</dd></dl><p className="as-notice">此设备通道目前提供诊断与工作区文件操作。浏览器、终端和远程桌面请使用右侧“执行电脑”。</p></>}
      </aside>}
    </div>}
    {editor && <Modal title={`${editor.id ? "编辑" : "新建"}${info.singular}`} close={() => { if (!busy) setEditor(null); }} wide={feature === "canvases"}><ResourceEditor feature={feature} item={editor} busy={busy} error={error} save={body => { void execute(() => save(body)); }} /></Modal>}
    {versionEditor && selected && <Modal title="添加技能版本" close={() => { if (!busy) setVersionEditor(false); }}><form className="as-form" onSubmit={event => { event.preventDefault(); const data = new FormData(event.currentTarget); void execute(async () => { await mutate(`/skills/${id(selected.id)}/versions`, { version: selected.version, content: data.get("content"), ...(data.get("passed") ? { evaluation: { passed: true, evidence: data.get("evidence") } } : {}) }); setVersionEditor(false); }); }}><label>方法与适用条件<textarea name="content" rows={9} required defaultValue={selected.versions?.find((item: Row) => item.id === selected.active_version_id)?.content || ""} /></label><label>评测依据<textarea name="evidence" rows={3} placeholder="填写实际手动评审或测试记录、任务或报告的引用；未评审时先保存候选版本。" /></label><label className="as-check"><input name="passed" type="checkbox" />已完成手动评审或测试，且上述依据证明通过</label><button className="as-primary" disabled={busy}>保存候选版本</button></form></Modal>}
    {teamVersion && selected && <Modal title="发布团队技能" close={() => { if (!busy) setTeamVersion(null); }}><form className="as-form" onSubmit={event => { event.preventDefault(); void execute(async () => { await mutate(`/skills/${id(selected.id)}/publish`, { version: selected.version, target_version_id: teamVersion.id, scope: "team", assignment_id: assignmentId, reviewed_for_team: true }); setTeamVersion(null); }); }}><p className="as-notice">发布“{selected.name}”版本 {teamVersion.number}。团队技能的内容和依据必须适合此任职的共享范围。</p><label className="as-check"><input type="checkbox" required />我已核对共享内容和来源，确认不包含私有会话或无权共享的信息</label><button className="as-primary" disabled={busy || !assignmentId}>发布给团队</button></form></Modal>}
    {preview && <Modal title={preview.title} close={() => setPreview(null)} wide><iframe className="as-canvas-preview" title={preview.title} sandbox="allow-scripts" referrerPolicy="no-referrer" srcDoc={preview.html} /></Modal>}
    {secret && <Modal title={secret.lease ? "人工控制租约" : "保存连接凭据"} close={() => setSecret(null)}><div className="as-form"><p className="as-notice">{secret.lease ? "控制权以服务端租约状态和有效期为准。" : "凭据仅本次显示。请保存在自己的设备或触发服务中。"}</p><Secret value={JSON.stringify(secret, null, 2)} />{secret.lease && <button disabled={busy} onClick={() => { void execute(async () => { await mutate(`/devices/${id(secret.device_id)}/lease/release`, { lease_id: secret.lease.id || secret.lease.lease_id }); setSecret(null); }); }}>释放控制权</button>}</div></Modal>}
  </section>;
}

function Secret({ value }: { value: string }) {
  const [copied, setCopied] = useState(false), [error, setError] = useState("");
  return <><textarea className="as-secret" aria-label="一次性连接凭据" value={value} readOnly rows={10} /><button onClick={() => { void navigator.clipboard.writeText(value).then(() => setCopied(true)).catch(() => setError("无法自动复制，请选中上方内容手动复制。")); }}>{copied ? <Check size={15} /> : <Copy size={15} />}{copied ? "已复制" : "复制凭据"}</button>{error && <p role="alert">{error}</p>}</>;
}

function ResourceEditor({ feature, item, busy, error, save }: { feature: Feature; item: Row; busy: boolean; error: string; save: (body: Row) => void }) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const data = new FormData(event.currentTarget), body: Row = {};
    for (const [key, value] of data.entries()) body[key] = value;
    if (feature === "routines") body.enabled = data.get("enabled") === "on";
    if (feature === "devices") body.capabilities = String(data.get("capabilities") || "").split(",").map(value => value.trim()).filter(Boolean);
    if (feature === "memories") { if (body.source) body.source = { kind: "manual", uri: body.source }; else delete body.source; }
    if (feature === "memories") { body.confidence = Number(data.get("confidence")) / 100; body.expires_at = data.get("expires_at") ? new Date(String(data.get("expires_at"))).toISOString() : null; }
    save(body);
  }
  const fields: ReactNode = feature === "memories" ? <><label>记忆内容<textarea name="content" required rows={7} defaultValue={item.content} placeholder="记录偏好、验证过的方法或需要持续保留的事实。" /></label><label>来源链接，可选<input name="source" type="url" defaultValue={item.source?.uri || ""} placeholder="https://…" /></label><div className="as-form-grid"><label>可信度（%）<input name="confidence" type="number" min={0} max={100} step={1} required defaultValue={Math.round((item.confidence ?? 1) * 100)} /></label><label>有效期，可选<input name="expires_at" type="datetime-local" defaultValue={item.expires_at ? new Date(new Date(item.expires_at).getTime() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16) : ""} /></label></div></> : feature === "devices" ? <><label>设备名称<input name="name" required defaultValue={item.name} placeholder="例如：我的开发电脑" maxLength={120} /></label><label>声明能力，使用英文逗号分隔<input name="capabilities" placeholder="diagnostics, workspace_files" defaultValue={(item.capabilities || ["diagnostics"]).join(", ")} /></label><p className="as-notice">当前支持设备诊断（diagnostics）与工作区文件（workspace_files）。保存后生成一次性设备令牌，设备代理连接后才会显示在线。</p></> : <><label>{feature === "canvases" ? "画布标题" : "名称"}<input name={feature === "canvases" ? "title" : "name"} required maxLength={200} defaultValue={item.name || item.title} /></label>{feature === "canvases" ? <label>HTML 内容<textarea className="as-code-input" name="html" rows={14} required defaultValue={item.html} placeholder={'<!doctype html>\n<html lang="zh-CN">\n<body>…</body>\n</html>'} /></label> : <label>{feature === "routines" ? "工作目标" : "技能方法"}<textarea name="content" rows={7} required defaultValue={item.content} /></label>}{feature === "routines" && <><div className="as-form-grid"><label>计划（Cron）<input name="cron" required defaultValue={item.cron || "0 9 * * 1-5"} placeholder="0 9 * * 1-5" /></label><label>时区<input name="timezone" required defaultValue={item.timezone || "Asia/Shanghai"} /></label></div><p className="as-muted">上例为周一至周五上午 9:00。依次填写分钟、小时、日、月、星期。</p><label className="as-check"><input name="enabled" type="checkbox" defaultChecked={item.enabled ?? true} />启用此例行任务</label></>}</>;
  return <form className="as-form" onSubmit={submit}>{fields}{error && <p className="as-notice as-notice-error" role="alert">{error}</p>}<button className="as-primary" disabled={busy}>{busy ? "正在保存…" : "保存"}</button></form>;
}






