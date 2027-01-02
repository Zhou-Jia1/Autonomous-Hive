import { useState } from "react";
import { Building, Building2, ChevronDown, ChevronRight, KeyRound, Plus, ShieldAlert, Undo2, UserCog } from "lucide-react";
import { api } from "../../api/client.ts";
import { useAction, useApi } from "../../api/hooks.ts";
import { Avatar, Button, Confirm, Empty, ErrorState, fmtDate, Load, Modal, Skeleton, Tabs, Tag } from "../../ui/kit.tsx";
import { useSession } from "../../app/session.tsx";
import { ENTITIES, maybeEntity } from "../../core/registry.ts";
import { test } from "../../core/expr.ts";

interface OrgData {
  tenant: { name: string };
  companies: Array<{ id: string; name: string; short: string; code: string; kind: string; parent_id: string | null; region: string }>;
  departments: Array<{ id: string; name: string; code: string; company_id: string; parent_id: string | null; head_user_id: string | null; systems: string[]; kind: string }>;
  positions: Array<{ id: string; name: string; dept_id: string; company_id: string; grade: string; reports_to: string | null; roles: string[] }>;
  users: Array<{ id: string; name: string; title: string; color: string; status: string; email: string; employee_no: string; phone: string }>;
  assignments: Array<{ id: string; user_id: string; position_id: string; company_id: string; dept_id: string; kind: string; start: string; end: string | null; status: string; reason?: string }>;
  teams: Array<{ id: string; name: string; kind: string; lead_user_id: string; members: Array<{ user_id: string; role: string }>; company_ids: string[]; purpose: string; project_code?: string; valid_to?: string | null }>;
  bindings: Array<{ id: string; user_id: string; role_id: string; company_id: string | null; valid_from: string; valid_to: string | null; revoked_at: string | null; granted_by: string; reason?: string }>;
  delegations: Array<{ id: string; from_user_id: string; to_user_id: string; permissions: string[]; start: string; end: string; reason: string; revoked_at: string | null }>;
  history: Array<{ at: string; actor: string; change: string; detail: Record<string, unknown> }>;
}
interface RoleDef { id: string; name: string; description: string; inherits?: string[]; perms: string[]; scope: string; scopes?: Record<string, string>; fields?: Record<string, string>; systems: string[]; delegable?: boolean; privileged?: boolean; builtin?: boolean }
interface RolesData { roles: RoleDef[]; policies: Array<{ id: string; name: string; effect: string; applies: string[]; when: string; require?: string; message: string; enabled: boolean; version: number }>; sod: Array<{ id: string; name: string; a: string; b: string; severity: string; rationale: string }>; scopes: Record<string, string> }

const KIND: Record<string, [string, "info" | "warning" | "progress" | "neutral"]> = { primary: ["主岗", "neutral"], concurrent: ["兼岗", "info"], temporary: ["借调", "warning"], acting: ["代理", "progress"] };
const SYSTEMS: Array<[string, string]> = [["crm", "CRM"], ["shop", "商城"], ["erp", "ERP"], ["mes", "MES"], ["sched", "排班"], ["hr", "人力"], ["pm", "项目"], ["fin", "财务"], ["svc", "售后"], ["oa", "OA"], ["office", "智能办公"], ["mobile", "移动"], ["device", "多终端"], ["mdm", "主数据"], ["core", "基础"], ["iam", "权限"], ["lowcode", "低代码"], ["ext", "扩展"]];

export function OrgPage() {
  const q = useApi<OrgData>("/org");
  const { can } = useSession();
  const [tab, setTab] = useState<"tree" | "people" | "teams" | "history">("tree");
  const [sel, setSel] = useState<string | null>(null);
  const [adding, setAdding] = useState<null | "dept" | "assignment">(null);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>组织架构</h1><div className="sub">集团 / 子公司 / 分公司 / 部门 / 子部门 / 岗位与汇报线 / 项目组与跨职能组；一人多岗（主岗、兼岗、借调、代理），变更留痕</div></div>
        <div className="row">{can("iam.org:create") && <Button icon={<Plus size={14} />} onClick={() => setAdding("dept")}>新建部门</Button>}{can("iam.org:update") && <Button icon={<UserCog size={14} />} onClick={() => setAdding("assignment")}>新增兼岗/借调</Button>}</div></div>
      <Load q={q}>{(d) => (
        <>
          <div className="grid g4" style={{ marginBottom: 16 }}>
            <div className="card stat"><div className="label">公司</div><div className="value">{d.companies.length}</div><div className="delta muted">{d.companies.map((c) => ({ group: "集团", subsidiary: "子公司", branch: "分公司" }[c.kind])).join(" · ")}</div></div>
            <div className="card stat"><div className="label">部门</div><div className="value">{d.departments.length}</div><div className="delta muted">含子部门 {d.departments.filter((x) => x.parent_id).length}</div></div>
            <div className="card stat"><div className="label">岗位 / 人员</div><div className="value">{d.positions.length} / {d.users.filter((u) => u.status === "active").length}</div><div className="delta muted">离职 {d.users.filter((u) => u.status === "offboarded").length}</div></div>
            <div className="card stat"><div className="label">多岗任职</div><div className="value">{d.assignments.filter((a) => a.kind !== "primary" && a.status !== "ended").length}</div><div className="delta muted">兼岗/借调/代理</div></div>
          </div>
          <div className="card">
            <Tabs value={tab} onChange={setTab} items={[{ id: "tree", label: "组织树" }, { id: "people", label: "人员与任职", count: d.users.length }, { id: "teams", label: "项目组 / 跨职能组", count: d.teams.length }, { id: "history", label: "变更历史", count: d.history.length }]} />
            {tab === "tree" && <div className="grid" style={{ gridTemplateColumns: "minmax(0,1fr) minmax(0,1.2fr)", padding: 16 }}>
              <div className="col" style={{ gap: 2 }}>{d.companies.filter((c) => !c.parent_id).map((c) => <CompanyNode key={c.id} d={d} id={c.id} depth={0} sel={sel} onSel={setSel} />)}</div>
              <div>{sel ? <DeptDetail d={d} id={sel} /> : <Empty title="选择部门查看岗位、负责人与系统访问" />}</div>
            </div>}
            {tab === "people" && <PeopleTable d={d} onDone={q.reload} />}
            {tab === "teams" && <div className="grid g2" style={{ padding: 16 }}>{d.teams.map((t) => <div key={t.id} className="panel col gap-2"><div className="row between"><b>{t.name}</b><Tag tone={t.kind === "project" ? "progress" : "info"}>{t.kind === "project" ? "项目组" : "跨职能组"}</Tag></div><span className="small muted">{t.purpose}</span><span className="xs">跨公司：{t.company_ids.map((c) => d.companies.find((x) => x.id === c)?.short).join("、")}{t.project_code ? ` · 项目 ${t.project_code}` : ""}{t.valid_to ? ` · 至 ${t.valid_to}` : ""}</span><div className="chips">{t.members.map((m) => <span key={m.user_id} className="chip">{d.users.find((u) => u.id === m.user_id)?.name}<span className="n">{m.role}</span></span>)}</div><span className="xs muted">项目组成员可读取关联项目的记录（只读，按项目编号关联），不扩大其部门权限。</span></div>)}</div>}
            {tab === "history" && (d.history.length ? <table className="table compact"><thead><tr><th>时间</th><th>操作人</th><th>变更</th><th>详情</th></tr></thead><tbody>{d.history.map((h, i) => <tr key={i}><td className="small nowrap">{fmtDate(h.at, true)}</td><td>{d.users.find((u) => u.id === h.actor)?.name ?? h.actor}</td><td><Tag tone="outline" plain>{h.change}</Tag></td><td className="xs mono">{JSON.stringify(h.detail).slice(0, 200)}</td></tr>)}</tbody></table> : <Empty title="暂无变更">调动、借调、入离职与授权变更会在此保留历史。</Empty>)}
          </div>
          {adding === "dept" && <AddDept d={d} onClose={() => setAdding(null)} onDone={q.reload} />}
          {adding === "assignment" && <AddAssignment d={d} onClose={() => setAdding(null)} onDone={q.reload} />}
        </>
      )}</Load>
    </div>
  );
}

