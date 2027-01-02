import { useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Bell, Camera, CheckCircle2, ClipboardList, Lightbulb, MapPin, Minus, MonitorSmartphone, Plus, QrCode, Radio, ShoppingCart, Sparkles, Wand2, Wifi, WifiOff, XCircle } from "lucide-react";
import { api, type ApiClientError } from "../../api/client.ts";
import { toast, useAction, useApi, useClient } from "../../api/hooks.ts";
import { Button, Confirm, Denied, Empty, ErrorState, fmtDate, fmtMoney, Load, Modal, Progress, SimTag, Skeleton, Tabs, Tag } from "../../ui/kit.tsx";
import { Bars, Donut, Line } from "../../ui/charts.tsx";
import { Barcode } from "../../ui/barcode.tsx";
import { navigate, recordHref, useSession } from "../../app/session.tsx";
import { entityDef, maybeEntity } from "../../core/registry.ts";
import { dec } from "../../core/decimal.ts";
import { autoSchedule, validateSchedule, type Assignment, type ScheduleResult } from "../../core/scheduling.ts";
import { FormModal, RecordDrawer, userName, useOrg } from "../entity/EntityWorkspace.tsx";
import type { Page, Rec } from "../../core/types.ts";

type Row = Rec & { _titles?: Record<string, string>; _can?: Record<string, boolean> };
const n = (v: unknown) => Number(v ?? 0) || 0;
const today = () => new Date().toISOString().slice(0, 10);
const addDays = (d: string, k: number) => new Date(Date.parse(`${d}T00:00:00Z`) + k * 86400000).toISOString().slice(0, 10);
const WEEK = ["日", "一", "二", "三", "四", "五", "六"];
function useRows(key: string, query: Record<string, unknown> = {}, deps: unknown[] = []) {
  const { can } = useSession();
  const def = maybeEntity(key);
  const allowed = !!def && can(`${key}:read`);
  const q = useApi<Page<Row>>(allowed ? def!.path : null, { limit: 200, ...query }, [key, ...deps]);
  return { ...q, allowed, rows: q.data?.items ?? [] };
}

// ---------------------------------------------------------------- roster & auto scheduling
export function RosterPage() {
  const { can } = useSession();
  const org = useOrg();
  const [from, setFrom] = useState(() => { const d = new Date(); d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7)); return d.toISOString().slice(0, 10); });
  const days = 14;
  const roster = useRows("sched.roster", { "f.date__gte": from, "f.date__lte": addDays(from, days - 1) }, [from]);
  const history = useRows("sched.roster", { "f.date__gte": addDays(from, -28), "f.date__lte": addDays(from, days - 1) }, [from]);
  const shifts = useRows("sched.shift");
  const leave = useRows("hr.leave", { state: ["approved"] });
  const holidays = useRows("sched.holiday");
  const [rules, setRules] = useState({ minRestHours: 11, maxConsecutive: 6, skipHolidays: false });
  const [coverage, setCoverage] = useState<Record<string, number>>({});
  const [preview, setPreview] = useState<ScheduleResult | null>(null);
  const [applying, setApplying] = useState<{ done: number; total: number; errors: string[] } | null>(null);
  const [cell, setCell] = useState<{ user: string; date: string; rec?: Row } | null>(null);
  const editable = can("sched.roster:create");
  const dates = Array.from({ length: days }, (_, i) => addDays(from, i));
  // Staff = people rostered in this window or the previous four weeks (the team this supervisor schedules).
  const staff = useMemo(() => { const ids = [...new Set([...roster.rows, ...history.rows].map((r) => String(r.user)))].sort(); return ids.map((id) => ({ id, name: userName(org, id) })); }, [roster.rows, history.rows, org]);
  const shiftDefs = shifts.rows.map((s) => ({ id: s.id, code: String(s.code), start: String(s.start), end: String(s.end), overnight: !!s.overnight, hours: n(s.hours), color: String(s.color ?? "#3E63DD"), min: n(s.min_staff), name: String(s.name) }));
  useEffect(() => { if (shiftDefs.length && !Object.keys(coverage).length) setCoverage(Object.fromEntries(shiftDefs.map((s) => [s.code, s.min || 1]))); }, [shiftDefs.length]); // eslint-disable-line react-hooks/exhaustive-deps
  const leaves = leave.rows.map((l) => ({ user: String(l.employee ?? l.owner_id), from: String(l.start), to: String(l.end) }));
  const current: Assignment[] = roster.rows.map((r) => ({ user: String(r.user), date: String(r.date), shift: String(r.shift), locked: !!r.locked, source: r.locked ? "locked" : "manual" }));
  const problems = shiftDefs.length ? validateSchedule(current, { shifts: shiftDefs, leave: leaves, rules }) : [];
  const shown = preview?.assignments ?? current;
  const at = (u: string, d: string) => shown.find((a) => a.user === u && a.date === d);
  const run = () => setPreview(autoSchedule({ staff, shifts: shiftDefs, from, days, coverage, leave: leaves, holidays: holidays.rows.filter((h) => h.type === "holiday").map((h) => String(h.date)), locked: current.filter((a) => a.locked), rules }));
  const diff = useMemo(() => {
    if (!preview) return null;
    const add: Assignment[] = []; const change: Array<{ rec: Row; to: Assignment }> = []; const remove: Row[] = [];
    for (const a of preview.assignments.filter((x) => !x.locked)) { const rec = roster.rows.find((r) => r.user === a.user && r.date === a.date); if (!rec) add.push(a); else if (rec.shift !== a.shift) change.push({ rec, to: a }); }
    for (const r of roster.rows.filter((x) => !x.locked)) if (!preview.assignments.some((a) => a.user === r.user && a.date === r.date)) remove.push(r);
    return { add, change, remove };
  }, [preview, roster.rows]);
  const apply = async () => {
    if (!diff) return;
    const path = entityDef("sched.roster").path;
    const ops: Array<[string, () => Promise<unknown>]> = [
      ...diff.add.map((a) => [`新增 ${userName(org, a.user)} ${a.date}`, () => api.post(path, { user: a.user, date: a.date, shift: a.shift, source: "auto", locked: false })] as [string, () => Promise<unknown>]),
      ...diff.change.map(({ rec, to }) => [`调整 ${userName(org, rec.user)} ${rec.date}`, () => api.patch(`${path}/${rec.id}`, { version: rec.version, values: { shift: to.shift, source: "auto" } })] as [string, () => Promise<unknown>]),
      ...diff.remove.map((rec) => [`取消 ${userName(org, rec.user)} ${rec.date}`, () => api.del(`${path}/${rec.id}?version=${rec.version}`)] as [string, () => Promise<unknown>]),
    ];
    const state = { done: 0, total: ops.length, errors: [] as string[] };
    setApplying({ ...state });
    for (const [lbl, op] of ops) { try { await op(); } catch (e) { state.errors.push(`${lbl}：${(e as ApiClientError).message}`); } state.done++; setApplying({ ...state }); }
    setPreview(null); roster.reload();
    toast(state.errors.length ? "warning" : "success", state.errors.length ? `已应用 ${state.total - state.errors.length}/${state.total}，${state.errors.length} 项失败` : `已应用 ${state.total} 项排班变更`);
  };
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>排班看板</h1><div className="sub">自动排班为确定性启发式算法（同一输入必得同一结果）：硬约束——每人每天一班、请假不排、班次间最少休息、最多连续上班、锁定不覆盖；软目标——总班次/夜班/周末均衡。无法满足的需求会列出原因。</div></div>
        <div className="row"><Button size="sm" onClick={() => setFrom(addDays(from, -7))}>上一周</Button><input className="input sm" type="date" value={from} onChange={(e) => setFrom(e.target.value)} aria-label="开始日期" /><Button size="sm" onClick={() => setFrom(addDays(from, 7))}>下一周</Button></div></div>
      {!roster.allowed ? <Denied /> : roster.error ? <ErrorState error={roster.error} onRetry={roster.reload} /> : !roster.data || !shifts.data ? <Skeleton /> : (
        <div className="col gap-4">
          {editable && <div className="card pad col gap-3">
            <div className="row wrap"><b className="small">排班规则</b><label className="row small">最少休息<input className="input sm" type="number" style={{ width: 64 }} min={0} max={24} value={rules.minRestHours} onChange={(e) => setRules({ ...rules, minRestHours: Number(e.target.value) })} />小时</label><label className="row small">最多连续<input className="input sm" type="number" style={{ width: 64 }} min={1} max={14} value={rules.maxConsecutive} onChange={(e) => setRules({ ...rules, maxConsecutive: Number(e.target.value) })} />天</label><label className="row small"><input type="checkbox" checked={rules.skipHolidays} onChange={(e) => setRules({ ...rules, skipHolidays: e.target.checked })} />法定假日不排班</label></div>
            <div className="row wrap"><b className="small">每班需求人数</b>{shiftDefs.map((s) => <label key={s.id} className="row small"><span className="pill" style={{ background: s.color, color: "#fff" }}>{s.name}</span><input className="input sm" type="number" style={{ width: 56 }} min={0} max={20} value={coverage[s.code] ?? 0} onChange={(e) => setCoverage({ ...coverage, [s.code]: Number(e.target.value) })} /></label>)}<span className="grow" /><Button kind="ai" icon={<Wand2 size={14} />} disabled={!staff.length} onClick={run}>生成排班预览</Button></div>
          </div>}
          {problems.length > 0 && !preview && <div className="callout warn small"><AlertTriangle size={14} /><div>当前排班存在 {problems.length} 项硬约束冲突：{problems.slice(0, 4).join("；")}{problems.length > 4 ? "…" : ""}</div></div>}
          {preview && diff && <div className="card"><div className="hd"><h3>预览（未保存）</h3><div className="row"><Button onClick={() => setPreview(null)}>放弃</Button><Button kind="primary" disabled={!diff.add.length && !diff.change.length && !diff.remove.length} onClick={() => void apply()}>应用：新增 {diff.add.length} · 调整 {diff.change.length} · 取消 {diff.remove.length}</Button></div></div>
            <div className="bd grid g4"><div><div className="xs muted">需求覆盖率</div><b>{preview.metrics.coverage}%</b></div><div><div className="xs muted">班次均衡（标准差）</div><b>{preview.metrics.fairness_sd.toFixed(2)}</b></div><div><div className="xs muted">夜班均衡（标准差）</div><b>{preview.metrics.night_sd.toFixed(2)}</b></div><div><div className="xs muted">硬约束违反</div><b style={{ color: preview.metrics.hard_violations ? "var(--danger)" : "var(--success)" }}>{preview.metrics.hard_violations}</b></div></div>
            {preview.unmet.length > 0 && <div className="bd"><div className="callout warn small"><AlertTriangle size={14} /><div><b>无法满足的需求 {preview.unmet.length} 项</b>（不会为了满足需求而违反硬约束）：{preview.unmet.slice(0, 6).map((u) => `${u.date} ${shiftDefs.find((s) => s.code === u.shift)?.name ?? u.shift} 缺 ${u.needed - u.assigned} 人（${u.why}）`).join("；")}</div></div></div>}
            <details className="bd"><summary className="small">分配说明（{preview.explanations.length}）· 算法：{preview.algorithm}</summary><ul className="xs">{preview.explanations.slice(0, 60).map((e, i) => <li key={i}>{e.date} {userName(org, e.user)} → {shiftDefs.find((s) => s.code === e.shift)?.name ?? e.shift}：{e.reason}</li>)}</ul></details>
          </div>}
          {applying && applying.done < applying.total && <div className="card pad"><span className="small">正在应用 {applying.done}/{applying.total}</span><Progress value={applying.done / applying.total} /></div>}
          {applying && applying.errors.length > 0 && applying.done === applying.total && <div className="callout danger small"><XCircle size={14} /><div>{applying.errors.join("；")}</div></div>}
          <div className="card"><div className="table-wrap"><table className="roster"><thead><tr><th>员工</th>{dates.map((d) => { const w = new Date(`${d}T00:00:00Z`).getUTCDay(); const h = holidays.rows.find((x) => x.date === d); return <th key={d} style={{ color: w === 0 || w === 6 || h ? "var(--danger)" : undefined }}>{d.slice(5)}<div className="xs">周{WEEK[w]}{h ? ` ${String(h.name)}` : ""}</div></th>; })}<th>合计</th></tr></thead>
            <tbody>{staff.map((u) => <tr key={u.id}><td className="name">{u.name}</td>{dates.map((d) => { const a = at(u.id, d); const s = shiftDefs.find((x) => x.id === a?.shift); const onLeave = leaves.some((l) => l.user === u.id && l.from <= d && l.to >= d); const bad = problems.some((p) => p.includes(u.id) && p.includes(d)); const rec = roster.rows.find((r) => r.user === u.id && r.date === d); return <td key={d} className={bad ? "conflict" : undefined} onClick={() => editable && !preview && setCell({ user: u.id, date: d, rec })} style={{ cursor: editable && !preview ? "pointer" : undefined }}>{s ? <div className="shift" style={{ background: s.color, opacity: preview && a?.source === "auto" ? 0.85 : 1, outline: a?.locked ? "2px solid var(--text)" : undefined }} title={a?.locked ? "已锁定" : undefined}>{s.code}</div> : onLeave ? <span className="xs" style={{ color: "var(--info)" }}>假</span> : <span className="xs muted">休</span>}</td>; })}<td className="small">{shown.filter((a) => a.user === u.id).length}</td></tr>)}
              <tr><td className="name muted">在岗 / 需求</td>{dates.map((d) => <td key={d} className="xs">{shiftDefs.map((s) => { const c = shown.filter((a) => a.date === d && a.shift === s.id).length; const need = coverage[s.code] ?? 0; return <div key={s.id} style={{ color: c < need ? "var(--danger)" : undefined }}>{s.code} {c}/{need}</div>; })}</td>)}<td /></tr>
            </tbody></table></div>
            <div className="legend" style={{ padding: 12 }}>{shiftDefs.map((s) => <span key={s.id}><i style={{ background: s.color }} />{s.name} {s.start}–{s.end}</span>)}<span><i style={{ outline: "2px solid var(--text)" }} />锁定</span><span><i style={{ background: "var(--danger-soft)", outline: "2px solid var(--danger)" }} />冲突</span></div>
          </div>
        </div>
      )}
      {cell && <CellEditor cell={cell} shifts={shiftDefs} onClose={() => setCell(null)} onDone={roster.reload} name={userName(org, cell.user)} />}
    </div>
  );
}

