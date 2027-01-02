import { useState } from "react";
import { AlarmClock, ArrowRight, Bell, Bot, CheckCheck, CornerUpLeft, FileText, Inbox, Plus, Search, Send, Sparkles, UserCheck, XCircle } from "lucide-react";
import { api } from "../api/client.ts";
import { toast, useAction, useApi } from "../api/hooks.ts";
import { Avatar, Button, Confirm, Empty, ErrorState, fmtDate, Load, Modal, SimTag, Skeleton, Stat, Tabs, Tag } from "../ui/kit.tsx";
import { navigate, recordHref, useRoute, useSession } from "../app/session.tsx";
import { ENTITIES, entityDef } from "../core/registry.ts";
import { iconFor } from "../ui/icons.ts";
import { MODULES } from "../app/nav.ts";
import { visibleItems } from "../app/Shell.tsx";

interface Task {
  id: string; data_version?: number; entity: string; record_id: string; record_code: string;
  record_title: string; entity_name: string; node_name: string; created_at: string; due_at: string | null;
  overdue: boolean; on_behalf_of: string | null; instance_id: string;
  on_behalf_of_name?: string; delegation_id?: string; can_reassign?: boolean; can_reject?: boolean;
}
interface InboxData { tasks: Task[]; handoffs: Array<{ id: string; title: string; body: string; link?: string; created_at: string; count: number }>; returned: Array<{ entity: string; id: string; title: string; state: string; entity_name: string }> }
interface Notice { id: string; kind: string; title: string; body: string; link?: string; created_at: string; updated_at: string; read_at: string | null; count: number; priority: string; channels: Record<string, string> }