function CompanyNode({ d, id, depth, sel, onSel }: { d: OrgData; id: string; depth: number; sel: string | null; onSel: (id: string) => void }) {
  const [open, setOpen] = useState(true);
  const c = d.companies.find((x) => x.id === id)!;
  const depts = d.departments.filter((x) => x.company_id === id && !x.parent_id);
  const subs = d.companies.filter((x) => x.parent_id === id);
  return (
    <div style={{ marginLeft: depth * 14 }}>
      <button className="btn ghost" style={{ justifyContent: "flex-start", width: "100%" }} onClick={() => setOpen((o) => !o)}>{open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}<Building size={14} /><b>{c.name}</b><Tag tone="outline" plain>{{ group: "集团", subsidiary: "子公司", branch: "分公司" }[c.kind]}</Tag><span className="xs muted">{c.region}</span></button>
      {open && <>{depts.map((x) => <DeptNode key={x.id} d={d} id={x.id} depth={depth + 1} sel={sel} onSel={onSel} />)}{subs.map((s) => <CompanyNode key={s.id} d={d} id={s.id} depth={depth + 1} sel={sel} onSel={onSel} />)}</>}
    </div>
  );
}

function DeptNode({ d, id, depth, sel, onSel }: { d: OrgData; id: string; depth: number; sel: string | null; onSel: (id: string) => void }) {
  const dept = d.departments.find((x) => x.id === id)!;
  const kids = d.departments.filter((x) => x.parent_id === id);
  const count = d.assignments.filter((a) => a.dept_id === id && a.status !== "ended").length;
  return (
    <div style={{ marginLeft: depth * 14 }}>
      <button className="btn ghost" style={{ justifyContent: "flex-start", width: "100%", background: sel === id ? "var(--primary-soft)" : undefined }} onClick={() => onSel(id)}><Building2 size={13} />{dept.name}<span className="xs muted mono">{dept.code}</span><span className="pill">{count}</span></button>
      {kids.map((k) => <DeptNode key={k.id} d={d} id={k.id} depth={1} sel={sel} onSel={onSel} />)}
    </div>
  );
}

function DeptDetail({ d, id }: { d: OrgData; id: string }) {
  const dept = d.departments.find((x) => x.id === id)!;
  const positions = d.positions.filter((p) => p.dept_id === id);
  const name = (u: string | null) => d.users.find((x) => x.id === u)?.name ?? "—";
  return (
    <div className="col gap-3">
      <div className="row between"><h3>{dept.name} <span className="mono small muted">{dept.code}</span></h3><span className="small">负责人：<b>{name(dept.head_user_id)}</b></span></div>
      <div className="small">可进入系统：<span className="chips" style={{ display: "inline-flex" }}>{dept.systems.map((s) => <span key={s} className="pill">{SYSTEMS.find((x) => x[0] === s)?.[1] ?? s}</span>)}</span></div>
      <table className="table compact"><thead><tr><th>岗位</th><th>职级</th><th>汇报给</th><th>默认角色</th><th>任职人员</th></tr></thead><tbody>{positions.map((p) => <tr key={p.id}><td>{p.name}</td><td>{p.grade}</td><td className="small">{d.positions.find((x) => x.id === p.reports_to)?.name ?? "—"}</td><td className="xs">{p.roles.join("、")}</td><td>{d.assignments.filter((a) => a.position_id === p.id && a.status !== "ended").map((a) => <span key={a.id} className="row" style={{ gap: 4 }}>{name(a.user_id)}<Tag tone={KIND[a.kind][1]} plain>{KIND[a.kind][0]}{a.end ? ` 至 ${a.end}` : ""}</Tag></span>)}</td></tr>)}</tbody></table>
    </div>
  );
}

