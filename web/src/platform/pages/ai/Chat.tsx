import { useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Bot, BookOpen, CircleStop, Cpu, ExternalLink, FileText, Headset, MessageSquarePlus, Paperclip, RefreshCw, Rocket, Send, ShieldAlert, Sparkles, Trash2, Wrench, X } from "lucide-react";
import { api, liveFetch } from "../../api/client.ts";
import { toast, useAction, useApi } from "../../api/hooks.ts";
import { Avatar, Button, Confirm, Drawer, Empty, ErrorState, fmtDate, Load, Modal, Progress, SimTag, Skeleton, Switch, Tabs, Tag } from "../../ui/kit.tsx";
import { navigate, recordHref, useRoute, useSession } from "../../app/session.tsx";
import type { AgentStep, Assistant, ChatMessage, Citation, Provider, Quota, RoutingRule, Session, StreamEvent, ToolCall } from "../../core/ai-chat.ts";
import { ENTITIES, entityDef, maybeEntity } from "../../core/registry.ts";
import { FieldInput, useOrg } from "../entity/EntityWorkspace.tsx";
import { dec } from "../../core/decimal.ts";

type AssistantView = Assistant & { prompt: { text: string; version: number } };
interface KbLite { id: string; name: string; description: string; docs: number; chunks: number }

// ---------------------------------------------------------------- chat panel (shared by page and drawer)
export function ChatPanel({ sessionId, onSession, compact, pageContext, initialText }: { sessionId: string | null; onSession: (id: string) => void; compact?: boolean; pageContext?: string; initialText?: string }) {
  const assistants = useApi<AssistantView[]>("/ai/assistants");
  const kbs = useApi<KbLite[]>("/ai/kbs");
  const session = useApi<Session>(sessionId ? `/ai/sessions/${sessionId}` : null, undefined, [sessionId]);
  const [assistantId, setAssistantId] = useState("asst-general");
  const [text, setText] = useState(initialText ?? "");
  const [attachments, setAttachments] = useState<ChatMessage["attachments"]>([]);
  const [streaming, setStreaming] = useState<{ partial: string; events: StreamEvent[] } | null>(null);
  const [showCite, setShowCite] = useState<Citation | null>(null);
  const controller = useRef<AbortController | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const s = session.data;
  const assistant = assistants.data?.find((a) => a.id === (s?.assistant_id ?? assistantId));
  useEffect(() => { scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" }); }, [s?.messages.length, streaming?.partial]);

  const send = async (content = text) => {
    if (!content.trim() || streaming) return;
    let id = sessionId;
    try {
      if (!id) {
        const created = await api.post<Session>("/ai/sessions", { assistant_id: assistantId });
        id = created.id;
        onSession(id);
      }
      setText("");
      const atts = attachments;
      setAttachments([]);
      controller.current = new AbortController();
      setStreaming({ partial: "", events: [] });
      const full = pageContext ? `${content}` : content;
      const res = await api.streamChat(id!, full, atts, (e) => setStreaming((cur) => (cur ? { partial: e.partial ?? cur.partial, events: e.type === "token" ? cur.events : [...cur.events, e] } : cur)), controller.current.signal);
      if (res.stopped) toast("info", "已停止生成", "已保留停止前的内容");
    } catch (e) {
      toast("error", (e as Error).message);
    } finally {
      setStreaming(null);
      controller.current = null;
      session.reload();
    }
  };
  const stop = () => controller.current?.abort();
  const retry = async () => {
    if (!sessionId) return;
    setStreaming({ partial: "", events: [{ type: "status", text: "重新生成…" }] });
    try { await api.post(`/ai/sessions/${sessionId}/retry`); } catch (e) { toast("error", (e as Error).message); } finally { setStreaming(null); session.reload(); }
  };
  const addFiles = async (files: FileList | null) => {
    for (const f of [...(files ?? [])]) {
      if (f.size > 10 * 1024 * 1024) { toast("error", `${f.name} 超过 10MB`); continue; }
      const textual = /^text\/|json|csv|markdown/.test(f.type) || /\.(txt|md|csv|json)$/i.test(f.name);
      const content = textual ? (await f.text()).slice(0, 20000) : undefined;
      setAttachments((a) => [...a, { name: f.name, size: f.size, mime: f.type || "application/octet-stream", text: content }]);
      if (!textual) toast("warning", `${f.name}：契约模拟只读取文本类附件`, "图片/PDF 的多模态理解需经模型网关（vision 能力）在后端处理");
    }
  };
  const messages = s?.messages ?? [];
  return (
    <div className="chat">
      {!compact && (
        <div className="row between" style={{ padding: "10px 16px", borderBottom: "1px solid var(--line)" }}>
          <div className="row wrap">
            {s ? <><b>{s.title}</b><Tag tone="outline" plain>{assistant?.name ?? s.assistant_id}</Tag></> : (
              <select className="select" style={{ width: 220 }} aria-label="选择助手" value={assistantId} onChange={(e) => setAssistantId(e.target.value)}>{assistants.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
            )}
            <SimTag label="沙箱模型（规则模拟）" />
            {s?.status === "handed_off" && <Tag tone="warning">已转人工</Tag>}
          </div>
          {s && <span className="xs muted">本会话 {s.usage.tokens} tokens · ¥{dec.fixed(s.usage.cost, 4)}</span>}
        </div>
      )}
      <div className="msgs" ref={scroller} aria-live="polite">
        {!messages.length && !streaming && (
          <div className="col" style={{ alignItems: "center", textAlign: "center", padding: 24, gap: 12 }}>
            <span className="avatar lg" style={{ background: "var(--ai-soft)", color: "var(--ai)", borderRadius: 12 }}><Bot size={20} /></span>
            <div><h3>{assistant?.name ?? "AI 助手"}</h3><p className="small muted">{assistant?.description}</p></div>
            {pageContext && <Tag tone="outline">当前页面：{pageContext}</Tag>}
            <div className="chips" style={{ justifyContent: "center" }}>{["请假超过3天需要谁审批？", "控制柜接地电阻要求是多少", "查询伺服驱动器的库存", "帮我起草一张请假单，明天请事假", "分析一下逾期应收并起草催款函", "列出我的销售订单", "转人工"].map((x) => <button key={x} className="chip" onClick={() => void send(x)}>{x}</button>)}</div>
            <p className="xs muted" style={{ maxWidth: 520 }}>回答只基于你有权访问的知识与数据；写操作先生成草稿并请你确认；资金、删除与权限类操作被策略禁止由 AI 执行。</p>
          </div>
        )}
        {messages.map((m) => <MessageView key={m.id} m={m} sessionId={s!.id} onCite={setShowCite} onChanged={session.reload} />)}
        {streaming && (
          <div className="msg">
            <span className="avatar" style={{ background: "var(--ai)" }}><Bot size={15} /></span>
            <div className="col" style={{ gap: 6, minWidth: 0 }}>
              {streaming.events.filter((e) => e.type === "agent" || e.type === "status" || e.type === "tool").map((e, i) => <div key={i} className="xs muted row">{e.type === "agent" ? <><Cpu size={12} />{e.step?.agent}：{e.step?.task}</> : e.type === "tool" ? <><Wrench size={12} />调用 {e.call?.label}（{e.call?.status}）</> : <><Sparkles size={12} />{e.text}</>}</div>)}
              <div className="bubble"><span className={streaming.partial ? "" : "muted"}>{streaming.partial || "思考中"}</span><span className="caret" /></div>
            </div>
          </div>
        )}
      </div>
      <div className="composer">
        {attachments.length > 0 && <div className="chips">{attachments.map((a, i) => <span key={i} className="chip"><Paperclip size={12} />{a.name}<button className="btn ghost icon sm" aria-label="移除附件" onClick={() => setAttachments((x) => x.filter((_, j) => j !== i))}><X size={11} /></button></span>)}</div>}
        <textarea className="textarea" aria-label="输入问题" placeholder={s?.status === "handed_off" ? "会话已转人工" : "输入问题，Enter 发送，Shift+Enter 换行"} disabled={s?.status === "handed_off"} value={text} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); } }} />
        <div className="row between">
          <div className="row">
            <input ref={fileRef} type="file" hidden multiple onChange={(e) => { void addFiles(e.target.files); e.target.value = ""; }} />
            <Button kind="ghost" size="sm" icon={<Paperclip size={14} />} onClick={() => fileRef.current?.click()}>附件</Button>
            {sessionId && <Button kind="ghost" size="sm" icon={<RefreshCw size={14} />} disabled={!!streaming || !messages.length} onClick={() => void retry()}>重新生成</Button>}
            {sessionId && <Button kind="ghost" size="sm" icon={<Headset size={14} />} disabled={!!streaming || s?.status === "handed_off"} onClick={() => void send("转人工")}>转人工</Button>}
          </div>
          {streaming ? <Button kind="danger" icon={<CircleStop size={14} />} onClick={stop}>停止</Button> : <Button kind="primary" icon={<Send size={14} />} disabled={!text.trim() || s?.status === "handed_off"} onClick={() => void send()}>发送</Button>}
        </div>
      </div>
      {showCite && <Modal title={`引用 [${showCite.n}] ${showCite.doc_title}`} onClose={() => setShowCite(null)} footer={<Button onClick={() => { setShowCite(null); navigate(`#/m/ai-kb/bases?doc=${showCite.doc_id}`); }} icon={<ExternalLink size={14} />}>打开原文与分块</Button>}><div className="col gap-3"><div className="row"><Tag tone="ai" plain>{showCite.kb}</Tag><span className="xs muted">相关度 {showCite.score} · 分块 {showCite.chunk_id}</span></div><blockquote className="panel" style={{ margin: 0 }}>{showCite.snippet}…</blockquote><p className="xs muted">引用只来自你有权访问的文档；文档删除或权限变化后，该引用将不可再打开。</p></div></Modal>}
    </div>
  );
}

