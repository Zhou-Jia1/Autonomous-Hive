import { useState } from "react";
import { Activity, ArrowRight, Boxes, ChevronDown, Download, FileSearch, FileText, Network, Plus, ShieldCheck, Upload } from "lucide-react";
import { ReportCenter } from "./ReportCenter";
import type { ReportFormat } from "./api";
import { CoverageGraph } from "./CoverageGraph";
import { RunDetail } from "./RunDetail";
import { ProjectReview } from "./ProjectReview";
import { Data, Empty, Heading, Notice, Panel, RecordButton, Status } from "./components";
import { activeRun, capabilitiesFrom, checkLabel, checksFrom, grantUsable, stamp, statusLabel, text, title } from "./model";
import type { Catalog, Inspect, Row, View, Workspace } from "./model";
import "./test-overview.css";

export type FormName = "project" | "run" | "asset" | "asset_import" | "finding" | "traffic" | "report";
type Props = { workspace: Workspace; catalog: Catalog; view: View; busy: boolean; open: (form: FormName) => void; inspect: (selection: Inspect) => void; selected: Inspect | null; go: (view: View) => void; runId: string; selectRun: (id: string) => void; runAction: (run: Row, verb: string) => void; download: (report: Row, format?: ReportFormat) => void; failure: (fault: unknown) => void };

export function WorkspaceView(props: Props) {
  const { workspace: space, view, inspect, open } = props;
  if (view === "coverage") return <CoverageGraph workspace={space} inspect={inspect} selected={props.selected} />;
  if (view === "overview") return <Overview {...props} />;
  if (view === "assets") return <Assets {...props} />;
  if (view === "runs") return <Runs {...props} />;
  if (view === "findings") return <Findings {...props} />;
  if (view === "evidence") return <Evidence {...props} />;
  if (view === "events") return <Events {...props} />;
  if (view === "scope") return <Scope {...props} />;
  if (view === "reports") return <Reports {...props} />;
  if (view === "capabilities") return <Capabilities catalog={props.catalog} />;
  return <Empty title="选择工作区视图" action={<button onClick={() => open("project")}>配置项目</button>} />;
}

export function canStartProjectTest(project: Row | null | undefined, grants: Row[]) {
  return !!project && project.status !== "archived" && grants.some(grant =>
    grant.id === project.grant_id && grantUsable(grant) && Array.isArray(grant.tools)
    && grant.tools.some((name: string) => ["*", "security.*", "security.check.execute"].includes(name)));
}

function runTime(value: unknown) {
  if (typeof value === "string" && !/^-?\d+(?:\.\d+)?$/.test(value.trim())) {
    const parsed = Date.parse(value);
    return Number.isFinite(parsed) ? parsed : -Infinity;
  }
  if (typeof value !== "number" && !(typeof value === "string" && value.trim())) return -Infinity;
  const n = Number(value);
  const ms = Math.abs(n) < 1e11 ? n * 1000 : n;
  return Number.isFinite(ms) && Math.abs(ms) <= 8.64e15 ? ms : -Infinity;
}

function byNewest(a: Row, b: Row) {
  const left = runTime(a.created_at), right = runTime(b.created_at);
  return left === right ? 0 : right > left ? 1 : -1;
}

export function featuredTestRun(runs: Row[]) {
  let featured: Row | undefined;
  let bestPriority = -1, bestTime = -Infinity;
  for (const run of runs) {
    const priority = run.status === "running" ? 3 : !activeRun(run) ? 0 : run.status === "queued" ? 1 : 2;
    const created = runTime(run.created_at);
    if (priority > bestPriority || (priority === bestPriority && created >= bestTime)) {
      featured = run; bestPriority = priority; bestTime = created;
    }
  }
  return featured;
}

export function linkedTestRecords(space: Workspace, run: Row) {
  const assetIds = new Set(Array.isArray(run.assets) ? run.assets : []);
  const belongs = (row: Row) => !row.project_id || row.project_id === space.project.id;
  const bound = (rows: Row[]) => rows.filter(row => belongs(row) && row.run_id === run.id).sort(byNewest);
  return {
    assets: space.assets.filter(row => belongs(row) && assetIds.has(row.id)),
    evidence: bound(space.evidence), findings: bound(space.findings), reports: bound(space.reports),
  };
}