function PeopleTable({ d, onDone }: { d: OrgData; onDone: () => void }) {
  const [q, setQ] = useState("");
  const { can } = useSession();
  const { run } = useAction();
  const [ending, setEnding] = useState<string | null>(null);
  const rows = d.users.filter((u) => !q || u.name.includes(q) || u.title.includes(q));
  return (
    <>
      <div className="toolbar"><input className="input" style={{ maxWidth: 260 }} placeholder="搜索姓名或岗位" value={q} onChange={(e) => setQ(e.target.value)} /></div>
      <table className="table responsive"><thead><tr><th>人员</th><th>工号</th><th>任职（公司 · 部门 · 岗位）</th><th>直接授权</th><th>状态</th></tr></thead><tbody>{rows.map((u) => {
        const as = d.assignments.filter((a) => a.user_id === u.id);
        return <tr key={u.id}><td data-label="人员"><span className="row"><Avatar name={u.name} color={u.color} />{u.name}</span></td><td data-label="工号" className="mono xs">{u.employee_no}</td><td data-label="任职"><div className="col" style={{ gap: 2 }}>{as.map((a) => <span key={a.id} className="small row" style={{ gap: 6, opacity: a.status === "ended" ? 0.5 : 1 }}><Tag tone={KIND[a.kind][1]} plain>{KIND[a.kind][0]}</Tag>{d.companies.find((c) => c.id === a.company_id)?.short} · {d.departments.find((x) => x.id === a.dept_id)?.name} · {d.positions.find((p) => p.id === a.position_id)?.name}{a.end && <span className="xs muted">至 {a.end}</span>}{a.status === "ended" && <span className="xs muted">（已结束）</span>}{a.kind !== "primary" && a.status !== "ended" && can("iam.org:update") && <button className="btn ghost sm" onClick={() => setEnding(a.id)}>结束</button>}</span>)}</div></td><td data-label="授权" className="xs">{d.bindings.filter((b) => b.user_id === u.id).map((b) => <div key={b.id}>{b.role_id}{b.valid_to ? ` 至 ${b.valid_to}` : ""}{b.revoked_at ? "（已撤销）" : ""}</div>)}</td><td data-label="状态"><Tag tone={u.status === "active" ? "success" : "muted"}>{{ active: "在职", offboarded: "已离职", suspended: "停用", onboarding: "入职中" }[u.status]}</Tag></td></tr>;
      })}</tbody></table>
      {ending && <Confirm title="结束任职" reason message="结束后该岗位的角色立即失效；历史单据与审计保留。" onClose={() => setEnding(null)} onConfirm={(reason) => run(() => api.post(`/org/assignments/${ending}/end`, { reason }), { success: "已结束任职，权限已重新计算" }).then(onDone)} />}
    </>
  );
}

function AddDept({ d, onClose, onDone }: { d: OrgData; onClose: () => void; onDone: () => void }) {
  const [form, setForm] = useState({ name: "", code: "", company_id: d.companies[0].id, parent_id: "" });
  const { run, busy } = useAction();
  return <Modal title="新建部门" onClose={onClose} footer={<><Button onClick={onClose}>取消</Button><Button kind="primary" loading={busy} onClick={() => void run(() => api.post("/org/departments", { ...form, parent_id: form.parent_id || null }), { success: "已创建（默认仅开通自助类系统）" }).then(() => { onDone(); onClose(); })}>创建</Button></>}><div className="form-grid" style={{ gridTemplateColumns: "1fr 1fr" }}><div className="field"><label>名称</label><input className="input" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></div><div className="field"><label>编码</label><input className="input mono" value={form.code} onChange={(e) => setForm({ ...form, code: e.target.value.toUpperCase() })} /></div><div className="field"><label>所属公司</label><select className="select" value={form.company_id} onChange={(e) => setForm({ ...form, company_id: e.target.value, parent_id: "" })}>{d.companies.map((c) => <option key={c.id} value={c.id}>{c.short}</option>)}</select></div><div className="field"><label>上级部门</label><select className="select" value={form.parent_id} onChange={(e) => setForm({ ...form, parent_id: e.target.value })}><option value="">（一级部门）</option>{d.departments.filter((x) => x.company_id === form.company_id).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</select></div></div></Modal>;
}

function AddAssignment({ d, onClose, onDone }: { d: OrgData; onClose: () => void; onDone: () => void }) {
  const [form, setForm] = useState({ user_id: "", position_id: "", kind: "concurrent", start: new Date().toISOString().slice(0, 10), end: "", reason: "" });
  const { run, busy } = useAction();
  return <Modal title="新增兼岗 / 借调 / 代理" onClose={onClose} footer={<><Button onClick={onClose}>取消</Button><Button kind="primary" loading={busy} onClick={() => void run(() => api.post<{ warnings: Array<{ name: string }> }>("/org/assignments", { ...form, end: form.end || null }), { success: (r) => `已生效${r.warnings.length ? `；职责分离提示：${r.warnings.map((w) => w.name).join("、")}` : ""}` }).then(() => { onDone(); onClose(); })}>保存</Button></>}><div className="form-grid" style={{ gridTemplateColumns: "1fr 1fr" }}><div className="field"><label>人员</label><select className="select" value={form.user_id} onChange={(e) => setForm({ ...form, user_id: e.target.value })}><option value="">选择</option>{d.users.filter((u) => u.status === "active").map((u) => <option key={u.id} value={u.id}>{u.name}（{u.title}）</option>)}</select></div><div className="field"><label>岗位</label><select className="select" value={form.position_id} onChange={(e) => setForm({ ...form, position_id: e.target.value })}><option value="">选择</option>{d.positions.map((p) => <option key={p.id} value={p.id}>{d.companies.find((c) => c.id === p.company_id)?.short} · {p.name}</option>)}</select></div><div className="field"><label>类型</label><select className="select" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}><option value="concurrent">兼岗</option><option value="temporary">临时借调</option><option value="acting">代理</option></select></div><div className="field"><label>开始</label><input className="input" type="date" value={form.start} onChange={(e) => setForm({ ...form, start: e.target.value })} /></div><div className="field"><label>结束{form.kind !== "concurrent" && <span className="req">*</span>}</label><input className="input" type="date" value={form.end} onChange={(e) => setForm({ ...form, end: e.target.value })} /></div><div className="field" style={{ gridColumn: "1 / -1" }}><label>原因</label><input className="input" value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} /></div></div><p className="xs muted mt-2">保存前会检查职责分离：阻断级冲突不能保存，提示级冲突会记录。</p></Modal>;
}