function MessageView({ m, sessionId, onCite, onChanged }: { m: ChatMessage; sessionId: string; onCite: (c: Citation) => void; onChanged: () => void }) {
  const { me } = useSession();
  const [traceOpen, setTraceOpen] = useState(false);
  if (m.role === "user") return <div className="msg user"><Avatar name={me?.user.name ?? "我"} color={me?.user.color} /><div className="bubble">{m.content}{m.attachments.length > 0 && <div className="xs" style={{ opacity: 0.8, marginTop: 4 }}>📎 {m.attachments.map((a) => a.name).join("、")}</div>}</div></div>;
  const parts = m.content.split(/(\[\d+\])/g);
  const kindLabel: Record<string, [string, "ai" | "warning" | "success" | "info" | "outline"]> = { draft: ["草稿 · 未提交", "ai"], recommendation: ["建议 · 需人工判断", "info"], refusal: ["无依据 · 已拒答", "warning"], action_result: ["已执行操作", "success"], handoff: ["已转人工", "warning"], answer: ["回答", "outline"] };
  const [label, tone] = kindLabel[m.kind] ?? ["回答", "outline"];
  return (
    <div className="msg">
      <span className="avatar" style={{ background: "var(--ai)" }}><Bot size={15} /></span>
      <div className="col" style={{ gap: 4, minWidth: 0, flex: 1 }}>
        <div className={`bubble${m.kind === "draft" ? " draft" : m.kind === "refusal" ? " refusal" : m.kind === "action_result" ? " action" : ""}`}>
          {parts.map((p, i) => { const n = /^\[(\d+)\]$/.exec(p); const c = n ? m.citations.find((x) => x.n === Number(n[1])) : undefined; return c ? <span key={i} className="cite" role="button" tabIndex={0} title={c.doc_title} onClick={() => onCite(c)} onKeyDown={(e) => { if (e.key === "Enter") onCite(c); }}>{c.n}</span> : <span key={i}>{p}</span>; })}
          {m.status === "stopped" && <div className="xs muted">（已停止）</div>}
        </div>
        {m.tool_calls.map((t) => <ToolCard key={t.id} t={t} sessionId={sessionId} messageId={m.id} onChanged={onChanged} />)}
        {m.citations.length > 0 && <div className="col" style={{ gap: 4 }}>{m.citations.map((c) => <button key={c.n} className="btn ghost sm" style={{ justifyContent: "flex-start", height: "auto", padding: "4px 8px", whiteSpace: "normal", textAlign: "left" }} onClick={() => onCite(c)}><span className="cite">{c.n}</span><BookOpen size={12} /><span className="small">{c.doc_title}</span><span className="xs muted">· {c.kb}</span></button>)}</div>}
        <div className="meta">
          <Tag tone={tone} plain>{label}</Tag>
          {m.flags.simulated && <Tag tone="sim" plain>模拟 AI 输出</Tag>}
          {m.flags.injection && <Tag tone="danger" title="输入或检索内容含疑似注入指令，已当作普通资料处理"><ShieldAlert size={11} /> 已拦截注入指令</Tag>}
          {m.usage && <span>{m.usage.model} · {m.usage.prompt}+{m.usage.completion} tokens · ¥{dec.fixed(m.usage.cost, 4)} · {m.usage.latency_ms}ms</span>}
          {m.agents.length > 0 && <button className="btn ghost sm" onClick={() => setTraceOpen((x) => !x)}><Cpu size={12} />{traceOpen ? "收起" : "查看"}协作过程（{m.agents.length}）</button>}
        </div>
        {m.flags.assumptions.length > 0 && <div className="callout warn"><AlertTriangle size={14} /><div className="grow small">{m.flags.assumptions.join("；")}</div></div>}
        {traceOpen && <div className="panel"><table className="table compact"><thead><tr><th>智能体</th><th>任务</th><th>证据</th><th className="right">tokens</th><th className="right">耗时</th></tr></thead><tbody>{m.agents.map((a: AgentStep, i) => <tr key={i}><td>{a.agent}</td><td className="small">{a.task}</td><td className="small muted">{a.evidence}</td><td className="num">{a.tokens}</td><td className="num">{a.ms}ms</td></tr>)}</tbody></table></div>}
      </div>
    </div>
  );
}

