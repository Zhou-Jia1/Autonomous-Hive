import { useEffect, useState } from "react";
import { BadgeCheck, Bot, Bug, CheckCircle2, CircleX, Download, FlaskConical, GitBranch, Play, Plus, ShieldCheck, Sparkles, Trash2, Wand2 } from "lucide-react";
import { api } from "../../api/client.ts";
import { toast, useAction, useApi } from "../../api/hooks.ts";
import { Button, Drawer, Empty, ErrorState, fmtDate, Load, Modal, Progress, SimTag, Skeleton, Switch, Tabs, Tag } from "../../ui/kit.tsx";
import { useSession } from "../../app/session.tsx";
import type { Defect, Step, StepKind, Suite, TestCase, TestRun } from "../../core/testing.ts";
import { ENTITIES } from "../../core/registry.ts";
import { Donut } from "../../ui/charts.tsx";

const TYPE: Record<TestCase["type"], string> = { api: "API", workflow: "跨系统流程", ui: "Web UI", ai_chat: "AI 对话", retrieval: "知识检索", agent: "智能体执行" };
const STATUS_TONE: Record<string, "success" | "danger" | "warning" | "progress" | "muted" | "info"> = { passed: "success", failed: "danger", error: "danger", skipped: "muted", running: "progress", queued: "progress", cancelled: "muted", draft: "warning", reviewed: "info", active: "success", deprecated: "muted" };

export function CasesPage() {
  const q = useApi<TestCase[]>("/testing/cases");
  const [type, setType] = useState("");
  const [status, setStatus] = useState("");
  const [editing, setEditing] = useState<TestCase | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const { run } = useAction();
  const { me } = useSession();
  const rows = (q.data ?? []).filter((c) => (!type || c.type === type) && (!status || c.status === status));
  const runCase = (c: TestCase) => run(() => api.post<TestRun>("/testing/runs", { case_ids: [c.id], trigger: "manual" }), { success: "已在隔离沙箱启动运行" }).then((r) => r && setRunId(r.id));
  return (
    <div className="page">
      <div className="page-head"><div><h1>测试用例</h1><div className="sub">Web UI · API · 跨系统业务流程 · AI 对话 · 知识检索 · 智能体执行；默认在全新隔离沙箱中运行</div></div><Button kind="primary" icon={<Plus size={14} />} onClick={() => setEditing({ id: `tc-${Date.now().toString(36)}`, tenant_id: "", project: "手工用例", title: "", type: "api", priority: "P1", tags: [], steps: [{ kind: "login", user: "u-rep" }], data: {}, status: "draft", origin: "manual", evidence: null, reviewed_by: null, version: 0, updated_at: "", updated_by: me?.user.id ?? "" })}>新建用例</Button></div>
      <div className="card">
        <div className="toolbar"><select className="select" style={{ width: 160 }} value={type} onChange={(e) => setType(e.target.value)} aria-label="类型"><option value="">全部类型</option>{Object.entries(TYPE).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select><select className="select" style={{ width: 140 }} value={status} onChange={(e) => setStatus(e.target.value)} aria-label="状态"><option value="">全部状态</option><option value="draft">草稿（待评审）</option><option value="active">已启用</option><option value="reviewed">已评审</option></select></div>
        {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton /> : !rows.length ? <Empty title="没有用例" /> : (
          <table className="table responsive"><thead><tr><th>用例</th><th>类型</th><th>优先级</th><th>步骤</th><th>来源</th><th>状态</th><th /></tr></thead><tbody>{rows.map((c) => <tr key={c.id} className="clickable" onClick={() => setEditing(c)}><td data-label="用例"><span className="link">{c.title}</span><div className="chips mt-2">{c.tags.slice(0, 4).map((t) => <span key={t} className="pill">{t}</span>)}</div></td><td data-label="类型">{TYPE[c.type]}</td><td data-label="优先级"><Tag tone={c.priority === "P0" ? "danger" : c.priority === "P1" ? "warning" : "neutral"} plain>{c.priority}</Tag></td><td data-label="步骤">{c.steps.length}</td><td data-label="来源">{c.origin === "ai_generated" ? <Tag tone="ai" plain>AI 生成</Tag> : "手工"}</td><td data-label="状态"><Tag tone={STATUS_TONE[c.status]}>{{ draft: "草稿", reviewed: "已评审", active: "启用", deprecated: "停用" }[c.status]}</Tag></td><td onClick={(e) => e.stopPropagation()}><Button size="sm" icon={<Play size={12} />} onClick={() => void runCase(c)}>运行</Button></td></tr>)}</tbody></table>
        )}
      </div>
      {editing && <CaseEditor tc={editing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); q.reload(); }} />}
      {runId && <RunDrawer id={runId} onClose={() => setRunId(null)} />}
    </div>
  );
}