export function SystemsPage() {
  const q = useApi<OrgData>("/org");
  const { can } = useSession();
  const { run } = useAction();
  const editable = can("iam.org:update");
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>部门系统访问</h1><div className="sub">部门可进入的系统构成上限：岗位角色的系统 ∩ 部门开通系统 = 实际可用系统（集团级直接授权可越过部门上限）。变更即时生效并留痕。</div></div></div>
      <div className="card"><Load q={q}>{(d) => (
        <div className="table-wrap"><table className="table compact matrix"><thead><tr><th>部门</th>{SYSTEMS.map(([k, l]) => <th key={k} style={{ textAlign: "center" }}>{l}</th>)}</tr></thead><tbody>{d.departments.map((x) => <tr key={x.id}><td className="nowrap">{d.companies.find((c) => c.id === x.company_id)?.short} · {x.name}</td>{SYSTEMS.map(([k]) => { const on = x.systems.includes(k); return <td key={k} className={on ? "yes" : "no"}>{editable ? <input type="checkbox" aria-label={`${x.name} ${k}`} checked={on} onChange={() => void run(() => api.patch(`/org/departments/${x.id}`, { systems: on ? x.systems.filter((s) => s !== k) : [...x.systems, k] }), { success: `${x.name}：${on ? "关闭" : "开通"} ${k}` }).then(q.reload)} /> : on ? "●" : "·"}</td>; })}</tr>)}</tbody></table></div>
      )}</Load></div>
    </div>
  );
}

export function RolesPage() {
  const q = useApi<RolesData>("/iam/roles");
  const org = useApi<OrgData>("/org");
  const { can } = useSession();
  const [sel, setSel] = useState("sales_rep");
  const [granting, setGranting] = useState(false);
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<string | null>(null);
  const { run } = useAction();
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>角色与授权</h1><div className="sub">角色 = 权限码集合 + 数据范围 + 敏感字段访问 + 系统；支持继承、到期、撤销；授予时执行职责分离检查</div></div><div className="row">{can("iam.role:create") && <Button icon={<Plus size={14} />} onClick={() => setCreating(true)}>自定义角色</Button>}{can("iam.binding:create") && <Button kind="primary" icon={<KeyRound size={14} />} onClick={() => setGranting(true)}>授予角色</Button>}</div></div>
      <Load q={q}>{(d) => {
        const role = d.roles.find((r) => r.id === sel) ?? d.roles[0];
        const chain = (r: RoleDef, seen = new Set<string>()): string[] => { if (seen.has(r.id)) return []; seen.add(r.id); return [r.id, ...(r.inherits ?? []).flatMap((p) => { const x = d.roles.find((y) => y.id === p); return x ? chain(x, seen) : []; })]; };
        return (
          <div className="grid" style={{ gridTemplateColumns: "260px minmax(0,1fr)", alignItems: "start" }}>
            <div className="card" style={{ maxHeight: "75vh", overflow: "auto" }}><div className="col" style={{ padding: 6, gap: 2 }}>{d.roles.map((r) => <button key={r.id} className="btn ghost" style={{ justifyContent: "space-between", background: r.id === role.id ? "var(--primary-soft)" : undefined }} onClick={() => setSel(r.id)}><span className="small">{r.name}</span><span className="row" style={{ gap: 4 }}>{r.privileged && <ShieldAlert size={12} color="var(--danger)" />}{!r.builtin && <Tag tone="info" plain>自定义</Tag>}</span></button>)}</div></div>
            <div className="col gap-4">
              <div className="card"><div className="hd"><div><h3>{role.name} <span className="mono small muted">{role.id}</span></h3><div className="small muted">{role.description}</div></div><div className="row">{role.privileged && <Tag tone="danger">高权限</Tag>}{role.delegable === false && <Tag tone="warning">不可委托</Tag>}</div></div>
                <div className="bd col gap-3">
                  <div className="small">继承链：{chain(role).map((id, i) => <span key={id}>{i > 0 && " → "}<Tag tone={i === 0 ? "info" : "outline"} plain>{d.roles.find((r) => r.id === id)?.name}</Tag></span>)}</div>
                  <div className="small">默认数据范围：<b>{d.scopes[role.scope]}</b>{role.scopes && Object.keys(role.scopes).length > 0 && <>；覆盖：{Object.entries(role.scopes).map(([k, v]) => `${k}=${d.scopes[v]}`).join("，")}</>}</div>
                  <div className="small">敏感字段：{Object.entries(role.fields ?? {}).map(([k, v]) => `${{ pii: "个人信息", financial: "财务", payroll: "薪资", confidential: "机密", credential: "凭据" }[k] ?? k}=${{ none: "不可见", mask: "脱敏", read: "只读", write: "可写" }[v]}`).join("，") || "默认（个人信息脱敏、薪资/机密/凭据不可见）"}</div>
                  <div className="small">系统：{role.systems.join("、")}</div>
                  <table className="table compact"><thead><tr><th>权限码（模式）</th><th>含义</th></tr></thead><tbody>{role.perms.map((p) => { const [e, a] = p.split(":"); const def = maybeEntity(e); return <tr key={p}><td className="mono xs">{p}</td><td className="small">{def ? def.name : e === "*" ? "全部业务对象" : e.endsWith(".*") ? `${e.slice(0, -2)} 系统全部对象` : e}：{a === "*" ? "全部动作" : a}</td></tr>; })}</tbody></table>
                </div>
              </div>
              <div className="card"><div className="hd"><h3>直接授权（含到期与撤销）</h3></div><Load q={org}>{(o) => <table className="table compact"><thead><tr><th>人员</th><th>角色</th><th>范围</th><th>有效期</th><th>原因</th><th>状态</th><th /></tr></thead><tbody>{o.bindings.map((b) => { const expired = b.valid_to && b.valid_to < new Date().toISOString().slice(0, 10); return <tr key={b.id}><td>{o.users.find((u) => u.id === b.user_id)?.name}</td><td>{d.roles.find((r) => r.id === b.role_id)?.name}</td><td>{b.company_id ? o.companies.find((c) => c.id === b.company_id)?.short : "全集团"}</td><td className="small">{b.valid_from} ~ {b.valid_to ?? "长期"}</td><td className="small">{b.reason}</td><td>{b.revoked_at ? <Tag tone="muted">已撤销</Tag> : expired ? <Tag tone="warning">已到期</Tag> : <Tag tone="success">有效</Tag>}</td><td>{!b.revoked_at && can("iam.binding:update") && <Button size="sm" kind="danger" icon={<Undo2 size={12} />} onClick={() => setRevoking(b.id)}>撤销</Button>}</td></tr>; })}</tbody></table>}</Load></div>
            </div>
          </div>
        );
      }}</Load>
      {granting && org.data && q.data && <GrantModal org={org.data} roles={q.data.roles} onClose={() => setGranting(false)} onDone={org.reload} />}
      {creating && q.data && <CustomRole roles={q.data} onClose={() => setCreating(false)} onDone={q.reload} />}
      {revoking && <Confirm title="撤销授权" reason danger message="撤销立即生效，相关会话下次请求即失去权限。" onClose={() => setRevoking(null)} onConfirm={(reason) => run(() => api.post(`/iam/bindings/${revoking}/revoke`, { reason }), { success: "已撤销" }).then(org.reload)} />}
    </div>
  );
}