function ToolCard({ t, sessionId, messageId, onChanged }: { t: ToolCall; sessionId: string; messageId: string; onChanged: () => void }) {
  const { run, busy } = useAction();
  const [values, setValues] = useState<Record<string, unknown>>((t.args.values as Record<string, unknown>) ?? {});
  const entity = typeof t.args.entity === "string" ? maybeEntity(t.args.entity) : undefined;
  const statusTone: Record<string, "success" | "danger" | "warning" | "muted" | "info"> = { executed: "success", denied: "danger", failed: "danger", awaiting_confirmation: "warning", cancelled: "muted", proposed: "info" };
  const result = t.result as { id?: string; entity?: string; code?: string } | Array<Record<string, unknown>> | null;
  return (
    <div className={`tool-card${t.status === "awaiting_confirmation" ? " awaiting" : t.status === "denied" ? " denied" : ""}`}>
      <div className="row between"><span className="row"><Wrench size={13} /><b>{t.label}</b><span className="mono xs muted">{t.permission}</span></span><Tag tone={statusTone[t.status]}>{{ executed: "已执行", denied: "被拒绝", failed: "失败", awaiting_confirmation: "待你确认", cancelled: "已取消", proposed: "已提议" }[t.status]}</Tag></div>
      {t.reason && <div className="small" style={{ color: t.status === "denied" ? "var(--danger)" : undefined }}>{t.reason}</div>}
      {t.status === "awaiting_confirmation" && t.tool === "draft.record" && entity && (
        <>
          <div className="small">AI 起草的「{entity.name}」字段（可修改，确认后才保存为草稿，仍需你本人提交审批）：</div>
          <div className="form-grid" style={{ gridTemplateColumns: "repeat(2, minmax(0,1fr))" }}>{entity.fields.filter((f) => !f.system && !f.formula && (values[f.key] !== undefined || f.required)).slice(0, 8).map((f) => <div className="field" key={f.key}><label>{f.label}{f.required && <span className="req">*</span>}</label><FieldInput f={f} value={values[f.key]} onChange={(v) => setValues((x) => ({ ...x, [f.key]: v }))} /></div>)}</div>
        </>
      )}
      {t.status === "awaiting_confirmation" && t.tool !== "draft.record" && <pre className="xs mono panel">{JSON.stringify(t.args, null, 2)}</pre>}
      {t.status === "awaiting_confirmation" && <div className="row end"><Button size="sm" disabled={busy} onClick={() => void run(() => api.post(`/ai/sessions/${sessionId}/messages/${messageId}/tool-calls/${t.id}/cancel`), { success: "已取消" }).then(onChanged)}>取消</Button><Button size="sm" kind="primary" loading={busy} onClick={() => void run(() => api.post<ToolCall>(`/ai/sessions/${sessionId}/messages/${messageId}/tool-calls/${t.id}/confirm`, t.tool === "draft.record" ? { args: { values } } : {}), { success: (r) => (r.status === "executed" ? "已执行" : `未执行：${r.reason ?? r.status}`) }).then(onChanged)}>确认执行</Button></div>}
      {t.status === "executed" && result && !Array.isArray(result) && result.id && result.entity && <a href={recordHref(result.entity, result.id)} className="small">打开 {result.code ?? result.id} →</a>}
      {t.status === "executed" && Array.isArray(result) && result.length > 0 && <details><summary className="xs">查看结果（{result.length} 条，已按你的权限过滤）</summary><pre className="xs mono">{JSON.stringify(result.slice(0, 8), null, 2)}</pre></details>}
    </div>
  );
}

