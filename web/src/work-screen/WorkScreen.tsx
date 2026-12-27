import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, ArrowLeft, ArrowUpRight, Bot, CheckCircle2, ChevronRight, Download, FileText, Hexagon, LoaderCircle, Maximize2, Minimize2, Monitor, Pause, Play, RefreshCw, Search, ShieldCheck, TriangleAlert, Workflow, X } from "lucide-react";
import { ApiRequestError, workspaceFetch } from "../api";
import { workspaceRequest } from "../workspace-read";
import { useAccountGuard, useWorkspaceAccount } from "../use-account-guard";
import type { Entity } from "../api";
import { Login } from "../pages/Login";
import { Content } from "./Content";
import { engines, eventLabel, label, number, stages, stamp } from "./model";
import type { Delivery, Engine, Mission, Snapshot } from "./model";

const endpoint = "/platform/v1/work-screen";
type Selection = { kind: "task"; id: string } | { kind: "artifact"; id: string; type: Delivery["kind"] };

export function WorkScreen() {
  const { user, booting, error, login, expire } = useWorkspaceAccount();
  if (booting) return <div className="ws-boot"><Hexagon size={36} /><p>正在读取工作空间…</p></div>;
  if (!user) return <><div className="as-login-label"><a href="/console/">← 蜂巢大屏</a><span>工作大屏 · 使用现有账号登录</span></div>{error && <p role="alert">{error}</p>}<Login onLogin={login} /></>;
  return <Board key={`${user.tenant_id}:${user.user_id || user.id}`} user={user} expire={expire} />;
}