const resourceViews = [
  { view: "assets", label: "资产", icon: Boxes }, { view: "evidence", label: "证据", icon: FileSearch },
  { view: "findings", label: "发现", icon: ShieldCheck }, { view: "reports", label: "报告", icon: FileText },
] as const;

function currentScope(space: Workspace) {
  if (space.project.environment === "lab") return "平台隔离实验室";
  if (space.project.environment === "source") {
    const sources = Array.isArray(space.project.source_ids) ? space.project.source_ids : [];
    return sources.length ? `${sources.length} 个已登记的源码快照` : "尚未选择源码快照";
  }
  const targets = Array.isArray(space.project.targets) ? space.project.targets : [];
  return targets.map((target: Row) => [target.url, target.path_prefix && target.path_prefix !== "/" ? target.path_prefix : ""]
    .filter(Boolean).join(" · ")).filter(Boolean).join("、") || "尚未配置目标";
}

function Overview(props: Props) {
  const { workspace: space, go, open, inspect } = props;
  const projectRuns = space.runs.filter(row => row.id && (!row.project_id || row.project_id === space.project.id));
  const run = featuredTestRun(projectRuns);
  const related = run && linkedTestRecords(space, run);
  const canStart = canStartProjectTest(space.project, props.catalog.grants);
  const checks = run && (run.checks || run.check_ids);
  const observations = space.findings.filter(row => row.classification === "observation").length;
  const candidates = space.findings.filter(row => row.classification === "candidate").length;
  const confirmed = space.findings.filter(row => row.classification === "vulnerability" && row.status === "confirmed").length;
  const created = runTime(run?.created_at);
  const targets = Array.isArray(run?.assets) ? run.assets : [];
  const stage = run && activeRun(run) ? "当前测试" : "最近一次测试";

  return <div className="st-overview">
    <ProjectReview key={space.project.id} project={space.project} active={projectRuns.some(activeRun)} go={go} failure={props.failure} />
    <section className="st-test-card" aria-label="项目测试">
      <header><span><Activity size={19} aria-hidden="true" />{run ? stage : "项目测试"}</span>
        <button onClick={() => go("runs")}>全部运行<ArrowRight size={14} aria-hidden="true" /></button></header>
      {run && related ? <>
        <div className="st-test-body">
          <div className="st-test-title"><h2>{run.goal || run.title || "安全测试运行"}</h2><Status value={run.status} /></div>
          <dl className="st-facts">
            <div><dt>运行编号</dt><dd><code>{run.id}</code></dd></div>
            <div><dt>创建时间</dt><dd>{Number.isFinite(created) ? stamp(new Date(created).toISOString()) : "未知"}</dd></div>
            <div><dt>执行方式</dt><dd>{statusLabel(run.execution || run.mode)}</dd></div>
            <div className="st-fact-wide"><dt>本次测试资产</dt><dd>{targets.length ? [
              ...targets.slice(0, 2).map((assetId: string) => {
                const asset = related.assets.find(row => row.id === assetId);
                return asset ? text(asset.canonical_url || asset.url || asset.name || asset.id) : String(assetId);
              }), ...(targets.length > 2 ? [`共 ${targets.length} 项`] : []),
            ].join("、") : "运行尚未记录目标资产"}</dd></div>
            {Array.isArray(checks) && checks.length > 0 && <div className="st-fact-wide"><dt>本次检查</dt><dd>{checks.map(checkLabel).join("、")}</dd></div>}
          </dl>
          {(run.error || run.blocked_reason) && <Notice error>{text(run.error || run.blocked_reason)}</Notice>}
          <div className="st-actions"><button className="sc-primary" onClick={() => { props.selectRun(run.id); go("runs"); }}>查看本次运行<ArrowRight size={15} aria-hidden="true" /></button>
            <button onClick={() => go("scope")}>查看项目范围</button></div>
        </div>
        <div className="st-resources" aria-label="本次测试关联资料">{resourceViews.map(({view, label, icon: Icon}) =>
          <details key={view}><summary><Icon size={16} aria-hidden="true" /><span>关联{label}</span><b>{related[view].length}</b><ChevronDown aria-hidden="true" size={14} /></summary>
            <div>{related[view].length === 0 && <p>本次测试暂无可读的关联{label}。</p>}
              {related[view].map(row => <button key={row.id} disabled={view === "reports" && props.busy} onClick={() => {
                if (view === "reports") { props.download(row); return; }
                go(view); inspect({ kind: view === "assets" ? "asset" : view === "findings" ? "finding" : "evidence", row });
              }}>{view === "reports" ? "下载 " : ""}{title(row)}{view === "reports" ? <Download size={14} aria-hidden="true" /> : <ArrowRight size={14} aria-hidden="true" />}</button>)}
              <button className="st-all" onClick={() => go(view)}>查看项目全部{label}</button>
            </div>
          </details>)}</div>
      </> : <div className="st-test-body">
        <h2>还没有测试运行</h2><p>先核对项目范围和允许检查，再启动第一次测试。</p>
        <dl className="st-facts"><div className="st-fact-wide"><dt>项目范围</dt><dd>{currentScope(space)}</dd></div></dl>
        <div className="st-actions"><button onClick={() => go("scope")}>查看范围与规则</button>
          {canStart && <button className="sc-primary" disabled={props.busy} onClick={() => open("run")}>选择检查并启动测试</button>}</div>
        {!canStart && <p>启动测试需要当前项目具备有效的安全检查执行授权，并处于可执行状态。</p>}
      </div>}
    </section>
    <section className="st-project-results" aria-label="项目测试结果">
      <button onClick={() => go("findings")}><span>已确认漏洞</span><strong>{confirmed}</strong><small>配置观察 {observations} · 漏洞候选 {candidates}</small></button>
      <button onClick={() => go("events")}><span>项目执行记录</span><strong>{space.events.length}</strong><small>查看事件与状态变化</small></button>
    </section>
    <CoverageGraph workspace={space} inspect={inspect} selected={props.selected} />
  </div>;
}