export function ChatPage() {
  const route = useRoute();
  const sessions = useApi<Array<{ id: string; title: string; assistant_id: string; updated_at: string; messages: number; status: string; last?: string }>>("/ai/sessions");
  const [current, setCurrent] = useState<string | null>(route.query.session ?? null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [liveOpen, setLiveOpen] = useState(false);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>AI 对话平台</h1><div className="sub">多轮上下文 · 知识库引用 · 授权工具调用与确认 · 停止/重试/转人工 · 用量与成本</div></div><div className="row"><Button icon={<Rocket size={14} />} onClick={() => setLiveOpen(true)}>联机：派发现有蜂巢任务</Button><Button kind="primary" icon={<MessageSquarePlus size={14} />} onClick={() => setCurrent(null)}>新对话</Button></div></div>
      <div className="grid" style={{ gridTemplateColumns: "260px minmax(0, 1fr)", alignItems: "stretch" }}>
        <div className="card" style={{ maxHeight: "calc(100vh - 190px)", overflow: "auto" }}>
          <div className="hd"><h3>会话历史</h3><span className="small muted">{sessions.data?.length ?? ""}</span></div>
          <Load q={sessions} empty={(d) => !d.length}>{(d) => <div className="col" style={{ padding: 6, gap: 2 }}>{d.map((x) => <div key={x.id} className="row" style={{ gap: 2 }}><button className="btn ghost grow" style={{ justifyContent: "flex-start", height: "auto", padding: "8px", textAlign: "left", background: current === x.id ? "var(--primary-soft)" : undefined }} onClick={() => setCurrent(x.id)}><span className="col" style={{ gap: 1, minWidth: 0 }}><b className="small truncate">{x.title}</b><span className="xs muted truncate">{x.last ?? "（空）"}</span><span className="xs muted">{fmtDate(x.updated_at, true)}{x.status === "handed_off" ? " · 已转人工" : ""}</span></span></button><Button kind="ghost" size="sm" aria-label="删除会话" icon={<Trash2 size={13} />} onClick={() => setDeleting(x.id)} /></div>)}</div>}</Load>
        </div>
        <div className="card" style={{ height: "calc(100vh - 190px)", minHeight: 480 }}><ChatPanel key={current ?? "new"} sessionId={current} initialText={current ? undefined : route.query.prompt} onSession={(id) => { setCurrent(id); sessions.reload(); }} /></div>
      </div>
      {deleting && <Confirm title="删除会话" danger message="删除后会话内容不可恢复；执行记录与审计日志仍会保留。" onClose={() => setDeleting(null)} onConfirm={() => api.del(`/ai/sessions/${deleting}`).then(() => { if (current === deleting) setCurrent(null); sessions.reload(); })} />}
      {liveOpen && <LiveHiveTask onClose={() => setLiveOpen(false)} />}
    </div>
  );
}

/** Real integration with the existing backend AI processing workflow (POST /api/tasks). */
function LiveHiveTask({ onClose }: { onClose: () => void }) {
  const [live, setLive] = useState<boolean | null>(null);
  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [task, setTask] = useState<{ id: string; status: string } | null>(null);
  const { run, busy } = useAction();
  useEffect(() => { void api.probeLive().then(setLive); }, []);
  useEffect(() => {
    if (!task || ["completed", "cancelled", "blocked"].includes(task.status)) return;
    const t = setInterval(() => { liveFetch<{ id: string; status: string }>(`/tasks/${task.id}`).then(setTask).catch(() => undefined); }, 3000);
    return () => clearInterval(t);
  }, [task]);
  return (
    <Modal title="派发到现有蜂巢 AI 任务（联机）" onClose={onClose} footer={<><Button onClick={onClose}>关闭</Button><Button kind="primary" disabled={!live || !title || !goal} loading={busy} onClick={() => void run(() => liveFetch<{ id: string; status: string }>("/tasks", { method: "POST", body: JSON.stringify({ title, goal, mode: "hybrid", scope: "private" }) }), { success: "已创建蜂巢任务" }).then((r) => r && setTask(r))}>创建任务</Button></>}>
      <div className="col gap-3">
        {live === null ? <Skeleton rows={2} /> : live ? <div className="callout ok"><Bot size={16} /><div className="grow">已连接现有后端（{api.liveIdentity?.name}）。任务通过已发布的 <code>POST /api/tasks</code> 创建，沿用你的长期授权、模型连接与工具回执；密钥只在后端。</div></div> : <div className="callout warn"><AlertTriangle size={16} /><div className="grow">未检测到现有后端登录会话。请在部署环境中先登录 <a href="/legacy/">/legacy/</a>（或运行 <code>hive serve</code> 后通过 Vite 代理访问），再使用联机派发。</div></div>}
        <div className="field"><label>任务标题</label><input className="input" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="例如：整理 HY-C100 常见故障处理手册" /></div>
        <div className="field"><label>目标与验收</label><textarea className="textarea" value={goal} onChange={(e) => setGoal(e.target.value)} placeholder="说明目标、资料范围与可验证的验收条件" /></div>
        {task && <div className="panel row between"><span>任务 <code>{task.id}</code> · 状态 <b>{task.status}</b></span><a href={`/legacy/?task=${encodeURIComponent(task.id)}`} target="_blank" rel="noreferrer">在蜂巢中查看进度 ↗</a></div>}
      </div>
    </Modal>
  );
}