function Board({ user, expire }: { user: Entity; expire: () => void }) {
  const [engine, setEngine] = useState<Engine>("all"), [input, setInput] = useState(""), [search, setSearch] = useState("");
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null), [error, setError] = useState(""), [loading, setLoading] = useState(true), [refresh, setRefresh] = useState(0);
  const [paused, setPaused] = useState(false), [clock, setClock] = useState(Date.now()), [fullscreen, setFullscreen] = useState(false), [selection, setSelection] = useState<Selection | null>(null);
  const root = useRef<HTMLDivElement>(null), revision = useRef(0), pausedRef = useRef(paused), priorScope = useRef(""); pausedRef.current = paused;
  const clearPrivate = useCallback(() => { revision.current += 1; setSnapshot(null); setSelection(null); expire(); }, [expire]);
  const failure = useCallback((fault: unknown) => { if (fault instanceof ApiRequestError && fault.status === 401) clearPrivate(); else if ((fault as Error).name !== "AbortError") setError((fault as Error).message); }, [clearPrivate]);
  const closeDetail = useCallback(() => setSelection(null), []);
  // During live polling the snapshot includes the server-side viewer key.
  useAccountGuard(user, clearPrivate, paused);
  useEffect(() => { const timer = setTimeout(() => setSearch(input.trim()), 350); return () => clearTimeout(timer); }, [input]);
  useEffect(() => { const timer = setInterval(() => setClock(Date.now()), 1000); const changed = () => setFullscreen(!!document.fullscreenElement); document.addEventListener("fullscreenchange", changed); return () => { clearInterval(timer); document.removeEventListener("fullscreenchange", changed); }; }, []);
  useEffect(() => {
    const controller = new AbortController(), current = ++revision.current;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const scope = `${engine}:${search}`;
    if (priorScope.current !== scope) { setSnapshot(null); setSelection(null); priorScope.current = scope; }
    setLoading(true); setError("");
    const poll = async (force = false) => {
      if (pausedRef.current && !force) { timer = setTimeout(() => { void poll(); }, 5000); return; }
      try {
        const data = await workspaceRequest<Snapshot>(`${endpoint}?engine=${engine}&search=${encodeURIComponent(search)}`, { signal: controller.signal });
        if (controller.signal.aborted || current !== revision.current || (pausedRef.current && !force)) return;
        if (data.viewer_key !== `${user.tenant_id}:${user.user_id || user.id}`) { clearPrivate(); return; } setSnapshot(data); setError("");
      } catch (fault) {
        if (controller.signal.aborted || current !== revision.current) return;
        if (fault instanceof ApiRequestError && [401, 403].includes(fault.status)) { clearPrivate(); return; }
        setError((fault as Error).message || "工作数据暂时不可用。");
      } finally { if (!controller.signal.aborted && current === revision.current) setLoading(false); }
      if (!controller.signal.aborted && current === revision.current) timer = setTimeout(() => { void poll(); }, document.hidden ? 20000 : 5000);
    };
    void poll(true); return () => { controller.abort(); if (timer) clearTimeout(timer); };
  }, [engine, search, refresh, clearPrivate]);
  async function toggleFullscreen() { try { if (document.fullscreenElement) await document.exitFullscreen(); else await root.current?.requestFullscreen(); } catch { setError("浏览器未允许全屏，请使用浏览器的全屏功能。"); } }
  const data = snapshot, metrics = data?.metrics;
  const maxDay = Math.max(1, ...data?.trend.map(point => point.created) || []);
  return <div className="ws-app" ref={root}>
    <header className="ws-header"><a className="ws-brand" href="/work-screen/"><span className="ws-brand-symbol"><Hexagon size={33} strokeWidth={1.4} /><Activity size={14} /></span><div><strong>蜂巢<span>工作大屏</span></strong><small>目标 · 协作 · 交付</small></div></a><nav aria-label="工作空间"><a href="/console/"><Bot size={15} />蜂巢大屏</a><a href="/legacy/"><ArrowUpRight size={15} />工作空间</a><a href="/report/">报告中心</a></nav><div className="ws-header-tools"><time>{new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }).format(clock)}</time><button onClick={() => { void toggleFullscreen(); }} title={fullscreen ? "退出全屏" : "全屏展示"}>{fullscreen ? <Minimize2 size={16} /> : <Maximize2 size={16} />}<span>{fullscreen ? "退出全屏" : "全屏"}</span></button></div></header>
    <section className="ws-command"><div><div className="ws-eyebrow"><span className={`ws-signal ${error ? "error" : paused ? "paused" : ""}`} />{error ? "同步中断" : paused ? "刷新已暂停" : data ? "真实数据同步" : "正在连接"}</div><h1>当前工作运行态势</h1><p>{user.name || "我的工作空间"} <span>／</span> 当前账号可见范围 <span>／</span> {data ? `更新于 ${stamp(data.as_of)}` : "正在核对数据"}</p></div><div className="ws-controls"><div className="ws-search"><Search size={15} /><input aria-label="查找主任务" placeholder="查找主任务…" value={input} onChange={event => setInput(event.target.value)} maxLength={100} />{input && <button aria-label="清空查找" onClick={() => setInput("")}><X size={14} /></button>}</div><button onClick={() => { if (paused) setRefresh(value => value + 1); setPaused(value => !value); }} aria-label={paused ? "继续自动刷新" : "暂停自动刷新"}>{paused ? <Play size={15} /> : <Pause size={15} />}<span>{paused ? "继续刷新" : "暂停刷新"}</span></button><button onClick={() => setRefresh(value => value + 1)} aria-label="刷新工作大屏" disabled={loading}><RefreshCw size={15} /></button></div></section>
    <div className="ws-engine-tabs" role="group" aria-label="工作范围">{engines.map(item => <button key={item.id} className={engine === item.id ? "selected" : ""} onClick={() => { setEngine(item.id); setSnapshot(null); setSelection(null); }}>{item.label}{data && <span>{number(item.id === "all" ? Object.values(data.engines).reduce((sum, count) => sum + count, 0) : data.engines[item.id])}</span>}</button>)}<small><Monitor size={13} />布局固定 · 点选查看详情</small></div>
    {error && <div className="ws-notice" role="alert"><TriangleAlert size={16} /><span>{error}{data ? " 正在展示上次成功同步的数据。" : ""}</span><button onClick={() => setRefresh(value => value + 1)}>重新连接</button></div>}
    <section className="ws-metrics" aria-label="工作指标">{[
      ["主任务", metrics?.missions, Workflow, "当前可见的独立目标"], ["活跃执行节点", metrics?.active_nodes, Activity, "持有效租约的任务节点"], ["已完成主任务", metrics?.completed, CheckCircle2, "以实际任务状态为准"], ["需要关注", metrics?.attention, TriangleAlert, "受阻、暂停或待处理节点"], ["成果与报告", metrics?.deliveries, FileText, "已保存且当前可读取"],
    ].map(([title, count, Icon, note], index) => { const Symbol = Icon as typeof Workflow; return <div className={`ws-metric metric-${index}`} key={String(title)}><span><Symbol size={16} />{String(title)}</span><strong>{count === undefined ? "—" : number(count as number)}</strong><small>{String(note)}</small></div>; })}</section>
    <main className="ws-grid">
      <aside className="ws-left"><section className="ws-panel ws-stage-panel"><PanelTitle title="工作负荷" note="主任务状态分布" /><div className="ws-stage-track">{stages.map(stage => <span key={stage.id} className={`tone-${stage.id}`} style={{ flexGrow: data?.stages[stage.id] || 0 }} title={`${stage.label} ${data?.stages[stage.id] || 0}`} />)}</div><div className="ws-stage-list">{stages.map(stage => <div key={stage.id}><i className={`tone-${stage.id}`} /><span>{stage.label}</span><strong>{data ? number(data.stages[stage.id]) : "—"}</strong></div>)}</div><div className="ws-capacity"><Hexagon size={23} /><div><strong>{data ? number(data.metrics.nodes) : "—"}<span>个当前任务节点</span></strong><small>含主任务与派生工蜂</small></div></div></section><section className="ws-panel ws-trend-panel"><PanelTitle title="新工作进入" note="近 7 日 · 上海时间" /><div className="ws-trend">{(data?.trend || []).map(point => <div key={point.date}><b>{point.created || ""}</b><div><span style={{ height: `${point.created / maxDay * 100}%` }} /></div><small>{point.date.slice(5).replace("-", "/")}</small></div>)}</div>{data && !data.trend.some(point => point.created) && <p className="ws-muted">近 7 日没有新建主任务</p>}<div className="ws-token-note"><span>累计已用 Token</span><strong>{data ? number(data.metrics.tokens_used) : "—"}</strong><small>可见主任务累计值，不重复相加子任务</small></div></section></aside>
      <section className="ws-panel ws-mission-panel"><PanelTitle title="蜂巢工作态势" note={data ? `最近 ${data.missions.length} / ${data.mission_total} 个主任务` : "等待真实工作数据"} /><div className="ws-mission-head"><span>目标与最新进展</span><span>工蜂协作</span><span>状态</span></div><div className="ws-missions">{loading && !data ? <Empty icon="loading" title="正在读取工作态势" note="核对当前任务及来源权限" /> : !data?.missions.length ? <Empty title={search ? "没有找到匹配的主任务" : "工作空间已准备好"} note={search ? "试试其他目标关键词，或切换工作范围。" : "创建一项任务后，真实协作过程会呈现在这里。"} action={!search} /> : data.missions.map(mission => <MissionRow key={mission.id} mission={mission} open={id => setSelection({ kind: "task", id })} />)}</div><div className="ws-panel-foot"><span>按真实任务更新，不推测完成百分比</span>{data && data.mission_total > data.preview_limit && <span>可用关键词定位其他主任务</span>}</div></section>
      <aside className="ws-right"><section className="ws-panel ws-attention-panel"><PanelTitle title="待处理事项" count={metrics?.attention} note="关注原因，而非重复重试" /><div className="ws-panel-list">{data?.blockers.length ? data.blockers.map(row => <button className="ws-blocker" key={row.id} onClick={() => setSelection({ kind: "task", id: row.id })}><span className="ws-status-mark tone-attention" /><div><strong>{row.title}</strong><p>{row.reason}</p><small>{label(row.status)}</small></div><ChevronRight size={14} /></button>) : <Empty title={data ? "暂无待处理事项" : "正在读取"} note="权限、依赖与执行问题会在此呈现" />}</div></section><section className="ws-panel ws-delivery-panel"><PanelTitle title="成果与报告" count={metrics?.deliveries} note="点击打开真实交付内容" /><div className="ws-panel-list">{data?.deliveries.length ? data.deliveries.map(row => <button className="ws-delivery" key={`${row.kind}:${row.id}`} onClick={() => setSelection({ kind: "artifact", id: row.id, type: row.kind })}><span><FileText size={17} /></span><div><strong>{row.title}</strong><small>{label(row.status)} · {stamp(row.created_at, true)}</small></div><ArrowUpRight size={14} /></button>) : <Empty title={data ? "成果还未产生" : "正在读取"} note="完成交付后可在此阅读与下载" />}</div></section></aside>
      <section className="ws-panel ws-events-panel"><PanelTitle title="工作现场" note="最近的实际任务事件" /><div className="ws-events">{data?.events.length ? data.events.map(event => <button key={event.id} onClick={() => setSelection({ kind: "task", id: event.task_id })}><time>{stamp(event.created_at)}</time><i /><div><span>{eventLabel(event.type)}</span><strong>{event.title}</strong></div><ArrowUpRight size={12} /></button>) : <p className="ws-muted">{data ? "暂无可见的任务事件。" : "等待工作记录…"}</p>}</div></section>
    </main><footer className="ws-footer"><span><ShieldCheck size={12} />当前身份 · 当前权限 · 实际记录</span><span>蜂巢任务汇总 / 独立任务宇宙</span><a href="/console/">进入蜂巢大屏<ArrowUpRight size={12} /></a></footer>
    {selection && <Detail key={`${selection.kind}:${selection.id}`} selection={selection} select={setSelection} close={closeDetail} failure={failure} />}
  </div>;
}