function Assets({ workspace, inspect, open }: Props) {
  const [query, setQuery] = useState("");
  const assets = workspace.assets.filter(row => JSON.stringify([row.name, row.url, row.canonical_url, row.asset_type, row.discovery_source, row.source]).toLowerCase().includes(query.toLowerCase()));
  return <><Heading title="资产清单" description="规范化地址与来源独立保存；发现资产不会自动扩大测试范围。">{workspace.project.environment === "authorized_http" && <button onClick={() => open("asset_import")}><Upload size={15} />导入资产</button>}{workspace.project.environment !== "lab" && <button onClick={() => open("asset")}><Plus size={15} />登记资产</button>}</Heading><div className="sc-toolbar"><input aria-label="筛选资产" type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索名称、URL 或来源" /><span>{assets.length} / {workspace.assets.length} 项</span></div>{assets.length ? <div className="sc-table-scroll"><table className="sc-table"><thead><tr><th>资产 / URL</th><th>类型</th><th>范围</th><th>来源</th><th>更新时间</th></tr></thead><tbody>{assets.map(row => <tr key={row.id}><td><button className="sc-table-button" onClick={() => inspect({ kind: "asset", row })}><strong>{title(row)}</strong><small>{text(row.canonical_url || row.url || row.id)}</small></button></td><td>{text(row.asset_type)}</td><td><Status value={row.scope_status || (row.in_scope === true ? "active" : row.in_scope === false ? "out_of_scope" : row.status || "unknown")} /></td><td>{text(row.discovery_source || row.source || row.origin)}</td><td>{stamp(row.updated_at || row.created_at)}</td></tr>)}</tbody></table></div> : <Empty title={query ? "没有匹配的资产" : "还没有登记资产"} action={!query && workspace.project.environment !== "lab" && <button onClick={() => open("asset")}>登记授权资产</button>}>{query ? "调整搜索词后重试。" : "HTTP 项目可登记当前授权范围中的 URL；实验室与源码运行会记录对应实际资产。"}</Empty>}</>;
}

