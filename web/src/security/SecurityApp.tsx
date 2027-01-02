import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, ArrowLeft, Bot, Boxes, FileCheck2, FileSearch, Hexagon, LayoutDashboard, LoaderCircle, LogOut, Menu, Network, Play, Plus, RefreshCw, Settings2, ShieldAlert, ShieldCheck, Workflow, X } from "lucide-react";
import { api, ApiRequestError } from "../zh/api";
import { ReadOrder } from "../zh/workspace-read";
import { useAccountGuard, useWorkspaceAccount } from "../zh/use-account-guard";
import { Login } from "../zh/pages/Login";
import { command, downloadReport, id, readWorkspace } from "./api";
import type { ReportFormat } from "./api";
import { Commercial } from "./Commercial";
import { AssetImport } from "./AssetImport";
import { Empty, Notice, Status } from "./components";
import { AssetForm, FindingForm, ProjectForm, ReportForm, RunForm, TrafficForm, projectDomainDeniedMessage } from "./forms";
import { Inspector } from "./Inspector";
import { ProjectEntryHome } from "./ProjectDrafts";
import "./project-entry-home.css";
import { activeRun, emptyCatalog, items, normalizeWorkspace, stamp, text } from "./model";
import type { Catalog, Inspect, Row, View, Workspace } from "./model";
import { canStartProjectTest, Capabilities, WorkspaceView } from "./views";
import type { FormName } from "./views";

const navigation = [
  { key: "overview", label: "测试工作台", icon: LayoutDashboard },
  { key: "assets", label: "资产清单", icon: Boxes },
  { key: "runs", label: "运行与工蜂", icon: Workflow },
  { key: "coverage", label: "测试覆盖", icon: Network },
  { key: "evidence", label: "证据与流量", icon: FileSearch },
  { key: "findings", label: "观察与问题", icon: ShieldAlert },
  { key: "reports", label: "报告与复测", icon: FileCheck2 },
  { key: "events", label: "执行记录", icon: Activity },
  { key: "scope", label: "范围与规则", icon: ShieldCheck },
  { key: "commercial", label: "验证工具箱", icon: FileSearch },
  { key: "capabilities", label: "能力与适配器", icon: Settings2 },
] as const;

type WorkbenchForm = FormName | "new-project" | "project-drafts";
function independentForm(form: WorkbenchForm | null) {
  return form === "new-project" || form === "project-drafts" ? form : null;
}

export function SecurityApp() {
  const { user, booting, error, login, expire } = useWorkspaceAccount();
  if (booting) return <div className="sc-boot"><Hexagon size={30} /><span>正在核对登录账户…</span></div>;
  if (!user) return <><div className="as-login-label"><a href="/assistant/">← 普通助理</a><span>安全测试工作区 · 共用账户登录</span></div>{error && <div role="alert" className="as-auth-error">{error}</div>}<Login onLogin={login} /></>;
  return <Workbench key={`${user.tenant_id}:${user.user_id || user.id}`} user={user} expire={expire} />;
}