function PanelTitle({ title, note, count }: { title: string; note?: string; count?: number }) { return <div className="ws-panel-title"><div><h2>{title}{count !== undefined && <span>{number(count)}</span>}</h2>{note && <p>{note}</p>}</div></div>; }
function Empty({ title, note, action, icon }: { title: string; note?: string; action?: boolean; icon?: string }) { return <div className="ws-empty">{icon === "loading" ? <LoaderCircle size={24} /> : <Hexagon size={29} strokeWidth={1.2} />}<strong>{title}</strong>{note && <p>{note}</p>}{action && <a href="/console/">开始一项工作<ArrowUpRight size={13} /></a>}</div>; }
function MissionRow({ mission, open }: { mission: Mission; open: (id: string) => void }) { return <article className="ws-mission"><button className="ws-mission-goal" onClick={() => open(mission.id)}><span className={`ws-domain engine-${mission.engine}`}>{engines.find(item => item.id === mission.engine)?.short}</span><strong>{mission.title}</strong><p>{mission.summary || mission.goal || "等待工蜂记录进展"}</p><small>{stamp(mission.updated_at, true)} 更新</small></button><div className="ws-workers"><div className="ws-worker-chain">{mission.workers.map(worker => <button className={`ws-worker tone-${worker.stage}`} key={worker.id} title={`${worker.title} · ${label(worker.stage)}`} aria-label={`查看工蜂 ${worker.title}`} onClick={() => open(worker.id)}><Hexagon size={30} fill="currentColor" strokeWidth={0} /><span>{worker.id === mission.id ? "主" : "蜂"}</span></button>)}</div><small>{mission.active_nodes > 0 ? `${mission.active_nodes} 个节点执行中` : `${mission.node_count} 个任务节点`}{mission.node_count > 8 ? ` · 另 ${mission.node_count - 8} 个` : ""}</small></div><button className="ws-mission-state" onClick={() => open(mission.id)}><span className={`ws-badge tone-${mission.stage}`}>{label(mission.stage)}</span><ArrowUpRight size={14} /></button></article>; }