export function Home() {
  const { me, can, transport } = useSession();
  const inbox = useApi<InboxData>("/inbox");
  const notes = useApi<{ items: Notice[]; unread: number }>("/notifications", { unread: "1" });
  if (!me) return null;
  const creatable = ENTITIES.filter((d) => d.lifecycle && can(`${d.key}:create`) && !d.master && d.system !== "lowcode").slice(0, 8);
  const quick = MODULES.filter((m) => m.section === "ai" || m.section === "biz").map((m) => ({ m, items: visibleItems(m, can) })).filter((x) => x.items.length).slice(0, 10);
  const hour = new Date().getHours();
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>{hour < 11 ? "早上好" : hour < 14 ? "中午好" : hour < 18 ? "下午好" : "晚上好"}，{me.user.name}</h1>
          <div className="sub">{me.context.company?.name} · {me.context.dept?.name} · {me.context.position?.name}{me.context.assignment_label && me.context.assignment_kind !== "primary" ? `（${me.context.assignment_label}）` : ""} · 角色：{me.roles.map((r) => r.name).filter((x, i, a) => a.indexOf(x) === i).join("、")}</div>
        </div>
        <div className="row wrap">{transport === "contract" && <SimTag />}<Button kind="ai" icon={<Bot size={15} />} onClick={() => navigate("#/m/ai-chat/chat")}>问 AI 助手</Button></div>
      </div>
      {me.delegated_in.length > 0 && <div className="callout info" style={{ marginBottom: 12 }}><UserCheck size={16} /><div className="grow">你当前持有委托权限：{me.delegated_in.map((d) => `${d.permissions.join("、")}（至 ${d.end}，${d.reason}）`).join("；")}。以委托身份执行的操作会在审计中记录“代谁办理”。</div></div>}
      {me.expired_bindings.length > 0 && <div className="callout warn" style={{ marginBottom: 12 }}><AlarmClock size={16} /><div className="grow">有 {me.expired_bindings.length} 项临时授权已到期失效：{me.expired_bindings.map((b) => `${b.role_id}（${b.valid_to}）`).join("、")}</div></div>}
      <div className="grid g4">
        <Stat label="待我审批" icon={<CheckCheck size={14} />} value={inbox.data?.tasks.length ?? "—"} tone={inbox.data?.tasks.some((t) => t.overdue) ? "danger" : undefined} sub={inbox.data ? `${inbox.data.tasks.filter((t) => t.overdue).length} 项已超时` : " "} onClick={() => navigate("#/inbox")} />
        <Stat label="跨部门交接" icon={<Send size={14} />} value={inbox.data?.handoffs.length ?? "—"} sub="其他部门转来待处理" onClick={() => navigate("#/inbox?tab=handoff")} />
        <Stat label="被退回 / 失败" icon={<CornerUpLeft size={14} />} value={inbox.data?.returned.length ?? "—"} tone={inbox.data?.returned.length ? "warning" : undefined} sub="需要修改后重新提交" onClick={() => navigate("#/inbox?tab=returned")} />
        <Stat label="未读消息" icon={<Bell size={14} />} value={notes.data?.unread ?? "—"} sub="同一事件已合并去重" onClick={() => navigate("#/notifications")} />
      </div>
      <div className="grid mt-4" style={{ gridTemplateColumns: "minmax(0, 2fr) minmax(0, 1fr)" }}>
        <div className="card">
          <div className="hd"><h3>待我审批</h3><a href="#/inbox">全部 <ArrowRight size={12} /></a></div>
          <Load q={inbox} empty={(d) => !d.tasks.length}>{(d) => <TaskTable tasks={d.tasks.slice(0, 6)} onDone={inbox.reload} />}</Load>
        </div>
        <div className="col gap-4">
          <div className="card">
            <div className="hd"><h3>快速发起</h3></div>
            <div className="bd" style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
              {creatable.length ? creatable.map((d) => { const Icon = iconFor(d.icon); return <Button key={d.key} size="sm" icon={<Icon size={14} />} onClick={() => navigate(`#/m/${MODULES.find((m) => m.items.some((i) => i.entity === d.key))?.key}/${d.key.split(".")[1].replace(/_/g, "-")}?new=1`)}>{d.name}</Button>; }) : <span className="muted small">当前岗位没有可直接发起的单据</span>}
            </div>
          </div>
          <div className="card">
            <div className="hd"><h3>最新消息</h3><a href="#/notifications">全部</a></div>
            <Load q={notes} empty={(d) => !d.items.length}>{(d) => <div className="col" style={{ padding: 8 }}>{d.items.slice(0, 5).map((n) => <NoticeRow key={n.id} n={n} compact onRead={notes.reload} />)}</div>}</Load>
          </div>
        </div>
      </div>
      <div className="card mt-4">
        <div className="hd"><h3>我的系统</h3><span className="small muted">按部门系统访问与岗位权限显示</span></div>
        <div className="bd grid g-auto">
          {quick.map(({ m, items }) => { const Icon = iconFor(m.icon); return (
            <a key={m.key} href={`#/m/${m.key}/${items[0].key}`} className="card hoverable pad" style={{ color: "inherit", textDecoration: "none", display: "flex", gap: 10 }}>
              <span className="avatar" style={{ background: "var(--primary-soft)", color: "var(--primary)", borderRadius: 8 }}><Icon size={16} /></span>
              <span className="col" style={{ gap: 2 }}><b>{m.label}</b><span className="small muted clamp-2">{m.description}</span></span>
            </a>
          ); })}
        </div>
      </div>
    </div>
  );
}