function CellEditor({ cell, shifts, onClose, onDone, name }: { cell: { user: string; date: string; rec?: Row }; shifts: Array<{ id: string; name: string; color: string }>; onClose: () => void; onDone: () => void; name: string }) {
  const [shift, setShift] = useState(String(cell.rec?.shift ?? ""));
  const [locked, setLocked] = useState(!!cell.rec?.locked);
  const { run, busy } = useAction();
  const path = entityDef("sched.roster").path;
  const save = () => void run(() => !shift ? api.del(`${path}/${cell.rec!.id}?version=${cell.rec!.version}`) : cell.rec ? api.patch(`${path}/${cell.rec.id}`, { version: cell.rec.version, values: { shift, locked, source: "manual" } }) : api.post(path, { user: cell.user, date: cell.date, shift, locked, source: "manual" }), { success: "已保存" }).then(() => { onDone(); onClose(); });
  return <Modal title={`${name} · ${cell.date}`} onClose={onClose} footer={<><Button onClick={onClose}>取消</Button><Button kind="primary" loading={busy} disabled={!shift && !cell.rec} onClick={save}>保存</Button></>}><div className="col gap-3"><div className="chips">{shifts.map((s) => <button key={s.id} className={`chip${shift === s.id ? " on" : ""}`} onClick={() => setShift(s.id)}><i style={{ width: 8, height: 8, borderRadius: 2, background: s.color, display: "inline-block" }} />{s.name}</button>)}<button className={`chip${!shift ? " on" : ""}`} onClick={() => setShift("")}>休息</button></div><label className="row small"><input type="checkbox" checked={locked} onChange={(e) => setLocked(e.target.checked)} />锁定（自动排班不覆盖）</label><p className="xs muted">保存后服务端按同样的硬约束校验；手工调整与换班审批会记录在历史中。</p></div></Modal>;
}

