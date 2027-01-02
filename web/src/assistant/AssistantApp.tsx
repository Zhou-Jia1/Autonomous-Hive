import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ArrowDown, ArrowLeft, ArrowUp, ArrowUpRight, BookOpen, Bot, Braces, CalendarClock, Check, ChevronDown, ChevronRight, CircleHelp, Code2, ExternalLink, File, FileCheck2, Files, Hexagon, LayoutPanelTop, LoaderCircle, LogOut, MessageSquare, Monitor, MoreHorizontal, PanelLeft, PanelRight, Paperclip, Pencil, Play, Plus, RefreshCw, Search, Settings2, ShieldCheck, Sparkles, Square, Star, Workflow, Wrench, X } from "lucide-react";
import { api, ApiRequestError } from "../zh/api";
import { ReadOrder, workspaceRequest } from "../zh/workspace-read";
import { useAccountGuard, useWorkspaceAccount } from "../zh/use-account-guard";
import type { Entity } from "../zh/api";
import { Login } from "../zh/pages/Login";
import { activeTurn, errorText, id, label, mutate, readStorage, request, safeLink, timestamp, writeStorage } from "./api";
import type { Row } from "./api";
import { Content, Empty, Modal, Status } from "./components";
import { Features, featureInfo } from "./Features";
import type { Feature } from "./Features";
import { DesktopPanel } from "./DesktopPanel";
import { appendDeliveryPreference } from "./delivery-preference";
import { MediaPanel } from "./MediaPanel";
import { ModelRoutingFields, modelRoutingBody } from "./ModelRoutingFields";
import { TaskTree } from "./TaskTree";

type Selection = { assistantId: string; sessionId: string };
type Pending = { key: string; body: Row; draft: string };
type Attachment = { id: string; task_id: string; name: string };
const sections = [{ key: "conversation", label: "对话", icon: MessageSquare }, ...Object.entries(featureInfo).map(([key, value]) => ({ key, label: value.title, icon: value.icon }))];

export function AssistantApp() {
  const { user, booting, error, login, expire } = useWorkspaceAccount();
  if (booting) return <div className="as-app as-boot" role="status"><Hexagon size={32} />正在连接数字助理工作台…</div>;
  if (!user) return <><div className="as-login-label"><a href="/">← 协同平台</a><span>数字助理工作台 · 账户登录</span></div>{error && <div className="as-auth-error" role="alert">{error}</div>}<Login onLogin={login} /></>;
  return <Workspace key={`${user.tenant_id}:${user.user_id || user.id}`} user={user} expired={expire} />;
}