function Detail({ selection, select, close, failure }: { selection: Selection; select: (selection: Selection) => void; close: () => void; failure: (error: unknown) => void }) {
  const [data, setData] = useState<Entity | null>(null), [error, setError] = useState(""), [downloading, setDownloading] = useState(false);
  const controller = useRef<AbortController | null>(null), closeButton = useRef<HTMLButtonElement>(null);
  useEffect(() => { const previous = document.activeElement as HTMLElement | null; closeButton.current?.focus(); const key = (event: KeyboardEvent) => { if (event.key === "Escape") close(); if (event.key === "Tab") { const dialog = closeButton.current?.closest("section"); const nodes = dialog ? Array.from(dialog.querySelectorAll<HTMLElement>("button:not(:disabled), a[href], input")) : []; if (nodes.length && event.shiftKey && document.activeElement === nodes[0]) { event.preventDefault(); nodes[nodes.length - 1].focus(); } else if (nodes.length && !event.shiftKey && document.activeElement === nodes[nodes.length - 1]) { event.preventDefault(); nodes[0].focus(); } } }; document.addEventListener("keydown", key); return () => { document.removeEventListener("keydown", key); previous?.focus(); }; }, [close]);
  useEffect(() => {
    const abort = new AbortController(); controller.current = abort;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const path = selection.kind === "task" ? `/tasks/${encodeURIComponent(selection.id)}` : `/artifacts/${encodeURIComponent(selection.id)}?kind=${selection.type}`;
    const load = async () => {
      try {
        const value = await workspaceRequest(`${endpoint}${path}`, { signal: abort.signal });
        if (!abort.signal.aborted) { setData(value); setError(""); }
      } catch (fault) {
        if (abort.signal.aborted) return;
        setData(null); setError((fault as Error).message); failure(fault);
        if (fault instanceof ApiRequestError && [401, 403, 404].includes(fault.status)) return;
      }
      if (!abort.signal.aborted && selection.kind === "task") timer = setTimeout(() => { void load(); }, 5000);
    };
    void load(); return () => { abort.abort(); if (timer) clearTimeout(timer); };
  }, [selection, failure]);
  async function download() { if (!data) return; setDownloading(true); try { const blob = new Blob([String(data.content || "")], { type: "text/plain;charset=utf-8" }); if (controller.current?.signal.aborted) return; const link = document.createElement("a"), url = URL.createObjectURL(blob); link.href = url; link.download = `工作成果-${selection.id.slice(0, 12)}.txt`; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); } catch (fault) { if (!controller.current?.signal.aborted) { setData(null); setError((fault as Error).message); failure(fault); } } finally { setDownloading(false); } }
  return <div className="ws-detail-overlay" onClick={event => { if (event.target === event.currentTarget) close(); }}><section className="ws-detail" role="dialog" aria-modal="true" aria-label={selection.kind === "task" ? "工作详情" : "成果详情"}><header><div><Hexagon size={19} /><strong>{selection.kind === "task" ? "工作详情" : "成果详情"}</strong></div><button aria-label="关闭详情" ref={closeButton} onClick={close}><X size={19} /></button></header><div className="ws-detail-content">{error ? <div className="ws-notice" role="alert">{error}</div> : !data ? <Empty title="正在读取实际记录" icon="loading" /> : selection.kind === "artifact" ? <><h2>{data.title}</h2><div className="ws-detail-actions"><button onClick={() => { void download(); }} disabled={downloading}><Download size={14} />{downloading ? "读取中…" : data.truncated && selection.kind === "artifact" && selection.type === "artifacts" ? "下载当前预览" : "下载成果"}</button>{data.task_id && <button onClick={() => select({ kind: "task", id: data.task_id })}><Workflow size={14} />来源任务</button>}</div>{data.truncated && <p className="ws-notice">当前展示前 100,000 字符，可进入原任务查看完整成果。</p>}{/^[\s]*[\[{]/.test(String(data.content || "")) ? <pre className="ws-content">{data.content || "此成果暂无正文。"}</pre> : <div className="ws-document ws-content"><Content text={data.content || "此成果暂无正文。"} /></div>}</> : <><div className="ws-detail-kicker"><span>{label(data.task.status)}</span><span>{stamp(data.task.updated_at, true)}</span></div><h2>{data.task.title}</h2>{data.task.parent_id && <button className="ws-parent" onClick={() => select({ kind: "task", id: data.task.parent_id })}><ArrowLeft size={13} />上级任务</button>}<h3>工作目标</h3><p className="ws-prose">{data.task.goal}</p>{data.task.summary && <><h3>最新进展</h3><p className="ws-prose">{data.task.summary}</p></>}{data.task.error && <div className="ws-notice">{data.task.error}</div>}<div className="ws-detail-facts"><span>任务步数 <b>{number(data.task.step)}</b></span><span>累计 Token <b>{number(data.task.tokens_used)}</b></span></div><h3>工蜂与子任务</h3>{data.children.length ? data.children.map((row: Entity) => <button className="ws-detail-row" key={row.id} onClick={() => select({ kind: "task", id: row.id })}><Workflow size={14} /><strong>{row.title}</strong><span>{label(row.status)}</span><ChevronRight size={13} /></button>) : <p className="ws-muted">暂无派生工蜂</p>}<h3>工作判断与行动摘要</h3>{data.decisions.length ? data.decisions.map((row: Entity) => <div className="ws-decision" key={row.id}><small>{stamp(row.created_at)} · {label(row.action)}</small><p>{row.summary}</p></div>) : <p className="ws-muted">暂未记录工作判断</p>}<h3>工具执行记录</h3>{data.operations.length ? data.operations.map((row: Entity) => <div className="ws-detail-row" key={row.id}><Activity size={14} /><strong>{row.name}</strong><span>{label(row.status)}</span></div>) : <p className="ws-muted">暂无工具操作</p>}<h3>成果</h3>{data.artifacts.length ? data.artifacts.map((row: Entity) => <button className="ws-detail-row" key={row.id} onClick={() => select({ kind: "artifact", id: row.id, type: "artifacts" })}><FileText size={14} /><strong>{row.title}</strong><span>{label(row.status)}</span><ArrowUpRight size={13} /></button>) : <p className="ws-muted">当前还没有成果记录</p>}<a className="ws-original" href={`/legacy/index.html?task=${encodeURIComponent(data.task.id)}`}>打开原任务工作空间<ArrowUpRight size={14} /></a></>}</div></section></div>;
}