// ---------------------------------------------------------------- attendance statistics
export function AttendanceStatsPage() {
  const org = useOrg();
  const [days, setDays] = useState(14);
  const att = useRows("hr.attendance", { "f.date__gte": addDays(today(), -days), sort: "date", order: "asc" }, [days]);
  if (!att.allowed) return <div className="page"><Denied /></div>;
  const by = att.rows.reduce<Record<string, Row[]>>((m, r) => { const k = String(r.user); (m[k] ??= []).push(r); return m; }, {});
  const dates = [...new Set(att.rows.map((r) => String(r.date)))].sort();
  const STATUS: Record<string, string> = { normal: "正常", late: "迟到", early: "早退", absent: "缺勤", leave: "请假", out_of_range: "范围外" };
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>考勤与工时统计</h1><div className="sub">统计范围随你的数据权限（本人/本部门/全公司）；异常（迟到、早退、缺勤、范围外打卡）可追溯到原始打卡记录与位置</div></div><select className="select" style={{ width: 120 }} value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="统计区间"><option value={7}>近 7 天</option><option value={14}>近 14 天</option><option value={30}>近 30 天</option></select></div>
      {att.error ? <ErrorState error={att.error} onRetry={att.reload} /> : !att.data ? <Skeleton /> : !att.rows.length ? <Empty title="区间内没有考勤记录" /> : (
        <div className="col gap-4">
          <div className="grid g4">
            <div className="card stat"><div className="label">出勤记录</div><div className="value">{att.rows.length}</div><div className="delta muted">{Object.keys(by).length} 人</div></div>
            <div className="card stat"><div className="label">异常次数</div><div className="value" style={{ color: "var(--warning)" }}>{att.rows.filter((r) => !["normal", "leave"].includes(String(r.status))).length}</div></div>
            <div className="card stat"><div className="label">总工时</div><div className="value">{att.rows.reduce((s, r) => s + n(r.work_hours), 0).toFixed(1)}</div></div>
            <div className="card stat"><div className="label">加班工时</div><div className="value">{att.rows.reduce((s, r) => s + n(r.overtime_hours), 0).toFixed(1)}</div></div>
          </div>
          <div className="grid g2">
            <div className="card"><div className="hd"><h3>每日工时</h3></div><div className="bd">{dates.length > 1 ? <Line title="工时" labels={dates.map((d) => d.slice(5))} series={[{ name: "工时", values: dates.map((d) => att.rows.filter((r) => r.date === d).reduce((s, r) => s + n(r.work_hours), 0)) }, { name: "加班", values: dates.map((d) => att.rows.filter((r) => r.date === d).reduce((s, r) => s + n(r.overtime_hours), 0)), color: "var(--warning)" }]} /> : <span className="small muted">数据不足</span>}</div></div>
            <div className="card"><div className="hd"><h3>结果分布</h3></div><div className="bd row" style={{ justifyContent: "center" }}><Donut title="结果" data={Object.entries(STATUS).map(([k, l]) => ({ label: l, value: att.rows.filter((r) => r.status === k).length })).filter((d) => d.value)} /></div></div>
          </div>
          <div className="card"><table className="table compact responsive"><thead><tr><th>员工</th><th className="num">出勤</th>{Object.values(STATUS).slice(1).map((l) => <th key={l} className="num">{l}</th>)}<th className="num">工时</th><th className="num">加班</th></tr></thead><tbody>{Object.entries(by).map(([u, rows]) => <tr key={u}><td data-label="员工">{userName(org, u)}</td><td data-label="出勤" className="num">{rows.filter((r) => r.status !== "absent" && r.status !== "leave").length}</td>{Object.keys(STATUS).slice(1).map((k) => { const c = rows.filter((r) => r.status === k).length; return <td key={k} data-label={STATUS[k]} className="num" style={{ color: c && k !== "leave" ? "var(--warning)" : undefined }}>{c || "—"}</td>; })}<td data-label="工时" className="num">{rows.reduce((s, r) => s + n(r.work_hours), 0).toFixed(1)}</td><td data-label="加班" className="num">{rows.reduce((s, r) => s + n(r.overtime_hours), 0).toFixed(1)}</td></tr>)}</tbody></table></div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- Gantt with critical path
interface Cpm { es: number; ef: number; ls: number; lf: number; slack: number }
function criticalPath(tasks: Row[]): Record<string, Cpm> {
  const byWbs = new Map(tasks.map((t) => [String(t.wbs), t]));
  const dur = (t: Row) => Math.max(1, n(t.duration) || Math.round((Date.parse(String(t.end)) - Date.parse(String(t.start))) / 86400000) + 1);
  const preds = (t: Row) => String(t.predecessors ?? "").split(/[,，\s]+/).filter((w) => byWbs.has(w));
  const out: Record<string, Cpm> = {};
  const order: Row[] = []; const seen = new Set<string>(); const visiting = new Set<string>();
  const visit = (t: Row) => { if (seen.has(t.id) || visiting.has(t.id)) return; visiting.add(t.id); for (const p of preds(t)) visit(byWbs.get(p)!); visiting.delete(t.id); seen.add(t.id); order.push(t); };
  tasks.forEach(visit);
  for (const t of order) { const es = Math.max(0, ...preds(t).map((p) => out[byWbs.get(p)!.id]?.ef ?? 0)); out[t.id] = { es, ef: es + dur(t), ls: 0, lf: 0, slack: 0 }; }
  const end = Math.max(0, ...Object.values(out).map((x) => x.ef));
  for (const t of [...order].reverse()) { const succ = order.filter((s) => preds(s).includes(String(t.wbs))); const lf = succ.length ? Math.min(...succ.map((s) => out[s.id].ls)) : end; out[t.id].lf = lf; out[t.id].ls = lf - dur(t); out[t.id].slack = out[t.id].ls - out[t.id].es; }
  return out;
}
export function GanttPage() {
  const projects = useRows("pm.project");
  const [project, setProject] = useState<string>("");
  useEffect(() => { if (!project && projects.rows.length) setProject(projects.rows[0].id); }, [projects.rows, project]);
  const tasks = useRows("pm.task", { "f.project": project, sort: "wbs", order: "asc" }, [project]);
  const ms = useRows("pm.milestone", { "f.project": project }, [project]);
  const [open, setOpen] = useState<string | null>(null);
  if (!projects.allowed) return <div className="page"><Denied /></div>;
  const rows = tasks.rows;
  const cpm = criticalPath(rows);
  const start = Math.min(...rows.map((t) => Date.parse(String(t.start))), ...ms.rows.map((m) => Date.parse(String(m.due))));
  const end = Math.max(...rows.map((t) => Date.parse(String(t.end))), ...ms.rows.map((m) => Date.parse(String(m.due))));
  const span = Math.max(1, (end - start) / 86400000 + 1);
  const pct = (d: string) => ((Date.parse(d) - start) / 86400000 / span) * 100;
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>甘特图</h1><div className="sub">任务按 WBS 排列；关键路径（总时差 = 0，按工期与前置关系计算）标红；点击任务打开详情修改日期、进度与前置任务</div></div><select className="select" style={{ width: 280 }} value={project} onChange={(e) => setProject(e.target.value)} aria-label="项目">{projects.rows.map((p) => <option key={p.id} value={p.id}>{String(p.code)} {String(p.name)}</option>)}</select></div>
      {tasks.error ? <ErrorState error={tasks.error} onRetry={tasks.reload} /> : !tasks.data ? <Skeleton /> : !rows.length ? <div className="card"><Empty title="该项目还没有任务" /></div> : (
        <div className="card gantt">
          <div className="row-g" style={{ background: "var(--surface-2)" }}><div className="label"><b>任务</b></div><div className="lane xs" style={{ display: "flex", justifyContent: "space-between", padding: "8px 6px" }}><span>{new Date(start).toISOString().slice(0, 10)}</span><span>{Math.round(span)} 天</span><span>{new Date(end).toISOString().slice(0, 10)}</span></div></div>
          {rows.map((t) => { const c = cpm[t.id]; const critical = c && c.slack <= 0; const left = pct(String(t.start)); const width = Math.max(1.5, pct(String(t.end)) - left + 100 / span); return <div key={t.id} className="row-g"><div className="label" title={String(t.name)}><span className="mono xs muted">{String(t.wbs)}</span> {String(t.name)}<div className="xs muted">{t._titles?.assignee ?? ""}{c ? ` · 总时差 ${c.slack} 天` : ""}</div></div><div className="lane"><div className="bar" role="button" tabIndex={0} onClick={() => setOpen(t.id)} onKeyDown={(e) => e.key === "Enter" && setOpen(t.id)} style={{ left: `${left}%`, width: `${width}%`, background: critical ? "var(--danger)" : undefined }} title={`${t.start} ~ ${t.end} · ${n(t.progress)}%${String(t.predecessors ?? "") ? ` · 前置 ${t.predecessors}` : ""}`}><div className="pg" style={{ width: `${n(t.progress)}%` }} /><span style={{ position: "relative" }}>{n(t.progress)}%</span></div></div></div>; })}
          {ms.rows.map((m) => <div key={m.id} className="row-g"><div className="label">◆ {String(m.name)}<div className="xs muted">{m.accepted_at ? `已验收 ${String(m.accepted_at)}` : `计划 ${String(m.due)}`}</div></div><div className="lane"><div title={String(m.name)} style={{ position: "absolute", top: 9, left: `calc(${pct(String(m.due))}% - 7px)`, width: 14, height: 14, transform: "rotate(45deg)", background: m.accepted_at ? "var(--success)" : "var(--warning)" }} /></div></div>)}
          <div className="today" style={{ left: `calc(260px + (100% - 260px) * ${Math.min(100, Math.max(0, pct(today()))) / 100})` }} />
          <div className="legend" style={{ padding: 12 }}><span><i style={{ background: "var(--danger)" }} />关键路径</span><span><i style={{ background: "var(--primary)" }} />非关键任务</span><span><i style={{ background: "var(--warning)" }} />里程碑（待验收）</span><span><i style={{ background: "var(--success)" }} />里程碑（已验收）</span></div>
        </div>
      )}
      {open && <RecordDrawer entity="pm.task" id={open} onClose={() => setOpen(null)} onChanged={tasks.reload} />}
    </div>
  );
}

// ---------------------------------------------------------------- project report (EVM)
export function ProjectReportPage() {
  const projects = useRows("pm.project");
  const ts = useRows("pm.timesheet");
  const risks = useRows("pm.risk", { sort: "score", order: "desc" });
  if (!projects.allowed) return <div className="page"><Denied /></div>;
  const now = Date.now();
  const rows = projects.rows.map((p) => {
    const budget = String(p.budget ?? "0"); const ac = String(p.cost_actual ?? "0");
    const ev = dec.round(dec.div(dec.mul(budget, String(p.progress ?? "0")), "100"), 2);
    const s = Date.parse(String(p.start_date)); const e = Date.parse(String(p.end_date));
    const elapsed = e > s ? Math.min(1, Math.max(0, (now - s) / (e - s))) : 0;
    const pv = dec.round(dec.mul(budget, String(elapsed.toFixed(4))), 2);
    const cpi = dec.isZero(ac) ? null : Number(dec.div(ev, ac)); const spi = dec.isZero(pv) ? null : Number(dec.div(ev, pv));
    const hours = ts.rows.filter((t) => t.project === p.id).reduce((x, t) => x + n(t.hours), 0);
    return { p, budget, ac, ev, pv, cpi, spi, hours };
  });
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>项目报表</h1><div className="sub">挣值分析：EV = 预算 × 完成%，PV = 预算 × 时间进度，AC = 实际成本；CPI = EV/AC（&lt;1 超支），SPI = EV/PV（&lt;1 滞后）。时间进度按开始/结束日期线性计算，属于简化口径。</div></div></div>
      {projects.error ? <ErrorState error={projects.error} onRetry={projects.reload} /> : !projects.data ? <Skeleton /> : (
        <div className="col gap-4">
          <div className="card"><div className="table-wrap"><table className="table compact responsive"><thead><tr><th>项目</th><th>健康度</th><th className="num">预算</th><th className="num">PV</th><th className="num">EV</th><th className="num">AC</th><th className="num">CPI</th><th className="num">SPI</th><th>进度</th><th className="num">工时</th><th className="num">收入计划 / 已开票</th></tr></thead><tbody>{rows.map(({ p, budget, ac, ev, pv, cpi, spi, hours }) => <tr key={p.id} className="clickable" onClick={() => navigate(recordHref("pm.project", p.id))}><td data-label="项目"><b className="small">{String(p.name)}</b><div className="xs muted mono">{String(p.code)}</div></td><td data-label="健康度"><Tag tone={p.health === "red" ? "danger" : p.health === "amber" ? "warning" : "success"}>{({ green: "正常", amber: "关注", red: "风险" } as Record<string, string>)[String(p.health)] ?? "—"}</Tag></td><td data-label="预算" className="num">{fmtMoney(budget)}</td><td data-label="PV" className="num">{fmtMoney(pv)}</td><td data-label="EV" className="num">{fmtMoney(ev)}</td><td data-label="AC" className="num">{fmtMoney(ac)}</td><td data-label="CPI" className="num" style={{ color: cpi !== null && cpi < 1 ? "var(--danger)" : undefined }}>{cpi === null ? "—" : cpi.toFixed(2)}</td><td data-label="SPI" className="num" style={{ color: spi !== null && spi < 1 ? "var(--warning)" : undefined }}>{spi === null ? "—" : spi.toFixed(2)}</td><td data-label="进度" style={{ width: 120 }}><Progress value={n(p.progress) / 100} /></td><td data-label="工时" className="num">{hours.toFixed(1)}</td><td data-label="收入" className="num xs">{fmtMoney(p.revenue_plan)}<br />{fmtMoney(p.invoiced)}</td></tr>)}</tbody></table></div></div>
          <div className="grid g2">
            <div className="card"><div className="hd"><h3>预算消耗</h3></div><div className="bd"><Bars horizontal title="预算消耗%" data={rows.map((r) => ({ label: String(r.p.name).slice(0, 12), value: n(r.p.cost_ratio) }))} format={(v) => `${v.toFixed(0)}%`} /></div></div>
            <div className="card"><div className="hd"><h3>高风险项（风险值 = 可能性 × 影响）</h3></div>{!risks.allowed ? <div className="bd small muted">无权查看</div> : <Load q={risks} empty={(d) => !d.items.length}>{(d) => <table className="table compact"><tbody>{d.items.slice(0, 8).map((r) => <tr key={r.id} className="clickable" onClick={() => navigate(recordHref("pm.risk", r.id))}><td><Tag tone={n(r.score) >= 15 ? "danger" : n(r.score) >= 8 ? "warning" : "neutral"}>{n(r.score)}</Tag></td><td className="small">{String(r.title)}<div className="xs muted">{r._titles?.project}</div></td><td className="xs">{String(r.mitigation ?? "")}</td></tr>)}</tbody></table>}</Load>}</div>
          </div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- storefront
interface Listing { id: string; title: string; price: string; member_price?: string; category?: string; sellable: string; sold?: number; state: string; _titles?: Record<string, string> }
export function StorefrontPage() {
  const { me, can } = useSession();
  const listings = useRows("shop.listing", { state: ["on_sale"] });
  const members = useRows("shop.member");
  const orders = useRows("shop.order", { sort: "created_at", order: "desc" });
  const key = `hy-cart-${me?.user.id}`;
  const [cart, setCart] = useState<Record<string, number>>(() => { try { return JSON.parse(localStorage.getItem(key) ?? "{}"); } catch { return {}; } });
  useEffect(() => { try { localStorage.setItem(key, JSON.stringify(cart)); } catch { /* storage unavailable */ } }, [cart, key]);
  const [member, setMember] = useState("");
  const [address, setAddress] = useState("");
  const [cat, setCat] = useState("");
  const [paying, setPaying] = useState<{ id: string; code: string; status: string; message: string } | null>(null);
  const { run, busy } = useAction();
  const items = (listings.rows as unknown as Listing[]).filter((l) => !cat || l.category === cat);
  const lines = Object.entries(cart).map(([id, qty]) => ({ l: (listings.rows as unknown as Listing[]).find((x) => x.id === id), qty })).filter((x) => x.l);
  const subtotal = dec.sum(lines, (x) => dec.mul(x.l!.price, String(x.qty)));
  const setQty = (id: string, q: number, max: number) => setCart((c) => { const next = { ...c }; if (q <= 0) delete next[id]; else next[id] = Math.min(q, max); return next; });
  const checkout = () => void run(async () => {
    const order = await api.post<Row>(entityDef("shop.order").path, { member, channel: "web", lines: lines.map((x) => ({ listing: x.l!.id, qty: x.qty, price: x.l!.price })), shipping_fee: dec.gte(subtotal, "99") ? "0" : "10", address });
    const pay = await api.post<{ status: string; message: string; txn_id: string }>(`/shop/orders/${order.id}/pay`);
    setPaying({ id: order.id, code: String(order.code), status: "pending", message: pay.message });
    setCart({});
    // Poll the order until the signed sandbox callback is processed (server-side verification decides the state).
    for (let i = 0; i < 10; i++) {
      await new Promise((r) => setTimeout(r, 800));
      const o = await api.get<Row>(`${entityDef("shop.order").path}/${order.id}`);
      if (o.state !== "pending_payment") { setPaying({ id: order.id, code: String(order.code), status: o.state, message: o.state === "paid" ? "支付回调验签通过，订单已支付（重复回调已去重）" : `订单状态：${o.state}` }); orders.reload(); listings.reload(); return o; }
    }
    setPaying((p) => p && { ...p, status: "unknown", message: "未在预期时间内收到支付结果，请稍后在订单中核对，不要重复支付" });
    return order;
  }, { pending: "正在下单并发起支付" });
  if (!listings.allowed) return <div className="page"><Denied message="需要商品查看权限" /></div>;
  const cats = [...new Set((listings.rows as unknown as Listing[]).map((l) => l.category).filter(Boolean))] as string[];
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>商城前台 / 购物车</h1><div className="sub">代客下单：价格以商品当前售价为准并由服务端复核；支付走沙箱支付网关，订单状态只由验签通过的回调改变，重复回调去重</div></div><SimTag label="沙箱支付" /></div>
      <div className="grid" style={{ gridTemplateColumns: "minmax(0,1fr) 340px", alignItems: "start" }}>
        <div className="col gap-3">
          <div className="chips"><button className={`chip${!cat ? " on" : ""}`} onClick={() => setCat("")}>全部</button>{cats.map((c) => <button key={c} className={`chip${cat === c ? " on" : ""}`} onClick={() => setCat(c)}>{c}</button>)}</div>
          <Load q={listings} empty={(d) => !d.items.length}>{() => <div className="grid g3">{items.map((l) => { const inCart = cart[l.id] ?? 0; const max = Math.floor(n(l.sellable)); return <div key={l.id} className="card pad col gap-2"><div style={{ height: 90, borderRadius: 8, background: "linear-gradient(135deg, var(--primary-soft), var(--surface-2))", display: "grid", placeItems: "center" }}><ShoppingCart size={28} color="var(--primary)" /></div><b className="small">{l.title}</b><div className="row between"><span style={{ color: "var(--danger)", fontWeight: 700 }}>{fmtMoney(l.price)}</span><span className="xs muted">可售 {max} · 已售 {l.sold ?? 0}</span></div>{max <= 0 ? <Tag tone="muted">缺货</Tag> : inCart ? <div className="row"><Button size="sm" icon={<Minus size={12} />} aria-label="减少" onClick={() => setQty(l.id, inCart - 1, max)} /><b>{inCart}</b><Button size="sm" icon={<Plus size={12} />} aria-label="增加" disabled={inCart >= max} onClick={() => setQty(l.id, inCart + 1, max)} /></div> : <Button size="sm" kind="primary" onClick={() => setQty(l.id, 1, max)}>加入购物车</Button>}</div>; })}</div>}</Load>
        </div>
        <div className="col gap-3" style={{ position: "sticky", top: 70 }}>
          <div className="card"><div className="hd"><h3>购物车</h3><span className="small muted">{lines.length} 件商品</span></div><div className="bd col gap-3">
            {!lines.length ? <span className="small muted">购物车是空的</span> : lines.map((x) => <div key={x.l!.id} className="row between small"><span className="truncate">{x.l!.title} × {x.qty}</span><span>{fmtMoney(dec.mul(x.l!.price, String(x.qty)))}</span></div>)}
            <div className="row between"><span className="small">商品金额</span><b>{fmtMoney(subtotal)}</b></div><div className="row between xs muted"><span>运费（满 99 包邮）</span><span>{dec.gte(subtotal, "99") || !lines.length ? "¥0.00" : "¥10.00"}</span></div>
            <div className="field"><label>会员 *</label><select className="select" value={member} onChange={(e) => setMember(e.target.value)}><option value="">选择会员</option>{members.rows.map((m) => <option key={m.id} value={m.id}>{String(m.name)}（{String(m.level ?? "")}）</option>)}</select></div>
            <div className="field"><label>收货地址 *</label><input className="input" value={address} onChange={(e) => setAddress(e.target.value)} /></div>
            <Button kind="primary" loading={busy} disabled={!lines.length || !member || !address.trim() || !can("shop.order:create")} title={can("shop.order:create") ? undefined : "需要商城订单新建权限"} onClick={checkout}>提交订单并支付</Button>
          </div></div>
          {paying && <div className={`callout ${paying.status === "paid" ? "ok" : paying.status === "unknown" ? "warn" : "info"} small`}>{paying.status === "paid" ? <CheckCircle2 size={14} /> : <Radio size={14} />}<div>订单 <a href={recordHref("shop.order", paying.id)}>{paying.code}</a>：{paying.message}</div></div>}
          <div className="card"><div className="hd"><h3>最近订单</h3></div>{!orders.allowed ? <div className="bd small muted">无权查看</div> : <Load q={orders} rows={3} empty={(d) => !d.items.length}>{(d) => <table className="table compact"><tbody>{d.items.slice(0, 6).map((o) => <tr key={o.id} className="clickable" onClick={() => navigate(recordHref("shop.order", o.id))}><td className="mono xs">{String(o.code)}</td><td className="num small">{fmtMoney(o.total)}</td><td><Tag plain tone="outline">{entityDef("shop.order").lifecycle?.states[o.state]?.label ?? o.state}</Tag></td></tr>)}</tbody></table>}</Load>}</div>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- intelligent office hub
export function OfficeHubPage() {
  const { can } = useSession();
  const org = useOrg();
  const inbox = useApi<{ tasks: Array<{ id: string; node_name: string; record_title: string; entity: string; record_id: string; entity_name: string; overdue: boolean; due_at: string | null }> }>("/inbox");
  const stock = useApi<Array<{ item: string; item_title: string; available: string; safety_stock: string }>>(can("erp.stock:read") ? "/inventory/stock" : null);
  const ar = useRows("fin.ar_invoice");
  const contracts = useRows("crm.contract", { state: ["approved", "signed"] });
  const customers = useRows("mdm.customer");
  const followups = useRows("crm.followup", { sort: "date", order: "desc" });
  const tickets = useRows("svc.ticket");
  const projects = useRows("pm.project");
  const [fill, setFill] = useState("");
  const [draft, setDraft] = useState<{ entity: string; values: Record<string, unknown>; evidence: string[] } | null>(null);
  const t = today();
  const warnings: Array<{ tone: "danger" | "warning"; text: string; href?: string; why: string }> = [];
  const lowItems = new Map<string, { title: string; avail: string; safety: string }>();
  for (const r of stock.data ?? []) { const cur = lowItems.get(r.item) ?? { title: r.item_title, avail: "0", safety: r.safety_stock || "0" }; cur.avail = dec.add(cur.avail, r.available); lowItems.set(r.item, cur); }
  for (const [id, v] of lowItems) if (dec.lt(v.avail, v.safety)) warnings.push({ tone: "warning", text: `${v.title} 可用 ${v.avail} 低于安全库存 ${v.safety}`, href: "#/m/erp/erp.stock", why: `规则：可用合计 < 安全库存（物料 ${id}）` });
  for (const r of ar.rows) if (String(r.due_date ?? "9999") < t && n(r.open_amount) > 0) warnings.push({ tone: "danger", text: `应收 ${r.code} 逾期未收 ${fmtMoney(r.open_amount)}（${r._titles?.customer ?? ""}）`, href: recordHref("fin.ar_invoice", r.id), why: "规则：到期日 < 今天 且 未收金额 > 0" });
  for (const r of tickets.rows) if (r.sla_due && String(r.sla_due) < new Date().toISOString() && !["resolved", "settled", "closed", "cancelled"].includes(r.state)) warnings.push({ tone: "danger", text: `服务工单 ${r.code} 已超 SLA`, href: recordHref("svc.ticket", r.id), why: "规则：当前时间 > SLA 截止 且 未解决" });
  for (const r of projects.rows) if (r.health === "red" || n(r.cost_ratio) > 90) warnings.push({ tone: "warning", text: `项目 ${r.name} ${r.health === "red" ? "健康度为风险" : `预算消耗 ${n(r.cost_ratio)}%`}`, href: recordHref("pm.project", r.id), why: "规则：健康度=红 或 预算消耗 > 90%" });
  const reminders = [
    ...(inbox.data?.tasks ?? []).filter((x) => x.overdue || (x.due_at && x.due_at.slice(0, 10) <= addDays(t, 1))).map((x) => ({ text: `${x.overdue ? "已超时" : "即将到期"}：${x.entity_name} ${x.record_title} · ${x.node_name}`, href: recordHref(x.entity, x.record_id) })),
    ...contracts.rows.filter((c) => c.end_date && String(c.end_date) <= addDays(t, 60) && String(c.end_date) >= t).map((c) => ({ text: `合同 ${c.code} 将于 ${c.end_date} 到期`, href: recordHref("crm.contract", c.id) })),
  ];
  const lastFollow = new Map<string, string>(); for (const f of followups.rows) { const k = String(f.customer); if (!lastFollow.has(k)) lastFollow.set(k, String(f.date ?? "")); }
  const recs = customers.rows.filter((c) => ["A", "B"].includes(String(c.level))).map((c) => ({ c, last: lastFollow.get(c.id) })).filter((x) => !x.last || x.last.slice(0, 10) < addDays(t, -30)).slice(0, 6);
  // Rule-based extraction for form filling: dates, leave type, amounts. Output is a draft the user reviews.
  const extract = () => {
    const ev: string[] = [];
    const dates = [...fill.matchAll(/(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})日?/g)].map((m) => `${m[1]}-${m[2].padStart(2, "0")}-${m[3].padStart(2, "0")}`);
    const amount = fill.match(/(\d+(?:\.\d{1,2})?)\s*(元|块|RMB)/);
    if (/请假|休假|年假|病假|事假|调休/.test(fill)) {
      const type = /年假/.test(fill) ? "annual" : /病假/.test(fill) ? "sick" : /调休/.test(fill) ? "comp" : "personal";
      ev.push(`识别为请假（关键词）`, dates.length ? `日期：${dates.join(" ~ ")}` : "未识别到日期");
      setDraft({ entity: "hr.leave", values: { type, start: dates[0], end: dates[1] ?? dates[0], reason: fill.slice(0, 200) }, evidence: ev });
    } else if (amount || /报销|差旅|发票/.test(fill)) {
      ev.push("识别为费用报销（金额/关键词）", amount ? `金额：${amount[1]}` : "未识别到金额");
      setDraft({ entity: "fin.expense", values: { title: fill.slice(0, 30), date: dates[0] ?? t, lines: amount ? [{ category: /差旅|出差|机票|酒店/.test(fill) ? "travel" : "other", amount: amount[1], description: fill.slice(0, 60) }] : [] }, evidence: ev });
    } else { setDraft(null); toast("warning", "未能识别单据类型", "请包含“请假/报销”等关键词，或直接新建单据"); }
  };
  const [formFor, setFormFor] = useState<typeof draft>(null);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>智能办公中心</h1><div className="sub">预警与提醒基于明确规则（每条都显示触发规则）；推荐为统计规则，不是学习模型；智能填单只生成草稿，需你核对后保存</div></div><Button kind="ai" icon={<Sparkles size={14} />} onClick={() => navigate("#/m/ai/ai.chat")}>打开 AI 助手</Button></div>
      <div className="grid g2">
        <div className="card"><div className="hd"><h3><AlertTriangle size={14} /> 智能预警（{warnings.length}）</h3></div>{warnings.length ? <div className="col" style={{ padding: 8, gap: 4, maxHeight: 360, overflow: "auto" }}>{warnings.slice(0, 20).map((w, i) => <a key={i} href={w.href} className="panel row" style={{ gap: 8 }}><Tag tone={w.tone}>{w.tone === "danger" ? "高" : "中"}</Tag><div className="grow"><div className="small">{w.text}</div><div className="xs muted">{w.why}</div></div></a>)}</div> : <Empty title="暂无预警">预警仅覆盖你有权查看的数据。</Empty>}</div>
        <div className="card"><div className="hd"><h3><Bell size={14} /> 智能提醒（{reminders.length}）</h3></div>{reminders.length ? <div className="col" style={{ padding: 8, gap: 4 }}>{reminders.slice(0, 12).map((r, i) => <a key={i} href={r.href} className="panel small">{r.text}</a>)}</div> : <Empty title="没有临近到期的事项" />}</div>
        <div className="card"><div className="hd"><h3><Wand2 size={14} /> 智能填单</h3><Tag tone="sim">规则抽取</Tag></div><div className="bd col gap-3"><textarea className="textarea" rows={3} placeholder="例：下周 2026-11-20 到 2026-11-21 请事假，家里有事 / 上海出差酒店 860 元 2026-11-05" value={fill} onChange={(e) => setFill(e.target.value)} /><div className="row"><Button disabled={!fill.trim()} onClick={extract}>识别</Button>{draft && <Button kind="primary" disabled={!can(`${draft.entity}:create`)} onClick={() => setFormFor(draft)}>在表单中核对（{maybeEntity(draft.entity)?.name}）</Button>}</div>{draft && <div className="panel xs">{draft.evidence.map((e, i) => <div key={i}>· {e}</div>)}<pre className="code xs">{JSON.stringify(draft.values, null, 1)}</pre></div>}</div></div>
        <div className="card"><div className="hd"><h3><Lightbulb size={14} /> 智能推荐：需要跟进的重点客户</h3></div>{!customers.allowed ? <div className="bd small muted">无客户查看权限</div> : recs.length ? <table className="table compact"><tbody>{recs.map(({ c, last }) => <tr key={c.id} className="clickable" onClick={() => navigate(recordHref("mdm.customer", c.id))}><td className="small">{String(c.name)}</td><td><Tag plain tone="outline">{String(c.level)}</Tag></td><td className="xs muted">{last ? `上次跟进 ${last.slice(0, 10)}` : "无跟进记录"}</td><td className="xs">{userName(org, c.sales_owner)}</td></tr>)}</tbody></table> : <Empty title="重点客户近 30 天均已跟进" />}<div className="xs muted" style={{ padding: "0 16px 12px" }}>规则：客户等级 A/B 且 30 天内无跟进记录</div></div>
        <div className="card"><div className="hd"><h3><ClipboardList size={14} /> 智能审批</h3></div><div className="bd col gap-2">{(inbox.data?.tasks ?? []).slice(0, 6).map((x) => <a key={x.id} href={recordHref(x.entity, x.record_id)} className="panel small row between"><span>{x.entity_name} · {x.record_title}</span><span className="xs muted">{x.node_name}{x.overdue && <Tag tone="danger" plain>超时</Tag>}</span></a>)}{!inbox.data?.tasks.length && <span className="small muted">没有待审批事项</span>}<span className="xs muted">流程中的 AI 节点只输出风险提示与依据，审批决定始终由人做出并记录。</span></div></div>
        <div className="card"><div className="hd"><h3>智能报表与分析</h3></div><div className="bd row wrap">{[["销售分析", "#/m/crm/crm.analytics"], ["服务分析", "#/m/svc/svc.analysis"], ["项目报表", "#/m/pm/pm.report"], ["账簿与报表", "#/m/fin/fin.ledger"], ["生产监控", "#/m/mes/mes.monitor"], ["报表设计器", "#/m/studio/studio.layout"]].map(([l, h]) => <Button key={h} size="sm" onClick={() => navigate(h)}>{l}</Button>)}<span className="xs muted">自然语言生成报表依赖真实大模型（外部依赖）；当前通过 AI 助手的分析工具提供预置分析。</span></div></div>
      </div>
      {formFor && <FormModal def={entityDef(formFor.entity)} initial={formFor.values} onClose={() => setFormFor(null)} onSaved={(r) => { setFormFor(null); setDraft(null); setFill(""); toast("success", "草稿已保存，请在单据中提交"); navigate(recordHref(formFor.entity, r.id)); }} />}
    </div>
  );
}

// ---------------------------------------------------------------- mobile workspace
export function MobilePage() {
  const narrow = typeof window !== "undefined" && window.matchMedia("(max-width: 767px)").matches;
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      {!narrow && <div className="page-head"><div><h1>移动工作台</h1><div className="sub">在手机浏览器中直接全屏显示；桌面端以手机外框预览。审批、签到、通讯录、日程、CRM 跟进、库存查询均调用同一套接口和权限。</div></div><SimTag label="定位/离线为浏览器能力" /></div>}
      {narrow ? <MobileApp framed={false} /> : <div className="row" style={{ justifyContent: "center" }}><div className="device-frame phone"><div className="notch" /><div style={{ height: "100%", overflow: "auto", paddingTop: 18 }}><MobileApp framed /></div></div></div>}
    </div>
  );
}

function MobileApp({ framed }: { framed: boolean }) {
  const { me } = useSession();
  const [tab, setTab] = useState<"home" | "approve" | "contacts" | "crm" | "stock">("home");
  const client = useClient();
  return (
    <div className="col" style={{ minHeight: "100%", gap: 0 }}>
      <div style={{ padding: "10px 14px", background: "var(--primary)", color: "#fff" }}><div className="row between"><b>{me?.user.name}</b><span className="xs">{client.forceOffline || (typeof navigator !== "undefined" && !navigator.onLine) ? <><WifiOff size={12} /> 离线</> : <><Wifi size={12} /> 在线</>}</span></div><div className="xs" style={{ opacity: 0.85 }}>{me?.context.company?.short} · {me?.context.dept?.name}</div></div>
      <div className="grow" style={{ padding: 12, order: 2 }}>
        {tab === "home" && <MobileHome go={setTab} />}
        {tab === "approve" && <MobileApprovals />}
        {tab === "contacts" && <MobileContacts />}
        {tab === "crm" && <MobileCrm />}
        {tab === "stock" && <MobileStock />}
      </div>
      <nav className="row" style={{ position: "sticky", ...(framed ? { bottom: 0, borderTop: "1px solid var(--line)" } : { top: 0, borderBottom: "1px solid var(--line)", zIndex: 5 }), order: framed ? 3 : 1, background: "var(--surface)", justifyContent: "space-around", padding: "6px 0" }} aria-label="移动工作台导航">{([["home", "工作台"], ["approve", "审批"], ["contacts", "通讯录"], ["crm", "客户"], ["stock", "库存"]] as const).map(([k, l]) => <button key={k} className="btn ghost sm" aria-current={tab === k} style={{ color: tab === k ? "var(--primary)" : undefined, fontWeight: tab === k ? 600 : 400 }} onClick={() => setTab(k)}>{l}</button>)}</nav>
    </div>
  );
}

function MobileHome({ go }: { go: (t: "approve" | "crm" | "stock") => void }) {
  const inbox = useApi<{ tasks: unknown[] }>("/inbox");
  const events = useRows("oa.event", { "f.start__gte": today(), sort: "start", order: "asc" });
  const notices = useRows("oa.notice", { sort: "created_at", order: "desc" });
  const [geo, setGeo] = useState<{ lat: number; lng: number; acc: number } | null>(null);
  const [locating, setLocating] = useState(false);
  const { run, busy } = useAction();
  const { can, me } = useSession();
  const OFFICE = { lat: 31.2304, lng: 121.4737 }; // demo office coordinate (Shanghai HQ); real geofence comes from company config
  const dist = geo ? Math.round(haversine(geo, OFFICE)) : null;
  const locate = () => { if (!("geolocation" in navigator)) { toast("error", "此设备不支持定位"); return; } setLocating(true); navigator.geolocation.getCurrentPosition((p) => { setGeo({ lat: p.coords.latitude, lng: p.coords.longitude, acc: Math.round(p.coords.accuracy) }); setLocating(false); }, (e) => { setLocating(false); toast("error", "定位失败", e.code === 1 ? "已拒绝定位权限，可在浏览器设置中开启" : e.message); }, { enableHighAccuracy: true, timeout: 10000 }); };
  const checkIn = () => void run(() => api.post(entityDef("hr.attendance").path, { user: me?.user.id, date: today(), check_in: new Date().toTimeString().slice(0, 5), source: "mobile", geo: geo ? `${geo.lat.toFixed(6)},${geo.lng.toFixed(6)}` : null, distance_m: dist }, { queueOffline: "移动签到" }), { success: "签到成功" }).catch(() => undefined);
  return (
    <div className="col gap-3">
      <div className="card pad col gap-2"><b className="small"><MapPin size={13} /> 移动签到</b>{geo ? <span className="xs">当前位置 {geo.lat.toFixed(4)}, {geo.lng.toFixed(4)}（精度 {geo.acc}m）· 距办公点 {dist! > 1000 ? `${(dist! / 1000).toFixed(1)} km` : `${dist} m`}</span> : <span className="xs muted">签到前先获取定位；范围外签到会被标记为“范围外”</span>}<div className="row"><Button size="sm" loading={locating} onClick={locate}>获取定位</Button><Button size="sm" kind="primary" loading={busy} disabled={!can("hr.attendance:create")} onClick={checkIn}>签到</Button></div></div>
      <div className="grid g2" style={{ gap: 8 }}><button className="card pad col" onClick={() => go("approve")}><span className="xs muted">待我审批</span><b style={{ fontSize: 22 }}>{inbox.data?.tasks.length ?? "…"}</b></button><button className="card pad col" onClick={() => go("crm")}><span className="xs muted">客户跟进</span><b style={{ fontSize: 22 }}>+</b></button></div>
      <div className="card"><div className="hd"><h3>今日及以后日程</h3></div>{!events.allowed ? <div className="bd xs muted">无权查看</div> : <Load q={events} rows={2} empty={(d) => !d.items.length}>{(d) => <div className="col" style={{ padding: 8, gap: 4 }}>{d.items.slice(0, 4).map((e) => <div key={e.id} className="panel xs"><b>{String(e.title)}</b><div className="muted">{fmtDate(e.start, true)} · {String(e.location ?? "")}</div></div>)}</div>}</Load>}</div>
      <div className="card"><div className="hd"><h3>公告</h3></div>{!notices.allowed ? <div className="bd xs muted">无权查看</div> : <Load q={notices} rows={2} empty={(d) => !d.items.length}>{(d) => <div className="col" style={{ padding: 8, gap: 4 }}>{d.items.slice(0, 3).map((x) => <a key={x.id} href={recordHref("oa.notice", x.id)} className="panel xs">{x.pinned ? "📌 " : ""}{String(x.title)}</a>)}</div>}</Load>}</div>
    </div>
  );
}
function haversine(a: { lat: number; lng: number }, b: { lat: number; lng: number }) { const R = 6371000; const r = (x: number) => (x * Math.PI) / 180; const dLat = r(b.lat - a.lat); const dLng = r(b.lng - a.lng); const h = Math.sin(dLat / 2) ** 2 + Math.cos(r(a.lat)) * Math.cos(r(b.lat)) * Math.sin(dLng / 2) ** 2; return 2 * R * Math.asin(Math.sqrt(h)); }

function MobileApprovals() {
  const q = useApi<{ tasks: Array<{ id: string; node_name: string; record_title: string; entity_name: string; entity: string; record_id: string; overdue: boolean }> }>("/inbox");
  const [deciding, setDeciding] = useState<{ id: string; decision: "approve" | "reject" } | null>(null);
  const { run } = useAction();
  return (
    <div className="col gap-2"><b className="small">待我审批</b><Load q={q} empty={(d) => !d.tasks.length}>{(d) => <>{d.tasks.map((t) => <div key={t.id} className="card pad col gap-2"><a href={recordHref(t.entity, t.record_id)} className="small"><b>{t.entity_name}</b> · {t.record_title}</a><span className="xs muted">{t.node_name}{t.overdue && <Tag tone="danger" plain>超时</Tag>}</span><div className="row"><Button size="sm" kind="primary" onClick={() => setDeciding({ id: t.id, decision: "approve" })}>同意</Button><Button size="sm" kind="danger" onClick={() => setDeciding({ id: t.id, decision: "reject" })}>驳回</Button></div></div>)}</>}</Load>
      {deciding && <Confirm title={deciding.decision === "approve" ? "同意" : "驳回"} reason={deciding.decision === "reject"} danger={deciding.decision === "reject"} message="审批不进入离线队列，需在线提交。" onClose={() => setDeciding(null)} onConfirm={(comment) => run(() => api.post(`/workflow/tasks/${deciding.id}/decision`, { decision: deciding.decision, comment }), { success: "已处理" }).then(q.reload)} />}
    </div>
  );
}

function MobileContacts() {
  const org = useOrg();
  const [q, setQ] = useState("");
  if (!org) return <Skeleton />;
  const users = org.users.filter((u) => !q || u.name.includes(q) || (u.title ?? "").includes(q)).slice(0, 40);
  return <div className="col gap-2"><input className="input" placeholder="搜索同事" value={q} onChange={(e) => setQ(e.target.value)} />{users.map((u) => <div key={u.id} className="panel row" style={{ gap: 8 }}><div className="avatar" style={{ background: u.color }}>{u.name.slice(-2)}</div><div className="grow"><div className="small">{u.name}</div><div className="xs muted">{u.title}</div></div>{(u as { phone?: string }).phone && <a className="xs" href={`tel:${(u as { phone?: string }).phone}`}>{(u as { phone?: string }).phone}</a>}</div>)}<span className="xs muted">手机号按你的字段权限脱敏。</span></div>;
}

function MobileCrm() {
  const customers = useRows("mdm.customer");
  const [cust, setCust] = useState("");
  const [content, setContent] = useState("");
  const { run, busy } = useAction();
  const { can } = useSession();
  if (!customers.allowed) return <Denied />;
  const save = () => void run(() => api.post(entityDef("crm.followup").path, { subject: `移动跟进 ${today()}`, customer: cust, method: "visit", date: new Date().toISOString(), content }, { queueOffline: "客户跟进" }), { success: "已记录跟进" }).then(() => { setContent(""); }).catch(() => undefined);
  return <div className="col gap-2"><b className="small">记录客户跟进</b><select className="select" value={cust} onChange={(e) => setCust(e.target.value)}><option value="">选择客户</option>{customers.rows.map((c) => <option key={c.id} value={c.id}>{String(c.name)}</option>)}</select><textarea className="textarea" rows={4} placeholder="拜访内容、客户需求、下一步" value={content} onChange={(e) => setContent(e.target.value)} /><Button kind="primary" loading={busy} disabled={!cust || !content.trim() || !can("crm.followup:create")} onClick={save}>保存（离线时排队）</Button><span className="xs muted">离线保存的跟进会在联网后按同一幂等键提交，不会重复。</span></div>;
}

function MobileStock() {
  const { can } = useSession();
  const [code, setCode] = useState("");
  const q = useApi<Array<{ key: string; item_title: string; warehouse_title: string; lot: string; available: string; reserved: string }>>(can("erp.stock:read") ? "/inventory/stock" : null);
  if (!can("erp.stock:read")) return <Denied message="需要库存查看权限" />;
  const rows = (q.data ?? []).filter((r) => !code || `${r.item_title}${r.lot}`.toLowerCase().includes(code.toLowerCase()));
  return <div className="col gap-2"><div className="row"><input className="input grow" placeholder="扫码或输入物料/批次" value={code} onChange={(e) => setCode(e.target.value)} /><Button size="sm" icon={<QrCode size={14} />} onClick={() => navigate("#/m/device/device.center")} aria-label="扫码" /></div><Load q={q}>{() => <>{rows.slice(0, 20).map((r) => <div key={r.key} className="panel xs"><b>{r.item_title}</b><div className="row between"><span className="muted">{r.warehouse_title} · {r.lot}</span><span>可用 <b>{r.available}</b> / 预留 {r.reserved}</span></div></div>)}</>}</Load></div>;
}

// ---------------------------------------------------------------- device capability center
export function DevicePage() {
  const [tab, setTab] = useState<"layout" | "scan" | "geo" | "multi" | "offline" | "app">("layout");
  const [w, setW] = useState(typeof window !== "undefined" ? window.innerWidth : 1280);
  useEffect(() => { const f = () => setW(window.innerWidth); window.addEventListener("resize", f); return () => window.removeEventListener("resize", f); }, []);
  const tier = w >= 1280 ? "桌面（≥1280）" : w >= 768 ? "平板（768–1279）" : "手机（<768）";
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>终端能力中心</h1><div className="sub">如实标注每项能力的实现方式：浏览器原生能力已实现；小程序、原生 APP、系统级推送、地图底图依赖外部账号/证书/服务，未在本交付中实现</div></div><Tag tone="info">当前布局：{tier} · {w}px</Tag></div>
      <div className="card">
        <Tabs value={tab} onChange={setTab} items={[{ id: "layout", label: "响应式与平板" }, { id: "scan", label: "扫码与条码" }, { id: "geo", label: "定位" }, { id: "multi", label: "多屏互动" }, { id: "offline", label: "离线与推送" }, { id: "app", label: "APP / 小程序" }]} />
        <div className="bd">
          {tab === "layout" && <div className="col gap-3"><p className="small">三档断点：桌面 ≥1280（侧边导航展开）、平板 768–1279（导航折叠、两栏变一栏）、手机 &lt;768（底部导航、表格转卡片、触控目标 ≥ 40px）。下方以真实页面在不同宽度下预览（同源 iframe，共享当前登录身份）。</p><div className="row wrap" style={{ alignItems: "flex-start", gap: 24 }}><div className="device-frame phone" style={{ transform: "scale(.8)", transformOrigin: "top left", marginRight: -75, marginBottom: -144 }}><div className="notch" /><iframe title="手机预览" src="platform.html#/inbox" style={{ width: "100%", height: "100%", border: 0 }} /></div><div className="device-frame tablet" style={{ transform: "scale(.8)", transformOrigin: "top left", marginBottom: -112 }}><iframe title="平板预览" src="platform.html#/" style={{ width: "100%", height: "100%", border: 0 }} /></div></div></div>}
          {tab === "scan" && <ScanPanel />}
          {tab === "geo" && <GeoPanel />}
          {tab === "multi" && <MultiScreen />}
          {tab === "offline" && <OfflinePanel />}
          {tab === "app" && <div className="grid g2"><div className="panel col gap-2"><b className="small">PWA（已实现）</b><span className="small">提供 Web App Manifest，可在支持的浏览器中“安装到桌面/主屏幕”，独立窗口运行。</span><InstallButton /></div><div className="panel col gap-2"><b className="small">原生 APP（未实现 · 外部依赖）</b><span className="small">需要原生/跨端工程、签名证书、应用商店账号与发布审核。接口与权限模型可直接复用本平台契约。</span></div><div className="panel col gap-2"><b className="small">微信/钉钉小程序（未实现 · 外部依赖）</b><span className="small">需要小程序主体账号、域名备案与白名单、平台审核；登录需对接对应平台身份并映射到平台用户。</span></div><div className="panel col gap-2"><b className="small">系统级推送（未实现 · 外部依赖）</b><span className="small">APNs/FCM/厂商通道需要证书与设备令牌注册服务；当前提供站内通知与浏览器通知。</span></div></div>}
        </div>
      </div>
    </div>
  );
}

function InstallButton() {
  const [evt, setEvt] = useState<Event & { prompt?: () => Promise<void> } | null>(null);
  useEffect(() => { const f = (e: Event) => { e.preventDefault(); setEvt(e); }; window.addEventListener("beforeinstallprompt", f); return () => window.removeEventListener("beforeinstallprompt", f); }, []);
  const standalone = typeof window !== "undefined" && window.matchMedia("(display-mode: standalone)").matches;
  return standalone ? <Tag tone="success">已作为应用运行</Tag> : evt ? <Button size="sm" onClick={() => void evt.prompt?.()}>安装到设备</Button> : <span className="xs muted">浏览器尚未提供安装入口（需 HTTPS 或 localhost，且满足 PWA 条件）。</span>;
}

function ScanPanel() {
  const video = useRef<HTMLVideoElement>(null);
  const [supported] = useState(() => typeof window !== "undefined" && "BarcodeDetector" in window);
  const [result, setResult] = useState("");
  const [scanning, setScanning] = useState(false);
  const [gen, setGen] = useState("ITM-000123");
  const stream = useRef<MediaStream | null>(null);
  const stop = () => { stream.current?.getTracks().forEach((t) => t.stop()); stream.current = null; setScanning(false); };
  useEffect(() => stop, []);
  const start = async () => {
    try {
      stream.current = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
      if (video.current) { video.current.srcObject = stream.current; await video.current.play(); }
      setScanning(true);
      const Detector = (window as unknown as { BarcodeDetector: new (o: unknown) => { detect: (v: HTMLVideoElement) => Promise<Array<{ rawValue: string }>> } }).BarcodeDetector;
      const det = new Detector({ formats: ["qr_code", "code_128", "ean_13"] });
      const loop = async () => { if (!stream.current || !video.current) return; try { const r = await det.detect(video.current); if (r[0]) { setResult(r[0].rawValue); stop(); return; } } catch { /* frame not ready */ } requestAnimationFrame(() => void loop()); };
      void loop();
    } catch (e) { toast("error", "无法打开摄像头", (e as Error).message); stop(); }
  };
  return (
    <div className="grid g2">
      <div className="col gap-3"><b className="small"><Camera size={14} /> 摄像头扫码</b>{supported ? <><video ref={video} muted playsInline style={{ width: "100%", maxHeight: 260, background: "#000", borderRadius: 8, display: scanning ? "block" : "none" }} /><div className="row">{scanning ? <Button onClick={stop}>停止</Button> : <Button kind="primary" onClick={() => void start()}>开始扫码</Button>}</div></> : <div className="callout info small">当前浏览器不支持 BarcodeDetector（常见于桌面 Firefox/Safari）。可使用扫码枪：扫码枪作为键盘输入，聚焦下方输入框后扫描即可。</div>}<input className="input mono" placeholder="扫码结果 / 扫码枪输入" value={result} onChange={(e) => setResult(e.target.value)} />{result && <div className="row"><Button size="sm" onClick={() => navigate(`#/search?q=${encodeURIComponent(result)}`)}>全局搜索</Button><Button size="sm" onClick={() => navigate(`#/m/mes/mes.trace?lot=${encodeURIComponent(result)}`)}>批次追溯</Button></div>}</div>
      <div className="col gap-3"><b className="small">Code 128 条码生成（物料/批次标签）</b><input className="input mono" value={gen} onChange={(e) => setGen(e.target.value)} /><div className="panel" style={{ background: "#fff" }}><Barcode value={gen} /></div><span className="xs muted">打印模板设计器中的条码元素使用同一实现。</span></div>
    </div>
  );
}

function GeoPanel() {
  const [pos, setPos] = useState<GeolocationPosition | null>(null);
  const [err, setErr] = useState("");
  return <div className="col gap-3"><div className="row"><Button kind="primary" icon={<MapPin size={14} />} onClick={() => { setErr(""); navigator.geolocation?.getCurrentPosition(setPos, (e) => setErr(e.code === 1 ? "已拒绝定位权限" : e.message), { enableHighAccuracy: true, timeout: 10000 }); }}>获取当前位置</Button></div>{err && <span className="err small">{err}</span>}{pos && <div className="panel small">纬度 {pos.coords.latitude.toFixed(6)} · 经度 {pos.coords.longitude.toFixed(6)} · 精度 {Math.round(pos.coords.accuracy)} m · {new Date(pos.timestamp).toLocaleTimeString()}</div>}<p className="xs muted">定位用于移动签到（地理围栏距离判定）、外勤拜访签到、服务工单上门签到。地图底图（高德/百度）需要服务端代理的地图 Key，属外部依赖，未嵌入第三方地图。</p></div>;
}

function MultiScreen() {
  const [log, setLog] = useState<string[]>([]);
  const ch = useRef<BroadcastChannel | null>(null);
  useEffect(() => { if (typeof BroadcastChannel === "undefined") return; ch.current = new BroadcastChannel("hy-multiscreen"); ch.current.onmessage = (e) => { setLog((l) => [`${new Date().toLocaleTimeString()} 收到：${e.data.text}`, ...l].slice(0, 20)); if (e.data.route) navigate(e.data.route); }; return () => ch.current?.close(); }, []);
  const send = (text: string, route?: string) => { ch.current?.postMessage({ text, route }); setLog((l) => [`${new Date().toLocaleTimeString()} 已发送：${text}`, ...l].slice(0, 20)); };
  return <div className="grid g2"><div className="col gap-3"><span className="small">在另一个窗口打开大屏后，可从本窗口切换其显示内容（同一浏览器内通过 BroadcastChannel；跨设备投屏需后端 WebSocket 通道）。</span><div className="row wrap"><Button icon={<MonitorSmartphone size={14} />} onClick={() => window.open("platform.html#/m/ext/ext.screen", "hy-screen", "width=1280,height=760")}>打开大屏窗口</Button><Button onClick={() => send("切换到数据大屏", "#/m/ext/ext.screen")}>大屏：经营态势</Button><Button onClick={() => send("切换到生产监控", "#/m/mes/mes.monitor")}>大屏：生产监控</Button></div></div><div className="panel xs" style={{ minHeight: 160 }}>{log.length ? log.map((l, i) => <div key={i}>{l}</div>) : <span className="muted">暂无消息</span>}</div></div>;
}

function OfflinePanel() {
  const client = useClient();
  const [online, setOnline] = useState(typeof navigator === "undefined" || navigator.onLine);
  useEffect(() => { const on = () => setOnline(true); const off = () => setOnline(false); window.addEventListener("online", on); window.addEventListener("offline", off); return () => { window.removeEventListener("online", on); window.removeEventListener("offline", off); }; }, []);
  return <div className="col gap-3"><div className="row small">网络：{online ? <Tag tone="success">在线</Tag> : <Tag tone="warning">离线</Tag>} 模拟离线：{client.forceOffline ? <Tag tone="warning">开启</Tag> : <Tag tone="muted">关闭</Tag>} 待同步：<b>{api.queue().length}</b><Button size="sm" onClick={() => navigate("#/m/core/core.settings")}>管理离线队列</Button></div><p className="small">离线策略：查看类数据使用最近一次结果；签到、客户跟进、报工备注等低风险新增在离线时进入本地队列（含幂等键），恢复网络后按顺序提交；若服务端版本已变化则标记冲突，由用户决定。审批、付款、删除等高风险操作不允许离线排队。切换身份或退出时清除本地队列与缓存。</p><p className="xs muted">未实现：Service Worker 静态资源离线缓存（需与部署路径和缓存失效策略一起设计）。</p></div>;
}

