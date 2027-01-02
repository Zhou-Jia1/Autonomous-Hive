import { useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Download, ExternalLink, FileJson, Search } from "lucide-react";
import { Button, Drawer, Empty, Tabs, Tag } from "../../ui/kit.tsx";
import { Bars, Donut } from "../../ui/charts.tsx";
import { navigate } from "../../app/session.tsx";
import { buildMatrix, CATEGORIES, FEATURE_COUNT, type MatrixRow } from "../../core/matrix.ts";
import { BASELINE, BASELINE_STATUS_LABEL } from "../../core/baseline.ts";
import { FLOWS } from "../../core/flows.ts";
import { buildOpenApi } from "../../core/contract.ts";
import { entityDef, maybeEntity } from "../../core/registry.ts";
import { MODULES } from "../../app/nav.ts";

const download = (name: string, content: string, type = "application/json") => { const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([content], { type })); a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000); };
const FE_LABEL: Record<string, [string, "success" | "info" | "warning" | "muted"]> = { complete: ["专用页面", "success"], generic: ["通用工作区", "info"], partial: ["部分", "warning"], none: ["无", "muted"] };
const INT_LABEL: Record<string, [string, "info" | "live" | "warning"]> = { contract_mock: ["契约模拟", "info"], "contract_mock+existing_live": ["契约模拟 + 现有接口", "live"], external_required: ["需外部服务", "warning"] };
// Entities exercised end-to-end by the seed flows (the seed test asserts every step succeeds) and by kernel unit tests.
const KERNEL_TESTED = new Set(["erp.sales_order", "fin.account", "fin.payment", "fin.voucher"]);
const FLOW_TESTED = new Set(FLOWS.flatMap((f) => f.steps.map((s) => s.entity)));
const PAGE_OF: Record<string, string> = Object.fromEntries(MODULES.flatMap((m) => m.items.map((i) => [i.page ?? i.entity ?? "", `#/m/${m.key}/${i.key}`])));

interface Row extends MatrixRow { baseline: string; baselineRefs: string[]; flowTested: boolean }
function rows(): Row[] {
  const base = buildMatrix(KERNEL_TESTED, new Set());
  let k = 0;
  return CATEGORIES.flatMap((c, ci) => c.features.map((_, fi) => { const r = base[k++]; const b = BASELINE[ci]?.items[fi]; return { ...r, baseline: b?.[1] ?? "unverified", baselineRefs: b?.[2] ?? [], flowTested: r.entities.some((e) => FLOW_TESTED.has(e)) }; }));
}