function Runs(props: Props) {
  const { workspace, runId, selectRun } = props, selected = workspace.runs.find(run => run.id === runId);
  const canStart = canStartProjectTest(workspace.project, props.catalog.grants);
  return <><Heading title="运行与工蜂" description="运行、任务完成与漏洞验证各自保留状态。"><button className="sc-primary" disabled={props.busy || !canStart} onClick={() => props.open("run")}><Plus size={15} />启动测试</button></Heading>{workspace.runs.length ? <div className="sc-runs-layout"><div className="sc-run-list">{[...workspace.runs].reverse().map(run => <button className={`sc-run-card${run.id === runId ? " selected" : ""}`} key={run.id} onClick={() => selectRun(run.id)}><div><Status value={run.status} /><time>{stamp(run.created_at)}</time></div><strong>{run.goal || run.title || "安全测试运行"}</strong><small>{run.id}</small><span>{statusLabel(run.execution || run.mode)} · {run.task_id ? `任务 ${String(run.task_id).slice(0, 9)}` : "任务尚未登记"}</span></button>)}</div>{selected ? <RunDetail key={selected.id} run={selected} busy={props.busy} action={props.runAction} failure={props.failure} /> : <Empty title="选择一次运行">查看根任务、工蜂协作、工具操作和实际检查回执。</Empty>}</div> : <Empty title="还没有运行记录" action={<button className="sc-primary" disabled={props.busy || !canStart} onClick={() => props.open("run")}>启动第一次测试</button>}>确定性检查可在无需模型的情况下保留真实请求证据。</Empty>}</>;
}

function Findings({ workspace, inspect, open }: Props) {
  const [classification, setClassification] = useState("all"), [query, setQuery] = useState("");
  const findings = workspace.findings.filter(row => (classification === "all" || row.classification === classification) && JSON.stringify([row.title, row.description, row.id]).toLowerCase().includes(query.toLowerCase()));
  return <><Heading title="观察与问题" description="配置观察、漏洞候选与已验证漏洞分开评估。"><button onClick={() => open("finding")}><Plus size={15} />登记观察 / 候选</button></Heading><div className="sc-toolbar"><input aria-label="搜索问题" type="search" placeholder="搜索标题或说明" value={query} onChange={event => setQuery(event.target.value)} /><select aria-label="证据等级" value={classification} onChange={event => setClassification(event.target.value)}><option value="all">全部证据等级</option><option value="observation">配置观察</option><option value="candidate">漏洞候选</option><option value="vulnerability">已验证漏洞</option></select></div><Notice>确认漏洞需要独立验证回执。配置观察与静态候选不自动升级为高危或已确认漏洞。</Notice>{findings.length ? <div className="sc-finding-list">{findings.map(row => <button className="sc-finding" key={row.id} onClick={() => inspect({ kind: "finding", row })}><div><Status value={row.classification} /><Status value={row.severity} /><Status value={row.status} /></div><h3>{title(row)}</h3><p>{text(row.description, "尚无说明")}</p><footer><span>{(row.evidence_ids || []).length} 份关联证据 · {stamp(row.created_at)}</span><span>查看与复核<ArrowRight size={13} /></span></footer></button>)}</div> : <Empty title={query || classification !== "all" ? "没有匹配的问题" : "尚无观察与问题"}>执行实际检查或导入证据后，在这里跟进观察与候选。空列表不代表目标安全。</Empty>}</>;
}