function GrantModal({ org, roles, onClose, onDone }: { org: OrgData; roles: RoleDef[]; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ user_id: "", role_id: "", company_id: "", valid_to: "", reason: "" });
  const { run, busy } = useAction();
  return <Modal title="授予角色" onClose={onClose} footer={<><Button onClick={onClose}>取消</Button><Button kind="primary" loading={busy} onClick={() => void run(() => api.post("/iam/bindings", { ...f, company_id: f.company_id || null, valid_to: f.valid_to || null }), { success: "已授予" }).then(() => { onDone(); onClose(); })}>授予</Button></>}><div className="form-grid" style={{ gridTemplateColumns: "1fr 1fr" }}><div className="field"><label>人员</label><select className="select" value={f.user_id} onChange={(e) => setF({ ...f, user_id: e.target.value })}><option value="">选择</option>{org.users.filter((u) => u.status === "active").map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}</select></div><div className="field"><label>角色</label><select className="select" value={f.role_id} onChange={(e) => setF({ ...f, role_id: e.target.value })}><option value="">选择</option>{roles.map((r) => <option key={r.id} value={r.id}>{r.name}{r.privileged ? "（高权限）" : ""}</option>)}</select></div><div className="field"><label>生效公司</label><select className="select" value={f.company_id} onChange={(e) => setF({ ...f, company_id: e.target.value })}><option value="">全集团</option>{org.companies.map((c) => <option key={c.id} value={c.id}>{c.short}</option>)}</select></div><div className="field"><label>到期日</label><input className="input" type="date" value={f.valid_to} onChange={(e) => setF({ ...f, valid_to: e.target.value })} /></div><div className="field" style={{ gridColumn: "1 / -1" }}><label>原因 *</label><input className="input" value={f.reason} onChange={(e) => setF({ ...f, reason: e.target.value })} /></div></div><p className="xs muted mt-2">服务端校验：不能给自己授权；授予后若违反阻断级职责分离规则则拒绝。</p></Modal>;
}