// ---------------------------------------------------------------- feature status matrix
export function MatrixPage() {
  const all = useMemo(rows, []);
  const [f, setF] = useState({ q: "", cat: "", fe: "", integ: "", ext: false });
  const [open, setOpen] = useState<Row | null>(null);
  const shown = all.filter((r) => (!f.q || `${r.id} ${r.zh} ${r.en}`.toLowerCase().includes(f.q.toLowerCase())) && (!f.cat || r.category === f.cat) && (!f.fe || r.frontend === f.fe) && (!f.integ || r.integration === f.integ) && (!f.ext || r.external));
  const count = (fn: (r: Row) => boolean) => all.filter(fn).length;
  const exportCsv = () => download(`功能状态矩阵-${new Date().toISOString().slice(0, 10)}.csv`, `﻿编号,类别,功能,English,原系统基线,前端,后端,集成,数据,测试,外部依赖,待决策,页面,对象,接口\n${all.map((r) => [r.id, r.category, r.zh, r.en, BASELINE_STATUS_LABEL[r.baseline], FE_LABEL[r.frontend][0], r.backend === "contract_reference" ? "契约参考实现（浏览器内）" : "契约参考实现 + 现有后端接口", INT_LABEL[r.integration][0], "契约模拟种子数据", [...r.testing, r.flowTested ? "seed-flow" : ""].filter(Boolean).join("/"), r.external ?? "", r.decision ?? "", r.pages.join(" "), r.entities.join(" "), r.apis.join(" ")].map((x) => `"${String(x).replace(/"/g, '""')}"`).join(",")).join("\n")}`, "text/csv");
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>功能状态矩阵</h1><div className="sub">{FEATURE_COUNT} 项逐项追踪：页面、对象、角色、权限、接口、规则、验收标准；前端 / 后端 / 集成 / 测试状态分开标注。“后端”指浏览器内契约参考实现，Python 后端尚未实现 /api/platform/v1——页面能打开不等于后端已交付。</div></div><div className="row"><Button icon={<Download size={14} />} onClick={exportCsv}>导出 CSV</Button><Button icon={<FileJson size={14} />} onClick={() => download("feature-matrix.json", JSON.stringify(all, null, 2))}>导出 JSON</Button></div></div>
      <div className="grid g4" style={{ marginBottom: 16 }}>
        <div className="card stat"><div className="label">专用页面 / 通用工作区</div><div className="value">{count((r) => r.frontend === "complete")} / {count((r) => r.frontend === "generic")}</div><div className="delta muted">部分 {count((r) => r.frontend === "partial")} · 无 {count((r) => r.frontend === "none")}</div></div>
        <div className="card stat"><div className="label">需外部服务</div><div className="value" style={{ color: "var(--warning)" }}>{count((r) => !!r.external)}</div><div className="delta muted">账号/证书/硬件/第三方</div></div>
        <div className="card stat"><div className="label">接入现有已发布接口</div><div className="value">{count((r) => r.integration === "contract_mock+existing_live")}</div><div className="delta muted">其余为契约模拟</div></div>
        <div className="card stat"><div className="label">Python 后端已实现</div><div className="value" style={{ color: "var(--danger)" }}>0</div><div className="delta muted">/api/platform/v1 待后端按契约实现</div></div>
      </div>
      <div className="grid g2" style={{ marginBottom: 16 }}>
        <div className="card"><div className="hd"><h3>原系统基线（交付前，只读盘点）</h3></div><div className="bd row" style={{ justifyContent: "space-around" }}><Donut title="基线状态" data={Object.entries(BASELINE_STATUS_LABEL).map(([k, l]) => ({ label: l, value: count((r) => r.baseline === k) }))} /><span className="xs muted" style={{ maxWidth: 220 }}>来源：随包《当前功能矩阵.json》（N11 运行版本）。本次交付不修改原账本。</span></div></div>
        <div className="card"><div className="hd"><h3>各类别专用页面覆盖</h3></div><div className="bd"><Bars horizontal title="专用页面数" data={CATEGORIES.map((c) => ({ label: c.zh, value: all.filter((r) => r.category === c.zh && r.frontend === "complete").length }))} /></div></div>
      </div>
      <div className="card">
        <div className="toolbar row wrap"><div className="search"><Search size={14} /><input className="input" placeholder="编号或功能名" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} /></div>
          <select className="select sm" style={{ width: 150 }} value={f.cat} onChange={(e) => setF({ ...f, cat: e.target.value })} aria-label="类别"><option value="">全部类别</option>{CATEGORIES.map((c) => <option key={c.code} value={c.zh}>{c.zh}（{c.features.length}）</option>)}</select>
          <select className="select sm" style={{ width: 130 }} value={f.fe} onChange={(e) => setF({ ...f, fe: e.target.value })} aria-label="前端"><option value="">前端：全部</option>{Object.entries(FE_LABEL).map(([k, [l]]) => <option key={k} value={k}>{l}</option>)}</select>
          <select className="select sm" style={{ width: 170 }} value={f.integ} onChange={(e) => setF({ ...f, integ: e.target.value })} aria-label="集成"><option value="">集成：全部</option>{Object.entries(INT_LABEL).map(([k, [l]]) => <option key={k} value={k}>{l}</option>)}</select>
          <label className="row small"><input type="checkbox" checked={f.ext} onChange={(e) => setF({ ...f, ext: e.target.checked })} />仅外部依赖</label><span className="grow" /><span className="small muted">{shown.length} / {all.length}</span></div>
        {!shown.length ? <Empty title="没有符合条件的功能" /> : <div className="table-wrap" style={{ maxHeight: "62vh" }}><table className="table compact responsive"><thead><tr><th>编号</th><th>功能</th><th>原基线</th><th>前端</th><th>集成</th><th>测试</th><th>外部依赖 / 待决策</th></tr></thead><tbody>{shown.map((r) => <tr key={r.id} className="clickable" onClick={() => setOpen(r)}><td data-label="编号" className="mono xs">{r.id}</td><td data-label="功能"><span className="small">{r.zh}</span><div className="xs muted">{r.category} · {r.en}</div></td><td data-label="原基线"><Tag plain tone={r.baseline === "verified" ? "success" : r.baseline === "partial" ? "warning" : r.baseline === "missing" ? "danger" : "muted"}>{BASELINE_STATUS_LABEL[r.baseline]}</Tag></td><td data-label="前端"><Tag tone={FE_LABEL[r.frontend][1]}>{FE_LABEL[r.frontend][0]}</Tag></td><td data-label="集成"><Tag plain tone={INT_LABEL[r.integration][1]}>{INT_LABEL[r.integration][0]}</Tag></td><td data-label="测试" className="xs">{[...r.testing.filter((t) => t !== "contract-schema"), r.flowTested ? "链路种子" : ""].filter(Boolean).join("、") || "契约结构"}</td><td data-label="外部" className="xs">{r.external && <div style={{ color: "var(--warning)" }}>{r.external}</div>}{r.decision && <div style={{ color: "var(--info)" }}>待决策：{r.decision}</div>}</td></tr>)}</tbody></table></div>}
      </div>
      {open && <FeatureDrawer r={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

function FeatureDrawer({ r, onClose }: { r: Row; onClose: () => void }) {
  const list = (title: string, items: string[], mono = false) => items.length ? <div><h4 className="small">{title}</h4><div className={`chips${mono ? " mono" : ""}`}>{items.map((x) => <span key={x} className="chip xs">{x}</span>)}</div></div> : null;
  return (
    <Drawer wide title={`${r.id} · ${r.zh}`} onClose={onClose}>
      <div className="col gap-4" style={{ padding: 16 }}>
        <div className="row wrap"><Tag tone={FE_LABEL[r.frontend][1]}>前端：{FE_LABEL[r.frontend][0]}</Tag><Tag tone="info">后端：{r.backend === "contract_reference" ? "契约参考实现（浏览器内）" : "契约参考 + 现有后端"}</Tag><Tag tone={INT_LABEL[r.integration][1]}>集成：{INT_LABEL[r.integration][0]}</Tag><Tag tone="sim">数据：契约模拟种子</Tag><Tag plain tone="outline">原基线：{BASELINE_STATUS_LABEL[r.baseline]}{r.baselineRefs.length ? `（${r.baselineRefs.join(", ")}）` : ""}</Tag></div>
        {r.note && <div className="callout info small">{r.note}</div>}
        {r.external && <div className="callout warn small">外部依赖：{r.external}</div>}
        {r.decision && <div className="callout info small">待业务决策：{r.decision}</div>}
        <div><h4 className="small">页面</h4><div className="row wrap">{r.pages.map((p) => <Button key={p} size="sm" icon={<ExternalLink size={12} />} onClick={() => { onClose(); navigate(PAGE_OF[p] ?? "#/"); }}>{p}</Button>)}{r.entities.map((e) => <Button key={e} size="sm" icon={<ExternalLink size={12} />} onClick={() => { onClose(); navigate(PAGE_OF[e] ?? "#/"); }}>{maybeEntity(e)?.name ?? e}</Button>)}</div></div>
        {list("角色", r.roles)}
        {list("权限码", r.permissions, true)}
        {list("接口", r.apis, true)}
        {r.rules.length > 0 && <div><h4 className="small">业务规则</h4><ul className="small">{r.rules.map((x) => <li key={x}>{x}</li>)}</ul></div>}
        <div><h4 className="small">验收标准</h4><ol className="small">{r.acceptance.map((x) => <li key={x}>{x}</li>)}</ol></div>
        <div className="xs muted">测试证据：{[...r.testing, r.flowTested ? "seed-flow（六条链路种子在单测中全步骤成功）" : ""].filter(Boolean).join("；")}</div>
      </div>
    </Drawer>
  );
}

// ---------------------------------------------------------------- cross-system flows
export function FlowsPage() {
  const [sel, setSel] = useState(FLOWS[0].id);
  const flow = FLOWS.find((x) => x.id === sel)!;
  const [openStep, setOpenStep] = useState<number | null>(null);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>跨系统业务链路</h1><div className="sub">每个交接点：负责部门与角色、所需权限、传递的数据、状态变化、异常处理。链路在契约内核中可完整执行（种子数据即按这些步骤以各角色身份生成）。</div></div></div>
      <div className="chips" style={{ marginBottom: 12 }}>{FLOWS.map((x) => <button key={x.id} className={`chip${sel === x.id ? " on" : ""}`} onClick={() => { setSel(x.id); setOpenStep(null); }}>{x.name.split("→")[0].trim()}…<span className="n">{x.systems.join("/")}</span></button>)}</div>
      <div className="card"><div className="hd"><div><h3>{flow.name}</h3><div className="small muted">{flow.summary}</div></div></div>
        <div className="bd"><div className="flow-lane">{flow.steps.map((s, i) => <button key={i} className="flow-step" style={{ textAlign: "left", cursor: "pointer", borderColor: openStep === i ? "var(--primary)" : undefined }} onClick={() => setOpenStep(openStep === i ? null : i)}><span className="dept">{s.dept}</span><b>{s.label}</b><span className="xs muted">{maybeEntity(s.entity)?.name ?? s.entity} · {s.action}</span><span className="xs">{s.state.split("→").slice(-1)[0]}</span>{s.exceptions.length > 0 && <Tag plain tone="warning">{s.exceptions.length} 个异常分支</Tag>}</button>)}</div></div>
        {openStep !== null && (() => { const s = flow.steps[openStep]; return <div className="bd" style={{ borderTop: "1px solid var(--line)" }}><div className="kv"><div><div className="k">负责部门</div><div className="v">{s.dept}</div></div><div><div className="k">角色</div><div className="v mono xs">{s.role}</div></div><div><div className="k">权限</div><div className="v mono xs">{s.permission}</div></div><div className="span-3"><div className="k">传递数据</div><div className="v">{s.transfers}</div></div><div className="span-3"><div className="k">状态变化</div><div className="v">{s.state}</div></div><div className="span-3"><div className="k">异常与规则</div><div className="v"><ul className="small">{s.exceptions.map((e) => <li key={e}>{e}</li>)}</ul></div></div></div><Button size="sm" className="mt-3" onClick={() => navigate(PAGE_OF[s.entity] ?? "#/")}>打开 {maybeEntity(s.entity)?.name}</Button></div>; })()}
      </div>
      <div className="grid g3 mt-4">
        <div className="card"><div className="hd"><h3>演示步骤</h3></div><ol className="bd small">{flow.demo.map((d) => <li key={d} style={{ marginBottom: 6 }}>{d}</li>)}</ol></div>
        <div className="card"><div className="hd"><h3>自动化验证</h3></div><ul className="bd small">{flow.tests.map((d) => <li key={d}>{d}</li>)}</ul></div>
        <div className="card"><div className="hd"><h3>已知缺口 / 待决策</h3></div><ul className="bd small">{flow.gaps.map((d) => <li key={d}>{d}</li>)}</ul></div>
      </div>
      <div className="card mt-4"><div className="hd"><h3>部门间数据流（授权共享 · 审批交接 · 同步 · 依赖）</h3></div><table className="table compact"><thead><tr><th>来源</th><th>去向</th><th>方式</th><th>控制</th></tr></thead><tbody>{DATAFLOWS.map((d) => <tr key={d[0] + d[1] + d[2]}><td className="small">{d[0]}</td><td className="small">{d[1]}</td><td className="small">{d[2]}</td><td className="xs">{d[3]}</td></tr>)}</tbody></table></div>
    </div>
  );
}
const DATAFLOWS: Array<[string, string, string, string]> = [
  ["销售部（商贸公司）", "应收组（集团财务共享）", "审批交接：销售订单信用审批", "流程任务派给应收会计；交接时把审批人加入单据参与人（只读该单据，不扩大部门范围）"],
  ["销售部", "计划部（制造公司）", "事件同步：缺货事件 erp.shortage", "事务外发箱同事务写入；计划部订阅方失败重试，死信可重投；MRP 生成建议需人工确认"],
  ["仓储物流部", "财务（总账）", "自动凭证：发运成本、入库暂估", "过账受期间控制（关账期间拒绝）；凭证可追溯到来源单据；冲回生成红字凭证"],
  ["采购部", "应付组", "单据下推：收货 → 应付发票 → 三单匹配", "价格/数量差异超容差进入复核；付款需 SoD（提交人≠审批人≠出纳）"],
  ["人力资源部", "全部系统", "身份同步：入职开通 / 调岗重算 / 离职回收", "hr.provision / hr.revoke 效果；权限变更即时失效缓存；历史单据保留归属"],
  ["人力资源部（薪酬组）", "财务（总账）", "薪资过账凭证", "薪资明细仅薪酬组可见（payroll 敏感级）；财务只看到汇总凭证"],
  ["售后服务部", "仓储 / 财务", "备件领用、服务收费开票", "保内/保外判定决定是否开票；备件出库走库存桶与流水"],
  ["项目管理部", "财务", "里程碑验收 → 按比例开票；工时 → 成本", "开票比例合计 ≤100%；工时审批后计入项目实际成本"],
  ["任意部门", "任意人员", "显式共享（只读/编辑，可设到期）", "共享写入审计；到期自动失效；被共享人仍受字段权限约束"],
  ["业务系统", "AI 平台", "检索与工具调用", "以调用人身份执行；知识库/文档 ACL 在召回前过滤；敏感动作需确认，付款/授权/删除禁止 AI 执行"],
];

// ---------------------------------------------------------------- API contract
export function ContractPage() {
  const spec = useMemo(() => buildOpenApi() as { info: { title: string; version: string; description?: string }; paths: Record<string, Record<string, { summary?: string; tags?: string[]; "x-permission"?: string; "x-contract-status"?: string; "x-transition"?: unknown; parameters?: Array<{ name: string; in: string; required?: boolean }>; requestBody?: unknown; responses?: Record<string, unknown> }>>; components: { schemas: Record<string, unknown> }; "x-conventions"?: Record<string, unknown> }, []);
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [tab, setTab] = useState<"paths" | "conventions" | "schemas">("paths");
  const ops = Object.entries(spec.paths).flatMap(([p, m]) => Object.entries(m).map(([method, op]) => ({ p, method, op }))).filter((x) => !q || `${x.p} ${x.op.summary ?? ""} ${x.op["x-permission"] ?? ""}`.toLowerCase().includes(q.toLowerCase()));
  const groups = ops.reduce<Record<string, typeof ops>>((m, x) => { const g = x.op.tags?.[0] ?? x.p.split("/")[1]; (m[g] ??= []).push(x); return m; }, {});
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>接口契约</h1><div className="sub">{spec.info.title} v{spec.info.version} · {Object.keys(spec.paths).length} 个路径 · {ops.length} 个操作 · {Object.keys(spec.components.schemas).length} 个模型。全部标注 x-contract-status: pending（待后端实现）；不要把这些接口当作已发布功能。已发布接口以随包《接口定义-openapi.json》为准。</div></div><Button kind="primary" icon={<Download size={14} />} onClick={() => download("platform-v1-openapi.json", JSON.stringify(spec, null, 2))}>下载 OpenAPI JSON</Button></div>
      <div className="card">
        <Tabs value={tab} onChange={setTab} items={[{ id: "paths", label: "接口" }, { id: "conventions", label: "通用约定" }, { id: "schemas", label: "数据模型" }]} />
        {tab === "paths" && <><div className="toolbar"><div className="search"><Search size={14} /><input className="input" placeholder="路径、摘要或权限码" value={q} onChange={(e) => setQ(e.target.value)} /></div></div>
          <div className="col" style={{ padding: 8, gap: 2 }}>{Object.entries(groups).map(([g, list]) => <div key={g}><button className="btn ghost" style={{ width: "100%", justifyContent: "flex-start" }} onClick={() => setOpen({ ...open, [g]: !open[g] })}>{open[g] ? <ChevronDown size={13} /> : <ChevronRight size={13} />}<b>{g}</b><span className="pill">{list.length}</span></button>{open[g] && <table className="table compact"><tbody>{list.map((x) => <tr key={x.method + x.p}><td style={{ width: 70 }}><Tag tone={x.method === "get" ? "info" : x.method === "delete" ? "danger" : x.method === "patch" || x.method === "put" ? "warning" : "success"}>{x.method.toUpperCase()}</Tag></td><td className="mono xs">{x.p}</td><td className="small">{x.op.summary}</td><td className="mono xs">{x.op["x-permission"]}</td><td>{x.op["x-contract-status"] && <Tag plain tone="outline">{x.op["x-contract-status"]}</Tag>}</td></tr>)}</tbody></table>}</div>)}</div></>}
        {tab === "conventions" && <pre className="code xs" style={{ margin: 12, maxHeight: "65vh", overflow: "auto" }}>{JSON.stringify(spec["x-conventions"] ?? spec.info.description, null, 2)}</pre>}
        {tab === "schemas" && <div className="col" style={{ padding: 8, gap: 2 }}>{Object.entries(spec.components.schemas).map(([k, s]) => <details key={k}><summary className="small mono">{k}</summary><pre className="code xs">{JSON.stringify(s, null, 2)}</pre></details>)}</div>}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- assessment & phased plan
const ASSESS: Array<[string, "复用" | "改进" | "替换" | "新增", string, string]> = [
  ["蜂巢 Python 后端（system/hive，FastAPI）", "复用", "任务/报告/知识库/授权/工具桥等已发布接口保持不变；平台在其上新增 /api/platform/v1 路由（待实现）", "新增路由需遵循本契约；数据库迁移需新增租户/公司/部门/岗位与业务表"],
  ["企业工作台（/enterprise，React）", "改进", "保留现有入口与用户习惯；新平台从 /legacy/platform.html 进入，二者互相链接", "逐步把工作台菜单迁到平台壳；样式令牌统一"],
  ["蜂巢控制台（/console，Three.js）", "复用", "运维可视化继续独立使用", "无改动"],
  ["已发布 OpenAPI（N11）", "复用", "AI 对话页“现有蜂巢任务”、知识库“已发布接口”面板直接调用现有接口", "不修改、不冒充"],
  ["现有功能基线（562 项 / 243 列项盘点）", "复用", "作为功能矩阵中“原系统基线”列逐项保留", "本交付不修改原账本状态"],
  ["组织/权限模型", "新增", "多公司/部门/岗位/多岗任职/委托/策略/SoD/字段权限的完整模型与执行器", "后端需按 access.ts 规则实现并以数据库行级安全兜底"],
  ["业务对象（约 110 个）与生命周期", "新增", "元数据驱动的实体、状态机、编号、流程、效果（库存、凭证、信用、预留等）", "后端实现时以 core/*.ts 作为可执行规格与测试基准"],
  ["AI 平台（知识库/对话/测试）", "新增", "统一网关、检索、工具注册表、确认执行、执行记录、测试平台", "真实模型与向量嵌入需配置（外部依赖）；当前为确定性规则模拟，已明确标注"],
];
const PHASES: Array<[string, string, string[], string]> = [
  ["阶段 0（本次交付）", "前端完整页面与交互 + 可执行契约", ["统一壳、设计系统、身份与上下文切换", "23 类功能的页面与通用工作区；六条跨系统链路可在契约内核完整运行", "OpenAPI 3.1 契约 + 浏览器内参考实现 + 单元测试", "AI 知识库 / 对话 / 测试平台的完整前端与规则模拟后端"], "已完成（契约模拟）；后端未实现"],
  ["阶段 1", "平台底座后端", ["身份/SSO、组织、权限执行（含行级安全）", "元数据、编号、流程引擎、审计、通知、外发箱", "按契约逐组实现 /api/platform/v1，前端切换“后端”传输验证"], "需后端开发；SSO 需客户 IdP"],
  ["阶段 2", "AI 首发三平台上线", ["模型网关接入真实模型（密钥仅在服务端 vault）", "向量嵌入与索引（pgvector），评测集回归", "测试平台执行器在隔离环境运行"], "需模型账号与成本审批"],
  ["阶段 3", "核心业务（O2C / P2P / MTO / 售后 / H2R / 项目）", ["按链路实现业务对象与效果，迁移主数据与期初", "银行/支付/物流/电子发票集成联调"], "需第三方账号与沙箱"],
  ["阶段 4", "业务 AI 集成与扩展", ["采购、销售库存、OA、MES、审批、商城的 AI：识别需求→检索分析→生成方案→授权执行→验证结果→审计", "小程序/原生 APP/系统推送/地图（外部）"], "按优先级排期"],
];
export function AssessmentPage() {
  return (
    <div className="page">
      <div className="page-head"><div><h1>现状评估与分期计划</h1><div className="sub">对随包源码与资料的评估：哪些复用、改进、替换或新增；依赖、假设、迁移与分期</div></div></div>
      <div className="card"><div className="hd"><h3>评估结论</h3></div><table className="table"><thead><tr><th>组成</th><th>处理</th><th>做法</th><th>影响 / 迁移</th></tr></thead><tbody>{ASSESS.map(([a, b, c, d]) => <tr key={a}><td><b className="small">{a}</b></td><td><Tag tone={b === "复用" ? "success" : b === "改进" ? "info" : b === "替换" ? "warning" : "progress"}>{b}</Tag></td><td className="small">{c}</td><td className="xs">{d}</td></tr>)}</tbody></table></div>
      <div className="grid g2 mt-4">
        <div className="card"><div className="hd"><h3>假设</h3></div><ul className="bd small"><li>“衡远集团”组织与人员为演示数据，用于验证结构与权限，不代表真实组织。</li><li>金额默认人民币，外币按单据锁定汇率折算；税率、个税与社保参数为演示配置，需财务/人事确认。</li><li>跨法人交易的内部定价、信用额度口径、薪资规则等列为“待业务决策”。</li><li>浏览器内契约内核仅用于演示与联调，不承载生产数据。</li></ul></div>
        <div className="card"><div className="hd"><h3>外部依赖</h3></div><ul className="bd small"><li>企业 IdP（OIDC/SAML）用于单点登录</li><li>大模型与嵌入服务账号（密钥仅存服务端 vault）</li><li>银企直连、支付、物流、电子发票、短信/邮件、地图服务</li><li>小程序/APP 主体账号与证书；系统级推送通道</li><li>设备网关（PLC/MES 采集）与扫码枪/PDA 硬件</li></ul></div>
      </div>
      <div className="card mt-4"><div className="hd"><h3>分期交付</h3></div><div className="col" style={{ padding: 12, gap: 10 }}>{PHASES.map(([p, t, items, s]) => <div key={p} className="panel"><div className="row between"><b>{p} · {t}</b><span className="xs muted">{s}</span></div><ul className="small">{items.map((x) => <li key={x}>{x}</li>)}</ul></div>)}</div></div>
      <div className="card mt-4"><div className="hd"><h3>快速核对</h3></div><div className="bd row wrap"><Button onClick={() => navigate("#/m/delivery/delivery.matrix")}>功能状态矩阵</Button><Button onClick={() => navigate("#/m/delivery/delivery.flows")}>跨系统链路</Button><Button onClick={() => navigate("#/m/delivery/delivery.contract")}>接口契约</Button><Button onClick={() => navigate("#/m/test/test.suites")}>运行测试套件</Button><span className="xs muted">{entityDef("erp.sales_order").name}等对象的详细规则见各对象详情页“接口”标签。</span></div></div>
    </div>
  );
}