function Evidence({ workspace, inspect, open }: Props) {
  const [tab, setTab] = useState("evidence"), [query, setQuery] = useState("");
  const records = (tab === "evidence" ? workspace.evidence : workspace.traffic).filter(row => JSON.stringify(row).toLowerCase().includes(query.toLowerCase()));
  return <><Heading title="证据与流量" description="脱敏、持久化与内容摘要先于分析；原始记录按当前项目权限读取。">{workspace.project.environment === "authorized_http" && <button onClick={() => open("traffic")}><Upload size={15} />导入 HAR</button>}</Heading><div className="sc-toolbar"><div className="sc-segment"><button className={tab === "evidence" ? "selected" : ""} onClick={() => setTab("evidence")}>证据 {workspace.evidence.length}</button><button className={tab === "traffic" ? "selected" : ""} onClick={() => setTab("traffic")}>流量 {workspace.traffic.length}</button></div><input aria-label="搜索证据与流量" type="search" placeholder="筛选 URL、摘要或编号" value={query} onChange={event => setQuery(event.target.value)} /></div>{records.length ? <div className="sc-evidence-list">{records.map((row, index) => <RecordButton key={row.id || index} row={{ ...row, name: row.name || row.title || row.url || row.request?.url || row.id }} onClick={() => inspect({ kind: tab === "evidence" ? "evidence" : "traffic", row })}><small>{tab === "evidence" ? `${text(row.evidence_type)} · ${text(row.sha256 || row.digest || row.content_hash)}` : `${text(row.method || row.request?.method)} · ${text(row.status_code || row.response?.status)} · ${text(row.evidence_id)}`}</small><small>{stamp(row.created_at)} · {text(row.run_id, "独立导入")}</small></RecordButton>)}</div> : <Empty title={query ? "没有匹配记录" : tab === "traffic" ? "尚无流量记录" : "尚无证据记录"} action={!query && workspace.project.environment === "authorized_http" && <button onClick={() => open("traffic")}>导入授权 HAR</button>}>{query ? "调整筛选后重试。" : "请求执行器或 HAR 导入会创建真实记录；证据内容在每次打开时重新鉴权。"}</Empty>}</>;
}

function eventTitle(event: Row) { return text(event.event_type || event.type || event.action || event.name, "项目事件"); }
function Events({ workspace, inspect }: Props) {
  const [query, setQuery] = useState("");
  const events = [...workspace.events].reverse().filter(event => JSON.stringify(event).toLowerCase().includes(query.toLowerCase()));
  return <><Heading title="执行记录" description="真实项目事件与运行变化，保留失败原因及来源编号。" /><div className="sc-toolbar"><input aria-label="筛选执行记录" type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索事件、运行或错误" /><span>{events.length} 条</span></div>{events.length ? <ol className="sc-timeline">{events.map((event, index) => <li key={event.id || index}><span className="sc-timeline-dot" /><button onClick={() => inspect({ kind: "event", row: event })}><time>{stamp(event.created_at)}</time><div><strong>{eventTitle(event)}</strong><p>{text(event.message || event.summary || event.payload?.reason || event.run_id || event.id)}</p></div><Status value={event.status || event.payload?.status || "observed"} /></button></li>)}</ol> : <Empty title="没有匹配的执行记录">真实执行事件会出现在这里，事件数量不代表检查覆盖率。</Empty>}</>;
}