export function AssistantDrawer({ onClose }: { onClose: () => void }) {
  const [session, setSession] = useState<string | null>(null);
  const route = useRoute();
  const ctx = route.parts[0] === "r" ? `${maybeEntity(route.parts[1])?.name ?? ""} ${route.parts[2]}` : route.parts[0] === "m" ? `${route.parts[1]}/${route.parts[2] ?? ""}` : "工作台";
  return (
    <Drawer title={<span className="row"><Bot size={16} color="var(--ai)" />AI 助手<SimTag label="模拟" /></span>} onClose={onClose} actions={<Button size="sm" kind="ghost" onClick={() => { onClose(); navigate(`#/m/ai-chat/chat${session ? `?session=${session}` : ""}`); }}>在对话平台打开</Button>}>
      <div style={{ height: "100%" }}><ChatPanel compact sessionId={session} onSession={setSession} pageContext={ctx} /></div>
    </Drawer>
  );
}

// ---------------------------------------------------------------- assistants (no-code builder + publishing)
export function AssistantsPage() {
  const list = useApi<AssistantView[]>("/ai/assistants", { manage: "1" });
  const [editing, setEditing] = useState<AssistantView | null>(null);
  const { can } = useSession();
  return (
    <div className="page">
      <div className="page-head"><div><h1>助手管理与发布</h1><div className="sub">无代码配置（模型、提示词版本、知识库、工具、预算、转人工）+ 低代码扩展钩子；发布到指定公司/部门/角色/业务系统</div></div>{can("lc.design:update") && <Button kind="primary" icon={<Sparkles size={14} />} onClick={() => setEditing({ id: `asst-${Date.now().toString(36)}`, tenant_id: "", name: "", description: "", icon: "Bot", model: "", prompt_key: "general", prompt_pin: "latest", kb_ids: [], tools: ["kb.search"], publish: { companies: [], depts: [], roles: [], systems: [] }, status: "draft", version: 0, session_budget_tokens: 40000, temperature: 0.2, mode: "no_code", hook: null, updated_at: "", updated_by: "", handoff_role: null, prompt: { text: "", version: 0 } })}>新建助手</Button>}</div>
      <Load q={list} empty={(d) => !d.length}>{(d) => (
        <div className="grid g-auto">
          {d.map((a) => (
            <div key={a.id} className="card">
              <div className="hd"><span className="row"><Bot size={16} color="var(--ai)" /><h3>{a.name}</h3></span><Tag tone={a.status === "published" ? "success" : "muted"}>{a.status === "published" ? `已发布 v${a.version}` : "草稿"}</Tag></div>
              <div className="bd col small">
                <span className="muted">{a.description}</span>
                <span>提示词：{a.prompt_key} {a.prompt_pin === "latest" ? `（最新已发布 v${a.prompt.version}）` : `（固定 v${a.prompt_pin}）`}</span>
                <span>知识库：{a.kb_ids.length} 个 · 工具：{a.tools.length} 个 · 会话预算 {a.session_budget_tokens} tokens</span>
                <span>发布范围：{[...a.publish.companies, ...a.publish.depts, ...a.publish.roles].join("、") || "全员"}；嵌入系统：{a.publish.systems.join("、") || "—"}</span>
                <span>模式：{a.mode === "no_code" ? "无代码" : "低代码（含受控脚本钩子）"}</span>
              </div>
              <div className="ft"><Button size="sm" onClick={() => setEditing(a)}>配置</Button></div>
            </div>
          ))}
        </div>
      )}</Load>
      {editing && <AssistantEditor a={editing} onClose={() => setEditing(null)} onSaved={() => { list.reload(); }} />}
    </div>
  );
}

