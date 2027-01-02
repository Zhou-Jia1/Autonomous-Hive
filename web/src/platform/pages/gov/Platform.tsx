import { useEffect, useMemo, useRef, useState } from "react";
import { Bell, Database, Download, FileUp, GitBranch, Maximize2, RefreshCw, Save, Send, ServerCog, ShieldCheck, Trash2, Wifi, WifiOff } from "lucide-react";
import { api, type ClientSettings, type QueuedMutation } from "../../api/client.ts";
import { toast, useAction, useApi, useClient, useUnsaved } from "../../api/hooks.ts";
import { Button, Confirm, Denied, Drawer, Empty, ErrorState, fmtDate, fmtMoney, Load, Modal, Pager, SimTag, Skeleton, Switch, Tabs, Tag } from "../../ui/kit.tsx";
import { Bars, Donut, Gauge, Line } from "../../ui/charts.tsx";
import { navigate, recordHref, useSession } from "../../app/session.tsx";
import { ENTITIES, entityDef, maybeEntity } from "../../core/registry.ts";
import { ImportModal, userName, useOrg } from "../entity/EntityWorkspace.tsx";
import { ReceiverDelivery } from "./ReceiverDelivery.tsx";
import type { AuditEvent, EntityDef, Page } from "../../core/types.ts";
import type { WfDefinition, WfInstance, WfTask } from "../../core/workflow.ts";

interface Monitor { records: Record<string, number>; audit_events: number; moves: number; workflow: { running: number; errors: number; open_tasks: number; overdue: number }; outbox: { pending: number; failed: number; dead: number; skipped: number }; webhooks: { processed: number; duplicate: number; failed: number }; inventory_invariants: number; storage_bytes: number; seeded_at: string; clock: string }

const VIA: Record<string, string> = { user: "用户", ai: "AI", system: "系统", delegation: "委托", integration: "集成" };
const download = (name: string, content: string, type = "application/json") => { const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([content], { type })); a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000); };

// ---------------------------------------------------------------- system monitor
export function MonitorPage() {
  const q = useApi<Monitor>("/monitor");
  const inv = useApi<{ problems: Array<{ key: string; problem: string }>; checked_rows: number; moves: number }>("/inventory/invariants");
  const { can } = useSession();
  const { run, busy } = useAction();
  const [latency, setLatency] = useState<number[]>([]);
  useEffect(() => {
    const t = setInterval(() => { const s = performance.now(); api.get("/monitor").then(() => setLatency((l) => [...l.slice(-29), Math.round(performance.now() - s)])).catch(() => setLatency((l) => [...l.slice(-29), -1])); }, 5000);
    return () => clearInterval(t);
  }, []);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>系统监控</h1><div className="sub">流程、事件外发、Webhook、库存不变量与接口延迟。数据来自契约模拟内核；生产环境由后端指标（Prometheus/日志/追踪）提供同名指标。</div></div>
        <div className="row"><SimTag />{can("core.job:update") && <Button loading={busy} icon={<RefreshCw size={14} />} onClick={() => void run(() => api.post<{ reminded: number; escalated: number }>("/workflow/tick"), { success: (r) => `流程计时器已执行：催办 ${r.reminded ?? 0}，升级 ${r.escalated ?? 0}` }).then(q.reload)}>执行流程计时器</Button>}<Button icon={<RefreshCw size={14} />} onClick={() => { q.reload(); inv.reload(); }}>刷新</Button></div></div>
      <Load q={q}>{(m) => {
        const deliveries = m.outbox.pending + m.outbox.failed + m.outbox.dead;
        const tables = Object.entries(m.records).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
        return (
          <div className="col gap-4">
            <div className="grid g4">
              <div className="card stat"><div className="label">运行中流程</div><div className="value">{m.workflow.running}</div><div className="delta muted">待办 {m.workflow.open_tasks} · 超时 <b style={{ color: m.workflow.overdue ? "var(--danger)" : undefined }}>{m.workflow.overdue}</b> · 异常 {m.workflow.errors}</div></div>
              <div className="card stat"><div className="label">事件外发积压</div><div className="value" style={{ color: m.outbox.dead ? "var(--danger)" : undefined }}>{deliveries}</div><div className="delta muted">待发 {m.outbox.pending} · 失败 {m.outbox.failed} · 死信 {m.outbox.dead}</div></div>
              <div className="card stat"><div className="label">Webhook</div><div className="value">{m.webhooks.processed}</div><div className="delta muted">去重 {m.webhooks.duplicate} · 拒绝/失败 {m.webhooks.failed}</div></div>
              <div className="card stat"><div className="label">库存不变量</div><div className="value" style={{ color: m.inventory_invariants ? "var(--danger)" : "var(--success)" }}>{m.inventory_invariants ? `${m.inventory_invariants} 项异常` : "一致"}</div><div className="delta muted">流水 {m.moves} · 审计 {m.audit_events}</div></div>
            </div>
            <div className="grid g2">
              <div className="card"><div className="hd"><h3>接口往返延迟（每 5 秒探测 /monitor）</h3><span className="xs muted">传输：{api.settings.transport === "contract" ? `契约模拟（注入延迟 ${api.settings.latency.join("–")}ms）` : "后端"}</span></div><div className="bd">{latency.length > 1 ? <Line title="延迟 ms" labels={latency.map((_, i) => String(i + 1))} series={[{ name: "ms", values: latency.map((x) => Math.max(0, x)) }]} /> : <span className="small muted">采样中…</span>}{latency.includes(-1) && <div className="err xs">有探测失败（-1）</div>}</div></div>
              <div className="card"><div className="hd"><h3>存储与时钟</h3></div><div className="bd row" style={{ justifyContent: "space-around" }}><Gauge value={Math.min(1, m.storage_bytes / (5 * 1024 * 1024))} label={`${(m.storage_bytes / 1024 / 1024).toFixed(2)} MB / 5 MB`} /><div className="col small"><span>数据初始化：{fmtDate(m.seeded_at, true)}</span><span>服务时钟：{fmtDate(m.clock, true)}</span><span className="xs muted">浏览器 localStorage 配额约 5MB；生产数据存于后端数据库。</span></div></div></div>
            </div>
            <div className="grid g2">
              <div className="card"><div className="hd"><h3>记录量 Top 15</h3></div><div className="bd"><Bars horizontal title="记录数" data={tables.slice(0, 15).map(([k, n]) => ({ label: maybeEntity(k)?.name ?? k, value: n }))} /></div></div>
              <div className="card"><div className="hd"><h3>库存一致性校验</h3><Button size="sm" onClick={inv.reload}>重新校验</Button></div><div className="bd"><Load q={inv}>{(r) => r.problems.length ? <table className="table compact"><tbody>{r.problems.map((p, i) => <tr key={i}><td className="mono xs">{p.key}</td><td className="small err">{p.problem}</td></tr>)}</tbody></table> : <div className="callout ok"><ShieldCheck size={16} /><div className="small">已检查 {r.checked_rows} 个库存余额行、{r.moves} 条流水：数量非负、可用 = 在库 − 预留、流水汇总与余额一致。</div></div>}</Load></div></div>
            </div>
          </div>
        );
      }}</Load>
    </div>
  );
}