function Scope({ workspace, catalog, open }: Props) {
  const project = workspace.project, grant = catalog.grants.find(row => row.id === project.grant_id), environments: Record<string, string> = { authorized_http: "已授权 HTTP 目标", lab: "平台隔离实验室", source: "已上传源码分析" };
  return <><Heading title="范围与规则" description="当前范围与现有授权取交集；范围变更后旧任务的执行代际失效。"><button onClick={() => open("project")}>编辑范围与规则</button></Heading><div className="sc-scope-grid"><Panel title="项目目标"><h3 className="sc-project-goal">{project.name}</h3><p className="sc-paragraph">{text(project.description, "尚未填写目标说明")}</p><Data row={{ environment: environments[project.environment] || project.environment, grant_id: project.grant_id, provider_id: project.provider_id || "确定性检查不使用模型", version: project.version, status: project.status }} /></Panel><Panel title="执行授权"><h3 className="sc-project-goal">{grant ? title(grant) : "原授权当前不可读或已撤销"}</h3>{grant ? <Data row={grant} omit={["id", "name"]} /> : <Notice error>请刷新授权配置。读取项目不意味着当前授权允许继续执行。</Notice>}<a className="sc-module-link" href="/legacy/index.html">打开既有能力与授权管理 ↗</a></Panel></div><Panel title={project.environment === "source" ? "源码范围" : "授权目标"}>{project.environment === "source" ? (project.source_ids || []).map((source: string) => <code className="sc-source-id" key={source}>{source}</code>) : project.environment === "lab" ? <Notice>使用平台创建的固定隔离站点；不接受用户指定 localhost 地址或任意宿主机路径。</Notice> : (project.targets || []).map((target: Row, index: number) => <div className="sc-target" key={`${target.url}:${index}`}><Network size={17} /><div><strong>{target.url}</strong><small>路径前缀 {target.path_prefix || "/"} · {target.include_subdomains ? "包括授权子域名" : "仅此主机"}</small></div><Status value="active" /></div>)}</Panel><Panel title="允许的检查"><div className="sc-check-cards">{(project.allowed_checks || []).map((check: string) => <div key={check}><FileSearch size={16} /><strong>{checkLabel(check)}</strong><code>{check}</code></div>)}</div></Panel></>;
}

function Reports({ workspace, open, download, busy, failure }: Props) {
  return <ReportCenter key={workspace.project.id} projectId={workspace.project.id} reports={workspace.reports}
    create={() => open("report")} download={download} busy={busy} failure={failure} />;
}

export function Capabilities({ catalog }: { catalog: Catalog }) {
  const checks = checksFrom(catalog.capabilities), adapters = capabilitiesFrom(catalog.capabilities);
  const modules = [{ title: "模型与执行授权", body: "复用现有模型连接、能力授权和预算。", href: "/legacy/index.html" }, { title: "技能、记忆与媒体", body: "在普通助理内管理已拥有的能力与私有经验。", href: "/assistant/" }, { title: "源码与编码工作台", body: "读取已有快照，上传获授权的源码 ZIP。", href: "/legacy/coding.html" }, { title: "执行电脑与设备", body: "复用普通助理中的设备、连接与人工控制租约。", href: "/assistant/?view=devices" }];
  return <><Heading title="能力与适配器" description="可发现的检查合同与当前依赖状态；外部扫描器以服务端健康检查为准。" /><Panel title="受控检查注册表">{checks.length ? <div className="sc-adapter-grid">{checks.map(check => <article className="sc-adapter" key={check.id || check.check_id}><h3>{checkLabel(check.check_id || check.id)}</h3><code>{check.check_id || check.id}</code><p>{text(check.description || check.effect || check.effect_class, "受项目、授权与执行代际约束")}</p><Status value={check.available === false ? "unavailable" : check.status || "available"} /><details><summary>输入、证据与效果合同</summary><Data row={check} /></details></article>)}</div> : <Empty title="服务尚未返回检查注册表">刷新工作区以读取当前已安装的检查合同。</Empty>}</Panel><Panel title="外部与隔离适配器">{adapters.length ? <div className="sc-adapter-grid">{adapters.map(adapter => <article className="sc-adapter" key={adapter.id || adapter.name}><div className="sc-row"><h3>{title(adapter)}</h3><Status value={adapter.available === true ? "available" : adapter.status || "unavailable"} /></div><p>{text(adapter.reason || adapter.message || adapter.description, adapter.available ? "依赖可用，执行时仍核对当前授权。" : "依赖尚未就绪。")}</p><details><summary>查看适配器合同</summary><Data row={adapter} /></details></article>)}</div> : <Empty title="没有返回外部适配器状态">当前未知，不能推断扫描器或隔离执行环境已经安装。</Empty>}</Panel><Heading title="已有蜂巢能力" description="共享同一账户、模型、任务与设备配置。" /><div className="sc-module-grid">{modules.map(module => <a key={module.title} href={module.href}><h3>{module.title}<ArrowRight size={15} /></h3><p>{module.body}</p></a>)}</div></>;
}