function CustomRole({ roles, onClose, onDone }: { roles: RolesData; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ id: "", name: "", description: "", inherits: [] as string[], perms: "", scope: "department", systems: [] as string[] });
  const { run, busy } = useAction();
  const perms = f.perms.split("\n").map((s) => s.trim()).filter(Boolean);
  const conflicts = roles.sod.filter((r) => perms.some((p) => p === r.a || p.split(":")[0] === r.a.split(":")[0] && p.endsWith(":*")) && perms.some((p) => p === r.b || p.split(":")[0] === r.b.split(":")[0] && p.endsWith(":*")));
  return <Modal size="wide" title="自定义角色" onClose={onClose} footer={<><Button onClick={onClose}>取消</Button><Button kind="primary" loading={busy} onClick={() => void run(() => api.post("/iam/roles", { ...f, perms }), { success: "已创建" }).then(() => { onDone(); onClose(); })}>创建</Button></>}>
    <div className="form-grid" style={{ gridTemplateColumns: "1fr 1fr" }}><div className="field"><label>标识</label><input className="input mono" value={f.id} onChange={(e) => setF({ ...f, id: e.target.value })} placeholder="如 regional_sales" /></div><div className="field"><label>名称</label><input className="input" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></div><div className="field"><label>继承</label><select className="select" multiple size={5} value={f.inherits} onChange={(e) => setF({ ...f, inherits: [...e.target.selectedOptions].map((o) => o.value) })}>{roles.roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select></div><div className="field"><label>默认数据范围</label><select className="select" value={f.scope} onChange={(e) => setF({ ...f, scope: e.target.value })}>{Object.entries(roles.scopes).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></div><div className="field" style={{ gridColumn: "1 / -1" }}><label>权限码（每行一个，如 crm.quote:read,create）</label><textarea className="textarea mono" rows={6} value={f.perms} onChange={(e) => setF({ ...f, perms: e.target.value })} /></div><div className="field" style={{ gridColumn: "1 / -1" }}><label>系统</label><div className="chips">{SYSTEMS.map(([k, l]) => <button key={k} type="button" className={`chip${f.systems.includes(k) ? " on" : ""}`} onClick={() => setF({ ...f, systems: f.systems.includes(k) ? f.systems.filter((x) => x !== k) : [...f.systems, k] })}>{l}</button>)}</div></div></div>
    {conflicts.length > 0 && <div className="callout warn mt-3"><ShieldAlert size={16} /><div className="grow small">职责分离：{conflicts.map((c) => `${c.name}（${c.severity === "block" ? "阻断" : "提示"}）`).join("；")}</div></div>}
  </Modal>;
}

export function EffectivePage() {
  const { me, can } = useSession();
  const org = useApi<OrgData>("/org");
  const [user, setUser] = useState(me?.user.id ?? "");
  const [assignment, setAssignment] = useState("");
  const [device, setDevice] = useState("desktop");
  const [filter, setFilter] = useState("");
  const canOthers = can("iam.binding:read");
  const q = useApi<{ context: Record<string, string>; dept?: { name: string }; position?: { name: string }; roles: Array<{ id: string; name: string; scope: string; source: { kind: string; label: string; until?: string | null } }>; systems: string[]; expired: unknown[]; checks: Array<{ code: string; allowed: boolean; reason: string; sources: Array<{ kind: string; label: string }>; policy: string | null }>; sod: Array<{ name: string; severity: string }> }>("/iam/effective", { user, assignment: assignment || undefined, device }, [user, assignment, device]);
  const checks = (q.data?.checks ?? []).filter((c) => !filter || c.code.includes(filter) || maybeEntity(c.code.split(":")[0])?.name.includes(filter));
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>有效权限预览</h1><div className="sub">按“人员 + 任职上下文 + 设备”计算最终权限，并给出每项权限的来源（岗位、继承、直接授权、委托）与被拒原因（部门系统上限、策略）</div></div></div>
      <div className="card pad row wrap" style={{ marginBottom: 12 }}>
        <select className="select" style={{ width: 200 }} value={user} disabled={!canOthers} onChange={(e) => { setUser(e.target.value); setAssignment(""); }} aria-label="人员">{(org.data?.users ?? []).filter((u) => u.status === "active").map((u) => <option key={u.id} value={u.id}>{u.name}（{u.title}）</option>)}</select>
        <select className="select" style={{ width: 300 }} value={assignment} onChange={(e) => setAssignment(e.target.value)} aria-label="任职上下文"><option value="">主岗</option>{org.data?.assignments.filter((a) => a.user_id === user && a.status !== "ended").map((a) => <option key={a.id} value={a.id}>{KIND[a.kind][0]}：{org.data!.positions.find((p) => p.id === a.position_id)?.name}</option>)}</select>
        <select className="select" style={{ width: 120 }} value={device} onChange={(e) => setDevice(e.target.value)} aria-label="设备"><option value="desktop">桌面</option><option value="mobile">移动</option></select>
        <input className="input" style={{ width: 200 }} placeholder="筛选对象/权限码" value={filter} onChange={(e) => setFilter(e.target.value)} />
        {!canOthers && <span className="small muted">你只能预览本人的权限</span>}
      </div>
      {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton /> : (
        <div className="grid" style={{ gridTemplateColumns: "minmax(0,1fr) minmax(0,2fr)", alignItems: "start" }}>
          <div className="col gap-4">
            <div className="card"><div className="hd"><h3>上下文</h3></div><div className="bd small col" style={{ gap: 4 }}><span>部门：{q.data.dept?.name}</span><span>岗位：{q.data.position?.name}（{KIND[q.data.context.assignment_kind]?.[0]}）</span><span>设备：{q.data.context.device}</span><span>可用系统：{q.data.systems.join("、")}</span></div></div>
            <div className="card"><div className="hd"><h3>角色来源</h3></div><div className="bd col" style={{ gap: 6 }}>{q.data.roles.map((r, i) => <div key={i} className="small"><b>{r.name}</b> <Tag tone={r.source.kind === "inherited" ? "outline" : r.source.kind === "direct" ? "info" : r.source.kind === "delegation" ? "warning" : "neutral"} plain>{{ position: "岗位", inherited: "继承", direct: "直接授权", delegation: "委托" }[r.source.kind]}</Tag><div className="xs muted">{r.source.label}{r.source.until ? ` · 至 ${r.source.until}` : ""} · 范围 {r.scope}</div></div>)}</div></div>
            {q.data.sod.length > 0 && <div className="callout warn"><ShieldAlert size={16} /><div className="grow small">职责分离：{q.data.sod.map((s) => `${s.name}（${s.severity === "block" ? "阻断" : "提示"}）`).join("；")}</div></div>}
          </div>
          <div className="card"><div className="hd"><h3>权限检查（{checks.filter((c) => c.allowed).length}/{checks.length} 允许）</h3></div>
            <div className="table-wrap" style={{ maxHeight: "65vh" }}><table className="table compact"><thead><tr><th>权限码</th><th>结果</th><th>来源 / 原因</th></tr></thead><tbody>{checks.map((c) => <tr key={c.code}><td className="mono xs">{c.code}<div className="xs muted">{maybeEntity(c.code.split(":")[0])?.name}</div></td><td>{c.allowed ? <Tag tone="success">允许</Tag> : <Tag tone={c.policy ? "warning" : "muted"}>{c.policy ? "策略拒绝" : "拒绝"}</Tag>}</td><td className="xs">{c.allowed ? c.sources.map((s) => s.label).join("；") : c.reason}</td></tr>)}</tbody></table></div>
          </div>
        </div>
      )}
    </div>
  );
}