// ---------------------------------------------------------------- audit
export function AuditPage() {
  const org = useOrg();
  const [tab, setTab] = useState<"audit" | "exports">("audit");
  const [f, setF] = useState({ entity: "", actor: "", outcome: "", via: "", offset: 0, limit: 50 });
  const q = useApi<{ items: AuditEvent[]; total: number }>(tab === "audit" ? "/audit" : null, { entity: f.entity || undefined, actor: f.actor || undefined, outcome: f.outcome || undefined, via: f.via || undefined, offset: f.offset, limit: f.limit }, [JSON.stringify(f), tab]);
  const ex = useApi<Array<{ id: string; user_id: string; entity: string; rows: number; fields: string[]; masked: string[]; at: string; format: string; filters: string; via: string }>>(tab === "exports" ? "/exports" : null, undefined, [tab]);
  const [open, setOpen] = useState<AuditEvent | null>(null);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>审计日志</h1><div className="sub">记录谁（含代谁办理、经由用户/AI/委托/集成）在什么上下文对什么做了什么、结果如何；拒绝也记录。审计只追加、不可编辑。</div></div></div>
      <div className="card">
        <Tabs value={tab} onChange={setTab} items={[{ id: "audit", label: "操作审计", count: q.data?.total }, { id: "exports", label: "导出记录" }]} />
        {tab === "audit" && <>
          <div className="toolbar row wrap">
            <select className="select sm" style={{ width: 160 }} value={f.entity} onChange={(e) => setF({ ...f, entity: e.target.value, offset: 0 })} aria-label="对象"><option value="">全部对象</option>{ENTITIES.map((d) => <option key={d.key} value={d.key}>{d.name}</option>)}</select>
            <select className="select sm" style={{ width: 140 }} value={f.actor} onChange={(e) => setF({ ...f, actor: e.target.value, offset: 0 })} aria-label="操作人"><option value="">全部人员</option>{org?.users.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}</select>
            <select className="select sm" style={{ width: 110 }} value={f.outcome} onChange={(e) => setF({ ...f, outcome: e.target.value, offset: 0 })} aria-label="结果"><option value="">全部结果</option><option value="success">成功</option><option value="denied">拒绝</option><option value="failed">失败</option></select>
            <select className="select sm" style={{ width: 110 }} value={f.via} onChange={(e) => setF({ ...f, via: e.target.value, offset: 0 })} aria-label="经由"><option value="">全部来源</option>{Object.entries(VIA).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
            <span className="grow" />
            <Button size="sm" icon={<Download size={13} />} disabled={!q.data?.items.length} onClick={() => download(`audit-${new Date().toISOString().slice(0, 10)}.csv`, `﻿时间,操作人,代办,经由,动作,对象,记录,结果,详情\n${q.data!.items.map((a) => [a.at, userName(org, a.actor_id), a.on_behalf_of ? userName(org, a.on_behalf_of) : "", VIA[a.via], a.action, a.entity ?? "", a.record_id ?? "", a.outcome, (a.detail ?? "").replace(/[",\n]/g, " ")].join(",")).join("\n")}`, "text/csv")}>导出本页</Button>
          </div>
          {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton /> : !q.data.items.length ? <Empty title="没有符合条件的审计记录" /> : <>
            <table className="table compact responsive"><thead><tr><th>时间</th><th>操作人</th><th>经由</th><th>动作</th><th>对象</th><th>结果</th><th>详情</th></tr></thead><tbody>{q.data.items.map((a) => <tr key={a.id} className="clickable" onClick={() => setOpen(a)}><td data-label="时间" className="nowrap small">{fmtDate(a.at, true)}</td><td data-label="操作人">{userName(org, a.actor_id)}{a.on_behalf_of && <div className="xs muted">代 {userName(org, a.on_behalf_of)}</div>}</td><td data-label="经由"><Tag tone={a.via === "ai" ? "ai" : a.via === "delegation" ? "warning" : a.via === "integration" ? "info" : "outline"} plain>{VIA[a.via]}</Tag></td><td data-label="动作" className="mono xs">{a.action}</td><td data-label="对象" className="small">{a.entity ? maybeEntity(a.entity)?.name : "—"}</td><td data-label="结果"><Tag tone={a.outcome === "success" ? "success" : a.outcome === "denied" ? "warning" : "danger"}>{{ success: "成功", denied: "拒绝", failed: "失败" }[a.outcome]}</Tag></td><td data-label="详情" className="xs truncate" style={{ maxWidth: 360 }}>{a.detail}</td></tr>)}</tbody></table>
            <Pager offset={f.offset} limit={f.limit} total={q.data.total} onChange={(offset, limit) => setF({ ...f, offset, limit })} />
          </>}
        </>}
        {tab === "exports" && <Load q={ex} empty={(d) => !d.length}>{(rows) => <table className="table compact"><thead><tr><th>时间</th><th>导出人</th><th>对象</th><th>行数</th><th>脱敏/剔除字段</th><th>条件</th><th>经由</th></tr></thead><tbody>{rows.map((e) => <tr key={e.id}><td className="small nowrap">{fmtDate(e.at, true)}</td><td>{userName(org, e.user_id)}</td><td>{maybeEntity(e.entity)?.name}</td><td className="num">{e.rows}</td><td className="xs">{e.masked.join("、") || "—"}</td><td className="xs mono">{e.filters}</td><td>{VIA[e.via] ?? e.via}</td></tr>)}</tbody></table>}</Load>}
      </div>
      {open && <Drawer title="审计详情" onClose={() => setOpen(null)}><div className="bd col gap-3" style={{ padding: 16 }}>
        <div className="kv" style={{ gridTemplateColumns: "1fr 1fr" }}><div><div className="k">时间</div><div className="v">{fmtDate(open.at, true)}</div></div><div><div className="k">请求 ID</div><div className="v mono xs">{open.request_id ?? "—"}</div></div><div><div className="k">操作人</div><div className="v">{userName(org, open.actor_id)}</div></div><div><div className="k">代谁办理</div><div className="v">{open.on_behalf_of ? userName(org, open.on_behalf_of) : "—"}</div></div><div><div className="k">角色</div><div className="v xs">{open.role_ids.join("、")}</div></div><div><div className="k">幂等键</div><div className="v mono xs">{open.idempotency_key ?? "—"}</div></div></div>
        {open.entity && open.record_id && <Button size="sm" onClick={() => navigate(recordHref(open.entity!, open.record_id!))}>打开记录</Button>}
        {open.changes && <table className="table compact"><thead><tr><th>字段</th><th>原值</th><th>新值</th></tr></thead><tbody>{Object.entries(open.changes).map(([k, c]) => <tr key={k}><td>{(open.entity && maybeEntity(open.entity)?.fields.find((x) => x.key === k)?.label) ?? k}</td><td className="xs mono">{JSON.stringify(c.from)}</td><td className="xs mono">{JSON.stringify(c.to)}</td></tr>)}</tbody></table>}
        <div className="small">{open.detail}</div>
      </div></Drawer>}
    </div>
  );
}

