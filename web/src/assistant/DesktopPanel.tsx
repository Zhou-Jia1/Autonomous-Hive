import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ArrowUpRight, Expand, LoaderCircle, Monitor, Play, RefreshCw, ShieldCheck, Square, X } from "lucide-react";
import { ApiRequestError } from "../zh/api";
import { errorText, id, mutate, request, timestamp } from "./api";
import type { Row } from "./api";
import { Empty, Modal, Status } from "./components";

const names: Record<string, string> = { "browser.navigate": "打开网页", "browser.state": "读取网页状态", "screen.capture": "截取当前画面", "terminal.exec": "执行终端命令", "desktop.click": "点击桌面", "desktop.type": "输入文字", "desktop.key": "发送按键" };

export function DesktopPanel({ sessionId, failure }: { sessionId: string; failure: (fault: unknown) => void }) {
  const [items, setItems] = useState<Row[]>([]), [availability, setAvailability] = useState<Row>({ available: false }), [selected, setSelected] = useState<Row | null>(null);
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [error, setError] = useState(""), [viewer, setViewer] = useState("");
  const [expanded, setExpanded] = useState(false), [receipts, setReceipts] = useState<Row[]>([]), [command, setCommand] = useState("");
  const alive = useRef(true), pending = useRef<{ key: string; body: Row } | null>(null), [hasPending, setHasPending] = useState(false);
  const createKey = useRef(crypto.randomUUID());
  const load = useCallback(async (signal?: AbortSignal) => {
    const data = await request(`/desktops?session_id=${id(sessionId)}`, { signal });
    if (signal?.aborted || !alive.current) return;
    setItems(data.items || []); setAvailability(data);
    setSelected(previous => previous ? (data.items || []).find((item: Row) => item.id === previous.id) || null : null);
  }, [sessionId]);
  useEffect(() => {
    alive.current = true; const controller = new AbortController();
    setLoading(true); setItems([]); setSelected(null); setViewer(""); setReceipts([]); pending.current = null; setHasPending(false);
    if (!sessionId) { setLoading(false); return () => { alive.current = false; controller.abort(); }; }
    void load(controller.signal).catch(fault => { if (!controller.signal.aborted) { setError((fault as Error).message); failure(fault); } }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => { alive.current = false; controller.abort(); };
  }, [sessionId, load, failure]);

  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    const update = async () => {
      try {
        const [desktop, commands] = await Promise.all([request(`/desktops/${id(selected.id)}`, { signal: controller.signal }), request(`/desktops/${id(selected.id)}/commands`, { signal: controller.signal })]);
        if (!controller.signal.aborted) { setSelected(desktop); setReceipts(commands.items || []); }
      } catch (fault) {
        if (controller.signal.aborted) return;
        if (fault instanceof ApiRequestError && [401, 403, 404].includes(fault.status)) { setViewer(""); setSelected(null); setReceipts([]); }
        setError((fault as Error).message); failure(fault);
      }
    };
    void update(); const timer = setInterval(() => { void update(); }, 5000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [selected?.id, failure]);

  async function action(work: () => Promise<unknown>) {
    if (busy) return; setBusy(true); setError("");
    try { await work(); await load(); }
    catch (fault) { if (alive.current) { setError((fault as Error).message); failure(fault); } }
    finally { if (alive.current) setBusy(false); }
  }
  async function openViewer(desktop: Row) {
    const result = await mutate(`/desktops/${id(desktop.id)}/view`);
    const url = new URL(result.url, location.origin);
    if (url.origin !== location.origin || !url.pathname.startsWith(`/api/platform/v1/ai/desktops/${id(desktop.id)}/`)) throw new Error("服务返回的执行电脑预览地址无效。");
    if (alive.current) setViewer(url.href);
  }
  function choose(desktop: Row) { setSelected(desktop); setViewer(""); setCommand(""); setReceipts([]); pending.current = null; setHasPending(false); }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!selected || busy) return;
    const data = new FormData(event.currentTarget), args: Row = {};
    if (command === "browser.navigate") args.url = data.get("url");
    if (command === "terminal.exec") { args.command = data.get("command"); args.timeout_seconds = Number(data.get("timeout_seconds") || 30); }
    if (command === "desktop.click") { args.x = Number(data.get("x")); args.y = Number(data.get("y")); }
    if (command === "desktop.type") args.text = data.get("text");
    if (command === "desktop.key") args.key = data.get("key");
    const submission = pending.current || { key: crypto.randomUUID(), body: { action: command, arguments: args, ...(selected.lease?.id ? { lease_id: selected.lease.id } : {}) } };
    pending.current = submission; setHasPending(true);
    await action(async () => {
      try {
        const receipt = await mutate(`/desktops/${id(selected.id)}/commands`, submission.body, "POST", submission.key);
        if (!alive.current) return;
        setReceipts(previous => [receipt, ...previous.filter(item => item.id !== receipt.id)]);
        pending.current = null; setHasPending(false);
      } catch (fault) {
        if (fault instanceof ApiRequestError && fault.status < 500 && fault.status !== 408) { pending.current = null; setHasPending(false); }
        throw fault;
      }
    });
  }
  const unknown = receipts.some(receipt => receipt.status === "outcome_unknown");
  const capabilities = (selected?.capabilities || []) as string[];
  const viewerFrame = <iframe title="执行电脑实时画面" className="as-desktop-frame" src={viewer} sandbox="allow-scripts allow-same-origin" referrerPolicy="no-referrer" allow="fullscreen" />;
  return <div className="as-desktop-panel">
    <div className="as-section-heading"><h3>执行电脑</h3><button className="as-icon" title="刷新执行环境" aria-label="刷新执行环境" disabled={busy || !sessionId} onClick={() => { void action(() => load()); }}><RefreshCw size={14} /></button></div>
    {!sessionId ? <Empty icon={<Monitor size={28} />} title="先选择一个会话">执行电脑与当前会话、任务和授权绑定。</Empty> : loading ? <div className="as-loading"><LoaderCircle size={17} className="as-spin" />读取执行环境…</div> : <>
      {!availability.available && <p className="as-notice">{availability.reason || "执行电脑环境尚未就绪。"}</p>}
      <button className="as-desktop-create" disabled={busy || !availability.available} onClick={() => { void action(async () => { const desktop = await mutate("/desktops", { session_id: sessionId }, "POST", createKey.current); createKey.current = crypto.randomUUID(); if (alive.current) choose(desktop); }); }}><Monitor size={15} />创建执行电脑<ArrowUpRight size={12} /></button>
      <div className="as-desktop-list">{items.map(item => <button key={item.id} className={selected?.id === item.id ? "selected" : ""} onClick={() => choose(item)}><Monitor size={15} /><span>{item.name || `执行电脑 ${String(item.id).slice(0, 8)}`}</span><Status value={item.status} /></button>)}</div>
      {!selected && !items.length && availability.available && <Empty icon={<Monitor size={26} />} title="给这项工作一台执行电脑">创建后可以查看实际画面，按需取得人工控制权。</Empty>}
      {selected && <>
        {selected.error && <p className="as-notice as-notice-error">{errorText(selected.error)}</p>}<div className="as-desktop-state"><Status value={selected.status} /><small>{selected.lease ? `人工控制至 ${timestamp(selected.lease.expires_at)}` : "自动执行 · 只读查看"}</small></div>
        <div className="as-resource-actions"><button disabled={busy || selected.status !== "running"} onClick={() => { void action(() => openViewer(selected)); }}><Play size={12} />{viewer ? "刷新画面" : "查看画面"}</button>{selected.lease?.holder === "human" ? <button disabled={busy} onClick={() => { void action(async () => { await mutate(`/desktops/${id(selected.id)}/release`, { lease_id: selected.lease.id }); const desktop = await request(`/desktops/${id(selected.id)}`); setSelected(desktop); if (viewer) await openViewer(desktop); }); }}><Play size={12} />恢复自动执行</button> : <button disabled={busy || selected.status !== "running" || !capabilities.includes("desktop.click")} title={capabilities.includes("desktop.click") ? "取得人工桌面控制权" : "当前授权未包含桌面输入与终端控制"} onClick={() => { void action(async () => { const lease = await mutate(`/desktops/${id(selected.id)}/takeover`, { ttl_seconds: 120 }); setSelected(previous => previous ? { ...previous, lease } : previous); if (viewer) await openViewer(selected); }); }}><ShieldCheck size={12} />人工接管</button>}<button disabled={busy} className="as-danger" onClick={() => { if (confirm("关闭这台执行电脑？运行中的交互会被终止。")) void action(async () => { await mutate(`/desktops/${id(selected.id)}`, {}, "DELETE"); setViewer(""); setSelected(null); }); }}><Square size={11} />关闭</button></div>
        {viewer && <div className="as-desktop-view"><button className="as-desktop-expand" aria-label="展开执行电脑画面" onClick={() => setExpanded(true)}><Expand size={14} />展开</button>{viewerFrame}</div>}
        <p className="as-notice">人工接管会暂停自动桌面操作；恢复自动执行会释放控制权。终端命令还需对应授权。</p>
        {unknown && <p className="as-notice as-notice-error">有操作尚未确认结果。请核对执行电脑与回执，再继续操作。</p>}
        {!!capabilities.length && <form className="as-desktop-command" onSubmit={event => { void submit(event); }}><label>受控操作<select value={command} disabled={hasPending || busy || unknown} onChange={event => setCommand(event.target.value)} required><option value="">选择实际可用能力</option>{capabilities.filter(value => names[value]).map(value => <option key={value} value={value}>{names[value]}</option>)}</select></label>{command === "browser.navigate" && <label>网页地址<input name="url" type="url" required placeholder="https://…" disabled={hasPending || busy} /></label>}{command === "terminal.exec" && <><label>终端命令<textarea name="command" rows={3} required disabled={hasPending || busy} /></label><label>超时秒数<input name="timeout_seconds" type="number" min={1} max={120} defaultValue={30} disabled={hasPending || busy} /></label></>}{command === "desktop.click" && <div className="as-form-grid"><label>X 坐标<input name="x" type="number" min={0} max={1279} required disabled={hasPending || busy} /></label><label>Y 坐标<input name="y" type="number" min={0} max={799} required disabled={hasPending || busy} /></label></div>}{command === "desktop.type" && <label>输入内容<textarea name="text" required rows={3} disabled={hasPending || busy} /></label>}{command === "desktop.key" && <label>按键名称<input name="key" required placeholder="Return" disabled={hasPending || busy} /></label>}<button type="submit" disabled={busy || !command || unknown || selected.status !== "running"}>{busy ? "执行中…" : hasPending ? "核对同一操作" : "执行操作"}</button></form>}
        <div className="as-section-heading"><h3>操作与正式回执</h3><small>{receipts.length} 项</small></div>{receipts.map(receipt => <details className="as-desktop-receipt" key={receipt.id}><summary><span>{names[receipt.action] || receipt.action}</span><Status value={receipt.status} /></summary>{receipt.error && <p>{errorText(receipt.error)}</p>}<pre>{JSON.stringify(receipt.result, null, 2)}</pre></details>)}
      </>}
    </>}
    {error && <p className="as-notice as-notice-error" role="alert">{error}</p>}
    {expanded && viewer && <Modal title="执行电脑实时画面" close={() => setExpanded(false)} wide><div className="as-desktop-expanded">{viewerFrame}</div></Modal>}
  </div>;
}