export function DataPermPage() {
  const roles = useApi<RolesData>("/iam/roles");
  const rules = useApi<Array<{ id: string; entity: string; field: string; role_id: string; access: string }>>("/iam/field-rules");
  const { can } = useSession();
  const [draft, setDraft] = useState({ entity: "crm.contract", field: "", role_id: "sales_rep", access: "read" });
  const { run } = useAction();
  const sensitive = ENTITIES.flatMap((d) => d.fields.filter((f) => f.sensitive).map((f) => ({ d, f })));
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>数据与字段权限</h1><div className="sub">数据范围：本人 / 本部门 / 本部门及下级 / 本公司及下属 / 全集团（叠加记录可见性：显式共享、流程参与人、项目团队）。字段：按敏感分类默认 + 显式字段规则，服务端投影后返回与导出。</div></div></div>
      <Load q={roles}>{(d) => (
        <div className="col gap-4">
          <div className="card"><div className="hd"><h3>角色 × 系统 数据范围</h3></div><div className="table-wrap"><table className="table compact matrix"><thead><tr><th>角色</th><th>默认</th>{SYSTEMS.slice(0, 12).map(([k, l]) => <th key={k} style={{ textAlign: "center" }}>{l}</th>)}</tr></thead><tbody>{d.roles.map((r) => <tr key={r.id}><td className="nowrap">{r.name}</td><td>{d.scopes[r.scope]}</td>{SYSTEMS.slice(0, 12).map(([k]) => { const has = r.perms.some((p) => p.startsWith("*") || p.startsWith(`${k}.`) || (k === "lowcode" && p.startsWith("lc."))); const override = Object.entries(r.scopes ?? {}).find(([pat]) => pat.startsWith(`${k}.`)); return <td key={k} className={has ? "yes" : "no"} title={override ? `${override[0]}=${override[1]}` : undefined}>{has ? (override ? d.scopes[override[1]] : d.scopes[r.scope]).replace("本部门及下级", "部门树").replace("本公司及下属", "公司") : "—"}</td>; })}</tr>)}</tbody></table></div></div>
          <div className="grid g2">
            <div className="card"><div className="hd"><h3>敏感字段清单</h3></div><div className="bd table-wrap" style={{ maxHeight: 420 }}><table className="table compact"><thead><tr><th>对象</th><th>字段</th><th>分类</th></tr></thead><tbody>{sensitive.map(({ d: e, f }) => <tr key={e.key + f.key}><td>{e.name}</td><td>{f.label}</td><td><Tag tone={f.sensitive === "credential" || f.sensitive === "payroll" ? "danger" : f.sensitive === "pii" ? "warning" : "info"} plain>{{ pii: "个人信息", financial: "财务", payroll: "薪资", confidential: "机密", credential: "凭据" }[f.sensitive!]}</Tag></td></tr>)}</tbody></table></div></div>
            <div className="card"><div className="hd"><h3>字段级规则（覆盖默认）</h3></div><div className="bd col gap-3">
              {can("iam.role:update") && <div className="row wrap"><select className="select sm" style={{ width: 140 }} value={draft.entity} onChange={(e) => setDraft({ ...draft, entity: e.target.value, field: "" })}>{ENTITIES.map((x) => <option key={x.key} value={x.key}>{x.name}</option>)}</select><select className="select sm" style={{ width: 120 }} value={draft.field} onChange={(e) => setDraft({ ...draft, field: e.target.value })}><option value="">字段</option>{maybeEntity(draft.entity)?.fields.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}</select><select className="select sm" style={{ width: 120 }} value={draft.role_id} onChange={(e) => setDraft({ ...draft, role_id: e.target.value })}>{d.roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select><select className="select sm" style={{ width: 90 }} value={draft.access} onChange={(e) => setDraft({ ...draft, access: e.target.value })}><option value="none">不可见</option><option value="mask">脱敏</option><option value="read">只读</option><option value="write">可写</option></select><Button size="sm" disabled={!draft.field} onClick={() => void run(() => api.put("/iam/field-rules", { rules: [...(rules.data ?? []), { id: `fr-${Date.now().toString(36)}`, ...draft }] }), { success: "规则已生效" }).then(rules.reload)}>添加</Button></div>}
              {rules.data?.length ? <table className="table compact"><thead><tr><th>对象.字段</th><th>角色</th><th>访问</th><th /></tr></thead><tbody>{rules.data.map((r) => <tr key={r.id}><td className="small">{maybeEntity(r.entity)?.name}.{maybeEntity(r.entity)?.fields.find((f) => f.key === r.field)?.label}</td><td>{d.roles.find((x) => x.id === r.role_id)?.name}</td><td>{{ none: "不可见", mask: "脱敏", read: "只读", write: "可写" }[r.access]}</td><td>{can("iam.role:update") && <Button size="sm" kind="ghost" onClick={() => void run(() => api.put("/iam/field-rules", { rules: rules.data!.filter((x) => x.id !== r.id) }), { success: "已删除" }).then(rules.reload)}>删除</Button>}</td></tr>)}</tbody></table> : <Empty title="暂无覆盖规则">默认：个人信息脱敏、薪资/机密/凭据不可见，财务字段只读；角色可提升。</Empty>}
            </div></div>
          </div>
        </div>
      )}</Load>
    </div>
  );
}