function AssistantEditor({ a, onClose, onSaved }: { a: AssistantView; onClose: () => void; onSaved: () => void }) {
  const [form, setForm] = useState<Assistant>(a);
  const gateway = useApi<{ providers: Provider[]; tools: Array<{ name: string; label: string; sensitivity: string; confirm: boolean; category: string }> }>("/ai/gateway");
  const prompts = useApi<Array<{ key: string; name: string; versions: Array<{ v: number; status: string }> }>>("/ai/prompts");
  const kbs = useApi<KbLite[]>("/ai/kbs");
  const org = useApi<{ companies: Array<{ id: string; short: string }>; departments: Array<{ id: string; name: string }> }>("/org");
  const roles = useApi<{ roles: Array<{ id: string; name: string }> }>("/iam/roles");
  const { run, busy } = useAction();
  const set = (patch: Partial<Assistant>) => setForm((f) => ({ ...f, ...patch }));
  const toggle = (list: string[], v: string) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);
  const save = (publish: boolean) => run(async () => { await api.put(`/ai/assistants/${form.id}`, form); if (publish) await api.post(`/ai/assistants/${form.id}/publish`); }, { success: publish ? "已发布：仅发布范围内的用户可见" : "草稿已保存（未发布前用户不可见）" }).then(() => { onSaved(); onClose(); });
  return (
    <Modal size="xwide" title={a.name ? `配置：${a.name}` : "新建助手"} onClose={onClose} footer={<><Button onClick={onClose}>取消</Button><Button loading={busy} onClick={() => void save(false)}>保存草稿</Button><Button kind="primary" loading={busy} onClick={() => void save(true)}>保存并发布</Button></>}>
      <div className="grid g2">
        <div className="col gap-3">
          <div className="field"><label>名称</label><input className="input" value={form.name} onChange={(e) => set({ name: e.target.value })} /></div>
          <div className="field"><label>描述</label><input className="input" value={form.description} onChange={(e) => set({ description: e.target.value })} /></div>
          <div className="grid g2"><div className="field"><label>模型（空 = 按路由规则）</label><select className="select" value={form.model} onChange={(e) => set({ model: e.target.value })}><option value="">按路由规则</option>{gateway.data?.providers.flatMap((p) => p.models.map((m) => <option key={`${p.id}/${m.id}`} value={`${p.id}/${m.id}`} disabled={p.status !== "active"}>{p.name} / {m.name}{p.status !== "active" ? "（未启用）" : ""}</option>))}</select></div>
            <div className="field"><label>提示词模板</label><select className="select" value={form.prompt_key} onChange={(e) => set({ prompt_key: e.target.value })}>{prompts.data?.map((p) => <option key={p.key} value={p.key}>{p.name}</option>)}</select></div>
            <div className="field"><label>版本</label><select className="select" value={String(form.prompt_pin)} onChange={(e) => set({ prompt_pin: e.target.value === "latest" ? "latest" : Number(e.target.value) })}><option value="latest">跟随最新已发布</option>{prompts.data?.find((p) => p.key === form.prompt_key)?.versions.filter((v) => v.status === "published").map((v) => <option key={v.v} value={v.v}>固定 v{v.v}</option>)}</select></div>
            <div className="field"><label>会话 token 预算</label><input className="input" type="number" value={form.session_budget_tokens} onChange={(e) => set({ session_budget_tokens: Number(e.target.value) })} /></div>
          </div>
          <div className="field"><label>知识库（用户只能检索其中自己有权访问的文档）</label><div className="chips">{kbs.data?.map((k) => <button key={k.id} type="button" className={`chip${form.kb_ids.includes(k.id) ? " on" : ""}`} onClick={() => set({ kb_ids: toggle(form.kb_ids, k.id) })}>{k.name}</button>)}</div></div>
          <div className="field"><label>授权工具</label><div className="col" style={{ gap: 4 }}>{gateway.data?.tools.map((t) => <label key={t.name} className="check small"><input type="checkbox" checked={form.tools.includes(t.name)} onChange={() => set({ tools: toggle(form.tools, t.name) })} /><span className="mono">{t.name}</span> {t.label}<Tag tone={t.sensitivity === "read" ? "success" : t.sensitivity === "draft" ? "ai" : "warning"} plain>{{ read: "只读", draft: "起草", write: "写入", sensitive: "敏感" }[t.sensitivity]}</Tag>{t.confirm && <Tag tone="outline" plain>需确认</Tag>}</label>)}</div></div>
          <div className="field"><label>转人工角色</label><select className="select" value={form.handoff_role ?? ""} onChange={(e) => set({ handoff_role: e.target.value || null })}><option value="">不支持转人工</option>{roles.data?.roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select></div>
        </div>
        <div className="col gap-3">
          <div className="panel col gap-3"><h4>发布范围（不选 = 本租户全员）</h4>
            <div className="field"><label>公司</label><div className="chips">{org.data?.companies.map((c) => <button key={c.id} type="button" className={`chip${form.publish.companies.includes(c.id) ? " on" : ""}`} onClick={() => set({ publish: { ...form.publish, companies: toggle(form.publish.companies, c.id) } })}>{c.short}</button>)}</div></div>
            <div className="field"><label>部门（含下级）</label><select className="select" multiple size={5} value={form.publish.depts} onChange={(e) => set({ publish: { ...form.publish, depts: [...e.target.selectedOptions].map((o) => o.value) } })}>{org.data?.departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></div>
            <div className="field"><label>角色</label><select className="select" multiple size={5} value={form.publish.roles} onChange={(e) => set({ publish: { ...form.publish, roles: [...e.target.selectedOptions].map((o) => o.value) } })}>{roles.data?.roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select></div>
            <div className="field"><label>嵌入业务系统</label><div className="chips">{["portal", "mobile", "crm", "erp", "mes", "svc", "fin", "hr", "oa", "shop"].map((sys) => <button key={sys} type="button" className={`chip${form.publish.systems.includes(sys) ? " on" : ""}`} onClick={() => set({ publish: { ...form.publish, systems: toggle(form.publish.systems, sys) } })}>{sys}</button>)}</div></div>
          </div>
          <div className="panel col gap-3"><div className="row between"><h4>低代码扩展</h4><label className="row small">启用 <Switch on={form.mode === "low_code"} onChange={(v) => set({ mode: v ? "low_code" : "no_code" })} label="低代码模式" /></label></div>
            {form.mode === "low_code" ? <><textarea className="textarea mono" rows={6} value={form.hook ?? ""} onChange={(e) => set({ hook: e.target.value })} placeholder={"// 回复后处理钩子（受控脚本）\n// 可用：reply.text, reply.citations；只能返回修改后的文本\nreturn reply.text.replace(/客户/g, '用户');"} /><span className="help xs">受控执行：禁止网络、DOM、存储、动态代码；服务端在隔离运行时（超时 200ms、无 I/O）执行，并随助手版本发布与回滚。</span></> : <span className="small muted">无代码模式：全部通过配置完成，与低代码共享同一元数据、权限、版本与发布机制。</span>}
          </div>
        </div>
      </div>
    </Modal>
  );
}

// ---------------------------------------------------------------- prompts
export function PromptsPage() {
  const q = useApi<Array<{ id: string; key: string; name: string; current: number; versions: Array<{ v: number; text: string; at: string; by: string; note: string; status: string }> }>>("/ai/prompts");
  const [sel, setSel] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [note, setNote] = useState("");
  const [compare, setCompare] = useState<number | null>(null);
  const { run, busy } = useAction();
  const t = q.data?.find((x) => x.key === sel) ?? q.data?.[0];
  useEffect(() => { if (t) setDraft(t.versions.at(-1)?.text ?? ""); }, [t?.key]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="page">
      <div className="page-head"><div><h1>提示词模板</h1><div className="sub">版本化管理：草稿 → 发布；助手可跟随最新或固定版本；变量仅允许白名单</div></div></div>
      <Load q={q}>{(d) => (
        <div className="grid" style={{ gridTemplateColumns: "240px minmax(0,1fr)" }}>
          <div className="card"><div className="col" style={{ padding: 6 }}>{d.map((x) => <button key={x.key} className="btn ghost" style={{ justifyContent: "space-between", background: t?.key === x.key ? "var(--primary-soft)" : undefined }} onClick={() => setSel(x.key)}>{x.name}<span className="pill">v{x.current}</span></button>)}</div></div>
          {t && <div className="card">
            <div className="hd"><h3>{t.name} <span className="mono small muted">{t.key}</span></h3><span className="small muted">变量：{"{{user_name}} {{company}} {{dept}} {{today}} {{kb_names}} {{tools}}"}</span></div>
            <div className="bd col gap-3">
              <textarea className="textarea mono" rows={6} value={draft} onChange={(e) => setDraft(e.target.value)} />
              <div className="row"><input className="input" placeholder="版本说明" value={note} onChange={(e) => setNote(e.target.value)} /><Button loading={busy} onClick={() => void run(() => api.post(`/ai/prompts/${t.key}/versions`, { text: draft, note }), { success: "已保存草稿版本" }).then(q.reload)}>保存草稿</Button><Button kind="primary" loading={busy} onClick={() => void run(() => api.post(`/ai/prompts/${t.key}/versions`, { text: draft, note, publish: true }), { success: "已发布新版本" }).then(q.reload)}>发布</Button></div>
              <table className="table compact"><thead><tr><th>版本</th><th>状态</th><th>说明</th><th>时间</th><th /></tr></thead><tbody>{t.versions.slice().reverse().map((v) => <tr key={v.v}><td>v{v.v}{v.v === t.current && <Tag tone="success" plain>当前</Tag>}</td><td>{v.status === "published" ? "已发布" : "草稿"}</td><td className="small">{v.note}</td><td className="small">{fmtDate(v.at, true)}</td><td><Button size="sm" onClick={() => setCompare(v.v)}>对比</Button><Button size="sm" kind="ghost" onClick={() => setDraft(v.text)}>载入</Button></td></tr>)}</tbody></table>
              {compare && <div className="grid g2"><div><h4>v{compare}</h4><pre className="panel small">{t.versions.find((v) => v.v === compare)?.text}</pre></div><div><h4>编辑中</h4><pre className="panel small">{draft}</pre></div></div>}
            </div>
          </div>}
        </div>
      )}</Load>
    </div>
  );
}

// ---------------------------------------------------------------- gateway
export function GatewayPage() {
  const q = useApi<{ providers: Provider[]; rules: RoutingRule[]; quotas: Quota[]; tools: Array<{ name: string; label: string; description: string; category: string; sensitivity: string; confirm: boolean; connector: string; permission_example: string }>; usage: { sessions: number; tokens: number; cost: string; by_user: Array<{ name: string; tokens: number; cost: string; sessions: number }> } }>("/ai/gateway");
  const [tab, setTab] = useState<"providers" | "routing" | "quotas" | "tools" | "usage">("providers");
  const { run } = useAction();
  return (
    <div className="page">
      <div className="page-head"><div><h1>模型网关与工具注册</h1><div className="sub">统一模型网关：多供应商、路由与降级、配额与成本；工具注册表：权限码、敏感级别、确认要求与连接器</div></div></div>
      <div className="card">
        <Tabs value={tab} onChange={setTab} items={[{ id: "providers", label: "模型连接" }, { id: "routing", label: "路由规则" }, { id: "quotas", label: "配额" }, { id: "tools", label: "工具注册表" }, { id: "usage", label: "用量与成本" }]} />
        <Load q={q}>{(d) => (
          <div style={{ padding: 16 }}>
            {tab === "providers" && <div className="col gap-3"><div className="callout info"><Cpu size={16} /><div className="grow">凭据只能以密钥库引用（vault://…）登记，明文密钥不会进入前端、日志或接口响应。联机模式下由后端网关转发到现有 /api/providers 中配置的 OpenAI 兼容服务。</div></div>
              <table className="table"><thead><tr><th>连接</th><th>类型</th><th>模型与单价（元/千 tokens）</th><th>凭据</th><th>状态</th><th /></tr></thead><tbody>{d.providers.map((p) => <tr key={p.id}><td><b>{p.name}</b><div className="xs muted">{p.note}</div></td><td>{{ sandbox: "沙箱", openai_compatible: "OpenAI 兼容", hive_existing: "现有蜂巢" }[p.kind]}</td><td className="small">{p.models.map((m) => `${m.name}（入 ${m.input_price} / 出 ${m.output_price}；${m.capabilities.join("/")}）`).join("；")}</td><td className="mono xs">{p.credential_ref ?? "未登记"}</td><td><Tag tone={p.status === "active" ? "success" : "muted"}>{p.status === "active" ? "启用" : "停用"}</Tag></td><td><Button size="sm" onClick={() => void run(() => api.patch(`/ai/providers/${p.id}`, { status: p.status === "active" ? "disabled" : "active" }), { success: "已更新" }).then(q.reload)}>{p.status === "active" ? "停用" : "启用"}</Button></td></tr>)}</tbody></table></div>}
            {tab === "routing" && <table className="table"><thead><tr><th>规则</th><th>条件（受控表达式）</th><th>首选</th><th>降级</th></tr></thead><tbody>{d.rules.map((r) => <tr key={r.id}><td>{r.name}</td><td className="mono small">{r.when}</td><td className="mono small">{r.model}</td><td className="mono small">{r.fallback.join(" → ")}</td></tr>)}</tbody></table>}
            {tab === "quotas" && <table className="table"><thead><tr><th>范围</th><th>对象</th><th>Token 用量</th><th>费用</th><th>超限处理</th></tr></thead><tbody>{d.quotas.map((x) => <tr key={x.id}><td>{{ tenant: "租户", company: "公司", dept: "部门", user: "个人" }[x.scope]}</td><td className="mono small">{x.ref}</td><td style={{ minWidth: 200 }}><Progress value={(x.used_tokens / x.monthly_tokens) * 100} tone={x.used_tokens / x.monthly_tokens > 0.8 ? "warning" : undefined} /><span className="xs muted">{x.used_tokens.toLocaleString()} / {x.monthly_tokens.toLocaleString()}</span></td><td className="small">¥{x.used_cost} / ¥{x.monthly_cost}</td><td>{x.hard ? <Tag tone="danger">硬限制（拒绝）</Tag> : <Tag tone="warning">软限制（提醒）</Tag>}</td></tr>)}</tbody></table>}
            {tab === "tools" && <table className="table"><thead><tr><th>工具</th><th>类别</th><th>敏感级别</th><th>确认</th><th>连接器</th><th>权限码示例</th></tr></thead><tbody>{d.tools.map((t) => <tr key={t.name}><td><span className="mono">{t.name}</span><div className="small">{t.label}</div><div className="xs muted">{t.description}</div></td><td>{t.category}</td><td><Tag tone={t.sensitivity === "read" ? "success" : t.sensitivity === "draft" ? "ai" : "warning"}>{t.sensitivity}</Tag></td><td>{t.confirm ? "需用户确认" : "—"}</td><td className="mono xs">{t.connector}</td><td className="mono xs">{t.permission_example}</td></tr>)}</tbody></table>}
            {tab === "usage" && <div className="col gap-3"><div className="grid g3"><div className="panel"><div className="muted small">会话数</div><b style={{ fontSize: 22 }}>{d.usage.sessions}</b></div><div className="panel"><div className="muted small">Tokens</div><b style={{ fontSize: 22 }}>{d.usage.tokens.toLocaleString()}</b></div><div className="panel"><div className="muted small">费用（模拟单价）</div><b style={{ fontSize: 22 }}>¥{dec.fixed(d.usage.cost, 4)}</b></div></div><table className="table compact"><thead><tr><th>用户</th><th className="right">会话</th><th className="right">tokens</th><th className="right">费用</th></tr></thead><tbody>{d.usage.by_user.map((u) => <tr key={u.name}><td>{u.name}</td><td className="num">{u.sessions}</td><td className="num">{u.tokens}</td><td className="num">¥{dec.fixed(u.cost, 4)}</td></tr>)}</tbody></table></div>}
          </div>
        )}</Load>
      </div>
    </div>
  );
}

export function RunsPage() {
  const q = useApi<{ runs: Array<{ id: string; user_id: string; at: string; question: string; intent: string; mode: string; steps: Array<{ agent: string; tool: string; status: string; detail: string; ms: number; tokens: number }>; outcome: string; tokens: number; latency_ms: number; flagged_injection: boolean; confirmed_by?: string | null }> }>("/ai/gateway");
  const org = useOrg();
  const [open, setOpen] = useState<string | null>(null);
  const runs = q.data?.runs ?? [];
  const sel = runs.find((r) => r.id === open);
  const byOutcome = useMemo(() => { const m = new Map<string, number>(); for (const r of runs) m.set(r.outcome, (m.get(r.outcome) ?? 0) + 1); return m; }, [runs]);
  return (
    <div className="page">
      <div className="page-head"><div><h1>AI 执行记录</h1><div className="sub">每一次问答、工具调用、确认与拒绝都有记录：谁、以什么身份、调用了什么、是否被权限或策略拒绝、耗费多少</div></div><div className="chips">{[...byOutcome].map(([k, n]) => <span key={k} className="chip">{k} <span className="n">{n}</span></span>)}</div></div>
      <div className="card">
        {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton /> : !runs.length ? <Empty title="还没有执行记录" /> : (
          <table className="table responsive"><thead><tr><th>时间</th><th>用户</th><th>请求</th><th>步骤</th><th>结果</th><th className="right">tokens</th><th className="right">耗时</th></tr></thead><tbody>{runs.map((r) => <tr key={r.id} className="clickable" onClick={() => setOpen(r.id)}><td data-label="时间" className="nowrap small">{fmtDate(r.at, true)}</td><td data-label="用户">{org?.users.find((u) => u.id === r.user_id)?.name ?? r.user_id}</td><td data-label="请求" className="small">{r.question}{r.flagged_injection && <Tag tone="danger">注入拦截</Tag>}</td><td data-label="步骤" className="small">{r.steps.map((s) => s.tool).join(" → ")}</td><td data-label="结果"><Tag tone={r.outcome === "refused" ? "warning" : r.outcome === "executed" ? "success" : r.outcome === "awaiting_confirmation" ? "progress" : "info"}>{r.outcome}</Tag></td><td className="num">{r.tokens}</td><td className="num">{r.latency_ms}ms</td></tr>)}</tbody></table>
        )}
      </div>
      {sel && <Drawer title="执行详情" onClose={() => setOpen(null)}><div style={{ padding: 16 }} className="col gap-3"><div className="panel small">{sel.question}</div><div className="row wrap"><Tag tone="sim">{sel.mode === "simulated" ? "模拟执行" : "联机"}</Tag><Tag tone="outline">{sel.intent}</Tag>{sel.confirmed_by && <Tag tone="info">确认人 {sel.confirmed_by}</Tag>}</div><table className="table compact"><thead><tr><th>执行者</th><th>工具/任务</th><th>状态</th><th>说明</th></tr></thead><tbody>{sel.steps.map((s, i) => <tr key={i}><td>{s.agent}</td><td className="mono xs">{s.tool}</td><td><Tag tone={s.status === "ok" ? "success" : s.status === "denied" ? "danger" : "muted"}>{s.status}</Tag></td><td className="small">{s.detail}</td></tr>)}</tbody></table></div></Drawer>}
    </div>
  );
}