function Workbench({ user, expire }: { user: Row; expire: (message?: string) => void }) {
  const verifyAccount = useAccountGuard(user, expire);
  const catalogReads = useRef(new ReadOrder()), spaceReads = useRef(new ReadOrder());
  const owner = `${user.tenant_id}:${user.user_id || user.id}`;
  const params = new URLSearchParams(location.search);
  const [catalog, setCatalog] = useState<Catalog>(emptyCatalog), [loadedSpace, setSpace] = useState<Workspace | null>(null);
  const [projectId, setProjectId] = useState(params.get("project") || ""), [view, setView] = useState<View>(navigation.some(item => item.key === params.get("view")) ? params.get("view") as View : "overview");
  const space = loadedSpace?.project.id === projectId ? loadedSpace : null;
  const [loading, setLoading] = useState(true), [projectLoading, setProjectLoading] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState(""), [formError, setFormError] = useState("");
  const [form, setForm] = useState<WorkbenchForm | null>(null), [editingFinding, setEditingFinding] = useState<Row | undefined>(), [inspection, setInspection] = useState<Inspect | null>(null);
  const creating = !!independentForm(form);
  const [initialDraft, setInitialDraft] = useState<Row>(), [drafts, setDrafts] = useState<Row[] | null>(null);
  const [catalogReady, setCatalogReady] = useState(false);
  const [draftError, setDraftError] = useState(""), [draftRevision, setDraftRevision] = useState(0);
  const draftRequest = useRef(0), previousProject = useRef(projectId);
  const [mobileOpen, setMobileOpen] = useState(false), [runId, setRunId] = useState(""), [connection, setConnection] = useState("connecting"), [lastSync, setLastSync] = useState<number | null>(null), [refreshKey, setRefreshKey] = useState(0);
  const live = useRef(true), epoch = useRef(0), authEpoch = useRef(0), working = useRef(false), currentProject = useRef(projectId); currentProject.current = projectId;
  const downloadAbort = useRef<AbortController | null>(null);
  const eventCursor = useRef(0);
  useEffect(() => { live.current = true; return () => { live.current = false; epoch.current += 1; authEpoch.current += 1; downloadAbort.current?.abort(); }; }, []);
  const failure = useCallback((fault: unknown, fromProjectRead = false) => {
    if (!live.current || (fault as Error).name === "AbortError") return;
    if (fault instanceof ApiRequestError && fault.status === 403) verifyAccount();
    if (fault instanceof ApiRequestError && fault.status === 401) {
      authEpoch.current += 1; epoch.current += 1; downloadAbort.current?.abort(); setCatalog(emptyCatalog); setSpace(null); setInspection(null); setForm(null); expire(); return;
    }
    if (fault instanceof ApiRequestError && [403, 404].includes(fault.status)) { epoch.current += 1; setSpace(null); setInspection(null); setForm(fromProjectRead ? independentForm : null); setProjectLoading(false); setConnection("denied"); }
    setError((fault as Error).message || "操作未完成，请重试。");
  }, [expire, verifyAccount]);
  const loadCatalog = useCallback(async (signal?: AbortSignal) => {
    const commit = catalogReads.current.issue();
    const revision = authEpoch.current, data = await readWorkspace("/workspace", signal);
    if (!live.current || signal?.aborted || revision !== authEpoch.current || !commit()) return;
    const next = { projects: items(data.projects), providers: items(data.providers), grants: items(data.grants), capabilities: data.capabilities || {} };
    setCatalog(next);
    setCatalogReady(true);
    setProjectId(previous => previous || next.projects[0]?.id || "");
  }, []);
  useEffect(() => { const controller = new AbortController(); setLoading(true); void loadCatalog(controller.signal).catch(failure).finally(() => { if (!controller.signal.aborted) setLoading(false); }); return () => controller.abort(); }, [loadCatalog, failure]);
  useEffect(() => {
    const controller = new AbortController(), sequence = ++draftRequest.current;
    setDraftError("");
    readWorkspace<{ items: Row[] }>("/project-drafts", controller.signal).then(result => {
      if (controller.signal.aborted || sequence !== draftRequest.current) return;
      if (!Array.isArray(result.items)) throw new Error("草稿列表返回格式错误。");
      setDrafts(result.items);
    }).catch(fault => {
      if (controller.signal.aborted || sequence !== draftRequest.current) return;
      setDrafts(null);
      if (fault instanceof ApiRequestError && fault.status === 401) failure(fault);
      else setDraftError((fault as Error).message || "读取草稿失败。");
    });
    return () => controller.abort();
  }, [draftRevision, refreshKey, failure]);
  function draftSaved(row: Row) {
    // A list read started before this write must never replace the just-saved version.
    draftRequest.current += 1;
    setDrafts(current => [row, ...(current || []).filter(other => other.id !== row.id)]);
    setDraftRevision(value => value + 1);
  }
  const loadSpace = useCallback(async (identifier: string, signal?: AbortSignal, revision = epoch.current) => {
    const commit = spaceReads.current.issue();
    const [data, batch] = await Promise.all([readWorkspace(`/projects/${id(identifier)}/workspace`, signal), readWorkspace(`/projects/${id(identifier)}/events?after=${eventCursor.current}`, signal)]);
    if (!live.current || signal?.aborted || revision !== epoch.current || currentProject.current !== identifier || !commit()) return;
    const next = normalizeWorkspace(data);
    if (next.project.id !== identifier) throw new ApiRequestError("工作区响应与所选项目不符，请重新核对访问权限。", 403);
    next.events = [...new Map([...next.events, ...items(batch)].map(event => [String(event.id), event])).values()].sort((a, b) => Number(a.id) - Number(b.id));
    eventCursor.current = Math.max(eventCursor.current, ...next.events.map(event => Number(event.id) || 0));
    setSpace(previous => {
      if (!previous || previous.project.id !== next.project.id) return next;
      const merged = [...new Map([...previous.events, ...next.events].map(event => [String(event.id), event])).values()].sort((a, b) => Number(a.id) - Number(b.id));
      return { ...next, events: merged.slice(-1000) };
    });
    setConnection("connected"); setLastSync(Date.now()); setError("");
    setRunId(previous => next.runs.some(run => run.id === previous) ? previous : next.runs[next.runs.length - 1]?.id || "");
    return next;
  }, []);
  useEffect(() => {
    epoch.current += 1; const revision = epoch.current, controller = new AbortController(); let timer: ReturnType<typeof setTimeout> | undefined;
    if (previousProject.current !== projectId) {
      setForm(independentForm); setInspection(null); setRunId(""); setSpace(null);
      previousProject.current = projectId;
    }
    eventCursor.current = 0; setError(""); setProjectLoading(!!projectId); setConnection(projectId ? "connecting" : "idle"); setLastSync(null); downloadAbort.current?.abort();
    if (!projectId) { setProjectLoading(false); return () => controller.abort(); }
    let delay = 4000;
    const poll = async () => {
      try { const next = await loadSpace(projectId, controller.signal, revision); if (next) delay = next.runs.some(activeRun) ? 2500 : 7000; }
      catch (fault) { if (controller.signal.aborted || revision !== epoch.current) return; if (fault instanceof ApiRequestError && [401, 403, 404].includes(fault.status)) { failure(fault, true); return; } setConnection("reconnecting"); setError((fault as Error).message); delay = Math.min(delay * 1.7, 20000); }
      finally { if (!controller.signal.aborted && revision === epoch.current) setProjectLoading(false); }
      if (!controller.signal.aborted && revision === epoch.current) timer = setTimeout(() => { void poll(); }, delay);
    };
    void poll(); return () => { controller.abort(); if (timer) clearTimeout(timer); };
  }, [projectId, refreshKey, loadSpace, failure]);
  useEffect(() => { const url = new URL(location.href); if (projectId) url.searchParams.set("project", projectId); else url.searchParams.delete("project"); url.searchParams.set("view", view); history.replaceState(null, "", url); }, [projectId, view]);
  const go = (next: View) => { setView(next); setInspection(null); setMobileOpen(false); };
  const open = (next: FormName) => { setError(""); setFormError(""); setEditingFinding(undefined); setForm(next); };
  function openProjectEntry(next: "new-project" | "project-drafts", draft?: Row) {
    setInitialDraft(draft); setError(""); setFormError(""); setMobileOpen(false); setForm(next);
  }
  const createProject = () => openProjectEntry("new-project");
  function selectProject(value: string) {
    setMobileOpen(false);
    if (value.startsWith("draft:")) {
      const draft = drafts?.find(row => row.id === value.slice(6));
      if (draft) openProjectEntry("new-project", draft);
    } else setProjectId(value);
  }
  const closeForm = () => { if (!working.current) { setForm(null); setFormError(""); setEditingFinding(undefined); } };

  async function perform(action: () => Promise<unknown>, options: { modal?: boolean; refresh?: boolean } = {}) {
    if (working.current) return; working.current = true; setBusy(true); setError(""); setFormError("");
    const revision = epoch.current, identity = authEpoch.current, selected = projectId;
    try {
      await action();
      if (!live.current || identity !== authEpoch.current) return;
      if (options.modal) setForm(null);
      if (options.refresh !== false) { await loadCatalog(); if (selected && selected === currentProject.current && revision === epoch.current) await loadSpace(selected, undefined, revision); }
    } catch (fault) {
      if (!live.current || identity !== authEpoch.current) return;
      if (options.modal && !(fault instanceof ApiRequestError && [401, 403, 404].includes(fault.status))) setFormError((fault as Error).message);
      else failure(fault);
    } finally { working.current = false; if (live.current) setBusy(false); }
  }
  async function save(body: Row) {
    const selectedForm = form, selectedProject = projectId, finding = editingFinding;
    await perform(async () => {
      let result: Row;
      if (selectedForm === "project" || creating) {
        try {
          result = await command(owner, creating ? "/projects" : `/projects/${id(selectedProject)}`, body, creating ? "POST" : "PATCH");
        } catch (fault) {
          if (fault instanceof ApiRequestError && fault.status === 403 && fault.code === "SECURITY_TARGET_DOMAIN_NOT_GRANTED") {
            // This particular scope error is editable inside the open project form.
            throw new Error(projectDomainDeniedMessage);
          }
          throw fault;
        }
        if (creating && live.current) { setProjectId(result.id); setView("overview"); }
      } else if (selectedForm === "finding" && finding) { result = await command(owner, `/findings/${id(finding.id)}`, body, "PATCH"); setInspection(null); }
      else if (selectedForm === "asset_import") {
        let completed = 0;
        for (const asset of items(body.assets)) {
          try { await command(owner, `/projects/${id(selectedProject)}/assets`, asset); completed += 1; }
          catch (fault) { if (fault instanceof ApiRequestError && [401, 403, 404].includes(fault.status)) throw fault; throw new Error(`已登记 ${completed} / ${body.assets.length} 项。${(fault as Error).message} 可保留原清单重试。`); }
        }
      }
      else {
        const suffix = { run: "runs", asset: "assets", finding: "findings", traffic: "traffic/import", report: "reports" }[selectedForm as Exclude<FormName, "project" | "asset_import">];
        result = await command(owner, `/projects/${id(selectedProject)}/${suffix}`, body);
        if (selectedForm === "run" && live.current && currentProject.current === selectedProject) { setRunId(result.id); setView("runs"); }
      }
    }, { modal: true });
  }
  function runAction(run: Row, verb: string) { void perform(async () => { const result = await command(owner, `/runs/${id(run.id)}/${verb}`, { version: run.version }); if (verb === "retest" && live.current) setRunId(result.id); }); }
  function download(report: Row, format?: ReportFormat) { void perform(async () => { downloadAbort.current?.abort(); const controller = new AbortController(); downloadAbort.current = controller; await downloadReport(report, controller.signal, format); }, { refresh: false }); }
  const active = space?.runs.filter(activeRun).length || 0, project = space?.project || catalog.projects.find(row => row.id === projectId);
  const canExecute = canStartProjectTest(space?.project, catalog.grants);
  const currentNav = navigation.find(item => item.key === view)!;
  const connectionLabel = connection === "idle"
    ? loading ? "正在读取工作区" : catalogReady ? "工作区已就绪" : "工作区未同步"
    : connection === "connected" ? "已同步" : connection === "reconnecting" ? "等待重连" : connection === "denied" ? "访问受限" : "正在连接";
  const formProps = { busy, error: formError, close: closeForm, save };
  return <div className={`sc-app${mobileOpen ? " sc-mobile-open" : ""}`}><a className="sc-skip" href="#security-main">跳到安全工作区</a>{mobileOpen && <button className="sc-nav-scrim" aria-label="关闭导航" onClick={() => setMobileOpen(false)} />}
    <aside className="sc-sidebar"><a className="sc-brand" href="/security/"><span><Hexagon size={27} strokeWidth={1.5} /><ShieldCheck size={13} /></span><div>蜂巢<small>安全测试工作区</small></div><span>HIVE</span></a><div className="sc-mode-switch"><a href="/assistant/"><Bot size={15} />普通助理</a><span><ShieldCheck size={15} />安全测试</span></div><div className="sc-project-picker"><label htmlFor="security-project">当前项目</label><div><select id="security-project" value={creating && initialDraft ? `draft:${initialDraft.id}` : projectId} onChange={event => selectProject(event.target.value)}><option value="" disabled>{loading ? "读取项目…" : "选择项目"}</option>{projectId && !catalog.projects.some(row => row.id === projectId) && <option value={projectId} disabled>{loading ? "读取所选项目…" : "所选项目暂不可读"}</option>}{catalog.projects.length > 0 && <optgroup label="正式项目">{catalog.projects.map(row => <option value={row.id} key={row.id}>{row.name}</option>)}</optgroup>}
        {!!drafts?.length && <optgroup label="项目草稿">{drafts.map(row => <option value={`draft:${row.id}`} key={row.id}>{row.name}（草稿）</option>)}</optgroup>}</select><button type="button" aria-haspopup="dialog" aria-label="新建安全项目" title="新建安全项目" onClick={createProject}><Plus size={17} /></button></div></div><nav aria-label="安全工作区功能">{navigation.map(({ key, label, icon: Icon }) => <button key={key} aria-current={view === key ? "page" : undefined} className={view === key ? "selected" : ""} onClick={() => go(key)}><Icon size={17} /><span>{label}</span>{space && key === "findings" && space.findings.length > 0 && <small>{space.findings.length}</small>}{key === "runs" && active > 0 && <small className="sc-live-count">{active}</small>}</button>)}</nav><div className="sc-sidebar-bottom"><p><ShieldCheck size={15} />当前范围 · 当前授权 · 实际证据</p><a href="/work-screen/"><LayoutDashboard size={14} />工作大屏</a><a href="/"><ArrowLeft size={14} />协同平台</a><div className="sc-account"><span>{String(user.name || "我").slice(0, 1)}</span><div><strong>{user.name || user.email}</strong><small>当前真实登录账户</small></div><button aria-label="退出登录" disabled={busy} onClick={() => { void perform(async () => { await api("/auth/logout", { method: "POST" }); expire(""); }, { refresh: false }); }}><LogOut size={16} /></button></div></div></aside>
    <div className="sc-shell"><header className="sc-topbar"><div className="sc-breadcrumb"><button className="sc-mobile-toggle" aria-label={mobileOpen ? "关闭导航" : "打开项目与导航"} onClick={() => setMobileOpen(value => !value)}>{mobileOpen ? <X size={19} /> : <Menu size={19} />}</button><ShieldCheck size={17} /><span>安全测试</span><span>/</span><strong>{currentNav.label}</strong></div><div className="sc-topbar-actions"><a className="sc-assistant-link" href="/assistant/" title="切换工作区，后台任务继续保留"><Bot size={15} />普通助理<ArrowLeft size={12} /></a><span className={`sc-connection ${connection}`} title={lastSync ? `最近同步 ${stamp(lastSync / 1000)}` : connectionLabel}><i />{connectionLabel}</span><button aria-label="刷新安全工作区" title="刷新安全工作区" disabled={busy || loading || projectLoading} onClick={() => { void perform(async () => { await loadCatalog(); setRefreshKey(value => value + 1); }, { refresh: false }); }}><RefreshCw size={16} /></button></div></header>
    <div className="sc-project-header"><div>
      {project && <span className="sc-eyebrow">{project.environment === "lab" ? "隔离实验室" : project.environment === "source" ? "源码审查" : "授权 HTTP 项目"}</span>}
      <h1>{project?.name || (projectId ? "所选安全项目" : (drafts?.length ? "我的安全项目" : "建立你的安全测试项目"))}{project && <Status value={project.status} />}</h1>
      {project?.description && <p>{project.description}</p>}
    </div><div className="sc-header-actions"><button type="button" disabled={busy} aria-haspopup="dialog" onClick={() => openProjectEntry("project-drafts")}>项目草稿</button>{project ? <><button onClick={() => open("project")} disabled={busy || !space}><Settings2 size={14} />项目规则</button><button className="sc-primary" disabled={busy || !canExecute || projectLoading} onClick={() => open("run")} title={!canExecute ? "需要当前有效的安全执行授权" : ""}><Play size={14} />启动测试</button></> : <button type="button" aria-haspopup="dialog" className="sc-primary" onClick={createProject}><Plus size={16} />新建项目</button>}</div></div>
    {error && <div className="sc-global-error"><Notice error>{error}</Notice></div>}<div className={`sc-body${inspection ? " sc-has-inspector" : ""}`}><main id="security-main" tabIndex={-1} className="sc-content">{loading || projectLoading ? <div className="sc-loading"><LoaderCircle size={23} /><p>正在读取{loading ? "真实工作区" : "项目与执行记录"}…</p></div> : view === "capabilities" ? <Capabilities catalog={catalog} /> : !projectId ? <ProjectEntryHome drafts={drafts} error={draftError} retry={() => setDraftRevision(v => v + 1)} create={createProject} openDraft={row => openProjectEntry("new-project", row)} /> : !space ? <Empty title="项目内容暂不可读取" action={<button onClick={() => setRefreshKey(value => value + 1)}>重新核对访问权限</button>}>请查看上方原因，或从项目菜单选择当前有权读取的项目。</Empty> : view === "commercial" ? <Commercial key={projectId} owner={owner} workspace={space} failure={failure} onProjectCleaned={async () => { epoch.current += 1; setProjectId(""); setSpace(null); setInspection(null); await loadCatalog(); setRefreshKey(value => value + 1); }} /> : <WorkspaceView workspace={space} catalog={catalog} view={view} busy={busy} open={open} inspect={setInspection} selected={inspection} go={go} runId={runId} selectRun={setRunId} runAction={runAction} download={download} failure={failure} />}</main>{inspection && space && <Inspector key={`${projectId}:${inspection.kind}:${inspection.row.id || `${inspection.row.asset_id}:${inspection.row.check_id}`}`} selection={inspection} workspace={space} close={() => setInspection(null)} select={setInspection} edit={finding => { setEditingFinding(finding); setFormError(""); setForm("finding"); }} failure={failure} />}</div><footer className="sc-statusbar"><span><ShieldCheck size={12} />{space ? `${space.assets.length} 资产 · ${space.evidence.length} 证据 · ${active} 运行中` : "账户内私有工作区"}</span><span>以真实回执判断覆盖与风险</span></footer></div>
    {(form === "project" || creating) && <ProjectForm key={creating ? [form, initialDraft?.id].join(":") : projectId} {...formProps} owner={owner} initialDraft={creating ? initialDraft : undefined} onDraftSaved={draftSaved} startWithDrafts={form === "project-drafts"} catalog={catalog} project={creating ? undefined : project} failure={failure} />}{space && form === "run" && <RunForm {...formProps} project={space.project} assets={space.assets} />}{space && form === "asset_import" && <AssetImport {...formProps} />}{space && form === "asset" && <AssetForm {...formProps} project={space.project} />}{space && form === "finding" && <FindingForm {...formProps} workspace={space} finding={editingFinding} />}{space && form === "traffic" && <TrafficForm {...formProps} workspace={space} />}{space && form === "report" && <ReportForm {...formProps} workspace={space} />}
  </div>;
}