function Workspace({ user, expired }: { user: Entity; expired: (message?: string) => void }) {
  const verifyAccount = useAccountGuard(user, expired);
  const catalogReads = useRef(new ReadOrder()), sessionReads = useRef(new ReadOrder());
  const owner = `${user.tenant_id}:${user.user_id || user.id}`;
  const [catalog, setCatalog] = useState<Row>({ assistants: [], sessions: [], providers: [], grants: [], assignments: [], capabilities: {} });
  const [selection, setSelection] = useState<Selection>({ assistantId: "", sessionId: new URLSearchParams(location.search).get("session") || "" });
  const [detail, setDetail] = useState<Row | null>(null), [workspace, setWorkspace] = useState<Row>({ files: [], artifacts: [], tasks: [], coding_runs: [] });
  const [events, setEvents] = useState<Row[]>([]), [streaming, setStreaming] = useState(false), [connection, setConnection] = useState("connecting");
  const [catalogStatus, setCatalogStatus] = useState<"loading" | "failed" | "ready">("loading");
  const [catalogAttempt, setCatalogAttempt] = useState(0);
  const loading = catalogStatus === "loading";
  const [sessionLoading, setSessionLoading] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [query, setQuery] = useState(""), [filter, setFilter] = useState("all"), [view, setView] = useState(() => sections.some(section => section.key === new URLSearchParams(location.search).get("view")) ? new URLSearchParams(location.search).get("view")! : "conversation"), [mobile, setMobile] = useState("conversation"), [rightOpen, setRightOpen] = useState(true);
  const [assistantEditor, setAssistantEditor] = useState<Row | null>(null), [sessionEditor, setSessionEditor] = useState(false), [attachmentBusy, setAttachmentBusy] = useState(false);
  const [draft, setDraft] = useState(""), [mode, setMode] = useState("chat"), [repository, setRepository] = useState(""), [repositories, setRepositories] = useState<Row[]>([]), [attachments, setAttachments] = useState<Attachment[]>([]);
  const [pending, setPending] = useState<Pending | null>(null), [scrollNotice, setScrollNotice] = useState(false), [hydratedKey, setHydratedKey] = useState("");
  const [historyLoading, setHistoryLoading] = useState(false);
  const current = useRef(selection); current.current = selection;
  const live = useRef(true), submitting = useRef(false), epoch = useRef(0), pollCursor = useRef(0), draftRef = useRef(draft); draftRef.current = draft;
  const transcript = useRef<HTMLDivElement>(null), fileInput = useRef<HTMLInputElement>(null);
  const historyPages = useRef<Array<{ before: number; limit: number; earliest: number }>>([]), historyAbort = useRef<AbortController | null>(null), historyBusy = useRef(false);
  const directoryCeiling = useRef<Record<string, number>>({ assistants: 0, sessions: 0 });
  const storageKey = `hive-assistant:${owner}:${selection.sessionId}`;
  const storageRef = useRef(storageKey); storageRef.current = storageKey;
  const active = (detail?.turns || []).filter(activeTurn) as Row[];
  const backgroundTurns = new Set<string>((detail?.turns || []).filter((turn: Row) =>
    (workspace.tasks || []).some((task: Row) => task.id === turn.delegated_task_id && !["completed", "cancelled", "failed"].includes(task.status)) ||
    (workspace.coding_runs || []).some((run: Row) => run.id === turn.coding_run_id && ["queued", "starting", "running", "cancel_requested"].includes(run.status))).map((turn: Row) => turn.id));
  const assistant = catalog.assistants.find((item: Row) => item.id === selection.assistantId) as Row | undefined;
  const provider = catalog.providers.find((item: Row) => item.id === assistant?.provider_id) as Row | undefined;
  const session = detail?.session;

  const failure = useCallback((fault: unknown) => {
    if (!live.current || (fault as Error).name === "AbortError") return;
    if (fault instanceof ApiRequestError && fault.status === 401) { epoch.current += 1; setDetail(null); setEvents([]); setWorkspace({}); expired(); return; }
    if (fault instanceof ApiRequestError && fault.status === 403) verifyAccount();
    setError((fault as Error).message || "操作未完成，请重试。");
  }, [expired, verifyAccount]);
  // Keep callback identities stable for subscriptions; the latest authentication handler is used.
  const failureRef = useRef(failure); failureRef.current = failure;
  const reportFailure = useCallback((fault: unknown) => failureRef.current(fault), []);
  useEffect(() => { live.current = true; return () => { live.current = false; epoch.current += 1; }; }, []);

  const loadCatalog = useCallback(async (signal?: AbortSignal) => {
    const commit = catalogReads.current.issue();
    const data = await request("/workspace", { signal });
    if (!["assistants", "sessions", "providers", "grants"].every(key => Array.isArray(data?.[key]))) {
      throw new Error("工作台返回的助理目录不完整，请重新读取。");
    }
    for (const kind of ["assistants", "sessions"]) {
      let next = data[`${kind}_next_offset`];
      while (next !== null && next !== undefined && next <= directoryCeiling.current[kind] && !signal?.aborted) {
        const page = await request(`/${kind}?limit=100&offset=${next}`, { signal });
        const rows = [...(data[kind] || []), ...(page.items || [])] as Row[];
        data[kind] = rows.filter((row, index) => rows.findIndex(item => item.id === row.id) === index);
        data[`${kind}_next_offset`] = page.next_offset;
        if (page.next_offset === next) break;
        next = page.next_offset;
      }
    }
    if (!live.current || signal?.aborted || !commit()) return;
    setCatalog({ ...data, assistants: data.assistants || [], sessions: data.sessions || [], providers: data.providers || [], grants: data.grants || [], assignments: data.assignments || [] });
    setCatalogStatus("ready");
    setSelection(previous => {
      const selectedSession = (data.sessions || []).find((item: Row) => item.id === previous.sessionId);
      if (selectedSession) return { assistantId: selectedSession.assistant_id, sessionId: selectedSession.id };
      if (previous.sessionId) return previous; // A direct link may refer to a session beyond the first catalog page.
      return { assistantId: (data.assistants || []).some((item: Row) => item.id === previous.assistantId) ? previous.assistantId : data.assistants?.[0]?.id || "", sessionId: "" };
    });
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    void loadCatalog(controller.signal).catch(fault => {
      if (controller.signal.aborted) return;
      setCatalogStatus("failed"); reportFailure(fault);
    });
    return () => controller.abort();
  }, [catalogAttempt, loadCatalog, reportFailure]);

  function retryCatalog() {
    setError(""); setCatalogStatus("loading");
    setCatalogAttempt(previous => previous + 1);
  }

  function openPrimaryAction() {
    if (catalogStatus === "failed") { retryCatalog(); return; }
    if (catalogStatus !== "ready") return;
    if (catalog.assistants.length) setSessionEditor(true);
    else setAssistantEditor({});
  }

  const refreshSession = useCallback(async (sessionId: string, signal?: AbortSignal) => {
    const commit = sessionReads.current.issue();
    const revision = epoch.current;
    const pages = [...historyPages.current];
    const [data, space] = await Promise.all([request(`/sessions/${id(sessionId)}`, { signal }), request(`/sessions/${id(sessionId)}/workspace`, { signal })]);
    if (!live.current || signal?.aborted || revision !== epoch.current || current.current.sessionId !== sessionId) return;
    if (data.session?.id !== sessionId || (space.session?.id && space.session.id !== sessionId)) {
      throw new ApiRequestError("会话数据与当前选择不一致，请重新读取。", 403);
    }
    const history: Row[] = [];
    if (pages.length) {
      const earliest = Math.min(...pages.map(page => page.earliest));
      let before = Number(data.messages?.[0]?.sequence || 0);
      while (before > earliest && !signal?.aborted && revision === epoch.current) {
        const page = await request(`/sessions/${id(sessionId)}/messages?before=${before}&limit=${Math.min(500, Math.max(100, before - earliest))}`, { signal });
        history.push(page);
        const next = Number(page.items?.[0]?.sequence || 0);
        if (!page.has_more || !next || next >= before) break;
        before = next;
      }
    }
    if (!live.current || signal?.aborted || revision !== epoch.current || current.current.sessionId !== sessionId) return;
    const cursor = Number(data.event_cursor || 0);
    if (!Number.isSafeInteger(cursor) || cursor < 0) throw new Error("会话事件序号无效，请重新读取。");
    if (pages.length !== historyPages.current.length || cursor < pollCursor.current || !commit()) return;
    if (history.length) {
      const rows = [...history.flatMap(page => page.items || []), ...(data.messages || [])] as Row[];
      data.messages = rows.filter((row, index) => rows.findIndex(item => item.id === row.id) === index).sort((a, b) => Number(a.sequence || 0) - Number(b.sequence || 0));
      data.messages_has_more = history[history.length - 1].has_more; data.messages_next_before = history[history.length - 1].next_before;
    }
    // The session, workspace and streaming state are a single projection.
    // Never apply a stale workspace beside a newer message list.
    setDetail(data); pollCursor.current = cursor; setStreaming((data.turns || []).some(activeTurn));
    setWorkspace(space);
    setSelection(previous => previous.sessionId === sessionId && previous.assistantId !== data.session.assistant_id ? { ...previous, assistantId: data.session.assistant_id } : previous);
    setCatalog(previous => previous.sessions.some((item: Row) => item.id === sessionId) ? previous : { ...previous, sessions: [...previous.sessions, data.session] });
    return data;
  }, []);

  useEffect(() => {
    if (!selection.assistantId || catalog.assistants.some((item: Row) => item.id === selection.assistantId)) return;
    const controller = new AbortController();
    void request(`/assistants/${id(selection.assistantId)}`, { signal: controller.signal }).then(profile => { if (!controller.signal.aborted) setCatalog(previous => ({ ...previous, assistants: [...previous.assistants.filter((item: Row) => item.id !== profile.id), profile] })); }).catch(reportFailure);
    return () => controller.abort();
  }, [selection.assistantId, catalog.assistants, reportFailure]);

  useEffect(() => {
    epoch.current += 1; const controller = new AbortController(), sessionId = selection.sessionId;
    historyAbort.current?.abort(); historyPages.current = []; historyBusy.current = false; setHistoryLoading(false);
    setDetail(null); setWorkspace({ files: [], artifacts: [], tasks: [], coding_runs: [] }); setEvents([]); pollCursor.current = 0; setStreaming(false); setError(""); setConnection("connecting");
    const stored = readStorage<{ draft: string; mode: string; repository: string; attachments: Attachment[]; pending: Pending | null }>(storageKey, { draft: "", mode: "chat", repository: "", attachments: [], pending: null });
    setDraft(stored.draft || ""); setMode(stored.mode || "chat"); setRepository(stored.repository || ""); setAttachments(stored.attachments || []); setPending(stored.pending || null); setHydratedKey(storageKey);
    if (!sessionId) { setSessionLoading(false); return () => controller.abort(); }
    setSessionLoading(true);
    let timer: ReturnType<typeof setTimeout> | undefined;
    let delay = 1200, lastSnapshot = Date.now();
    const poll = async () => {
      if (controller.signal.aborted) return;
      try {
        const batch = await request(`/sessions/${id(sessionId)}/events?after=${pollCursor.current}`, { signal: controller.signal });
        if (controller.signal.aborted || current.current.sessionId !== sessionId) return;
        const incoming = (batch.items || []).filter((item: Row) => Number(item.id) > pollCursor.current) as Row[];
        setConnection("connected"); delay = 1200;
        if (incoming.length) {
          const nearBottom = transcript.current ? transcript.current.scrollHeight - transcript.current.scrollTop - transcript.current.clientHeight < 100 : true;
          setEvents(previous => [...previous, ...incoming].slice(-300));
          let needsSnapshot = false;
          for (const event of incoming) {
            const payload = event.payload || {};
            if (event.event_type === "assistant.text_delta") {
              const delta = payload.text ?? payload.delta ?? "";
              if (typeof delta === "string") setDetail(previous => {
                if (!previous) return previous;
                const messages = [...(previous.messages || [])];
                const index = messages.findIndex((message: Row) => message.role === "assistant" && message.turn_id === payload.turn_id);
                if (index >= 0) messages[index] = { ...messages[index], content: (messages[index].content || "") + delta, status: "streaming" };
                else messages.push({ id: payload.message_id || `stream:${payload.turn_id}`, role: "assistant", turn_id: payload.turn_id, content: delta, status: "streaming" });
                return { ...previous, messages };
              });
              setStreaming(true);
            } else needsSnapshot = true;
          }
          pollCursor.current = Number(batch.next_cursor ?? incoming[incoming.length - 1].id);
          if (needsSnapshot) {
            const data = await refreshSession(sessionId, controller.signal);
            if (data && !controller.signal.aborted) {
              lastSnapshot = Date.now();
              // Snapshot includes every persisted delta through its cursor. Never replay it twice.
              pollCursor.current = Math.max(pollCursor.current, Number(data.event_cursor || 0));
              setStreaming((data.turns || []).some(activeTurn));
            }
          }
          if (!nearBottom) setScrollNotice(true);
        } else {
          if (batch.next_cursor !== undefined) pollCursor.current = Math.max(pollCursor.current, Number(batch.next_cursor));
          if (Date.now() - lastSnapshot > 10000) { await refreshSession(sessionId, controller.signal); lastSnapshot = Date.now(); }
        }
      } catch (fault) {
        if (controller.signal.aborted) return;
        if (fault instanceof ApiRequestError && [401, 403, 404].includes(fault.status)) { epoch.current += 1; historyAbort.current?.abort(); setDetail(null); setWorkspace({}); setEvents([]); setStreaming(false); setConnection("denied"); reportFailure(fault); return; }
        setConnection("reconnecting"); delay = Math.min(delay * 1.6, 15000);
      }
      if (!controller.signal.aborted) timer = setTimeout(() => { void poll(); }, delay);
    };
    const initialize = async () => {
      try {
        const data = await refreshSession(sessionId, controller.signal);
        if (controller.signal.aborted) return;
        if (!data) { timer = setTimeout(() => { void poll(); }, 0); return; }
        const history = await request(`/sessions/${id(sessionId)}/events?after=${Math.max(0, pollCursor.current - 500)}&limit=500`, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setEvents((history.items || []).filter((item: Row) => Number(item.id) <= pollCursor.current).slice(-300));
        timer = setTimeout(() => { void poll(); }, 0);
      } catch (fault) {
        if (controller.signal.aborted) return;
        if (fault instanceof ApiRequestError && [401, 403, 404].includes(fault.status)) { epoch.current += 1; historyAbort.current?.abort(); setDetail(null); setWorkspace({}); setEvents([]); setStreaming(false); setConnection("denied"); reportFailure(fault); return; }
        setConnection("reconnecting"); delay = Math.min(delay * 1.6, 15000); timer = setTimeout(() => { void initialize(); }, delay);
      } finally { if (!controller.signal.aborted) setSessionLoading(false); }
    };
    void initialize();
    const url = new URL(location.href); url.searchParams.set("session", sessionId); history.replaceState(null, "", url);
    return () => { controller.abort(); historyAbort.current?.abort(); clearTimeout(timer); };
  }, [selection.sessionId, storageKey, refreshSession, reportFailure]);

  useEffect(() => {
    if (selection.sessionId && hydratedKey === storageKey) writeStorage(storageKey, { draft, mode, repository, attachments, pending });
  }, [draft, mode, repository, attachments, pending, storageKey, selection.sessionId, hydratedKey]);
  useEffect(() => {
    if (mode !== "coding") return;
    const controller = new AbortController();
    void workspaceRequest("/coding/repositories", { signal: controller.signal }).then(data => { if (!controller.signal.aborted) setRepositories(data.items || []); }).catch(reportFailure);
    return () => controller.abort();
  }, [mode, reportFailure]);
  useEffect(() => {
    const online = () => setConnection(value => value === "denied" ? value : "reconnecting");
    window.addEventListener("online", online); return () => window.removeEventListener("online", online);
  }, []);

  async function action(work: () => Promise<unknown>) {
    if (busy) return; setBusy(true); setError("");
    try { await work(); } catch (fault) { reportFailure(fault); } finally { if (live.current) setBusy(false); }
  }
  async function loadMore(kind: "assistants" | "sessions") {
    const offset = catalog[`${kind}_next_offset`]; if (offset === null || offset === undefined) return;
    const page = await request(`/${kind}?limit=100&offset=${offset}`);
    directoryCeiling.current[kind] = Math.max(directoryCeiling.current[kind], Number(offset));
    setCatalog(previous => { const rows = [...previous[kind], ...(page.items || [])] as Row[]; return { ...previous, [kind]: rows.filter((row, index) => rows.findIndex(item => item.id === row.id) === index), [`${kind}_next_offset`]: page.next_offset }; });
  }
  function chooseSession(item: Row) { setSelection({ assistantId: item.assistant_id, sessionId: item.id }); setView("conversation"); setMobile("conversation"); setScrollNotice(false); }
  function chooseAssistant(item: Row) {
    const recent = catalog.sessions.find((row: Row) => row.assistant_id === item.id);
    setSelection({ assistantId: item.id, sessionId: recent?.id || "" }); setView("conversation"); setMobile("conversation");
  }
  async function createSession(body: Row) {
    const data = await mutate("/sessions", body); await loadCatalog(); chooseSession(data); setSessionEditor(false);
  }
  async function submit(event?: FormEvent) {
    event?.preventDefault();
    if (submitting.current || !selection.sessionId || sessionLoading || (active.length && !pending)) return;
    const sessionId = selection.sessionId, keyAtStart = storageKey;
    if (!pending && (!draft.trim() || (mode === "coding" && !repository))) return;
    const submission = pending || { key: crypto.randomUUID(), body: { content: draft.trim(), mode, ...(mode === "coding" ? { repository_id: repository } : {}), ...(attachments.length ? { attachments: attachments.map(item => ({ id: item.id, task_id: item.task_id })) } : {}) }, draft };
    submitting.current = true; setBusy(true); setPending(submission); setError("");
    writeStorage(keyAtStart, { draft, mode, repository, attachments, pending: submission });
    try {
      await mutate(`/sessions/${id(sessionId)}/turns`, submission.body, "POST", submission.key);
      writeStorage(keyAtStart, null);
      if (current.current.sessionId === sessionId) { setDraft(""); setAttachments([]); setPending(null); await refreshSession(sessionId); await loadCatalog(); }
    } catch (fault) {
      // A network failure has an unknown outcome. Retrying keeps the exact body and key.
      if (fault instanceof ApiRequestError && ![408, 429].includes(fault.status) && fault.status < 500 && current.current.sessionId === sessionId) setPending(null);
      reportFailure(fault);
    } finally { submitting.current = false; if (live.current) setBusy(false); }
  }
  async function upload(files: FileList | null) {
    if (!files?.length || !selection.sessionId || pending) return;
    const sessionId = selection.sessionId, remaining = 20 - attachments.length;
    if (files.length > remaining) { setError("每轮最多添加 20 个附件。"); return; }
    setAttachmentBusy(true); setError("");
    try {
      for (const file of [...files]) {
        const body = new FormData(); body.append("file", file);
        const result = await request(`/sessions/${id(sessionId)}/attachments`, { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() }, body });
        if (current.current.sessionId === sessionId && live.current) setAttachments(previous => [...previous, { ...result, name: result.name || file.name } as Attachment]);
      }
      if (current.current.sessionId === sessionId) await refreshSession(sessionId);
    } catch (fault) { reportFailure(fault); } finally { if (live.current) setAttachmentBusy(false); if (fileInput.current) fileInput.current.value = ""; }
  }
  async function stop(stopTask: boolean) {
    const sessionId = selection.sessionId;
    await Promise.all(active.map(turn => mutate(`/turns/${id(turn.id)}/stop`, { stop_task: stopTask, reason: stopTask ? "用户停止后台任务" : "用户停止当前回复" })));
    if (current.current.sessionId === sessionId) await refreshSession(sessionId);
  }
  async function loadEarlier() {
    if (!detail?.messages_next_before || historyBusy.current) return;
    const sessionId = selection.sessionId, before = Number(detail.messages_next_before), controller = new AbortController(); historyAbort.current = controller;
    historyBusy.current = true; setHistoryLoading(true);
    try {
      const history = await request(`/sessions/${id(sessionId)}/messages?before=${before}&limit=100`, { signal: controller.signal });
      if (controller.signal.aborted || current.current.sessionId !== sessionId) return;
      historyPages.current.push({ before, limit: 100, earliest: Number(history.items?.[0]?.sequence || before) });
      setDetail(previous => previous ? { ...previous, messages: [...(history.items || []), ...(previous.messages || [])].filter((row, index, rows) => rows.findIndex(item => item.id === row.id) === index), messages_has_more: history.has_more, messages_next_before: history.next_before } : previous);
    } catch (fault) { reportFailure(fault); }
    finally { if (!controller.signal.aborted) { historyBusy.current = false; setHistoryLoading(false); } }
  }
  const filteredAssistants = catalog.assistants.filter((item: Row) => (!query || `${item.name} ${item.description || ""}`.includes(query)) && (filter !== "favorites" || item.favorite));
  const sessions = catalog.sessions.filter((item: Row) => (!selection.assistantId || item.assistant_id === selection.assistantId) && (!query || (item.title || "").includes(query)) && (filter !== "running" || Number(item.active_turn_count || 0) > 0));

  return <div className={`as-app${rightOpen ? "" : " as-right-hidden"} as-mobile-${mobile}`}>
    <a className="as-skip" href="#assistant-main">跳到对话</a>
    <aside className="as-sidebar" aria-label="助理与会话">
      <a className="as-brand" href="/assistant/"><span><Hexagon size={24} strokeWidth={1.5} /></span><div>蜂巢<small>数字助理工作台</small></div><span className="as-brand-label">HIVE</span></a>
      <div className="as-side-tools"><button className="as-primary" onClick={openPrimaryAction} disabled={loading}><Plus size={17} />{loading ? "正在读取助理目录…" : catalogStatus === "failed" ? "重试读取助理目录" : catalog.assistants.length ? "新建会话" : "创建第一位助理"}<span>↗</span></button><label className="as-search"><Search size={15} /><input aria-label="搜索已加载的助理与会话" placeholder="搜索当前已加载列表…" value={query} onChange={event => setQuery(event.target.value)} /><kbd>/</kbd></label></div>
      <div className="as-side-scroll"><div className="as-side-label"><span>我的助理</span><button className="as-icon" title="创建助理" aria-label="创建助理" disabled={catalogStatus !== "ready"} onClick={() => setAssistantEditor({})}><Plus size={15} /></button></div>
        <div className="as-assistants">{filteredAssistants.map((item: Row) => <div className={`as-assistant-row${item.id === selection.assistantId ? " selected" : ""}`} key={item.id}><button onClick={() => chooseAssistant(item)}><span className="as-avatar"><Bot size={19} /></span><span><strong>{item.name}</strong><small>{item.enabled === false ? "已停用" : item.scope === "team" ? "团队助理" : item.description || "个人助理"}</small></span>{item.favorite && <Star size={11} fill="currentColor" />}</button><button className="as-assistant-settings as-icon" aria-label={`管理${item.name}`} onClick={() => setAssistantEditor(item)}><MoreHorizontal size={16} /></button></div>)}{catalogStatus === "ready" && !filteredAssistants.length && <p className="as-side-hint">{query ? "没有匹配的助理。" : "为日常工作创建一位长期助理。"}</p>}</div>
        {catalog.assistants_next_offset !== null && catalog.assistants_next_offset !== undefined && <button className="as-load-more" disabled={busy} onClick={() => { void action(() => loadMore("assistants")); }}>加载更多助理</button>}<div className="as-side-label as-sessions-label"><span>会话</span><span>{sessions.length}</span></div><div className="as-filter-row">{[["all", "全部"], ["running", "运行中"], ["favorites", "已收藏"]].map(([key, text]) => <button key={key} className={filter === key ? "selected" : ""} onClick={() => setFilter(key)}>{text}</button>)}</div>
        <div className="as-sessions">{sessions.map((item: Row) => <button key={item.id} className={selection.sessionId === item.id ? "selected" : ""} onClick={() => chooseSession(item)}><MessageSquare size={15} /><span><strong>{item.title || "新会话"}</strong><small>{timestamp(item.updated_at || item.created_at)}</small></span>{Number(item.active_turn_count || 0) > 0 && <span className="as-running-dot" />}</button>)}{catalogStatus === "ready" && !sessions.length && <p className="as-side-hint">{query ? "没有匹配的会话。" : "新建会话，开始一件具体的工作。"}</p>}</div>
      </div>
      {catalog.sessions_next_offset !== null && catalog.sessions_next_offset !== undefined && <button className="as-load-more" disabled={busy} onClick={() => { void action(() => loadMore("sessions")); }}>加载更多会话</button>}<div className="as-sidebar-foot"><div className="as-side-links"><a href="/"><ArrowLeft size={14} />协同平台</a><a href="/legacy/coding.html"><Code2 size={14} />编码工作台</a><a href="/security/"><ShieldCheck size={14} />安全测试</a></div><div className="as-user"><span className="as-user-avatar">{String(user.name || "我").slice(0, 1)}</span><div><strong>{user.name || user.email}</strong><small>当前真实登录账户</small></div><button className="as-icon" disabled={busy} aria-label="退出登录" title="退出登录" onClick={() => { void action(async () => { await api("/auth/logout", { method: "POST" }); expired(""); }); }}><LogOut size={16} /></button></div></div>
    </aside>
    <div className="as-main-shell">
      <header className="as-topbar"><div className="as-context"><button className="as-icon as-show-mobile" aria-label="打开助理列表" onClick={() => setMobile("assistants")}><PanelLeft size={19} /></button><span className="as-context-avatar"><Bot size={21} /></span><div><strong>{assistant?.name || "数字助理"}<ChevronDown size={12} /></strong><small>{provider ? `${provider.name} · ${provider.model || "已配置模型"}` : "选择助理，连接你的工作"}</small></div>{session?.assignment_id ? <span className="as-context-badge"><ShieldCheck size={12} />任职上下文</span> : <span className="as-context-badge">个人空间</span>}</div><div className="as-topbar-actions"><a href="/work-screen/" title="打开真实工作大屏" style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 11, color: "#237b96", textDecoration: "none", whiteSpace: "nowrap", padding: "5px 7px" }}><Monitor size={14} />工作大屏</a><a href="/security/" title="切换到安全测试工作区，后台任务继续保留" style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 11, color: "#237b96", textDecoration: "none", whiteSpace: "nowrap", padding: "5px 7px" }}><ShieldCheck size={14} />安全测试</a><span className={`as-connection ${connection}`} role="status"><i />{!selection.sessionId ? "工作空间" : connection === "connected" ? "实时同步" : connection === "reconnecting" ? "正在重连" : connection === "denied" ? "访问已停止" : "正在连接"}</span><button className="as-icon" title="刷新" aria-label="刷新工作台" disabled={busy || loading} onClick={() => { if (catalogStatus === "failed") { retryCatalog(); return; } void action(async () => { await loadCatalog(); if (selection.sessionId) await refreshSession(selection.sessionId); }); }}><RefreshCw size={16} /></button><button className={`as-icon${rightOpen ? " selected" : ""}`} aria-label={rightOpen ? "折叠工作空间" : "展开工作空间"} title="工作空间" onClick={() => { if (matchMedia("(max-width: 1000px)").matches) { setRightOpen(true); setMobile(value => value === "workspace" ? "conversation" : "workspace"); } else setRightOpen(value => !value); }}><PanelRight size={18} /></button></div></header>
      <nav className="as-view-tabs" aria-label="助理功能">{sections.map(({ key, label: text, icon: Icon }) => <button key={key} className={view === key ? "selected" : ""} disabled={key !== "devices" && key !== "conversation" && !selection.assistantId} onClick={() => { setView(key); setMobile("conversation"); }}><Icon size={15} />{text}</button>)}<button className="as-settings-tab" title="管理当前助理" disabled={!assistant} onClick={() => setAssistantEditor(assistant || {})}><Settings2 size={15} /><span>助理设置</span></button></nav>
      {error && <div className="as-global-error" role="alert"><span>{error}</span><button className="as-icon" aria-label="关闭提示" onClick={() => setError("")}><X size={15} /></button></div>}
      <div className="as-body">
        <main id="assistant-main" className="as-main" tabIndex={-1}>
          {connection === "denied" ? <Empty title="会话访问已停止">当前身份或授权已变化，请选择其他会话，或重新登录后恢复。</Empty> : view !== "conversation" ? <Features key={`${view}:${selection.assistantId}:${selection.sessionId}`} feature={view as Feature} assistantId={selection.assistantId} sessionId={selection.sessionId} assignmentId={session?.assignment_id} failure={reportFailure} /> : <>
            {selection.sessionId && <div className="as-conversation-heading"><div><h1>{session?.title || "当前会话"}</h1><span>{active.length ? `${active.length} 个轮次正在推进` : "对话与任务记录保存在此会话"}</span></div><button className="as-icon" aria-label="新建会话" title="新建会话" onClick={() => setSessionEditor(true)}><Pencil size={16} /></button></div>}
            <div className="as-transcript" ref={transcript} onScroll={() => { const node = transcript.current; if (node && node.scrollHeight - node.scrollTop - node.clientHeight < 100) setScrollNotice(false); }} aria-live="polite" aria-relevant="additions text">
              {loading || sessionLoading ? <div className="as-loading"><LoaderCircle size={20} className="as-spin" />正在读取{loading ? "工作空间" : "会话记录"}…</div> : catalogStatus === "failed" ? <Empty title="助理目录读取失败">请重新读取目录后选择助理、模型和授权。</Empty> : !(detail?.messages || []).length ? <div className="as-welcome"><span className="as-welcome-mark"><Hexagon size={48} strokeWidth={1.1} /><Sparkles size={23} /></span><span className="as-eyebrow">让想法成为看得见的成果</span><h1>{assistant ? `和${assistant.name}一起，\n开始下一件工作。` : "你的数字助理，\n从这里开始工作。"}</h1><p>{assistant ? "提出问题、交办任务，或启动一次编码。执行记录与成果会持续留在这个空间。" : "创建一位助理，选择模型和授权。对话、记忆与工作成果将有自己的归属。"}</p><div className="as-start-cards"><button onClick={() => { if (!selection.sessionId) setSessionEditor(true); else { setMode("task"); setDraft("请研究这个主题，核对来源并整理一份报告："); } }} disabled={!assistant}><Search size={20} /><strong>研究一个主题</strong><span>核对来源，整理成报告<ArrowUpRight size={14} /></span></button><button onClick={() => { if (!selection.sessionId) setSessionEditor(true); else { setMode("task"); setDraft("帮我推进这项工作，先明确目标、步骤和交付成果："); } }} disabled={!assistant}><Workflow size={20} /><strong>推进一项工作</strong><span>从目标到可验收的交付<ArrowUpRight size={14} /></span></button><button onClick={() => { if (!selection.sessionId) setSessionEditor(true); else { setMode("coding"); setDraft("请基于所选源码快照完成以下开发，并运行验收："); } }} disabled={!assistant}><Code2 size={20} /><strong>完成一次开发</strong><span>工蜂协作，保留验收记录<ArrowUpRight size={14} /></span></button></div>{!assistant && <button className="as-primary" onClick={() => setAssistantEditor({})}><Plus size={16} />创建我的助理</button>}</div> : <div className="as-messages">{detail?.messages_has_more && <button className="as-earlier" disabled={historyLoading} onClick={() => { void loadEarlier(); }}>{historyLoading ? "读取更早记录…" : "加载更早对话"}</button>}{detail!.messages.map((message: Row) => <article key={message.id} className={`as-message as-message-${message.role}`}><span className="as-message-avatar">{message.role === "user" ? String(user.name || "我").slice(0, 1) : <Bot size={18} />}</span><div className="as-message-body"><div className="as-message-author"><strong>{message.role === "user" ? "我" : assistant?.name || "助理"}</strong><time>{timestamp(message.created_at)}</time>{message.status === "streaming" && <span className="as-badge">实时回复</span>}</div><Content text={message.content || ""} />{message.role === "assistant" && ["interrupted", "failed", "stopped"].includes(message.status) && <div className="as-message-controls"><Status value={message.status} /><button disabled={busy} onClick={() => { void action(async () => { await mutate(`/turns/${id(message.turn_id)}/resume`); await refreshSession(selection.sessionId); }); }}><Play size={12} />恢复此轮任务</button>{backgroundTurns.has(message.turn_id) && <button disabled={busy} onClick={() => { void action(async () => { await mutate(`/turns/${id(message.turn_id)}/stop`, { stop_task: true, reason: "用户停止关联后台任务" }); await refreshSession(selection.sessionId); }); }}><Square size={10} />停止关联后台任务</button>}</div>}{message.error && <p className="as-notice as-notice-error">{errorText(message.error)}</p>}{message.attachments?.length > 0 && <div className="as-message-files">{message.attachments.map((attachment: Row) => <span key={attachment.id}><Paperclip size={13} />{attachment.name || attachment.id}</span>)}</div>}{message.citations?.length > 0 && <div className="as-citations">{message.citations.map((citation: Row, index: number) => { const href = safeLink(citation.url || citation.uri); return href ? <a key={index} href={href} target="_blank" rel="noreferrer">{index + 1}. {citation.title || citation.name || "查看来源"}<ExternalLink size={11} /></a> : <span key={index}>{citation.title || citation.name || "来源记录"}</span>; })}</div>}</div></article>)}{active.length > 0 && <div className="as-activity-hint"><span className="as-running-dot" />{streaming ? "助理正在处理这轮输入" : "任务已接收，等待执行事件"}<span>可在右侧查看运行记录</span></div>}</div>}
            </div>
            {scrollNotice && <button className="as-new-content" onClick={() => { transcript.current?.scrollTo({ top: transcript.current.scrollHeight, behavior: "smooth" }); setScrollNotice(false); }}><ArrowDown size={14} />查看新内容</button>}
            <div className="as-composer-wrap"><form className="as-composer" onSubmit={event => { void submit(event); }}>
              {pending && <div className="as-pending"><RefreshCw size={14} /><span>上次提交的结果尚未确认。重试会恢复同一轮次。</span><button type="submit" disabled={busy}>重试提交</button></div>}
              {attachments.length > 0 && <div className="as-attached">{attachments.map(item => <span key={item.id}><File size={13} />{item.name}<button type="button" disabled={!!pending} aria-label={`移除附件 ${item.name}`} onClick={() => setAttachments(previous => previous.filter(row => row.id !== item.id))}><X size={12} /></button></span>)}</div>}
              {mode === "coding" && <label className="as-repository">源码快照<select aria-label="编码源码快照" value={repository} disabled={!!pending} onChange={event => setRepository(event.target.value)}><option value="">选择已上传的源码快照</option>{repositories.filter(item => item.status === "ready").map(item => <option key={item.id} value={item.id}>{item.name} · {item.files || 0} 个文件</option>)}</select><a href="/legacy/coding.html">上传源码<ArrowUpRight size={12} /></a></label>}
              <textarea aria-label="给助理发送消息" placeholder={!selection.sessionId ? "先新建一个会话，再开始工作…" : "描述你的问题，或交办一件具体的工作…"} value={draft} disabled={!detail?.session || connection === "denied" || !!pending || assistant?.enabled === false} rows={3} onChange={event => setDraft(event.target.value)} onKeyDown={event => { if ((event.ctrlKey || event.metaKey) && event.key === "Enter") { event.preventDefault(); void submit(); } }} />
              <div className="as-composer-tools"><div className="as-row"><input ref={fileInput} type="file" multiple hidden onChange={event => { void upload(event.target.files); }} /><button className="as-icon" type="button" disabled={!detail?.session || connection === "denied" || attachmentBusy || !!pending} aria-label="添加附件" title="添加附件" onClick={() => fileInput.current?.click()}>{attachmentBusy ? <LoaderCircle size={17} className="as-spin" /> : <Paperclip size={18} />}</button><span className="as-tool-divider" /><label className="as-mode-label"><select aria-label="执行方式" value={mode} disabled={!!pending} onChange={event => setMode(event.target.value)}><option value="chat">对话</option><option value="task">交办任务</option><option value="coding">编码交付</option></select><ChevronDown size={12} /></label>{assistant?.grant_id && <span className="as-grant-hint" title="每次执行仍会检查当前授权"><ShieldCheck size={13} />已绑定授权</span>}</div><div className="as-row">{active.length > 0 ? <><button type="button" className="as-stop-text" disabled={busy} onClick={() => { void action(() => stop(false)); }}><Square size={11} />停止回复</button><button type="button" className="as-stop-task" disabled={busy} onClick={() => { void action(() => stop(true)); }}>停止任务</button></> : <><span className="as-shortcut">Ctrl ↵</span><button type="submit" className="as-send" aria-label="发送消息" disabled={busy || attachmentBusy || !detail?.session || connection === "denied" || (!pending && !draft.trim()) || (mode === "coding" && !repository) || assistant?.enabled === false}>{busy ? <LoaderCircle size={18} className="as-spin" /> : <ArrowUp size={19} />}</button></>}</div></div>
            </form><div className="as-composer-caption"><ShieldCheck size={11} /><span>{assistant?.enabled === false ? "此助理已停用，可在设置中重新启用。" : "以当前会话身份执行 · 重要结论请核对来源"}</span><button onClick={() => setRightOpen(true)} type="button"><CircleHelp size={12} />执行记录</button></div></div>
          </>}
        </main>
        <WorkspacePanel key={selection.sessionId} workspace={workspace} events={events} selected={!!selection.sessionId} sessionId={selection.sessionId} owner={owner} providers={catalog.providers} capabilities={catalog.capabilities} failure={reportFailure} close={() => { setRightOpen(false); setMobile("conversation"); }} />
      </div>
    </div>
    <nav className="as-mobile-nav" aria-label="移动端工作区"><button className={mobile === "assistants" ? "selected" : ""} onClick={() => setMobile("assistants")}><Bot size={19} />助理</button><button className={mobile === "conversation" ? "selected" : ""} onClick={() => setMobile("conversation")}><MessageSquare size={19} />对话</button><button className={mobile === "workspace" ? "selected" : ""} onClick={() => { setMobile("workspace"); setRightOpen(true); }}><LayoutPanelTop size={19} />工作空间</button></nav>
    {assistantEditor && <Modal title={assistantEditor.id ? "助理设置" : "创建数字助理"} close={() => { if (!busy) setAssistantEditor(null); }}><AssistantEditor item={assistantEditor} catalog={catalog} busy={busy} error={error} save={body => { void action(async () => { const result = await mutate(`/assistants${assistantEditor.id ? `/${id(assistantEditor.id)}` : ""}`, { ...body, ...(assistantEditor.id ? { version: assistantEditor.version } : {}) }, assistantEditor.id ? "PATCH" : "POST"); await loadCatalog(); setAssistantEditor(null); if (!assistantEditor.id) setSelection({ assistantId: result.id, sessionId: "" }); }); }} /></Modal>}
    {sessionEditor && <Modal title="新建会话" close={() => { if (!busy) setSessionEditor(false); }}><form className="as-form" onSubmit={event => { event.preventDefault(); const data = new FormData(event.currentTarget); const body: Row = { assistant_id: data.get("assistant_id"), title: data.get("title") || "新会话" }; if (data.get("assignment_id")) body.assignment_id = data.get("assignment_id"); void action(() => createSession(body)); }}><label>助理<select name="assistant_id" required defaultValue={selection.assistantId}><option value="">请选择助理</option>{catalog.assistants.filter((item: Row) => item.enabled !== false).map((item: Row) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label><label>会话名称<input name="title" placeholder="例如：本周客户研究" maxLength={200} /></label><label>工作身份<select name="assignment_id"><option value="">个人空间</option>{catalog.assignments.map((item: Row) => <option key={item.assignment_id || item.id} value={item.assignment_id || item.id}>{item.label || item.name || `${item.company_name || ""} · ${item.position_name || "任职"}`}</option>)}</select></label><p className="as-notice">会话创建后绑定此身份。切换任职请创建新会话，运行中的任务保留原身份。</p>{error && <p className="as-notice as-notice-error" role="alert">{error}</p>}<button className="as-primary" disabled={busy}>{busy ? "正在创建…" : "创建会话"}</button></form></Modal>}
  </div>;
}

function AssistantEditor({ item, catalog, busy, error, save }: { item: Row; catalog: Row; busy: boolean; error: string; save: (body: Row) => void }) {
  const grants = catalog.grants.filter((row: Row) => !row.revoked && (!row.expires_at || new Date(typeof row.expires_at === "number" ? row.expires_at * 1000 : row.expires_at).getTime() > Date.now()));
  const providers = catalog.providers.filter((row: Row) => row.enabled !== false);
  return <form className="as-form" onSubmit={event => { event.preventDefault(); const data = new FormData(event.currentTarget); save({ ...modelRoutingBody(data, item), name: data.get("name"), description: data.get("description"), instructions: data.get("instructions"), provider_id: data.get("provider_id"), grant_id: data.get("grant_id"), api_format: data.get("api_format"), scope: data.get("scope"), favorite: data.get("favorite") === "on", enabled: data.get("enabled") === "on", tools: String(data.get("tools") || "").split(",").map(value => value.trim()).filter(Boolean) }); }}>
    <div className="as-form-grid"><label>助理名称<input name="name" required defaultValue={item.name} maxLength={100} placeholder="例如：研究助理" /></label><label>发布范围<select name="scope" defaultValue={item.scope || "private"}><option value="private">仅自己</option><option value="team">团队可用</option></select></label></div>
    <label>一句话介绍<input name="description" defaultValue={item.description} maxLength={500} placeholder="这位助理擅长什么" /></label>
    <RequirementsField key={item.id || "new"} initial={String(item.instructions || "")} busy={busy} />
    <label>模型连接<select name="provider_id" required defaultValue={item.provider_id || ""}><option value="">选择已配置的模型</option>{providers.map((row: Row) => <option key={row.id} value={row.id}>{row.name} · {row.model || "模型连接"}</option>)}</select></label>
    <div className="as-form-grid"><label>工具授权<select name="grant_id" required defaultValue={item.grant_id || ""}><option value="">选择当前有效授权</option>{grants.map((row: Row) => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label><label>模型协议<select name="api_format" defaultValue={item.api_format || "openai"}><option value="openai">OpenAI Chat</option><option value="openai-responses">OpenAI Responses</option><option value="anthropic">Anthropic Messages</option></select></label></div>
    <label>工具范围，可选<input name="tools" defaultValue={(item.tools || []).join(", ")} placeholder="留空在当前授权内发现；多个工具使用英文逗号分隔" /></label><div className="as-form-grid"><label className="as-check"><input type="checkbox" name="enabled" defaultChecked={item.enabled !== false} />启用助理</label><label className="as-check"><input type="checkbox" name="favorite" defaultChecked={!!item.favorite} />收藏助理</label></div>
    <ModelRoutingFields item={item} providers={catalog.providers} />{!grants.length && <p className="as-notice">当前账户暂无有效的工具授权。</p>}{!providers.length && <p className="as-notice">还没有可用模型。<a href="/legacy/index.html">前往蜂巢工作空间配置模型连接</a>。</p>}<p className="as-muted">团队共享助理配置；对话与个人记忆仍按各自权限读取。</p>{error && <p className="as-notice as-notice-error" role="alert">{error}</p>}<button className="as-primary" disabled={busy || !providers.length || !grants.length}>{busy ? "正在保存…" : "保存助理"}</button>
  </form>;
}

function RequirementsField({ initial, busy }: { initial: string; busy: boolean }) {
  const [value, setValue] = useState(initial);
  const [message, setMessage] = useState("");
  function append() {
    try {
      const updated = appendDeliveryPreference(value);
      setValue(updated);
      setMessage(updated === value ? "工作要求已包含这份偏好。" : "已追加到草稿，保存助理后用于新提交的工作。");
    } catch (error) { setMessage((error as Error).message); }
  }
  return <>
    <label>工作要求<textarea name="instructions" required rows={5} value={value}
      onChange={event => { setValue(event.currentTarget.value); setMessage(""); }}
      placeholder="说明助理的职责、工作方法、交付格式与必要约束。" /></label>
    <button type="button" disabled={busy} onClick={append}>追加中文交付偏好</button>
    {message && <p role="status" className="as-muted">{message}</p>}
  </>;
}

function WorkspacePanel({ workspace, events, selected, sessionId, owner, providers, capabilities, failure, close }: { workspace: Row; events: Row[]; selected: boolean; sessionId: string; owner: string; providers: Row[]; capabilities: Row; failure: (fault: unknown) => void; close: () => void }) {
  const [tab, setTab] = useState("outputs"), [preview, setPreview] = useState<Row | null>(null), [downloading, setDownloading] = useState("");
  const artifacts = [...(workspace.artifacts || []), ...(workspace.files || [])] as Row[];
  const artifactKey = (row: Row) => `${row.task_id || ""}:${row.id || row.path || row.name || ""}`;
  const unique = artifacts.filter((item, index) => artifacts.findIndex(row => artifactKey(row) === artifactKey(item)) === index);
  const tools = events.filter(event => ["assistant.tool_started", "assistant.tool_completed"].includes(event.event_type));
  const displayEvents = events.filter((event, index) => event.event_type !== "assistant.text_delta" || !events.slice(index + 1).some(later => later.event_type === "assistant.text_delta" && later.payload?.turn_id === event.payload?.turn_id));
  const tasks = workspace.tasks || [], coding = workspace.coding_runs || [];
  useEffect(() => { setPreview(previous => previous ? [...(workspace.artifacts || []), ...(workspace.files || [])].find((item: Row) => previous.id ? item.id === previous.id : item.task_id === previous.task_id && item.path === previous.path) || null : null); }, [workspace]);
  async function downloadArtifact(item: Row) {
    setDownloading(item.id);
    try {
      const current = await request(`/sessions/${id(sessionId)}/workspace`);
      const artifact = (current.artifacts || []).find((row: Row) => row.id === item.id);
      if (!artifact) throw new Error("此成果已不可读取，请刷新工作空间。");
      const content = artifact.output?.content || artifact.content || artifact.summary || JSON.stringify(artifact.output, null, 2);
      if (!content) throw new Error("此成果没有可下载的正文。");
      const url = URL.createObjectURL(new Blob([content], { type: "text/markdown;charset=utf-8" }));
      const anchor = document.createElement("a"); anchor.href = url; anchor.download = `${String(artifact.name || artifact.title || "助理成果").replace(/[\\/:*?"<>|]/g, "_").replace(/\.md$/i, "")}.md`; anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
    } catch (fault) { failure(fault); }
    finally { setDownloading(""); }
  }
  return <aside className="as-workspace" aria-label="会话工作空间"><header><div><span className="as-eyebrow">WORKSPACE</span><h2>工作空间<span>{unique.length}</span></h2></div><button className="as-icon" aria-label="折叠工作空间" onClick={close}><PanelRight size={17} /></button></header><div className="as-workspace-tabs">{[["outputs", "成果", Files], ["tasks", "任务", Workflow], ["tools", "记录", Wrench], ["desktop", "电脑", Monitor], ["media", "媒体", Sparkles]].map(([key, text, Icon]) => { const TabIcon = Icon as typeof Files; return <button key={String(key)} className={tab === key ? "selected" : ""} onClick={() => setTab(String(key))}><TabIcon size={14} />{String(text)}</button>; })}</div><div className="as-workspace-body">
    {tab === "media" && <MediaPanel key={sessionId} sessionId={sessionId} owner={owner} providers={providers} failure={failure} />}{tab === "desktop" && <DesktopPanel key={sessionId} sessionId={sessionId} failure={failure} />}{tab === "outputs" && <><div className="as-section-heading"><h3>文件与报告</h3><small>{unique.length} 项</small></div>{unique.length ? unique.map(item => { const href = safeLink(item.download_url || item.url || (item.path && item.task_id ? `/api/tasks/${id(item.task_id)}/files/${String(item.path).split("/").map(id).join("/")}` : "")); return <article key={artifactKey(item)} className="as-output-card"><span className="as-output-icon">{["report", "markdown"].includes(item.kind || item.type) ? <FileCheck2 size={21} /> : <File size={21} />}</span><div><strong>{item.name || item.title || "任务产物"}</strong><small>{item.kind || item.type || "文件"}{item.version ? ` · v${item.version}` : ""} · {timestamp(item.created_at || item.modified_at)}</small><div className="as-output-actions">{(item.output?.content || item.content || item.summary) && <><button onClick={() => setPreview(item)}>查看内容</button><button disabled={downloading === item.id} onClick={() => { void downloadArtifact(item); }}>{downloading === item.id ? "准备下载…" : "下载报告"}</button></>}{href && <a href={href} target="_blank" rel="noreferrer">打开 / 下载<ArrowUpRight size={12} /></a>}{!href && !item.content && !item.summary && <span>产物引用已保存</span>}</div></div></article>; }) : <Empty icon={<Files size={27} />} title="成果会出现在这里">{selected ? "任务生成的报告、文件与候选交付会保留实际来源。" : "选择会话后，查看这项工作的文件与报告。"}</Empty>}<div className="as-workspace-note"><ShieldCheck size={16} /><p>文件与产物在每次打开时检查访问权限。成果以实际验收记录为准。</p></div></>}
    {tab === "tasks" && <><div className="as-section-heading"><h3>任务与工蜂协作</h3><small>{tasks.length + coding.length} 项</small></div>{!tasks.length && !coding.length && <Empty icon={<Workflow size={28} />} title="当前没有运行任务">在对话中选择“交办任务”或“编码交付”开始。</Empty>}{tasks.length > 0 && <TaskTree tasks={tasks} failure={failure} />}{coding.map((run: Row) => <article className="as-task-card" key={run.id}><div className="as-row"><Code2 size={16} /><strong>{run.goal || "编码交付"}</strong></div><Status value={run.status} /><p>{run.reason || "执行计划、命令验收与候选源码保存在运行记录。"}</p>{run.result?.integrationBranch && <div className="as-output-actions"><a href={`/api/coding/runs/${id(run.id)}/files/candidate.zip`}>候选源码 ZIP</a><a href={`/api/coding/runs/${id(run.id)}/files/changes.patch`}>差异补丁</a></div>}<a href={`/legacy/coding.html?run=${id(run.id)}`}>打开编码工作台<ArrowUpRight size={12} /></a></article>)}</>}
    {tab === "tools" && <><div className="as-section-heading"><h3>最近执行记录</h3><small>{events.length} 条</small></div>{!events.length ? <Empty icon={<Wrench size={27} />} title="等待执行事件">工具调用、状态变化与成果记录会按服务端顺序显示。</Empty> : <ol className="as-event-timeline">{displayEvents.slice(-80).reverse().map(event => <li key={event.id}><i /><div><strong>{event.event_type === "assistant.text_delta" ? "回复内容已更新" : event.event_type === "assistant.tool_started" ? "开始调用工具" : event.event_type === "assistant.tool_completed" ? "工具调用结束" : event.event_type === "assistant.artifact" ? "成果已保存" : "轮次状态更新"}</strong><small>{event.payload?.tool_call?.name || event.payload?.name || event.payload?.tool_name || (event.payload?.status ? label(event.payload.status) : "")} · {timestamp(event.created_at)}</small>{event.event_type !== "assistant.text_delta" && <details><summary>查看记录</summary><pre>{JSON.stringify(event.payload, null, 2)}</pre></details>}</div></li>)}</ol>}<div className="as-section-heading"><h3>已连接的能力</h3><small>{tools.length} 次工具事件</small></div><div className="as-capabilities">{Object.entries(workspace.capabilities || capabilities || {}).map(([key, value]) => { const state = typeof value === "object" && value !== null ? value as Row : { enabled: !!value }; return <div key={key}><span>{({ chat: "模型对话", tasks: "蜂巢任务", coding: "编码交付", devices: "执行设备", canvas: "交互画布", multimodal: "多模态", routines: "例行任务" } as Record<string, string>)[key] || key}</span><small>{state.enabled || state.ready || state.available ? "可用" : state.reason || "未启用"}</small></div>; })}</div></>}
  </div>{preview && <Modal title={preview.name || preview.title || "成果内容"} close={() => setPreview(null)} wide><div className="as-report-preview"><Content text={String(preview.output?.content || preview.content || preview.summary || "")} /></div></Modal>}</aside>;
}