const STEP_KINDS: Array<[StepKind, string]> = [["login", "切换身份"], ["api", "API 调用"], ["act", "单据动作"], ["approve_all", "完成审批"], ["assert", "断言"], ["ui", "UI 操作"], ["chat", "AI 对话"], ["retrieve", "知识检索"], ["wait", "等待"], ["note", "备注"]];

function CaseEditor({ tc, onClose, onSaved }: { tc: TestCase; onClose: () => void; onSaved: () => void }) {
  const [c, setC] = useState<TestCase>(structuredClone(tc));
  const [dataText, setDataText] = useState(JSON.stringify(tc.data, null, 2));
  const { run, busy } = useAction();
  const { me } = useSession();
  const setStep = (i: number, s: Step) => setC((x) => ({ ...x, steps: x.steps.map((y, j) => (j === i ? s : y)) }));
  const save = () => { let data: Record<string, unknown>; try { data = JSON.parse(dataText || "{}"); } catch { toast("error", "测试数据不是有效 JSON"); return; } void run(() => api.put(`/testing/cases/${c.id}`, { ...c, data }), { success: "已保存（修改已启用用例会回到“已评审”状态）" }).then(onSaved); };
  const review = (approve: boolean) => run(() => api.post(`/testing/cases/${c.id}/review`, { approve }), { success: approve ? "评审通过，已启用" : "已退回草稿" }).then(onSaved);
  return (
    <Drawer wide title={tc.title || "新建用例"} onClose={onClose} footer={<div className="row end">{c.status === "draft" && tc.version > 0 && <Button icon={<BadgeCheck size={14} />} onClick={() => void review(true)} disabled={busy}>评审通过</Button>}<Button onClick={onClose}>取消</Button><Button kind="primary" loading={busy} onClick={save}>保存</Button></div>}>
      <div style={{ padding: 16 }} className="col gap-3">
        {c.evidence && <div className="callout ai"><Sparkles size={16} /><div className="grow"><b>AI 生成依据（需评审）</b><div className="small">来源句：“{c.evidence.sentence}”</div><div className="small">规则：{c.evidence.rules.join("；")}</div><div className="xs">{c.evidence.generator} · 置信度 {Math.round(c.evidence.confidence * 100)}%{c.updated_by === me?.user.id ? " · 你是编辑人，需由他人评审" : ""}</div></div></div>}
        <div className="form-grid">
          <div className="field span-2"><label>标题</label><input className="input" value={c.title} onChange={(e) => setC({ ...c, title: e.target.value })} /></div>
          <div className="field"><label>类型</label><select className="select" value={c.type} onChange={(e) => setC({ ...c, type: e.target.value as TestCase["type"] })}>{Object.entries(TYPE).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></div>
          <div className="field"><label>优先级</label><select className="select" value={c.priority} onChange={(e) => setC({ ...c, priority: e.target.value as "P0" })}><option>P0</option><option>P1</option><option>P2</option></select></div>
          <div className="field span-2"><label>标签</label><input className="input" value={c.tags.join("，")} onChange={(e) => setC({ ...c, tags: e.target.value.split(/[,，]/).map((s) => s.trim()).filter(Boolean) })} /></div>
        </div>
        <div className="field"><label>测试数据（JSON，可用 ${"{变量}"} 在步骤中引用；含 &lt;&lt;…&gt;&gt; 占位符的用例不能评审通过）</label><textarea className="textarea mono" rows={4} value={dataText} onChange={(e) => setDataText(e.target.value)} /></div>
        <div className="row between"><h4>步骤</h4><Button size="sm" icon={<Plus size={13} />} onClick={() => setC({ ...c, steps: [...c.steps, { kind: "api", method: "GET", path: "/me" }] })}>添加步骤</Button></div>
        {c.steps.map((s, i) => (
          <div key={i} className="panel col gap-2">
            <div className="row"><b className="small">{i + 1}.</b><select className="select sm" style={{ width: 120 }} value={s.kind} onChange={(e) => setStep(i, { kind: e.target.value as StepKind })}>{STEP_KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select><div className="grow" /><Button size="sm" kind="ghost" aria-label="删除步骤" icon={<Trash2 size={12} />} onClick={() => setC({ ...c, steps: c.steps.filter((_, j) => j !== i) })} /></div>
            <StepFields s={s} onChange={(n) => setStep(i, n)} />
          </div>
        ))}
      </div>
    </Drawer>
  );
}

function StepFields({ s, onChange }: { s: Step; onChange: (s: Step) => void }) {
  const inp = (key: keyof Step, label: string, w = 180) => <input className="input sm" style={{ width: w }} placeholder={label} aria-label={label} value={String(s[key] ?? "")} onChange={(e) => onChange({ ...s, [key]: e.target.value })} />;
  const exp = (key: string, label: string, w = 120) => <input className="input sm" style={{ width: w }} placeholder={label} aria-label={label} value={String((s.expect as Record<string, unknown>)?.[key] ?? "")} onChange={(e) => onChange({ ...s, expect: { ...s.expect, [key]: key === "status" || key === "citations_min" || key === "top_k" ? (e.target.value ? Number(e.target.value) : undefined) : e.target.value || undefined } })} />;
  switch (s.kind) {
    case "login": return <div className="row">{inp("user", "用户 ID，如 u-rep")}</div>;
    case "api": return <div className="col gap-2"><div className="row wrap"><select className="select sm" style={{ width: 90 }} value={s.method ?? "GET"} onChange={(e) => onChange({ ...s, method: e.target.value })}>{["GET", "POST", "PATCH", "PUT", "DELETE"].map((m) => <option key={m}>{m}</option>)}</select>{inp("path", "/路径", 280)}{exp("status", "期望状态码", 100)}{exp("code", "期望错误码")}</div><textarea className="textarea mono" rows={2} placeholder="请求体 JSON（可空）" value={s.body === undefined ? "" : typeof s.body === "string" ? s.body : JSON.stringify(s.body)} onChange={(e) => { let body: unknown = e.target.value; try { body = e.target.value ? JSON.parse(e.target.value) : undefined; } catch { /* keep text */ } onChange({ ...s, body }); }} /><input className="input sm" placeholder='保存变量，如 {"id":"id"}' value={s.save ? JSON.stringify(s.save) : ""} onChange={(e) => { try { onChange({ ...s, save: e.target.value ? JSON.parse(e.target.value) : undefined }); } catch { /* ignore */ } }} /></div>;
    case "act": return <div className="row wrap"><select className="select sm" style={{ width: 160 }} value={s.entity ?? ""} onChange={(e) => onChange({ ...s, entity: e.target.value })}><option value="">业务对象</option>{ENTITIES.filter((d) => d.lifecycle).map((d) => <option key={d.key} value={d.key}>{d.name}</option>)}</select>{inp("id", "记录 ID 或 ${变量}", 160)}{inp("action", "动作", 110)}{exp("state", "期望状态")}{exp("status", "期望状态码", 100)}</div>;
    case "approve_all": return <div className="row wrap"><select className="select sm" style={{ width: 160 }} value={s.entity ?? ""} onChange={(e) => onChange({ ...s, entity: e.target.value })}><option value="">业务对象</option>{ENTITIES.filter((d) => d.lifecycle).map((d) => <option key={d.key} value={d.key}>{d.name}</option>)}</select>{inp("id", "记录 ID 或 ${变量}", 160)}<select className="select sm" style={{ width: 90 }} value={s.decision ?? "approve"} onChange={(e) => onChange({ ...s, decision: e.target.value as "approve" })}><option value="approve">批准</option><option value="reject">驳回</option></select>{exp("state", "期望最终状态")}</div>;
    case "assert": return <div className="row">{inp("expr", "受控表达式，如 so_state == 'shipped'", 380)}</div>;
    case "ui": return <div className="row wrap"><select className="select sm" style={{ width: 120 }} value={s.ui?.op ?? "goto"} onChange={(e) => onChange({ ...s, ui: { op: e.target.value as "goto", target: s.ui?.target ?? "", value: s.ui?.value } })}><option value="goto">打开页面</option><option value="click">点击</option><option value="fill">填写</option><option value="select">选择</option><option value="expect_text">期望文本</option><option value="expect_no_text">不应出现</option></select><input className="input sm" style={{ width: 220 }} placeholder="目标（文本/标签/路由）" value={s.ui?.target ?? ""} onChange={(e) => onChange({ ...s, ui: { op: s.ui?.op ?? "goto", target: e.target.value, value: s.ui?.value } })} /><input className="input sm" style={{ width: 140 }} placeholder="值" value={s.ui?.value ?? ""} onChange={(e) => onChange({ ...s, ui: { op: s.ui?.op ?? "fill", target: s.ui?.target ?? "", value: e.target.value } })} /></div>;
    case "chat": return <div className="row wrap">{inp("assistant", "助手 ID", 130)}{inp("message", "问题", 260)}<input className="input sm" style={{ width: 160 }} placeholder="必须包含（逗号分隔）" value={(s.expect?.contains ?? []).join(",")} onChange={(e) => onChange({ ...s, expect: { ...s.expect, contains: e.target.value.split(",").filter(Boolean) } })} />{exp("citations_min", "最少引用", 90)}<label className="check xs"><input type="checkbox" checked={!!s.expect?.refusal} onChange={(e) => onChange({ ...s, expect: { ...s.expect, refusal: e.target.checked || undefined } })} />期望拒答</label></div>;
    case "retrieve": return <div className="row wrap">{inp("kb", "知识库 ID", 130)}{inp("query", "查询", 240)}{exp("doc", "期望命中文档")}{exp("top_k", "Top K", 70)}<label className="check xs"><input type="checkbox" checked={!!s.expect?.refusal} onChange={(e) => onChange({ ...s, expect: { ...s.expect, refusal: e.target.checked || undefined } })} />期望无结果（无权）</label></div>;
    case "wait": return <div className="row"><input className="input sm" type="number" style={{ width: 100 }} value={s.ms ?? 500} onChange={(e) => onChange({ ...s, ms: Number(e.target.value) })} /> 毫秒</div>;
    default: return <div className="row">{inp("title", "说明", 360)}</div>;
  }
}

const SAMPLE_REQ = `销售代表创建采购申请后提交审批，金额超过5万需要采购经理审批。
请假超过3天需要部门负责人审批。
员工在知识库中询问报销标准时，回答需要给出引用来源。
费用报销由报销人提交，财务审核通过后生成付款。`;

export function GeneratePage() {
  const [req, setReq] = useState(SAMPLE_REQ);
  const [cases, setCases] = useState<TestCase[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [note, setNote] = useState("");
  const { run, busy } = useAction();
  const gen = () => run(() => api.post<{ cases: TestCase[]; note: string }>("/testing/cases/generate", { requirement: req })).then((r) => { if (r) { setCases(r.cases); setPicked(r.cases.map((c) => c.id)); setNote(r.note); } });
  const save = () => run(async () => { for (const c of cases.filter((x) => picked.includes(x.id))) await api.put(`/testing/cases/${c.id}`, { ...c, version: undefined }); }, { success: `已保存 ${picked.length} 个草稿用例，需他人评审后才能进入回归` }).then(() => { setCases([]); });
  return (
    <div className="page">
      <div className="page-head"><div><h1>从业务需求生成测试用例</h1><div className="sub">识别业务对象、阈值、角色与动作，映射到元数据（生命周期、必填、流程条件、权限），生成可编辑的草稿用例与证据</div></div><SimTag label="规则生成器（模拟 AI）" /></div>
      <div className="grid" style={{ gridTemplateColumns: "minmax(0,1fr) minmax(0,1.4fr)", alignItems: "start" }}>
        <div className="card"><div className="hd"><h3>业务需求</h3></div><div className="bd col gap-3"><textarea className="textarea" rows={10} value={req} onChange={(e) => setReq(e.target.value)} /><div className="callout"><ShieldCheck size={16} /><div className="grow small">生成的用例只会在隔离沙箱运行；占位测试数据必须补全，且须由编辑人以外的人员评审后才能加入定时/CI 回归，防止误操作真实业务数据。</div></div><Button kind="ai" icon={<Wand2 size={14} />} loading={busy} onClick={() => void gen()}>生成用例</Button></div></div>
        <div className="card"><div className="hd"><h3>生成结果（{cases.length}）</h3>{cases.length > 0 && <Button kind="primary" disabled={!picked.length} loading={busy} onClick={() => void save()}>保存所选为草稿</Button>}</div>
          {!cases.length ? <Empty title="尚未生成" /> : <div className="col" style={{ padding: 12, gap: 10 }}>{note && <div className="callout ai small"><Bot size={14} /><div className="grow">{note}</div></div>}{cases.map((c) => <div key={c.id} className="panel col gap-2"><label className="check"><input type="checkbox" checked={picked.includes(c.id)} onChange={() => setPicked((p) => (p.includes(c.id) ? p.filter((x) => x !== c.id) : [...p, c.id]))} /><b>{c.title}</b><Tag tone="outline" plain>{TYPE[c.type]}</Tag><Tag tone={c.priority === "P0" ? "danger" : "warning"} plain>{c.priority}</Tag></label><div className="small muted">依据句：“{c.evidence?.sentence}”</div><ul className="small" style={{ margin: 0, paddingLeft: 18 }}>{c.evidence?.rules.map((r) => <li key={r}>{r}</li>)}</ul><div className="row xs muted">置信度 {Math.round((c.evidence?.confidence ?? 0) * 100)}% · {c.steps.length} 步{JSON.stringify(c.data).includes("<<") && <Tag tone="warning">需补全测试数据</Tag>}</div></div>)}</div>}
        </div>
      </div>
    </div>
  );
}

export function SuitesPage() {
  const q = useApi<Suite[]>("/testing/suites");
  const cases = useApi<TestCase[]>("/testing/cases");
  const [runId, setRunId] = useState<string | null>(null);
  const [editing, setEditing] = useState<Suite | null>(null);
  const { run } = useAction();
  return (
    <div className="page">
      <div className="page-head"><div><h1>套件与回归计划</h1><div className="sub">按套件编排用例；定时回归（cron）与 CI 触发只允许已评审用例</div></div><Button kind="primary" icon={<Plus size={14} />} onClick={() => setEditing({ id: `suite-${Date.now().toString(36)}`, tenant_id: "", name: "", case_ids: [], env: "sandbox", schedule: null, ci_enabled: false, updated_at: "" })}>新建套件</Button></div>
      <Load q={q}>{(d) => (
        <div className="grid g-auto">
          {d.map((s) => (
            <div key={s.id} className="card">
              <div className="hd"><h3>{s.name}</h3><Tag tone="outline" plain>{s.env === "sandbox" ? "隔离沙箱" : "预发环境"}</Tag></div>
              <div className="bd col small" style={{ gap: 4 }}><span>{s.case_ids.length} 个用例</span><span>定时：<span className="mono">{s.schedule ?? "未设置"}</span></span><span>CI 触发：{s.ci_enabled ? "已启用" : "未启用"}</span><div className="chips mt-2">{s.case_ids.map((id) => <span key={id} className="pill">{cases.data?.find((c) => c.id === id)?.title ?? id}</span>)}</div></div>
              <div className="ft"><Button size="sm" onClick={() => setEditing(s)}>编辑</Button><Button size="sm" kind="primary" icon={<Play size={12} />} onClick={() => void run(() => api.post<TestRun>("/testing/runs", { suite_id: s.id, trigger: "manual" }), { success: "已在隔离沙箱启动" }).then((r) => r && setRunId(r.id))}>运行</Button></div>
            </div>
          ))}
        </div>
      )}</Load>
      {editing && <Modal title={editing.name || "新建套件"} onClose={() => setEditing(null)} footer={<><Button onClick={() => setEditing(null)}>取消</Button><Button kind="primary" onClick={() => void run(() => api.put(`/testing/suites/${editing.id}`, editing), { success: "已保存" }).then(() => { setEditing(null); q.reload(); })}>保存</Button></>}>
        <div className="col gap-3"><div className="field"><label>名称</label><input className="input" value={editing.name} onChange={(e) => setEditing({ ...editing, name: e.target.value })} /></div><div className="grid g2"><div className="field"><label>环境</label><select className="select" value={editing.env} onChange={(e) => setEditing({ ...editing, env: e.target.value as "sandbox" })}><option value="sandbox">隔离沙箱（默认）</option><option value="staging">预发环境（需测试负责人授权）</option></select></div><div className="field"><label>定时（cron）</label><input className="input mono" value={editing.schedule ?? ""} placeholder="0 2 * * *" onChange={(e) => setEditing({ ...editing, schedule: e.target.value || null })} /></div></div><label className="row small"><Switch on={editing.ci_enabled} onChange={(v) => setEditing({ ...editing, ci_enabled: v })} label="CI 触发" />允许 CI 流水线触发</label><div className="field"><label>用例</label><div className="col" style={{ maxHeight: 220, overflow: "auto" }}>{cases.data?.map((c) => <label key={c.id} className="check small"><input type="checkbox" checked={editing.case_ids.includes(c.id)} onChange={() => setEditing({ ...editing, case_ids: editing.case_ids.includes(c.id) ? editing.case_ids.filter((x) => x !== c.id) : [...editing.case_ids, c.id] })} />{c.title}{c.status === "draft" && <Tag tone="warning" plain>未评审</Tag>}</label>)}</div></div></div>
      </Modal>}
      {runId && <RunDrawer id={runId} onClose={() => setRunId(null)} />}
    </div>
  );
}

export function RunsPage() {
  const q = useApi<Array<Omit<TestRun, "results"> & { results: Array<{ case_id: string; title: string; status: string; ms: number; type: string }> }>>("/testing/runs");
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => { if (q.data?.some((r) => r.status === "running" || r.status === "queued")) { const t = setTimeout(q.reload, 1200); return () => clearTimeout(t); } }, [q.data, q.reload]);
  const totals = (q.data ?? []).reduce((a, r) => ({ passed: a.passed + r.summary.passed, failed: a.failed + r.summary.failed + r.summary.error, skipped: a.skipped + r.summary.skipped }), { passed: 0, failed: 0, skipped: 0 });
  return (
    <div className="page">
      <div className="page-head"><div><h1>运行与报告</h1><div className="sub">每次运行创建全新内存沙箱（独立种子数据），运行记录证明未写入工作数据</div></div><Button onClick={q.reload}>刷新</Button></div>
      {q.data && q.data.length > 0 && <div className="card pad" style={{ marginBottom: 16 }}><Donut title="最近运行结果" data={[{ label: "通过", value: totals.passed, color: "var(--success)" }, { label: "失败/错误", value: totals.failed, color: "var(--danger)" }, { label: "跳过", value: totals.skipped, color: "var(--muted)" }]} /></div>}
      <div className="card">
        {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton /> : !q.data.length ? <Empty title="还没有运行记录">在“测试用例”或“套件”中启动运行。</Empty> : (
          <table className="table responsive"><thead><tr><th>开始</th><th>套件</th><th>触发</th><th>结果</th><th>通过率</th><th>耗时</th><th>隔离</th></tr></thead><tbody>{q.data.map((r) => <tr key={r.id} className="clickable" onClick={() => setOpen(r.id)}><td data-label="开始" className="small nowrap">{fmtDate(r.started_at, true)}</td><td data-label="套件">{r.suite_id ?? "临时运行"}</td><td data-label="触发">{{ manual: "手工", schedule: "定时", ci: "CI" }[r.trigger]}{r.ci?.commit && <span className="mono xs"> {r.ci.commit.slice(0, 7)}</span>}</td><td data-label="结果"><Tag tone={STATUS_TONE[r.status]}>{{ passed: "通过", failed: "失败", running: "运行中", queued: "排队", error: "错误", cancelled: "取消" }[r.status]}</Tag></td><td data-label="通过率" style={{ minWidth: 140 }}><Progress value={r.summary.total ? (r.summary.passed / r.summary.total) * 100 : 0} tone={r.summary.failed + r.summary.error ? "danger" : "success"} /><span className="xs muted">{r.summary.passed}/{r.summary.total}</span></td><td data-label="耗时" className="num">{(r.summary.ms / 1000).toFixed(1)}s</td><td data-label="隔离">{r.isolation.writes_outside_sandbox === 0 ? <Tag tone="success" plain>未触碰工作数据</Tag> : <Tag tone="danger">检测到外部写入</Tag>}</td></tr>)}</tbody></table>
        )}
      </div>
      {open && <RunDrawer id={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

export function RunDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const q = useApi<TestRun>(`/testing/runs/${id}`);
  const [caseId, setCaseId] = useState<string | null>(null);
  const [snapshot, setSnapshot] = useState<string | null>(null);
  useEffect(() => { if (q.data && (q.data.status === "running" || q.data.status === "queued")) { const t = setTimeout(q.reload, 800); return () => clearTimeout(t); } }, [q.data, q.reload]);
  const r = q.data;
  const sel = r?.results.find((x) => x.case_id === (caseId ?? r.results.find((y) => y.status !== "passed")?.case_id ?? r.results[0]?.case_id));
  const junit = async () => { const j = await api.get<{ filename: string; content: string }>(`/testing/runs/${id}/junit`); const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([j.content], { type: "application/xml" })); a.download = j.filename; a.click(); };
  return (
    <Drawer wide title={<span className="row"><FlaskConical size={16} />运行报告 <span className="mono small muted">{id}</span></span>} onClose={onClose} actions={r && r.status !== "running" ? <Button size="sm" icon={<Download size={13} />} onClick={() => void junit()}>JUnit XML</Button> : undefined}>
      {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !r ? <Skeleton /> : (
        <div style={{ padding: 16 }} className="col gap-3">
          <div className="row wrap"><Tag tone={STATUS_TONE[r.status]}>{r.status}</Tag><span className="small">通过 {r.summary.passed} · 失败 {r.summary.failed} · 错误 {r.summary.error} · 跳过 {r.summary.skipped} · {(r.summary.ms / 1000).toFixed(1)}s</span></div>
          <div className="callout ok"><ShieldCheck size={16} /><div className="grow small">{r.isolation.mode}；种子 {r.isolation.seed}；工作数据外部写入：{r.isolation.writes_outside_sandbox}</div></div>
          {(r.status === "running" || r.status === "queued") && <Progress value={(r.results.length / Math.max(1, r.case_ids.length)) * 100} />}
          <div className="grid" style={{ gridTemplateColumns: "240px minmax(0,1fr)" }}>
            <div className="col" style={{ gap: 2 }}>{r.results.map((x) => <button key={x.case_id} className="btn ghost" style={{ justifyContent: "flex-start", height: "auto", padding: 8, textAlign: "left", background: sel?.case_id === x.case_id ? "var(--primary-soft)" : undefined }} onClick={() => setCaseId(x.case_id)}>{x.status === "passed" ? <CheckCircle2 size={14} color="var(--success)" /> : <CircleX size={14} color="var(--danger)" />}<span className="small">{x.title}</span></button>)}</div>
            {sel && <div className="col gap-3">
              <h4>{sel.title} <span className="muted small">{(sel.ms / 1000).toFixed(2)}s</span></h4>
              {sel.diagnosis && <div className="callout danger"><Bug size={16} /><div className="grow"><b>{{ assertion: "断言不符", permission: "权限/策略", validation: "字段校验", business_rule: "业务规则", environment: "环境", timeout: "超时", flaky: "不稳定", data: "数据" }[sel.diagnosis.category]}：{sel.diagnosis.summary}</b><div className="small">{sel.diagnosis.suggestion}</div><div className="xs">{sel.diagnosis.evidence.join(" · ")}</div>{sel.defect_id && <div className="xs">已关联缺陷 {sel.defect_id}</div>}</div></div>}
              <table className="table compact"><thead><tr><th>#</th><th>步骤</th><th>结果</th><th>详情</th></tr></thead><tbody>{sel.steps.map((s) => <tr key={s.i}><td>{s.i}</td><td className="small">{s.title}</td><td><Tag tone={STATUS_TONE[s.status]}>{s.status}</Tag></td><td className="small"><div>{s.detail}</div>{(s.request || s.response) ? <details><summary className="xs">请求 / 响应</summary><pre className="xs mono">{JSON.stringify({ request: s.request, response: s.response }, null, 2).slice(0, 4000)}</pre></details> : null}{s.snapshot && <Button size="sm" kind="ghost" onClick={() => setSnapshot(s.snapshot!)}>查看页面快照</Button>}</td></tr>)}</tbody></table>
            </div>}
          </div>
        </div>
      )}
      {snapshot && <Modal size="xwide" title="页面快照（DOM，脚本已移除）" onClose={() => setSnapshot(null)}><iframe title="快照" sandbox="" srcDoc={`<base target="_blank"><link rel="stylesheet" href="${[...document.styleSheets].map((s) => s.href).find(Boolean) ?? ""}">${snapshot}`} style={{ width: "100%", height: "70vh", border: "1px solid var(--line)", borderRadius: 8, background: "#fff" }} /></Modal>}
    </Drawer>
  );
}

export function DefectsPage() {
  const q = useApi<Defect[]>("/testing/defects");
  const org = useApi<{ users: Array<{ id: string; name: string }> }>("/org");
  const { run } = useAction();
  const next: Record<string, Defect["status"]> = { open: "triaged", triaged: "fixed", fixed: "closed", verified: "closed" };
  return (
    <div className="page">
      <div className="page-head"><div><h1>缺陷跟踪</h1><div className="sub">失败用例自动建档（按用例去重）；修复后下次运行通过自动标记“已验证”</div></div></div>
      <div className="card">
        {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton /> : !q.data.length ? <Empty title="没有缺陷" /> : (
          <table className="table responsive"><thead><tr><th>缺陷</th><th>严重度</th><th>诊断</th><th>负责人</th><th>状态</th><th>更新</th><th /></tr></thead><tbody>{q.data.map((d) => <tr key={d.id}><td data-label="缺陷"><b className="small">{d.title}</b><div className="xs muted">用例 {d.case_id} · 运行 {d.run_id}</div></td><td data-label="严重度"><Tag tone={d.severity === "S1" ? "danger" : d.severity === "S2" ? "warning" : "neutral"}>{d.severity}</Tag></td><td data-label="诊断" className="small">{d.diagnosis.summary}<div className="xs muted">{d.diagnosis.suggestion}</div></td><td data-label="负责人"><select className="select sm" value={d.assignee ?? ""} onChange={(e) => void run(() => api.patch(`/testing/defects/${d.id}`, { assignee: e.target.value || null })).then(q.reload)}><option value="">未分派</option>{org.data?.users.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}</select></td><td data-label="状态"><Tag tone={d.status === "closed" || d.status === "verified" ? "success" : d.status === "fixed" ? "info" : "warning"}>{{ open: "新建", triaged: "已确认", fixed: "已修复", verified: "已验证", closed: "已关闭" }[d.status]}</Tag></td><td data-label="更新" className="small">{fmtDate(d.updated_at, true)}</td><td>{next[d.status] && <Button size="sm" onClick={() => void run(() => api.patch(`/testing/defects/${d.id}`, { status: next[d.status] }), { success: "已更新" }).then(q.reload)}>{({ triaged: "确认", fixed: "标记已修复", closed: "关闭" } as Record<string, string>)[next[d.status]]}</Button>}</td></tr>)}</tbody></table>
        )}
      </div>
    </div>
  );
}

export function CiPage() {
  const suites = useApi<Suite[]>("/testing/suites");
  const [runId, setRunId] = useState<string | null>(null);
  const { run } = useAction();
  const yaml = `# .github/workflows/platform-regression.yml（示例，需后端交付后启用）
on: [pull_request]
jobs:
  regression:
    runs-on: ubuntu-latest
    steps:
      - name: 触发平台回归（隔离沙箱）
        run: |
          RUN=$(curl -sf -X POST "$PLATFORM_URL/api/platform/v1/testing/runs" \\
            -H "Authorization: Bearer $PLATFORM_CI_TOKEN" -H "Idempotency-Key: $GITHUB_RUN_ID" \\
            -H "Content-Type: application/json" \\
            -d '{"suite_id":"suite-core","trigger":"ci","ci":{"commit":"'$GITHUB_SHA'","branch":"'$GITHUB_HEAD_REF'","pipeline":"'$GITHUB_RUN_ID'"}}' | jq -r .id)
          for i in $(seq 1 60); do
            S=$(curl -sf -H "Authorization: Bearer $PLATFORM_CI_TOKEN" "$PLATFORM_URL/api/platform/v1/testing/runs/$RUN" | jq -r .status)
            [ "$S" = passed ] && exit 0; [ "$S" = failed ] || [ "$S" = error ] && break; sleep 10; done
          curl -sf -H "Authorization: Bearer $PLATFORM_CI_TOKEN" "$PLATFORM_URL/api/platform/v1/testing/runs/$RUN/junit" | jq -r .content > junit.xml
          exit 1`;
  return (
    <div className="page">
      <div className="page-head"><div><h1>CI/CD 集成</h1><div className="sub">流水线通过 API 触发套件、轮询状态、下载 JUnit；CI 令牌为服务账号，权限仅限 lc.test:run</div></div></div>
      <div className="grid g2">
        <div className="card"><div className="hd"><h3>集成方式</h3><Tag tone="warning" plain>后端接口待交付</Tag></div><div className="bd col gap-3 small">
          <div>1. 在密钥库创建 CI 服务账号令牌（仅 <code>lc.test:run</code>、<code>lc.test:read</code>）。</div>
          <div>2. 流水线调用 <code>POST /api/platform/v1/testing/runs</code>（带 <code>Idempotency-Key</code>，重复触发不重复运行）。</div>
          <div>3. 轮询 <code>GET /testing/runs/{"{id}"}</code> 或订阅 Webhook <code>testing.run.finished</code>。</div>
          <div>4. 下载 <code>/testing/runs/{"{id}"}/junit</code> 作为测试报告产物；失败自动生成缺陷。</div>
          <div>5. CI 只能运行已评审用例；默认隔离沙箱，预发环境需测试负责人授权。</div>
        </div></div>
        <div className="card"><div className="hd"><h3>模拟一次 CI 触发</h3></div><div className="bd col gap-3"><span className="small muted">以当前身份模拟流水线触发（trigger=ci），验证“未评审用例不能进入 CI”的规则。</span><div className="row wrap">{suites.data?.map((s) => <Button key={s.id} size="sm" icon={<GitBranch size={13} />} onClick={() => void run(() => api.post<TestRun>("/testing/runs", { suite_id: s.id, trigger: "ci", ci: { commit: "a1b2c3d4e5", branch: "feature/x", pipeline: "local-sim" } }), { success: "CI 运行已启动" }).then((r) => r && setRunId(r.id))}>{s.name}</Button>)}</div></div></div>
      </div>
      <div className="card mt-4"><div className="hd"><h3>GitHub Actions 示例</h3></div><div className="bd"><pre className="code-view">{yaml}</pre></div></div>
      {runId && <RunDrawer id={runId} onClose={() => setRunId(null)} />}
    </div>
  );
}