// ---------------------------------------------------------------- backup
export function BackupPage() {
  const { can } = useSession();
  const runs = useApi<Array<{ id: string; job: string; started_at: string; finished_at: string; status: string; detail: string }>>(can("core.job:read") ? "/jobs/runs" : null);
  const [snap, setSnap] = useState<{ taken_at: string; bytes: number; tables: Record<string, number>; checksum: string; note: string } | null>(null);
  const { run, busy } = useAction();
  return (
    <div className="page">
      <div className="page-head"><div><h1>数据备份</h1><div className="sub">快照校验、备份任务运行记录与恢复演练要求</div></div><Button kind="primary" loading={busy} icon={<Database size={14} />} onClick={() => void run(() => api.get<NonNullable<typeof snap>>("/backup/snapshot"), { success: "快照已生成并写入审计" }).then((r) => r && setSnap(r))}>生成一致性快照</Button></div>
      {snap && <div className="card" style={{ marginBottom: 16 }}><div className="hd"><h3>快照 {fmtDate(snap.taken_at, true)}</h3><SimTag /></div><div className="bd col gap-3"><div className="row wrap small"><span>大小 <b>{(snap.bytes / 1024).toFixed(0)} KB</b></span><span>校验和 <span className="mono">{snap.checksum}</span></span><span>表 {Object.keys(snap.tables).length}</span><span>记录 {Object.values(snap.tables).reduce((a, b) => a + b, 0)}</span></div><div className="callout info small">{snap.note}</div></div></div>}
      <div className="grid g2">
        <div className="card"><div className="hd"><h3>备份策略（交付要求）</h3></div><div className="bd small col gap-2"><span>· 数据库：每日全量 + 15 分钟 WAL 归档，保留 35 天；跨可用区副本</span><span>· 附件对象存储：版本化 + 生命周期，删除保护 30 天</span><span>· 恢复目标：RPO ≤ 15 分钟，RTO ≤ 2 小时</span><span>· 每季度恢复演练：在隔离环境恢复并运行“核心流程”测试套件，结果归档</span><span>· 备份文件加密；恢复操作需双人授权并审计</span><span className="xs muted">以上由后端/运维实施；本页“快照”仅校验契约数据一致性，不能替代生产备份。</span></div></div>
        <div className="card"><div className="hd"><h3>定时任务运行记录</h3><Button size="sm" kind="ghost" onClick={() => navigate("#/m/core/core.job")}>管理任务</Button></div>{!can("core.job:read") ? <Denied message="需要定时任务查看权限" /> : <Load q={runs} empty={(d) => !d.length}>{(rows) => <table className="table compact"><thead><tr><th>任务</th><th>开始</th><th>结果</th><th>说明</th></tr></thead><tbody>{rows.slice(0, 20).map((r) => <tr key={r.id}><td className="small">{r.job}</td><td className="small nowrap">{fmtDate(r.started_at, true)}</td><td><Tag tone={r.status === "success" ? "success" : r.status === "failed" ? "danger" : "muted"}>{{ success: "成功", failed: "失败", skipped: "跳过" }[r.status] ?? r.status}</Tag></td><td className="xs">{r.detail}</td></tr>)}</tbody></table>}</Load>}</div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- notification preferences
interface Prefs { muted: string[]; channels: { inapp: boolean; email: boolean; push: boolean }; digest: boolean; quiet_hours: { start: string; end: string } | null }
const KINDS: Array<[string, string]> = [["task", "待办任务"], ["handoff", "跨部门交接"], ["mention", "@提及"], ["delegation", "委托"], ["reminder", "催办"], ["escalation", "超时升级"], ["system", "系统通知"], ["ai", "AI 结果"], ["integration", "集成告警"]];
export function NotifyPage() {
  const q = useApi<Prefs>("/notifications/preferences");
  const [draft, setDraft] = useState<Prefs | null>(null);
  const { run, busy } = useAction();
  useEffect(() => { if (q.data && !draft) setDraft(q.data); }, [q.data, draft]);
  const dirty = !!draft && !!q.data && JSON.stringify(draft) !== JSON.stringify(q.data);
  useUnsaved(dirty);
  const [perm, setPerm] = useState(typeof Notification !== "undefined" ? Notification.permission : "unsupported");
  return (
    <div className="page">
      <div className="page-head"><div><h1>通知设置</h1><div className="sub">同一事件按去重键合并，不会因多个渠道或重复触发而多次打扰；审批与安全类通知不可关闭</div></div><Button kind="primary" icon={<Save size={14} />} disabled={!dirty} loading={busy} onClick={() => void run(() => api.put<Prefs>("/notifications/preferences", draft), { success: "已保存" }).then((r) => r && q.setData(r))}>保存</Button></div>
      {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !draft ? <Skeleton /> : (
        <div className="grid g2">
          <div className="card"><div className="hd"><h3>渠道</h3></div><div className="bd col gap-3">
            <Switch showLabel on={draft.channels.inapp} disabled label="站内消息（始终开启）" onChange={() => undefined} />
            <Switch showLabel on={draft.channels.email} label="邮件（需后端配置邮件通道）" onChange={(v) => setDraft({ ...draft, channels: { ...draft.channels, email: v } })} />
            <Switch showLabel on={draft.channels.push} label="移动推送 / 浏览器通知" onChange={(v) => setDraft({ ...draft, channels: { ...draft.channels, push: v } })} />
            <div className="row small">浏览器通知权限：<Tag tone={perm === "granted" ? "success" : perm === "denied" ? "danger" : "muted"}>{perm}</Tag>{perm === "default" && <Button size="sm" icon={<Bell size={12} />} onClick={() => void Notification.requestPermission().then(setPerm)}>请求权限</Button>}{perm === "granted" && <Button size="sm" onClick={() => new Notification("衡远平台", { body: "测试通知：浏览器通知已启用" })}>发送测试</Button>}</div>
            <Switch showLabel on={draft.digest} label="非紧急通知改为每日摘要（09:00）" onChange={(v) => setDraft({ ...draft, digest: v })} />
            <div className="row small"><Switch showLabel on={!!draft.quiet_hours} label="免打扰时段" onChange={(v) => setDraft({ ...draft, quiet_hours: v ? { start: "22:00", end: "08:00" } : null })} />{draft.quiet_hours && <><input className="input sm" type="time" style={{ width: 110 }} value={draft.quiet_hours.start} onChange={(e) => setDraft({ ...draft, quiet_hours: { ...draft.quiet_hours!, start: e.target.value } })} />—<input className="input sm" type="time" style={{ width: 110 }} value={draft.quiet_hours.end} onChange={(e) => setDraft({ ...draft, quiet_hours: { ...draft.quiet_hours!, end: e.target.value } })} /></>}</div>
          </div></div>
          <div className="card"><div className="hd"><h3>按类型静音</h3></div><div className="bd col gap-2">{KINDS.map(([k, l]) => { const locked = k === "task" || k === "escalation"; return <Switch showLabel key={k} on={!draft.muted.includes(k)} disabled={locked} label={`${l}${locked ? "（审批类不可关闭）" : ""}`} onChange={(v) => setDraft({ ...draft, muted: v ? draft.muted.filter((x) => x !== k) : [...draft.muted, k] })} />; })}</div></div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- run settings
export function SettingsPage() {
  useClient();
  const client = api;
  const { me, theme, setTheme } = useSession();
  const [s, setS] = useState<ClientSettings>(client.settings);
  const [queue, setQueue] = useState<QueuedMutation[]>(client.queue());
  const [live, setLive] = useState<boolean | null>(null);
  const [resetting, setResetting] = useState(false);
  const { run, busy } = useAction();
  const save = (next: Partial<ClientSettings>) => { const v = { ...s, ...next }; setS(v); client.saveSettings(next); };
  useEffect(() => { const off = client.subscribe(() => setQueue(client.queue())); return () => { off(); }; }, [client]);
  return (
    <div className="page">
      <div className="page-head"><div><h1>运行设置</h1><div className="sub">选择接口传输方式、注入延迟/故障/超时以检验加载、错误、重试与离线行为；管理离线队列与本地数据</div></div></div>
      <div className="grid g2">
        <div className="card"><div className="hd"><h3>接口传输</h3></div><div className="bd col gap-3">
          <label className="row small"><input type="radio" name="tr" checked={s.transport === "contract"} onChange={() => save({ transport: "contract" })} /> 契约模拟（浏览器内执行 /api/platform/v1 契约内核）</label>
          <label className="row small"><input type="radio" name="tr" checked={s.transport === "backend"} onChange={() => save({ transport: "backend" })} /> 后端（向同源 /api/platform/v1 发送真实请求；未实现的接口返回“后端尚未实现”）</label>
          <div className="row small">现有蜂巢后端：{live === null ? <Button size="sm" onClick={() => void client.probeLive().then(setLive)}>探测</Button> : live ? <Tag tone="live">已连接 · {client.liveIdentity?.name}</Tag> : <Tag tone="muted">未连接（/api/auth/me 不可用或未登录）</Tag>}</div>
        </div></div>
        <div className="card"><div className="hd"><h3>故障注入（仅契约模拟）</h3></div><div className="bd col gap-3">
          <div className="field"><label>延迟范围 {s.latency[0]}–{s.latency[1]} ms</label><div className="row"><input className="input sm" type="number" min={0} max={20000} value={s.latency[0]} onChange={(e) => save({ latency: [Number(e.target.value), Math.max(Number(e.target.value), s.latency[1])] })} /><input className="input sm" type="number" min={0} max={20000} value={s.latency[1]} onChange={(e) => save({ latency: [s.latency[0], Math.max(s.latency[0], Number(e.target.value))] })} /></div></div>
          <div className="field"><label>故障率 {(s.failRate * 100).toFixed(0)}%（可重试的 503）</label><input type="range" min={0} max={0.5} step={0.05} value={s.failRate} onChange={(e) => save({ failRate: Number(e.target.value) })} /></div>
          <div className="field"><label>超时（毫秒）</label><input className="input sm" type="number" min={1000} max={60000} value={s.timeoutMs} onChange={(e) => save({ timeoutMs: Number(e.target.value) })} /><span className="help">延迟超过超时会出现“结果未知”提示；重试复用同一幂等键。</span></div>
          <Switch showLabel on={s.forceOffline} label="模拟离线（变更进入离线队列）" onChange={(v) => save({ forceOffline: v })} />
          <Button size="sm" onClick={() => save({ latency: [120, 380], failRate: 0, timeoutMs: 12000, forceOffline: false })}>恢复默认</Button>
        </div></div>
        <div className="card"><div className="hd"><h3>离线队列（{queue.length}）</h3><Button size="sm" loading={busy} icon={s.forceOffline ? <WifiOff size={13} /> : <Wifi size={13} />} disabled={!queue.length || s.forceOffline} onClick={() => void run(() => client.flushQueue(), { success: (r) => `已发送 ${r.sent}，冲突 ${r.conflicts}，失败 ${r.failed}` }).then(() => setQueue(client.queue()))}>立即同步</Button></div>{queue.length ? <table className="table compact"><tbody>{queue.map((m) => <tr key={m.id}><td className="small">{m.label}<div className="xs muted mono">{m.method} {m.path}</div></td><td><Tag tone={m.status === "conflict" ? "warning" : m.status === "failed" ? "danger" : "muted"}>{{ pending: "待同步", conflict: "冲突", failed: "失败" }[m.status]}</Tag>{m.error && <div className="xs err">{m.error}</div>}</td><td><Button size="sm" kind="ghost" icon={<Trash2 size={12} />} onClick={() => { client.dropQueued(m.id); setQueue(client.queue()); }}>丢弃</Button></td></tr>)}</tbody></table> : <Empty title="离线队列为空">离线时的签到、报工、备注等低风险变更会排队，联网后按幂等键发送；版本冲突需人工确认。审批、付款等不进入离线队列。</Empty>}</div>
        <div className="card"><div className="hd"><h3>外观与本地数据</h3></div><div className="bd col gap-3">
          <div className="row small">主题：{(["auto", "light", "dark"] as const).map((t) => <button key={t} className={`chip${theme === t ? " on" : ""}`} onClick={() => setTheme(t)}>{{ auto: "跟随系统", light: "浅色", dark: "深色" }[t]}</button>)}</div>
          <div className="small muted">当前身份：{me?.user.name} · {me?.context.company?.short} · {me?.context.dept?.name}（{me?.context.assignment_label}）</div>
          <Button kind="danger" icon={<Trash2 size={14} />} onClick={() => setResetting(true)}>重置契约模拟数据</Button>
          <span className="xs muted">清除本浏览器中的契约模拟数据库并重新生成种子数据。不影响现有蜂巢后端。</span>
        </div></div>
      </div>
      {resetting && <Confirm danger title="重置契约模拟数据" message="所有在本浏览器中创建的单据、流程、知识库文档与测试记录将被清除并重新初始化。" confirmLabel="重置" onClose={() => setResetting(false)} onConfirm={async () => { client.resetContractData(); location.reload(); }} />}
    </div>
  );
}

// ---------------------------------------------------------------- workflow instances
export function InstancesPage() {
  const [state, setState] = useState("running");
  const [key, setKey] = useState("");
  const q = useApi<WfInstance[]>("/workflow/instances", { state: state || undefined, key: key || undefined }, [state, key]);
  const defs = useApi<WfDefinition[]>("/workflow/definitions");
  const [open, setOpen] = useState<string | null>(null);
  const keys = [...new Set((defs.data ?? []).map((d) => d.key))];
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>流程实例监控</h1><div className="sub">每个实例固定在发起时的流程版本；可查看轨迹、待办、超时，并在兼容时迁移到新版本</div></div></div>
      <div className="card">
        <div className="toolbar row wrap">{["running", "approved", "rejected", "cancelled", "error", ""].map((s) => <button key={s} className={`chip${state === s ? " on" : ""}`} onClick={() => setState(s)}>{{ running: "运行中", approved: "已通过", rejected: "已驳回", cancelled: "已撤销", error: "异常", "": "全部" }[s]}</button>)}<select className="select sm" style={{ width: 200 }} value={key} onChange={(e) => setKey(e.target.value)} aria-label="流程"><option value="">全部流程</option>{keys.map((k) => <option key={k} value={k}>{defs.data!.find((d) => d.key === k)?.name ?? k}</option>)}</select></div>
        <Load q={q} empty={(d) => !d.length}>{(rows) => <table className="table compact responsive"><thead><tr><th>流程</th><th>版本</th><th>单据</th><th>当前节点</th><th>发起</th><th>状态</th></tr></thead><tbody>{rows.map((i) => { const latest = Math.max(0, ...(defs.data ?? []).filter((d) => d.key === i.key && d.status === "published").map((d) => d.version)); return <tr key={i.id} className="clickable" onClick={() => setOpen(i.id)}><td data-label="流程">{i.name}</td><td data-label="版本">v{i.version}{latest > i.version && <Tag tone="warning" plain>可迁移至 v{latest}</Tag>}</td><td data-label="单据" className="mono xs">{i.record_code}</td><td data-label="当前节点" className="small">{i.active.join("、") || "—"}</td><td data-label="发起" className="small">{fmtDate(i.started_at, true)}</td><td data-label="状态"><Tag tone={i.state === "running" ? "progress" : i.state === "approved" ? "success" : i.state === "error" ? "danger" : "muted"}>{{ running: "运行中", approved: "已通过", rejected: "已驳回", cancelled: "已撤销", error: "异常" }[i.state]}</Tag></td></tr>; })}</tbody></table>}</Load>
      </div>
      {open && <InstanceDrawer id={open} defs={defs.data ?? []} onClose={() => setOpen(null)} onChanged={q.reload} />}
    </div>
  );
}

function InstanceDrawer({ id, defs, onClose, onChanged }: { id: string; defs: WfDefinition[]; onClose: () => void; onChanged: () => void }) {
  const q = useApi<WfInstance & { tasks: WfTask[]; definition?: WfDefinition }>(`/workflow/instances/${id}`);
  const org = useOrg();
  const { can } = useSession();
  const [migrating, setMigrating] = useState(false);
  const [target, setTarget] = useState(0);
  const { run, busy } = useAction();
  return (
    <Drawer wide title="流程实例" onClose={onClose}><div style={{ padding: 16 }}><Load q={q}>{(i) => {
      const versions = defs.filter((d) => d.key === i.key && d.status === "published" && d.version !== i.version);
      return (
        <div className="col gap-4">
          <div className="row between"><div><h3>{i.name} · v{i.version}</h3><a className="small" href={recordHref(i.entity, i.record_id)}>{i.record_code}</a></div>{can("core.workflow:update") && i.state === "running" && versions.length > 0 && <Button icon={<GitBranch size={14} />} onClick={() => { setTarget(versions[versions.length - 1].version); setMigrating(true); }}>迁移版本</Button>}</div>
          <table className="table compact"><thead><tr><th>节点</th><th>处理人</th><th>状态</th><th>期限</th><th>处理时间</th></tr></thead><tbody>{i.tasks.map((t) => <tr key={t.id}><td>{t.node_name}</td><td>{userName(org, t.assignee_id)}{t.on_behalf_of && <div className="xs muted">代 {userName(org, t.on_behalf_of)}</div>}</td><td><Tag tone={t.state === "open" ? "progress" : t.state === "approved" ? "success" : t.state === "rejected" ? "danger" : "muted"}>{{ open: "待处理", waiting: "等待", approved: "同意", rejected: "驳回", reassigned: "已转交", cancelled: "取消" }[t.state]}</Tag></td><td className="small">{t.due_at ? fmtDate(t.due_at, true) : "—"}</td><td className="small">{t.decided_at ? fmtDate(t.decided_at, true) : "—"}</td></tr>)}</tbody></table>
          <div><h4 className="small">轨迹</h4><ol className="timeline">{(i.history ?? []).map((e, k) => <li key={k}><span className="xs muted">{fmtDate(e.at, true)}</span> <Tag tone="outline" plain>{e.type}</Tag> {e.node && <b className="small">{e.node}</b>} {e.actor && <span className="small">{userName(org, e.actor)}</span>} <span className="small">{e.detail}</span></li>)}</ol></div>
          <details><summary className="small">实例变量</summary><pre className="code xs">{JSON.stringify(i.vars, null, 2)}</pre></details>
        </div>
      );
    }}</Load></div>
    {migrating && <Modal title="迁移流程版本" onClose={() => setMigrating(false)} footer={<><Button onClick={() => setMigrating(false)}>取消</Button><Button kind="primary" loading={busy} onClick={() => void run(() => api.post(`/workflow/instances/${id}/migrate`, { version: target }), { success: `已迁移到 v${target}` }).then(() => { setMigrating(false); q.reload(); onChanged(); })}>迁移</Button></>}><div className="col gap-3"><select className="select" value={target} onChange={(e) => setTarget(Number(e.target.value))}>{defs.filter((d) => d.key === q.data?.key && d.status === "published").map((d) => <option key={d.version} value={d.version}>v{d.version} · {d.changelog ?? ""}</option>)}</select><p className="small muted">当前所在节点必须在目标版本中存在（同 ID）；不兼容时服务端拒绝迁移，实例保持原版本继续运行。迁移写入轨迹与审计。</p></div></Modal>}
    </Drawer>
  );
}

// ---------------------------------------------------------------- online documents
const TAB_ID = Math.random().toString(36).slice(2);
interface Doc { id: string; title: string; folder?: string; body?: string; version: number; updated_at: string; updated_by?: string; owner_id: string; _can?: Record<string, boolean> }
export function DocsPage() {
  const docDef = entityDef("ext.doc");
  const list = useApi<Page<Doc>>(docDef.path, { limit: 200, sort: "updated_at", order: "desc" });
  const [sel, setSel] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const { can } = useSession();
  const { run, busy } = useAction();
  const [title, setTitle] = useState("");
  const folders = useMemo(() => { const m = new Map<string, Doc[]>(); for (const d of list.data?.items ?? []) { const k = d.folder || "未分类"; m.set(k, [...(m.get(k) ?? []), d]); } return [...m.entries()]; }, [list.data]);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>在线文档</h1><div className="sub">私有文档默认仅本人可见，可通过“共享”授权给人员/部门；保存使用版本号防止覆盖他人修改</div></div>{can("ext.doc:create") && <Button kind="primary" onClick={() => setCreating(true)}>新建文档</Button>}</div>
      <div className="grid" style={{ gridTemplateColumns: "260px minmax(0,1fr)", alignItems: "start" }}>
        <div className="card" style={{ maxHeight: "75vh", overflow: "auto" }}><Load q={list} empty={(d) => !d.items.length}>{() => <div className="col" style={{ padding: 6, gap: 2 }}>{folders.map(([f, docs]) => <div key={f}><div className="xs muted" style={{ padding: "6px 8px" }}>{f}</div>{docs.map((d) => <button key={d.id} className="btn ghost" style={{ width: "100%", justifyContent: "space-between", background: sel === d.id ? "var(--primary-soft)" : undefined }} onClick={() => setSel(d.id)}><span className="small truncate">{d.title}</span><span className="xs muted">v{d.version}</span></button>)}</div>)}</div>}</Load></div>
        {sel ? <DocEditor key={sel} id={sel} onSaved={list.reload} /> : <div className="card"><Empty title="选择或新建文档" /></div>}
      </div>
      {creating && <Modal title="新建文档" onClose={() => setCreating(false)} footer={<><Button onClick={() => setCreating(false)}>取消</Button><Button kind="primary" disabled={!title.trim()} loading={busy} onClick={() => void run(() => api.post<Doc>(docDef.path, { title, folder: "我的文档", body: `# ${title}\n\n` }), { success: "已创建" }).then((d) => { setCreating(false); setTitle(""); list.reload(); if (d) setSel(d.id); })}>创建</Button></>}><div className="field"><label>标题</label><input className="input" autoFocus value={title} onChange={(e) => setTitle(e.target.value)} /></div></Modal>}
    </div>
  );
}

function DocEditor({ id, onSaved }: { id: string; onSaved: () => void }) {
  const path = `${entityDef("ext.doc").path}/${id}`;
  const q = useApi<Doc>(path);
  const { me } = useSession();
  const [body, setBody] = useState<string | null>(null);
  const [conflict, setConflict] = useState<Doc | null>(null);
  const [peers, setPeers] = useState<string[]>([]);
  const { run, busy } = useAction();
  const dirty = body !== null && body !== (q.data?.body ?? "");
  useUnsaved(dirty);
  // Presence between tabs of this browser only (labelled honestly); real co-editing needs a backend channel.
  useEffect(() => {
    if (typeof BroadcastChannel === "undefined" || !me) return;
    const ch = new BroadcastChannel(`hy-doc-${id}`);
    const seen = new Map<string, number>();
    ch.onmessage = (e) => { if (e.data.tab === TAB_ID) return; seen.set(e.data.name, Date.now()); setPeers([...seen.entries()].filter(([, t]) => Date.now() - t < 8000).map(([n]) => n)); if (e.data.saved) q.reload(); };
    const t = setInterval(() => ch.postMessage({ tab: TAB_ID, name: `${me.user.name}（另一标签页）` }), 3000);
    return () => { clearInterval(t); ch.close(); };
  }, [id, me]); // eslint-disable-line react-hooks/exhaustive-deps
  const save = (version: number) => run(() => api.patch<Doc>(path, { version, values: { body } }), { success: "已保存", silentError: true }).then((d) => {
    if (d) { q.setData(d); setBody(null); setConflict(null); onSaved(); try { const ch = new BroadcastChannel(`hy-doc-${id}`); ch.postMessage({ tab: TAB_ID, name: `${me?.user.name}（另一标签页）`, saved: true }); ch.close(); } catch { /* unsupported */ } }
  }).catch(async (e) => { if (e.code === "VERSION_CONFLICT") setConflict(await api.get<Doc>(path)); else toast("error", e.message); });
  return (
    <div className="card"><Load q={q}>{(d) => (
      <>
        <div className="hd"><div><h3>{d.title}</h3><div className="xs muted">v{d.version} · {fmtDate(d.updated_at, true)}{peers.length > 0 && <> · 同时打开：{peers.join("、")}</>}</div></div><div className="row">{dirty && <Tag tone="warning">未保存</Tag>}<Button kind="primary" size="sm" icon={<Save size={13} />} disabled={!dirty || !d._can?.update} loading={busy} onClick={() => void save(d.version)}>保存</Button></div></div>
        <div className="grid g2" style={{ padding: 0, gap: 0 }}>
          <textarea className="textarea mono" aria-label="正文" readOnly={!d._can?.update} style={{ minHeight: "62vh", border: 0, borderRight: "1px solid var(--line)", borderRadius: 0 }} value={body ?? d.body ?? ""} onChange={(e) => setBody(e.target.value)} />
          <div className="md" style={{ padding: 16, overflow: "auto", maxHeight: "62vh" }}>{(body ?? d.body ?? "").split("\n").map((line, i) => line.startsWith("# ") ? <h2 key={i}>{line.slice(2)}</h2> : line.startsWith("## ") ? <h3 key={i}>{line.slice(3)}</h3> : line.startsWith("- ") ? <li key={i}>{line.slice(2)}</li> : line ? <p key={i}>{line}</p> : <br key={i} />)}</div>
        </div>
        {!d._can?.update && <div className="callout info small" style={{ margin: 12 }}>只读：你通过共享获得了查看权限。</div>}
        {conflict && <Modal size="wide" title="保存冲突：文档已被他人修改" onClose={() => setConflict(null)} footer={<><Button onClick={() => { setBody(null); q.setData(conflict); setConflict(null); }}>放弃我的修改，载入最新</Button><Button kind="danger" onClick={() => void save(conflict.version)}>以我的版本覆盖 v{conflict.version}</Button></>}><div className="grid g2"><div><h4 className="small">最新（v{conflict.version}）</h4><pre className="code xs">{conflict.body}</pre></div><div><h4 className="small">我的修改</h4><pre className="code xs">{body}</pre></div></div></Modal>}
      </>
    )}</Load></div>
  );
}

// ---------------------------------------------------------------- IM
interface Msg { id: string; channel: string; author: string; body: string; at: string; mentions: string[]; via?: string }
export function ImPage() {
  const { me, can } = useSession();
  const org = useOrg();
  const channels = useMemo(() => [["general", "全员频道"], [`dept:${me?.context.dept_id}`, `部门 · ${me?.context.dept?.name ?? ""}`], ["project:PRJ", "项目协作"], ["it-help", "IT 服务台"]], [me]);
  const [channel, setChannel] = useState("general");
  const q = useApi<Msg[]>("/im/messages", { channel }, [channel]);
  const [text, setText] = useState("");
  const { run, busy } = useAction();
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { const t = setInterval(() => q.reload(), 5000); return () => clearInterval(t); }, [channel]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [q.data?.length]);
  const mention = text.match(/@([一-龥]{0,3})$/);
  const send = () => void run(() => api.post<Msg>("/im/messages", { channel, body: text })).then((m) => { if (m) { setText(""); q.reload(); } });
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>即时通讯</h1><div className="sub">部门频道仅本部门可进入；@提及会生成通知（去重）；消息检索受租户隔离。消息推送在契约模拟中为 5 秒轮询，生产使用 WebSocket。</div></div><SimTag /></div>
      <div className="grid" style={{ gridTemplateColumns: "220px minmax(0,1fr)", alignItems: "stretch" }}>
        <div className="card"><div className="col" style={{ padding: 6, gap: 2 }}>{channels.map(([k, l]) => <button key={k} className="btn ghost" style={{ justifyContent: "flex-start", background: channel === k ? "var(--primary-soft)" : undefined }} onClick={() => setChannel(k)}># {l}</button>)}</div></div>
        <div className="card col" style={{ height: "70vh", gap: 0 }}>
          <div className="grow" style={{ overflow: "auto", padding: 16 }}>{q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton /> : !q.data.length ? <Empty title="还没有消息" /> : q.data.map((m) => <div key={m.id} className="row" style={{ alignItems: "flex-start", marginBottom: 12 }}><div className="avatar" style={{ background: org?.users.find((u) => u.id === m.author)?.color }}>{userName(org, m.author).slice(-2)}</div><div><div className="small"><b>{userName(org, m.author)}</b> <span className="xs muted">{fmtDate(m.at, true)}</span>{m.via === "ai" && <Tag tone="ai" plain>AI</Tag>}</div><div style={{ whiteSpace: "pre-wrap" }}>{m.body.split(/(@[一-龥]{2,4})/).map((s, i) => s.startsWith("@") ? <b key={i} style={{ color: "var(--primary)" }}>{s}</b> : s)}</div></div></div>)}<div ref={end} /></div>
          {can("ext.channel:create") ? <div style={{ borderTop: "1px solid var(--line)", padding: 10, position: "relative" }}>
            {mention && org && <div className="menu" style={{ position: "absolute", bottom: "100%", left: 10 }}>{org.users.filter((u) => u.name.startsWith(mention[1])).slice(0, 6).map((u) => <button key={u.id} className="menu-item" onClick={() => setText(text.replace(/@[一-龥]{0,3}$/, `@${u.name} `))}>{u.name}<span className="xs muted">{u.title}</span></button>)}</div>}
            <div className="row"><textarea className="textarea grow" rows={2} placeholder="输入消息，@姓名 提及同事，Ctrl+Enter 发送" value={text} maxLength={4000} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && text.trim()) send(); }} /><Button kind="primary" icon={<Send size={14} />} loading={busy} disabled={!text.trim()} onClick={send}>发送</Button></div>
          </div> : <div className="small muted" style={{ padding: 10 }}>你没有发言权限</div>}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- data screen
function useList<T = Record<string, unknown>>(key: string, query: Record<string, unknown> = {}) {
  const def = maybeEntity(key);
  const { can } = useSession();
  return useApi<Page<T>>(def && can(`${key}:read`) ? def.path : null, { limit: 200, ...query }, [key]);
}
export function ScreenPage() {
  const so = useList<{ total: string; state: string; date: string; customer: string; _titles?: Record<string, string> }>("erp.sales_order");
  const wo = useList<{ state: string; qty: string; done_qty: string }>("mes.work_order");
  const tk = useList<{ state: string; priority: string }>("svc.ticket");
  const shop = useList<{ state: string; total: string }>("shop.order");
  const ref = useRef<HTMLDivElement>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => { const t = setInterval(() => { so.reload(); wo.reload(); tk.reload(); shop.reload(); setTick((x) => x + 1); }, 30000); return () => clearInterval(t); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const sum = (rows: Array<{ total: string }> = []) => rows.reduce((a, r) => a + Number(r.total ?? 0), 0);
  const byState = (rows: Array<{ state: string }> = [], def: EntityDef) => Object.entries(rows.reduce<Record<string, number>>((m, r) => ({ ...m, [r.state]: (m[r.state] ?? 0) + 1 }), {})).map(([k, v]) => ({ label: def.lifecycle?.states[k]?.label ?? k, value: v }));
  const tile = (title: string, q: { data?: unknown; error: unknown }, body: React.ReactNode) => <div className="tile">{<div className="xs" style={{ opacity: 0.7, marginBottom: 6 }}>{title}</div>}{q.error ? <span className="small" style={{ opacity: 0.6 }}>无权或不可用</span> : q.data === undefined ? <span className="small" style={{ opacity: 0.6 }}>加载中…</span> : body}</div>;
  const customers = Object.entries((so.data?.items ?? []).reduce<Record<string, number>>((m, r) => { const n = r._titles?.customer ?? r.customer; return { ...m, [n]: (m[n] ?? 0) + Number(r.total ?? 0) }; }, {})).sort((a, b) => b[1] - a[1]).slice(0, 6);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>数据大屏</h1><div className="sub">数据按当前身份的权限与数据范围计算，无权的指标显示“无权”；每 30 秒刷新</div></div><div className="row"><SimTag /><Button icon={<Maximize2 size={14} />} onClick={() => void ref.current?.requestFullscreen?.()}>全屏</Button></div></div>
      <div className="screen" ref={ref} key={tick}>
        <div className="row between" style={{ marginBottom: 14 }}><h2 style={{ color: "#fff" }}>衡远集团 · 经营运行态势</h2><span className="mono small">{new Date().toLocaleString("zh-CN")}</span></div>
        <div className="grid g4" style={{ marginBottom: 14 }}>
          {tile("销售订单金额（可见范围）", so, <div className="big">{fmtMoney(String(sum(so.data?.items)))}</div>)}
          {tile("在制工单", wo, <div className="big">{(wo.data?.items ?? []).filter((w) => ["released", "in_progress"].includes(w.state)).length}</div>)}
          {tile("未结服务工单", tk, <div className="big">{(tk.data?.items ?? []).filter((t) => !["closed", "cancelled", "resolved"].includes(t.state)).length}</div>)}
          {tile("商城订单金额", shop, <div className="big">{fmtMoney(String(sum(shop.data?.items)))}</div>)}
        </div>
        <div className="grid g3">
          {tile("销售订单状态", so, <Donut title="销售订单状态" data={byState(so.data?.items, entityDef("erp.sales_order"))} />)}
          {tile("客户贡献 Top 6", so, <Bars horizontal title="客户金额" data={customers.map(([label, value]) => ({ label, value }))} format={(n) => `${(n / 10000).toFixed(1)} 万`} />)}
          {tile("工单状态", wo, <Donut title="工单状态" data={byState(wo.data?.items, entityDef("mes.work_order"))} />)}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- webhook & event deliveries
interface Wh { id: string; integration: string; event: string; delivery_id: string; signature_ok: boolean; received_at: string; status: string; attempts: number; error: string | null; payload_hash: string; payload: Record<string, unknown> }
interface Ob { id: string; type: string; entity: string; record_id: string; dedupe_key: string; created_at: string; payload: Record<string, unknown>; deliveries: Array<{ subscriber: string; status: string; attempts: number; last_error?: string | null; next_retry_at?: string | null }> }
export function DeliveriesPage() {
  if (api.settings.transport === "backend") {
    return <ReceiverDelivery key={JSON.stringify([api.session.user_id, api.session.assignment_id])} />;
  }
  return <SimulatedDeliveries />;
}

function SimulatedDeliveries() {
  const { can } = useSession();
  const [tab, setTab] = useState<"in" | "out">("in");
  const wh = useApi<Wh[]>(tab === "in" && can("ext.webhook:read") ? "/integrations/deliveries" : null, undefined, [tab]);
  const ob = useApi<Ob[]>(tab === "out" ? "/outbox" : null, undefined, [tab]);
  const [payload, setPayload] = useState<Wh | Ob | null>(null);
  const { run, busy } = useAction();
  const forge = () => void run(() => api.post<Wh>("/integrations/payment/webhook", { headers: { signature: "forged-signature", timestamp: new Date().toISOString(), delivery_id: `forged-${Date.now()}` }, payload: { event: "payment.succeeded", order_id: "unknown", amount: "1.00" } }), { success: (r) => `已记录：${r.status === "rejected" ? "拒绝（签名错误）" : r.status}` }).then(wh.reload);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>Webhook 与事件</h1><div className="sub">入站：验签 + 5 分钟时间窗 + 投递 ID 去重 + 重试/死信 + 人工重放；出站：事务外发箱（与业务同事务写入），订阅方失败指数退避，死信可重投</div></div><div className="row"><SimTag label="沙箱回调" />{tab === "in" && can("ext.webhook:read") && <Button loading={busy} onClick={forge}>发送伪造回调（验证拒绝）</Button>}</div></div>
      <div className="card">
        <Tabs value={tab} onChange={setTab} items={[{ id: "in", label: "入站 Webhook" }, { id: "out", label: "出站事件（Outbox）" }]} />
        {tab === "in" && (!can("ext.webhook:read") ? <Denied /> : <Load q={wh} empty={(d) => !d.length}>{(rows) => <table className="table compact responsive"><thead><tr><th>接收时间</th><th>集成</th><th>事件</th><th>投递 ID</th><th>验签</th><th>状态</th><th>错误</th><th /></tr></thead><tbody>{rows.map((w) => <tr key={w.id}><td data-label="时间" className="small nowrap">{fmtDate(w.received_at, true)}</td><td data-label="集成" className="small">{w.integration}</td><td data-label="事件" className="mono xs">{w.event}</td><td data-label="投递 ID" className="mono xs">{w.delivery_id}</td><td data-label="验签">{w.signature_ok ? <Tag tone="success">通过</Tag> : <Tag tone="danger">失败</Tag>}</td><td data-label="状态"><Tag tone={w.status === "processed" ? "success" : w.status === "duplicate" ? "info" : "danger"}>{{ processed: "已处理", duplicate: "重复（未执行）", rejected: "拒绝", failed: "失败", dead: "死信" }[w.status] ?? w.status}</Tag></td><td data-label="错误" className="xs">{w.error}</td><td><div className="row"><Button size="sm" kind="ghost" onClick={() => setPayload(w)}>载荷</Button>{["failed", "dead"].includes(w.status) && can("ext.webhook:update") && <Button size="sm" onClick={() => void run(() => api.post(`/integrations/deliveries/${w.id}/replay`), { success: "已重放" }).then(wh.reload)}>重放</Button>}</div></td></tr>)}</tbody></table>}</Load>)}
        {tab === "out" && <Load q={ob} empty={(d) => !d.length}>{(rows) => <table className="table compact responsive"><thead><tr><th>时间</th><th>事件</th><th>来源</th><th>去重键</th><th>订阅投递</th><th /></tr></thead><tbody>{rows.map((e) => <tr key={e.id}><td data-label="时间" className="small nowrap">{fmtDate(e.created_at, true)}</td><td data-label="事件" className="mono xs">{e.type}</td><td data-label="来源"><a className="small" href={recordHref(e.entity, e.record_id)}>{maybeEntity(e.entity)?.name}</a></td><td data-label="去重键" className="mono xs">{e.dedupe_key}</td><td data-label="投递">{e.deliveries.map((d) => <div key={d.subscriber} className="xs row" style={{ gap: 4 }}><Tag tone={d.status === "delivered" ? "success" : d.status === "skipped" ? "muted" : d.status === "pending" ? "progress" : "danger"} plain>{d.status}</Tag>{d.subscriber} ×{d.attempts}{d.last_error && <span className="err">{d.last_error}</span>}</div>)}</td><td><div className="row"><Button size="sm" kind="ghost" onClick={() => setPayload(e)}>载荷</Button>{e.deliveries.some((d) => ["failed", "dead"].includes(d.status)) && can("ext.integration:update") && <Button size="sm" onClick={() => void run(() => api.post(`/outbox/${e.id}/redeliver`), { success: "已重新投递" }).then(ob.reload)}>重投</Button>}</div></td></tr>)}</tbody></table>}</Load>}
      </div>
      {payload && <Modal title="载荷" onClose={() => setPayload(null)}><pre className="code xs">{JSON.stringify(payload.payload, null, 2)}</pre></Modal>}
    </div>
  );
}

// ---------------------------------------------------------------- import & migration
export function ImportPage() {
  const { can } = useSession();
  const importable = ENTITIES.filter((d) => d.importable || d.master);
  const [def, setDef] = useState<EntityDef | null>(null);
  return (
    <div className="page">
      <div className="page-head"><div><h1>导入与迁移</h1><div className="sub">模板下载 → 字段映射 → 预校验（类型、必填、枚举、唯一、引用）→ 重复检测 → 错误报告 → 全部通过才提交（同一事务，任一行失败不落库）</div></div></div>
      <div className="grid g3">{importable.map((d) => { const ok = can(`${d.key}:create`); return <div key={d.key} className="card pad col gap-2"><div className="row between"><b>{d.name}</b>{d.master && <Tag tone="info" plain>主数据</Tag>}</div><span className="xs muted">去重规则：{d.dedupe?.length ? d.dedupe.map((x) => (Array.isArray(x) ? x : [x]).join("+")).join("；") : "编码唯一"}</span><Button size="sm" icon={<FileUp size={13} />} disabled={!ok} title={ok ? undefined : "需要该对象的新建权限"} onClick={() => setDef(d)}>{ok ? "开始导入" : "无导入权限"}</Button></div>; })}</div>
      <div className="card mt-4"><div className="hd"><h3>从现有系统迁移（计划）</h3></div><div className="bd small col gap-2">
        <span>1. 主数据（客户、供应商、物料、人员）：从旧 ERP/CRM 导出 → 按本页模板映射 → 预校验与查重 → 由数据负责人确认合并 → 提交，保留旧编码到“外部编码”字段以支持历史引用。</span>
        <span>2. 期初余额（库存、应收应付、总账）：按期间导入并生成期初凭证，借贷平衡和库存不变量校验通过后才能启用该期间。</span>
        <span>3. 未完结单据：只迁移未完结的订单/合同/工单，状态映射表由业务负责人签字；已完结历史单据以只读归档方式迁移。</span>
        <span>4. 现有蜂巢（hive）任务、知识库与报告继续由已发布接口提供，不迁移；新平台通过 AI 工具注册表调用。</span>
        <span className="xs muted">迁移脚本与旧系统连接需后端与源系统访问凭据（外部依赖），未在前端实现。</span>
      </div></div>
      {def && <ImportModal def={def} onClose={() => setDef(null)} onDone={() => undefined} />}
    </div>
  );
}

// ---------------------------------------------------------------- tenancy & SSO
export function TenancyPage() {
  const { me } = useSession();
  const enforcement: Array<[string, string, string]> = [
    ["数据库", "每行 tenant_id + company_id + dept_id + owner_id；后端在仓储层强制附加租户条件（建议 PostgreSQL RLS 兜底）", "engine.list/get → visible()"],
    ["接口", "会话解析出租户与任职上下文；路径中的 ID 不属于当前租户一律 404（不泄露存在性）", "tc-tenant 用例"],
    ["缓存", "缓存键前缀 tenant:company:user:assignment；权限变更（orgChanged）使有效权限缓存失效", "access.resolve 缓存失效"],
    ["搜索", "按对象读权限 + 记录可见性 + 字段可见性（脱敏字段不参与检索）过滤", "/search"],
    ["文件", "附件继承记录可见性；机密附件仅上传人和可编辑者可见；下载需签名 URL（后端）", "attachments 路由"],
    ["导出", "导出受 :export 权限与策略约束（移动端禁止导出、薪资仅薪酬组）；字段投影后导出并记录导出日志", "/exports"],
    ["通知", "通知只发往同租户用户；内容按收件人权限生成，不含其不可见字段", "notify()"],
    ["后台任务", "任务以“系统身份 + 租户”执行，每租户独立锁与计数器", "core.job"],
    ["AI 检索", "知识库 ACL + 文档 ACL + 租户过滤在召回前执行；AI 以调用人身份调用工具，权限不放大", "tc-ai-acl 用例"],
  ];
  return (
    <div className="page">
      <div className="page-head"><div><h1>多租户与单点登录</h1><div className="sub">隔离级别：私有 / 部门 / 公司 / 租户 / 显式共享；跨租户访问一律拒绝</div></div></div>
      <div className="grid g2">
        <div className="card"><div className="hd"><h3>当前租户</h3></div><div className="bd small col gap-2"><span>租户：<b>{me?.tenant.name}</b>（{me?.tenant.code}）</span><span>演示数据另含隔离租户“启明科技”（t-qm）用于验证跨租户不可见。</span><Button size="sm" onClick={() => navigate("#/m/test/test.cases")}>运行“租户隔离”测试用例</Button></div></div>
        <div className="card"><div className="hd"><h3>统一身份（SSO）契约</h3><Tag tone="warning">外部依赖</Tag></div><div className="bd small col gap-2"><span>协议：OIDC（授权码 + PKCE）/ SAML 2.0；企业 IdP 由客户提供</span><span>映射：IdP subject → 平台用户（工号/邮箱匹配，首次登录需管理员确认）</span><span>会话：服务端 HttpOnly Cookie；切换任职上下文通过 X-Assignment-Id，服务端校验该任职属于本人且有效</span><span>登出：清除服务端会话 + 本地离线队列与缓存（已在前端实现本地清理）</span><span className="xs muted">当前版本以“演示身份选择”代替 IdP 登录，仅用于契约模拟，生产必须关闭。</span></div></div>
      </div>
      <div className="card mt-4"><div className="hd"><h3>隔离执行点</h3></div><table className="table"><thead><tr><th>层</th><th>规则</th><th>契约内核 / 验证</th></tr></thead><tbody>{enforcement.map(([a, b, c]) => <tr key={a}><td><b>{a}</b></td><td className="small">{b}</td><td className="xs mono">{c}</td></tr>)}</tbody></table></div>
    </div>
  );
}

// ---------------------------------------------------------------- service architecture
export function ServicesPage() {
  const systems = useMemo(() => { const m = new Map<string, EntityDef[]>(); for (const d of ENTITIES) m.set(d.system, [...(m.get(d.system) ?? []), d]); return [...m.entries()]; }, []);
  const platform: Array<[string, string, string]> = [
    ["身份与会话", "/me, /session/*", "SSO、任职上下文、会话过期"], ["组织与权限", "/org/*, /iam/*", "组织树、角色、策略、委托、有效权限"], ["元数据与低代码", "/designs/*, /numbering/*", "表单/布局/打印/编号设计，版本与发布"],
    ["流程引擎", "/workflow/*, /inbox", "版本化定义、实例、任务、计时器、迁移"], ["业务记录", "/{system}/{entity}", "通用 CRUD、生命周期动作、共享、附件、历史"], ["库存与账务", "/inventory/*, /finance/*", "库存桶与流水、凭证、试算、报表"],
    ["AI 网关", "/ai/gateway, /ai/providers", "路由、降级、配额、成本"], ["知识检索", "/ai/kbs, /ai/retrieve", "多知识库、ACL、混合检索、评测"], ["对话与工具", "/ai/sessions, /ai/assistants", "助手、工具注册表、确认执行、记录"],
    ["测试平台", "/testing/*", "用例、生成、沙箱运行、缺陷、JUnit"], ["集成", "/integrations/*, /outbox", "Webhook 入站、事件外发、重放"], ["通知与检索", "/notifications/*, /search", "去重通知、全局搜索"],
  ];
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>服务架构</h1><div className="sub">前端统一通过 ApiClient 访问 /api/platform/v1；契约内核与后端实现可替换。现有蜂巢后端（/api/tasks、/api/knowledge 等已发布接口）保持不变并由 AI 工具桥调用。</div></div><Button icon={<ServerCog size={14} />} onClick={() => navigate("#/m/delivery/delivery.contract")}>查看接口契约</Button></div>
      <div className="grid g3">{platform.map(([n, p, d]) => <div key={n} className="card pad col gap-2"><b>{n}</b><span className="mono xs">{p}</span><span className="small muted">{d}</span></div>)}</div>
      <div className="card mt-4"><div className="hd"><h3>业务服务（按系统划分的对象）</h3></div><table className="table compact"><thead><tr><th>系统</th><th>对象数</th><th>对象</th></tr></thead><tbody>{systems.map(([s, defs]) => <tr key={s}><td><b>{s}</b></td><td className="num">{defs.length}</td><td className="xs">{defs.map((d) => d.name).join("、")}</td></tr>)}</tbody></table></div>
      <div className="card mt-4"><div className="hd"><h3>部署拓扑（建议）</h3></div><div className="bd small col gap-2"><span>· 网关：TLS 终止、限流、请求 ID、租户路由</span><span>· 应用：FastAPI（现有 hive 进程扩展 /api/platform/v1 路由），无状态多副本</span><span>· 数据：PostgreSQL（行级安全兜底）、对象存储、Redis（缓存/锁/限流）、向量索引（pgvector）</span><span>· 异步：事务外发箱 + 工作进程（Webhook 投递、定时任务、索引构建、测试运行）</span><span>· 可观测：结构化日志（含 request_id/tenant/user）、指标、追踪；审计单独存储只追加</span></div></div>
    </div>
  );
}