export function PoliciesPage() {
  const q = useApi<RolesData>("/iam/roles");
  const { can } = useSession();
  const { run } = useAction();
  const [tester, setTester] = useState({ subject: '{ "dept_code": "SALES-E", "assignment_kind": "primary" }', resource: '{ "amount_base": 680000 }', env: '{ "device": "desktop", "via": "user" }' });
  let evalErr = "";
  let parsed: Record<string, unknown> = {};
  try { parsed = { subject: JSON.parse(tester.subject), resource: JSON.parse(tester.resource), env: JSON.parse(tester.env) }; } catch (e) { evalErr = (e as Error).message; }
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>策略与职责分离</h1><div className="sub">上下文策略（ABAC）在角色权限之后评估：拒绝优先；“需要”型策略要求额外权限。条件解析失败按命中处理（失败即拒绝）。</div></div></div>
      <Load q={q}>{(d) => (
        <div className="col gap-4">
          <div className="card"><div className="hd"><h3>上下文策略</h3></div><table className="table"><thead><tr><th>策略</th><th>作用于</th><th>条件</th><th>效果</th><th>测试结果</th><th>启用</th></tr></thead><tbody>{d.policies.map((p) => { const hit = !evalErr && test(p.when, parsed); return <tr key={p.id}><td><b className="small">{p.name}</b><div className="xs muted">{p.message}</div></td><td className="mono xs">{p.applies.join(" ")}</td><td className="mono xs">{p.when}</td><td>{p.effect === "deny" ? <Tag tone="danger">拒绝</Tag> : <Tag tone="warning">需要 {p.require}</Tag>}</td><td>{evalErr ? "—" : hit ? <Tag tone="warning">命中</Tag> : <Tag tone="muted">未命中</Tag>}</td><td><input type="checkbox" aria-label={`启用 ${p.name}`} checked={p.enabled} disabled={!can("iam.policy:update")} onChange={() => void run(() => api.put(`/iam/policies/${p.id}`, { enabled: !p.enabled }), { success: "策略已更新（版本 +1）" }).then(q.reload)} /> v{p.version}</td></tr>; })}</tbody></table></div>
          <div className="grid g2">
            <div className="card"><div className="hd"><h3>策略测试器</h3></div><div className="bd col gap-3">{(["subject", "resource", "env"] as const).map((k) => <div key={k} className="field"><label>{k}</label><input className="input mono" value={tester[k]} onChange={(e) => setTester({ ...tester, [k]: e.target.value })} /></div>)}{evalErr && <span className="err">{evalErr}</span>}</div></div>
            <div className="card"><div className="hd"><h3>职责分离（SoD）规则</h3></div><table className="table compact"><thead><tr><th>规则</th><th>冲突权限</th><th>级别</th></tr></thead><tbody>{d.sod.map((s) => <tr key={s.id}><td><b className="small">{s.name}</b><div className="xs muted">{s.rationale}</div></td><td className="mono xs">{s.a}<br />{s.b}</td><td><Tag tone={s.severity === "block" ? "danger" : "warning"}>{s.severity === "block" ? "阻断" : "提示 + 单据级强制"}</Tag></td></tr>)}</tbody></table></div>
          </div>
        </div>
      )}</Load>
    </div>
  );
}

export function DelegationPage() {
  const { me } = useSession();
  const org = useApi<OrgData>("/org");
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<string | null>(null);
  const { run, busy } = useAction();
  const [f, setF] = useState({ to_user_id: "", permissions: "", start: new Date().toISOString().slice(0, 10), end: "", reason: "" });
  if (!me) return null;
  return (
    <div className="page">
      <div className="page-head"><div><h1>委托与临时授权</h1><div className="sub">只能委托自己持有且可委托的权限；最长 90 天；受托人不能再委托；以委托身份执行的操作记录“代谁办理”；到期自动失效，可随时撤销</div></div><Button kind="primary" icon={<Plus size={14} />} onClick={() => setCreating(true)}>发起委托</Button></div>
      <Load q={org}>{(d) => {
        const mine = d.delegations.filter((x) => x.from_user_id === me.user.id || x.to_user_id === me.user.id);
        return mine.length ? <div className="card"><table className="table"><thead><tr><th>委托人</th><th>受托人</th><th>权限</th><th>期间</th><th>原因</th><th>状态</th><th /></tr></thead><tbody>{mine.map((x) => <tr key={x.id}><td>{d.users.find((u) => u.id === x.from_user_id)?.name}</td><td>{d.users.find((u) => u.id === x.to_user_id)?.name}</td><td className="mono xs">{x.permissions.join(" ")}</td><td className="small">{x.start} ~ {x.end}</td><td className="small">{x.reason}</td><td>{x.revoked_at ? <Tag tone="muted">已撤销</Tag> : x.end < new Date().toISOString().slice(0, 10) ? <Tag tone="warning">已到期</Tag> : <Tag tone="success">生效</Tag>}</td><td>{!x.revoked_at && x.from_user_id === me.user.id && <Button size="sm" kind="danger" onClick={() => setRevoking(x.id)}>撤销</Button>}</td></tr>)}</tbody></table></div> : <Empty title="没有与你相关的委托" />;
      }}</Load>
      {creating && <Modal title="发起委托" onClose={() => setCreating(false)} footer={<><Button onClick={() => setCreating(false)}>取消</Button><Button kind="primary" loading={busy} onClick={() => void run(() => api.post("/iam/delegations", { ...f, permissions: f.permissions.split(/[\s,，]+/).filter(Boolean) }), { success: "委托已生效，受托人已收到通知" }).then(() => { setCreating(false); org.reload(); })}>委托</Button></>}>
        <div className="col gap-3"><div className="field"><label>受托人</label><select className="select" value={f.to_user_id} onChange={(e) => setF({ ...f, to_user_id: e.target.value })}><option value="">选择</option>{org.data?.users.filter((u) => u.status === "active" && u.id !== me.user.id).map((u) => <option key={u.id} value={u.id}>{u.name}（{u.title}）</option>)}</select></div><div className="field"><label>权限码（空格分隔）</label><input className="input mono" value={f.permissions} onChange={(e) => setF({ ...f, permissions: e.target.value })} placeholder="如 fin.expense:approve" /><span className="help">你当前可委托的权限来自：{me.roles.map((r) => r.name).join("、")}</span></div><div className="grid g2"><div className="field"><label>开始</label><input className="input" type="date" value={f.start} onChange={(e) => setF({ ...f, start: e.target.value })} /></div><div className="field"><label>结束</label><input className="input" type="date" value={f.end} onChange={(e) => setF({ ...f, end: e.target.value })} /></div></div><div className="field"><label>原因</label><input className="input" value={f.reason} onChange={(e) => setF({ ...f, reason: e.target.value })} /></div></div>
      </Modal>}
      {revoking && <Confirm title="撤销委托" onClose={() => setRevoking(null)} onConfirm={() => run(() => api.post(`/iam/delegations/${revoking}/revoke`), { success: "已撤销" }).then(org.reload)} />}
    </div>
  );
}