export function TaskTable({ tasks, onDone }: { tasks: Task[]; onDone: () => void }) {
  const [deciding, setDeciding] = useState<{ task: Task; decision: "approve" | "reject" } | null>(null);
  const [reassign, setReassign] = useState<Task | null>(null);
  return (
    <>
      <div className="table-wrap">
        <table className="table responsive">
          <thead><tr><th>单据</th><th>审批节点</th><th>到达时间</th><th>时限</th><th className="right">操作</th></tr></thead>
          <tbody>
            {tasks.map((t) => (
              <tr key={t.id}>
                <td data-label="单据"><a href={recordHref(t.entity, t.record_id)}>{t.record_title}</a>
                  <div className="row wrap xs muted">{t.entity_name}
                    {t.on_behalf_of && <Tag tone="info">代 {t.on_behalf_of_name || "原处理人"} 审批</Tag>}
                  </div>
                </td>
                <td data-label="节点">{t.node_name}</td>
                <td data-label="到达">{fmtDate(t.created_at, true)}</td>
                <td data-label="时限">{t.due_at ? <Tag tone={t.overdue ? "danger" : "neutral"}>{t.overdue ? "已超时" : fmtDate(t.due_at, true)}</Tag> : "—"}</td>
                <td className="right" data-label="操作"><div className="actions" style={{ justifyContent: "flex-end" }}>
                  <Button size="sm" kind="primary" onClick={() => setDeciding({ task: t, decision: "approve" })}>批准</Button>
                  {t.can_reject !== false && <Button size="sm" kind="danger" onClick={() => setDeciding({ task: t, decision: "reject" })}>驳回</Button>}
                  {t.can_reassign !== false && <Button size="sm" kind="ghost" onClick={() => setReassign(t)}>转交</Button>}
                </div></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {deciding && <DecisionDialog task={deciding.task} decision={deciding.decision} onClose={() => setDeciding(null)} onDone={onDone} />}
      {reassign && <ReassignDialog task={reassign} onClose={() => setReassign(null)} onDone={onDone} />}
    </>
  );
}

function DecisionDialog({ task, decision, onClose, onDone }: { task: Task; decision: "approve" | "reject"; onClose: () => void; onDone: () => void }) {
  const { transport } = useSession();
  const definition = entityDef(task.entity);
  const record = useApi<Record<string, unknown>>(definition.path + "/" + task.record_id);
  const { run } = useAction();
  const action = decision === "approve" ? "批准" : "驳回";
  const revision = record.data?.version;
  const state = String(record.data?.state ?? "");
  const submit = (reason: string) => {
    if (!record.data || record.error) throw new Error("请先等待单据加载完成，再确认审批。");
    if (transport !== "contract" && (typeof revision !== "number" || !Number.isInteger(revision))) {
      throw new Error("没有取得单据版本，请刷新待办后再试。");
    }
    return run(() => api.post("/workflow/tasks/" + task.id + "/decision", {
      decision, comment: reason || "同意",
      ...(task.data_version ? { version: task.data_version } : {}),
      ...(transport !== "contract" && { record_version: revision }),
      ...(task.delegation_id && { delegation_id: task.delegation_id }),
    }), { success: "已" + action, pending: "提交审批结果…" }).then(onDone);
  };
  return (
    <Confirm title={action + " · " + task.record_title} reason={decision === "reject"} danger={decision === "reject"}
      confirmLabel={action} onConfirm={submit} onClose={onClose}
      extra={<div className="panel small">{record.data ? <div className="col gap-2">
        {task.on_behalf_of && <div><Tag tone="info">代 {task.on_behalf_of_name || "原处理人"} 审批</Tag> 审批记录将保留双方身份。</div>}
        <div>{task.node_name} · {definition.lifecycle?.states[state]?.label ?? state}
          {typeof revision === "number" && <span className="muted"> · 单据版本 {revision}</span>}</div>
        <div className="muted">提交前请核对单据内容。<a href={recordHref(task.entity, task.record_id)}>查看完整单据 →</a></div>
      </div> : record.error ? <ErrorState error={record.error} /> : <Skeleton rows={2} />}</div>} />
  );
}

function ReassignDialog({ task, onClose, onDone }: { task: Task; onClose: () => void; onDone: () => void }) {
  const org = useApi<{ users: Array<{ id: string; name: string; title: string }> }>("/org");
  const [to, setTo] = useState("");
  const { run } = useAction();
  return (
    <Confirm title="转交审批任务" reason confirmLabel="转交" extra={<div className="field"><label>转交给</label><select className="select" value={to} onChange={(e) => setTo(e.target.value)}><option value="">选择人员</option>{org.data?.users.filter((u) => u.id !== api.session.user_id).map((u) => <option key={u.id} value={u.id}>{u.name}（{u.title}）</option>)}</select><span className="help">不能转交给发起人（职责分离）。转交记录进入流程历史与审计。</span></div>}
      onConfirm={(reason) => { if (!to) throw new Error("请选择转交对象"); return run(() => api.post(`/workflow/tasks/${task.id}/reassign`, { to, reason, ...(task.data_version ? { version: task.data_version } : {}) }), { success: "已转交" }).then(onDone); }} onClose={onClose} />
  );
}

export function InboxPage() {
  const route = useRoute();
  const [tab, setTab] = useState<"tasks" | "handoff" | "returned">((route.query.tab as "tasks") ?? "tasks");
  const q = useApi<InboxData>("/inbox");
  return (
    <div className="page">
      <div className="page-head"><div><h1>待办中心</h1><div className="sub">审批任务、跨部门交接与被退回单据统一在此处理</div></div><Button onClick={q.reload}>刷新</Button></div>
      <div className="card">
        <Tabs value={tab} onChange={setTab} items={[{ id: "tasks", label: "待我审批", count: q.data?.tasks.length }, { id: "handoff", label: "交接给我", count: q.data?.handoffs.length }, { id: "returned", label: "退回与失败", count: q.data?.returned.length }]} />
        <Load q={q}>{(d) => (
          tab === "tasks" ? (d.tasks.length ? <TaskTable tasks={d.tasks} onDone={q.reload} /> : <Empty title="没有待审批的任务" />) :
          tab === "handoff" ? (d.handoffs.length ? <div className="col" style={{ padding: 8 }}>{d.handoffs.map((n) => <NoticeRow key={n.id} n={n as Notice} onRead={q.reload} />)}</div> : <Empty title="没有交接事项">其他部门把单据交接给你的岗位时会出现在这里，例如“已发货待开票”“来料待检验”。</Empty>) :
          d.returned.length ? <table className="table responsive"><thead><tr><th>单据</th><th>类型</th><th>状态</th></tr></thead><tbody>{d.returned.map((r) => <tr key={r.id}><td data-label="单据"><a href={recordHref(r.entity, r.id)}>{r.title}</a></td><td data-label="类型">{r.entity_name}</td><td data-label="状态"><Tag tone="danger">{entityDef(r.entity).lifecycle?.states[r.state]?.label ?? r.state}</Tag></td></tr>)}</tbody></table> : <Empty title="没有被退回的单据" />
        )}</Load>
      </div>
    </div>
  );
}

function NoticeRow({ n, compact, onRead }: { n: Notice; compact?: boolean; onRead: () => void }) {
  const open = async () => {
    if (!n.read_at) await api.post(`/notifications/${n.id}/read`).catch(() => undefined);
    onRead();
    if (n.kind === "delegation" && n.link === "inbox") navigate("#/inbox");
    else if (n.link) { const [entity, id] = n.link.split("/"); if (entity && id && entity.includes(".")) navigate(recordHref(entity, id)); }
  };
  return (
    <button className="btn ghost" style={{ height: "auto", padding: compact ? "6px 8px" : "10px 12px", justifyContent: "flex-start", textAlign: "left", alignItems: "flex-start", whiteSpace: "normal" }} onClick={() => void open()}>
      <span style={{ width: 8, height: 8, borderRadius: 4, background: n.read_at ? "transparent" : n.priority === "high" ? "var(--danger)" : "var(--primary)", marginTop: 7, flex: "none" }} />
      <span className="col grow" style={{ gap: 2 }}>
        <span className="row between"><b className="small">{n.title}{n.count > 1 && <span className="pill" style={{ marginLeft: 6 }}>×{n.count}</span>}</b>{!compact && <span className="xs muted">{fmtDate(n.updated_at, true)}</span>}</span>
        <span className="small muted clamp-2">{n.body}</span>
        {!compact && <span className="row xs muted" style={{ gap: 8 }}>{Object.entries(n.channels).map(([c, s]) => <span key={c}>{{ inapp: "站内", email: "邮件", push: "推送", sms: "短信" }[c] ?? c}：{{ delivered: "已送达", queued: "排队中", skipped: "未配置通道", failed: "失败", sent: "已发送" }[s] ?? s}</span>)}</span>}
      </span>
    </button>
  );
}

export function NotificationsPage() {
  const [unread, setUnread] = useState(false);
  const q = useApi<{ items: Notice[]; unread: number }>("/notifications", unread ? { unread: "1" } : undefined);
  const { run, busy } = useAction();
  return (
    <div className="page">
      <div className="page-head"><div><h1>消息通知</h1><div className="sub">同一业务事件影响多个模块时只发送一条，重复事件以计数合并；外部通道需在集成中启用</div></div>
        <div className="row"><Button onClick={() => setUnread((u) => !u)}>{unread ? "显示全部" : "只看未读"}</Button><Button loading={busy} icon={<CheckCheck size={14} />} onClick={() => void run(() => api.post("/notifications/read-all"), { success: "已全部标为已读" }).then(q.reload)}>全部已读</Button><Button onClick={() => navigate("#/m/core/notify")}>通知偏好</Button></div></div>
      <div className="card"><Load q={q} empty={(d) => !d.items.length}>{(d) => <div className="col" style={{ padding: 8, gap: 2 }}>{d.items.map((n) => <NoticeRow key={n.id} n={n} onRead={q.reload} />)}</div>}</Load></div>
    </div>
  );
}

interface Hit { entity: string; entity_name: string; system: string; id: string; title: string; state: string; score: number; snippet: string; kb_id?: string }

export function SearchPage() {
  const route = useRoute();
  const [text, setText] = useState(route.query.q ?? "");
  const [only, setOnly] = useState<string>("");
  const q = useApi<{ items: Hit[]; total: number; tokens: string[] }>(route.query.q ? "/search" : null, { q: route.query.q, entity: only || undefined }, [route.query.q, only]);
  const groups = new Map<string, number>();
  for (const h of q.data?.items ?? []) groups.set(h.entity, (groups.get(h.entity) ?? 0) + 1);
  return (
    <div className="page">
      <div className="page-head"><div><h1>全局搜索</h1><div className="sub">只返回你有权查看的单据与知识；敏感字段不参与检索；中文按字/双字切分，英文按词</div></div></div>
      <div className="card pad">
        <form className="row" onSubmit={(e) => { e.preventDefault(); navigate(`#/search?q=${encodeURIComponent(text)}`); }}>
          <div className="grow" style={{ position: "relative" }}><Search size={15} style={{ position: "absolute", left: 10, top: 9, color: "var(--text-3)" }} /><input className="input" style={{ paddingLeft: 32 }} value={text} onChange={(e) => setText(e.target.value)} placeholder="例如：恒润、HY-C100、逾期、接地电阻" aria-label="搜索关键词" autoFocus /></div>
          <Button kind="primary" type="submit">搜索</Button>
        </form>
        {q.data && <div className="chips mt-3"><button className={`chip${!only ? " on" : ""}`} onClick={() => setOnly("")}>全部 <span className="n">{q.data.total}</span></button>{[...groups].map(([k, n]) => <button key={k} className={`chip${only === k ? " on" : ""}`} onClick={() => setOnly(k)}>{k === "ai.kb" ? "知识库" : entityDef(k).name} <span className="n">{n}</span></button>)}</div>}
      </div>
      <div className="card mt-4">
        {!route.query.q ? <Empty title="输入关键词开始搜索" /> : q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton /> : !q.data.items.length ? <Empty title="没有找到结果">可能是没有匹配内容，或匹配的单据不在你的数据范围内。</Empty> : (
          <div className="col" style={{ padding: 8 }}>
            <div className="xs muted" style={{ padding: "0 8px" }}>分词：{q.data.tokens.join(" / ")}</div>
            {q.data.items.map((h) => (
              <a key={`${h.entity}-${h.id}`} className="btn ghost" style={{ height: "auto", padding: "10px 12px", justifyContent: "flex-start", textAlign: "left", whiteSpace: "normal" }} href={h.entity === "ai.kb" ? `#/m/ai-kb/bases?kb=${h.kb_id}&doc=${h.id}` : recordHref(h.entity, h.id)}>
                {h.entity === "ai.kb" ? <Sparkles size={16} color="var(--ai)" /> : <FileText size={16} color="var(--text-3)" />}
                <span className="col grow" style={{ gap: 2 }}><span className="row"><b>{h.title}</b><Tag tone={h.entity === "ai.kb" ? "ai" : "outline"} plain>{h.entity_name}</Tag>{h.state && <span className="xs muted">{h.state}</span>}</span><span className="small muted clamp-2">{h.snippet}</span></span>
                <span className="xs muted">相关度 {h.score}</span>
              </a>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

