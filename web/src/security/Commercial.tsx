import { useCallback, useEffect, useRef, useState } from "react";
import { command, id, protectedContent, request } from "./api";
import { Data, Empty, Heading, Notice, Panel, Status } from "./components";
import { commercialTabs, objectInput, saveBlob, verificationSamples } from "./commercial-model";
import { Intelligence } from "./Intelligence";
import { DeploymentReadiness } from "./DeploymentReadiness";
import type { CommercialTab } from "./commercial-model";
import { items, text, title } from "./model";
import type { Row, Workspace } from "./model";
import "./commercial.css";

type Props = { owner: string; workspace: Workspace; failure: (error: unknown) => void; onProjectCleaned: () => Promise<void> };

export function Commercial({ owner, workspace, failure, onProjectCleaned }: Props) {
  const projectId = String(workspace.project.id), path = `/projects/${id(projectId)}`;
  const [tab, setTab] = useState<CommercialTab>("verify"), [data, setData] = useState<Row>({});
  const tabList = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const list = tabList.current;
    if (!list) return;
    const showSelected = () => {
      const selected = list.querySelector<HTMLElement>('[aria-selected="true"]');
      if (!selected || list.scrollWidth <= list.clientWidth) return;
      const bounds = list.getBoundingClientRect(), item = selected.getBoundingClientRect();
      if (item.left < bounds.left) list.scrollLeft += item.left - bounds.left;
      else if (item.right > bounds.right) list.scrollLeft += item.right - bounds.right;
    };
    showSelected();
    const observer = new ResizeObserver(showSelected);
    observer.observe(list);
    return () => observer.disconnect();
  }, [tab]);
  const [busy, setBusy] = useState(false), [loading, setLoading] = useState(true), [error, setError] = useState("");
  const [revision, refresh] = useState(0), [result, setResult] = useState<Row | null>(null);
  const active = useRef(true), abort = useRef<AbortController | null>(null);
  const downloadAbort = useRef(new AbortController());
  useEffect(() => { active.current = true; downloadAbort.current = new AbortController(); return () => { active.current = false; abort.current?.abort(); downloadAbort.current.abort(); }; }, []);
  const download = async (url: string, filename: string, asJson = false) => {
    const signal = downloadAbort.current.signal;
    const blob = asJson ? new Blob([JSON.stringify(await request(url, { signal }), null, 2)], { type: "application/json" }) : (await protectedContent(url, signal)).blob;
    if (active.current && !signal.aborted) saveBlob(blob, filename);
  };
  useEffect(() => {
    const controller = new AbortController(); abort.current?.abort(); abort.current = controller;
    setLoading(true); setError(""); setData({}); setResult(null);
    const get = (suffix: string) => request(path + suffix, { signal: controller.signal });
    const read = async () => {
      if (tab === "graphs") return get("/assurance/graph");
      if (tab === "goals") { const [goals, regressions] = await Promise.all([get("/assurance/goals"), get("/assurance/regressions")]); return { goals: items(goals), regressions: items(regressions) }; }
      if (tab === "verify") { const [catalogue, results] = await Promise.all([get("/verification/catalogue"), get("/verification/results")]); return { catalogue, results: items(results) }; }
      if (tab === "knowledge") return get("/knowledge");
      if (tab === "governance") return get("/governance");
      if (tab === "credentials") return get("/credentials");
      if (tab === "maintenance") return {};
      if (tab === "intelligence") return get("/intelligence");
      if (tab === "deployment") return get("/deployment-assessments");
      return get("/capability-health");
    };
    void read().then(value => { if (!controller.signal.aborted) setData(value); }).catch(fault => {
      if (!controller.signal.aborted) { setError((fault as Error).message); failure(fault); }
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [path, tab, revision, failure]);
  const perform = useCallback(async (operation: () => Promise<Row | void>, reload = true) => {
    setBusy(true); setError("");
    try { const value = await operation(); if (!active.current) return; if (value) setResult(value); if (reload) { setLoading(true); refresh(value => value + 1); } }
    catch (fault) { if (active.current) { setError((fault as Error).message); failure(fault); } }
    finally { if (active.current) setBusy(false); }
  }, [failure]);
  const mutate = (url: string, body: Row, method = "POST") => command(owner, url, body, method);
  return <section className="sc-commercial"><Heading title="验证工具箱"><button disabled={busy || loading} onClick={() => { setLoading(true); refresh(value => value + 1); }}>刷新当前功能</button></Heading>
    <div ref={tabList} className="sc-commercial-tabs" role="tablist" aria-label="验证工具">{commercialTabs.map(([key, label]) => <button key={key} role="tab" aria-selected={tab === key} disabled={busy} onClick={() => { if (tab !== key) { setLoading(true); setData({}); setResult(null); setTab(key); } }}>{label}</button>)}</div>
    {error && <Notice error>{error}</Notice>}{loading ? <p role="status">正在读取当前项目的真实数据…</p> : <>
      {tab === "graphs" && <Graphs data={data} />}
      {tab === "goals" && <Goals data={data} workspace={workspace} busy={busy} perform={perform} mutate={mutate} path={path} />}
      {tab === "verify" && <Verify data={data} workspace={workspace} busy={busy} perform={perform} mutate={mutate} path={path} />}
      {tab === "knowledge" && <Knowledge data={data} workspace={workspace} busy={busy} perform={perform} mutate={mutate} path={path} download={download} />}
      {tab === "governance" && <Governance key={data.policy?.version} data={data} busy={busy} perform={perform} mutate={mutate} path={path} />}
      {tab === "credentials" && <Credentials data={data} busy={busy} perform={perform} mutate={mutate} path={path} />}
      {tab === "maintenance" && <Maintenance data={data} busy={busy} perform={perform} mutate={mutate} path={path} onCleaned={onProjectCleaned} />}
      {tab === "intelligence" && <Intelligence data={data} workspace={workspace} busy={busy} perform={perform} mutate={mutate} path={path} />}
      {tab === "deployment" && <DeploymentReadiness data={data} busy={busy}
        observe={signal => request(path + "/deployment-observation", { signal })}
        readPage={(offset, signal) => request(path + `/deployment-assessments?offset=${offset}&limit=25`, { signal })}
        onFailure={failure} save={observations => perform(async () => { await mutate(path + "/deployment-assessments", observations); })} />}
      {tab === "delivery" && <Delivery data={data} workspace={workspace} busy={busy} perform={perform} download={download} />}
    </>}{result && <Panel title="本次操作回执"><Data row={result} /></Panel>}
  </section>;
}

type ActionProps = { data: Row; busy: boolean; perform: (op: () => Promise<Row | void>, reload?: boolean) => Promise<void>; mutate: (url: string, body: Row, method?: string) => Promise<Row>; path: string };

function Graphs({ data }: { data: Row }) {
  return <><div className="sc-commercial-grid">{[["asset_graph", "资产关系图"], ["task_graph", "工蜂探索图"]].map(([key, label]) => {
    const graph = data[key] || {}, nodes = items(graph.nodes), edges = items(graph.edges);
    return <Panel key={key} title={label} extra={<small>{nodes.length} 节点 · {edges.length} 关系</small>}>
      {!nodes.length ? <Empty title="暂无图节点">创建资产或运行后，图会从实际数据生成。</Empty> : <><GraphCanvas nodes={nodes} edges={edges} label={label} /><div className="sc-commercial-nodes">{nodes.map((node, i) => <details key={String(node.id || i)}><summary><span>{text(node.label || node.title || node.name || node.url || node.id)}</span><small>{text(node.type || node.kind || node.asset_type)}</small><Status value={node.status || "observed"} /></summary><Data row={node} /></details>)}</div></>}
      {edges.length > 0 && <details className="sc-commercial-detail"><summary>查看关系及血缘</summary><Data row={{ edges }} /></details>}
    </Panel>;
  })}</div><Panel title="主机聚合">{items(data.hosts).map((host, i) => <details key={String(host.host || i)}><summary>{text(host.host || host.hostname || host.id)}</summary><Data row={host} /></details>)}{!items(data.hosts).length && <p>当前项目没有 HTTP 主机资产。</p>}</Panel></>;
}

function GraphCanvas({ nodes, edges, label }: { nodes: Row[]; edges: Row[]; label: string }) {
  const [selected, setSelected] = useState<Row | null>(null);
  const width = 640, height = Math.max(180, Math.ceil(nodes.length / 3) * 90 + 30);
  const positions = new Map(nodes.map((node, index) => [String(node.id), { x: 105 + index % 3 * 210, y: 55 + Math.floor(index / 3) * 90 }]));
  return <><div className="sc-commercial-canvas"><svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={label + "，可点击节点查看详情"}>
    {edges.map((edge, i) => { const start = positions.get(String(edge.source)), end = positions.get(String(edge.target)); return start && end ? <line key={i} x1={start.x} y1={start.y} x2={end.x} y2={end.y} stroke="#8caea8" strokeWidth="1.5" /> : null; })}
    {nodes.map(node => { const point = positions.get(String(node.id))!, name = text(node.label || node.title || node.name || node.url || node.id); return <g key={node.id} role="button" tabIndex={0} aria-label={name} onClick={() => setSelected(node)} onKeyDown={event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setSelected(node); } }}><title>{name}</title><rect x={point.x - 87} y={point.y - 24} width="174" height="48" rx="12" fill={selected?.id === node.id ? "#d5efea" : "#f1f8f6"} stroke="#35897c" /><text x={point.x} y={point.y - 1} textAnchor="middle" fontSize="11" fill="#194e47">{name.length > 21 ? name.slice(0, 20) + "…" : name}</text><text x={point.x} y={point.y + 14} textAnchor="middle" fontSize="9" fill="#55756f">{text(node.type || node.kind)}</text></g>; })}
  </svg></div>{selected && <Data row={selected} />}</>;
}

function Goals({ data, workspace, busy, perform, mutate, path }: ActionProps & { workspace: Workspace }) {
  const [name, setName] = useState(""), [description, setDescription] = useState("");
  const [kind, setKind] = useState("check_completed"), [check, setCheck] = useState(String(workspace.project.allowed_checks?.[0] || ""));
  const [proofs, setProofs] = useState<string[]>([]), [run, setRun] = useState("");
  const [asset, setAsset] = useState(""), [baseline, setBaseline] = useState("");
  const goals = items(data.goals), snapshots = items(data.regressions);
  return <><Panel title="添加可验收目标"><form className="sc-commercial-form" onSubmit={event => { event.preventDefault(); void perform(() => mutate(`${path}/assurance/goals`, {
    title: name, run_id: run || null, proof_ids: proofs,
    criteria: [{ id: crypto.randomUUID(), description, kind, minimum_level: kind === "evidence_present" ? "L1" : kind === "verification_proved" ? "L3" : "L2", ...(asset ? { asset_id: asset } : {}), ...(kind !== "evidence_present" ? { check_id: kind === "verification_proved" ? "payment.hmac" : check } : {}) }],
  })); }}>
    <label>目标名称<input required value={name} onChange={e => setName(e.target.value)} maxLength={200} /></label>
    <label>验收要求<input required value={description} onChange={e => setDescription(e.target.value)} /></label>
    <label>验收依据<select aria-label="验收依据" value={kind} onChange={e => setKind(e.target.value)}><option value="check_completed">检查真实完成（L2）</option><option value="evidence_present">证据已归档（L1）</option><option value="verification_proved">确定性离线支付控制核验（L3）</option></select></label>
    <label>指定运行<select aria-label="指定运行" value={run} onChange={e => setRun(e.target.value)}><option value="">适用于项目所有运行</option>{workspace.runs.map(row => <option key={row.id} value={row.id}>{title(row)}</option>)}</select></label>
    <label>指定资产<select aria-label="指定资产" value={asset} onChange={e => setAsset(e.target.value)}><option value="">项目范围</option>{workspace.assets.map(row => <option key={row.id} value={row.id}>{title(row)}</option>)}</select></label>
    {kind === "check_completed" && <label>检查<select aria-label="检查" value={check} onChange={e => setCheck(e.target.value)}>{(workspace.project.allowed_checks || []).map((value: string) => <option key={value}>{value}</option>)}</select></label>}
    <label>证据引用（可多选）<select aria-label="证据引用（可多选）" multiple value={proofs} onChange={e => setProofs(Array.from(e.target.selectedOptions).map(option => option.value))}>{workspace.evidence.map(row => <option key={row.id} value={row.id}>{text(row.evidence_type)} · {row.id}</option>)}</select></label>
    <button className="sc-primary" disabled={busy || !name || !description}>保存验收目标</button></form></Panel>
    <Panel title="目标与逐条证明">{!goals.length && <p>尚未设定目标。执行成功不等于完成业务目标。</p>}{goals.map(goal => <div className="sc-commercial-record" key={goal.id}><strong>{title(goal)}</strong><Status value={goal.status} /><button disabled={busy} onClick={() => { void perform(() => mutate(`/assurance/goals/${id(goal.id)}/evaluate`, { version: goal.version })); }}>重新验收</button><details><summary>验收条件与证明明细</summary><Data row={goal} /></details></div>)}</Panel>
    <Panel title="离线回归基线"><Notice>只比较保存的回执和证据；缺少复测不能判为已修复，不会重放网络请求。</Notice><div className="sc-actions"><button disabled={busy} onClick={() => { void perform(() => mutate(`${path}/assurance/regressions`, { title: "回归基线", run_id: run || null })); }}>保存当前基线</button><select aria-label="回归基线" value={baseline} onChange={e => setBaseline(e.target.value)}><option value="">选择已保存基线</option>{snapshots.map(row => <option key={row.id} value={row.id}>{title(row)}</option>)}</select><button disabled={busy || !baseline} onClick={() => { void perform(() => mutate(`/assurance/regressions/${id(baseline)}/compare`, { run_id: run || null }), false); }}>与当前回执比较</button></div></Panel>
  </>;
}

function Verify({ data, workspace, busy, perform, mutate, path }: ActionProps & { workspace: Workspace }) {
  const checks = items(data.catalogue?.checks), [checker, setChecker] = useState("access.comparison");
  const [source, setSource] = useState("sample"), [sample, setSample] = useState(JSON.stringify(verificationSamples[checker], null, 2)), [evidence, setEvidence] = useState("");
  const current = checks.find(row => row.id === checker);
  return <><Panel title="只读离线安全核验"><Notice>分析已有样本，不发起绕过、上传、回调或真实支付。样本加密归档；结果仅包含脱敏核验回执。直接输入的密钥会随样本加密保留，用于后续证据复核；不会进入回执或模型上下文。</Notice><form className="sc-commercial-form" onSubmit={event => { event.preventDefault(); void perform(() => mutate(`${path}/verification/results`, { check_id: checker, ...(source === "sample" ? { sample: objectInput(sample) } : { evidence_id: evidence }) }), true); }}>
    <label>核验工具<select aria-label="核验工具" value={checker} onChange={e => { setChecker(e.target.value); setSample(JSON.stringify(verificationSamples[e.target.value] || {}, null, 2)); }}>{checks.map(row => <option key={row.id} value={row.id}>{text(row.name || row.id)}</option>)}</select></label>
    <label>样本来源<select aria-label="样本来源" value={source} onChange={e => setSource(e.target.value)}><option value="sample">输入自有测试样本</option><option value="evidence">使用已有加密证据</option></select></label>
    {source === "sample" ? <label className="sc-commercial-wide">结构化样本（JSON）<textarea aria-label="结构化样本（JSON）" spellCheck={false} rows={14} value={sample} onChange={e => setSample(e.target.value)} /></label> : <label>已有证据<select aria-label="已有证据" value={evidence} required onChange={e => setEvidence(e.target.value)}><option value="">选择证据</option>{workspace.evidence.map(row => <option value={row.id} key={row.id}>{text(row.evidence_type)} · {row.id}</option>)}</select></label>}
    <button className="sc-primary" disabled={busy || !current}>执行离线核验</button></form>
    {current && <details className="sc-commercial-detail"><summary>查看输入格式及核验边界</summary><Data row={current} /></details>}</Panel>
    <Panel title="真实核验记录">{items(data.results).slice().reverse().map(row => <details className="sc-commercial-detail" key={row.id}><summary>{text(checks.find(c => c.id === row.check_id)?.name || row.check_id)}<Status value={row.status} /></summary><Data row={row} /></details>)}{!items(data.results).length && <p>尚无核验记录。缺失样本会返回未知，不能作为安全结论。</p>}</Panel></>;
}

function Knowledge({ data, workspace, busy, perform, mutate, path, download }: ActionProps & { workspace: Workspace; download: (url: string, filename: string, asJson?: boolean) => Promise<void> }) {
  const [name, setName] = useState(""), [domain, setDomain] = useState("web"), [summary, setSummary] = useState("");
  const [reason, setReason] = useState(""), [confirmed, setConfirmed] = useState(false), [query, setQuery] = useState(""), [archive, setArchive] = useState("");
  const [evidenceIds, setEvidenceIds] = useState<string[]>([]);
  const review = (row: Row, decision: string) => { void perform(() => mutate(`/knowledge/proposals/${id(row.id)}/review`, { version: row.version, decision, reason, human_confirmed: confirmed })); };
  return <><Notice>当前采用项目所有者的显式人工复核。草稿、未发布和撤回内容不会进入知识检索；不将其称为独立人员复核。</Notice><Panel title="提出专家知识卡"><form className="sc-commercial-form" onSubmit={event => { event.preventDefault(); void perform(() => mutate(`${path}/knowledge/proposals`, { name, domain, summary, entries: [{ title: name, summary, evidence_ids: evidenceIds }] })); }}><label>知识名称<input required value={name} onChange={e => setName(e.target.value)} /></label><label>专业域<select aria-label="专业域" value={domain} onChange={e => setDomain(e.target.value)}>{[["windows", "Windows与组织环境"], ["ci", "CI/CD与供应链"], ["cloud", "云与容器"], ["java_dotnet", "Java/.NET"], ["network", "网络服务"], ["web", "Web安全"]].map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label><label className="sc-commercial-wide">方法与适用限制<textarea aria-label="方法与适用限制" required rows={5} value={summary} onChange={e => setSummary(e.target.value)} /></label><label>来源证据（必选）<select aria-label="来源证据（必选）" multiple required value={evidenceIds} onChange={e => setEvidenceIds(Array.from(e.target.selectedOptions).map(option => option.value))}>{workspace.evidence.map(row => <option key={row.id} value={row.id}>{text(row.evidence_type)} · {row.id}</option>)}</select></label><button className="sc-primary" disabled={busy || !evidenceIds.length}>保存为待审提案</button><button type="button" disabled={busy || !evidenceIds.length} onClick={() => { void perform(() => mutate(`${path}/knowledge/classify`, { evidence_ids: evidenceIds }), false); }}>按证据元数据识别技术域</button></form></Panel>
    <Panel title="审核与发布"><div className="sc-commercial-form"><label>复核理由<input required value={reason} onChange={e => setReason(e.target.value)} /></label><label className="sc-commercial-checkbox"><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />我已人工复核此变更</label></div>{items(data.proposals).slice().reverse().map(row => <div className="sc-commercial-record" key={row.id}><strong>{text(row.content?.name || title(row))}</strong><Status value={row.status} /><div className="sc-actions">{row.status === "draft" && <><button disabled={busy || !confirmed || !reason} onClick={() => review(row, "approve")}>批准</button><button disabled={busy || !confirmed || !reason} onClick={() => review(row, "reject")}>驳回</button></>}{row.status === "approved" && <button disabled={busy || !confirmed || !reason} onClick={() => review(row, "publish")}>发布知识</button>}{row.status === "published" && <button disabled={busy || !confirmed || !reason} onClick={() => review(row, "revoke")}>撤回版本</button>}</div><details><summary>内容与来源</summary><Data row={row} /></details></div>)}</Panel>
    <Panel title="已发布知识与签名包"><div className="sc-actions"><input aria-label="检索已发布知识" value={query} maxLength={500} onChange={e => setQuery(e.target.value)} placeholder="输入知识关键词" /><button disabled={busy || !query.trim()} onClick={() => { void perform(() => request(`${path}/knowledge/search?q=${encodeURIComponent(query)}`), false); }}>检索已发布知识</button></div>{items(data.packs).map(row => <div className="sc-commercial-record" key={row.id}><strong>{text(row.content?.name || title(row))}</strong><button disabled={busy} onClick={() => { void perform(() => download(`/knowledge/packs/${id(row.id)}/export`, "security-knowledge-pack.json", true), false); }}>导出可信签名包</button></div>)}<label className="sc-commercial-label">导入本站签名的数据包<textarea aria-label="导入本站签名的数据包" rows={4} value={archive} onChange={e => setArchive(e.target.value)} /></label><button disabled={busy || !archive} onClick={() => { void perform(() => mutate(`${path}/knowledge/import`, { archive: objectInput(archive) })); }}>校验签名并导入草稿</button></Panel></>;
}

function Governance({ data, busy, perform, mutate, path }: ActionProps) {
  const policy = data.policy || {}, [profile, setProfile] = useState(policy.profile || "standard");
  const [max, setMax] = useState(policy.max_requests || 10000), [hostMax, setHostMax] = useState(policy.per_host_requests || 5000);
  return <><Panel title="持久请求治理"><Notice>{text(data.semantics)} 档位只约束目标负载；实际速率还受项目已有规则约束。</Notice><form className="sc-commercial-form" onSubmit={event => { event.preventDefault(); void perform(() => mutate(`${path}/governance`, { version: policy.version || 0, profile, max_requests: Number(max), per_host_requests: Number(hostMax) }, "PUT")); }}><label>保护档位<select aria-label="保护档位" value={profile} onChange={e => setProfile(e.target.value)}>{Object.entries(data.profiles || {}).map(([key, value]) => <option key={key} value={key}>{text((value as Row).name)}</option>)}</select></label><label>单次运行总请求预算<input type="number" min={1} max={1000000} value={max} onChange={e => setMax(Number(e.target.value))} /></label><label>单主机请求预算<input type="number" min={1} max={1000000} value={hostMax} onChange={e => setHostMax(Number(e.target.value))} /></label><button className="sc-primary" disabled={busy}>保存保护策略</button></form><p>当前有效速率：{text(data.effective_rps)} 请求/秒；降低额度不会清零历史消耗。</p></Panel><Panel title="各运行真实额度占用">{items(data.usage).map(row => <details className="sc-commercial-detail" key={row.id}><summary>{text(row.run_id)} · 已预留 {text(row.reserved_requests)} 次</summary><Data row={row} /></details>)}{!items(data.usage).length && <p>尚未预留网络请求。</p>}</Panel></>;
}

function Delivery({ data, workspace, busy, perform, download }: { data: Row; workspace: Workspace; busy: boolean; perform: ActionProps["perform"]; download: (url: string, filename: string) => Promise<void> }) {
  const [report, setReport] = useState(workspace.reports[0]?.id || ""), [finding, setFinding] = useState("");
  const downloadReport = () => { void perform(() => download(`/reports/${id(report)}/export${finding ? `?finding_id=${id(finding)}` : ""}`, finding ? "安全问题报告.docx" : "安全测试报告.docx"), false); };
  return <><Panel title="不可变报告 Word 交付"><Notice>导出已保存报告的快照；问题修改后不会改写旧报告。单问题必须存在于选定报告中。</Notice><div className="sc-commercial-form"><label>报告<select aria-label="报告" value={report} onChange={e => setReport(e.target.value)}><option value="">选择已保存报告</option>{workspace.reports.map(row => <option key={row.id} value={row.id}>{title(row)}</option>)}</select></label><label>导出范围<select aria-label="导出范围" value={finding} onChange={e => setFinding(e.target.value)}><option value="">整份报告</option>{workspace.findings.map(row => <option key={row.id} value={row.id}>{title(row)}</option>)}</select></label><button className="sc-primary" disabled={busy || !report} onClick={downloadReport}>下载 Word 报告</button></div></Panel><Panel title="平台运行能力体检"><p>命令存在与适配器可用分别展示，不自动下载或执行外来脚本。</p><Data row={data} /></Panel></>;
}

function Credentials({ data, busy, perform, mutate, path }: ActionProps) {
  const [name, setName] = useState(""), [kind, setKind] = useState("hmac_key"), [secret, setSecret] = useState("");
  const [expiry, setExpiry] = useState(""), [reason, setReason] = useState("");
  return <><Panel title="项目私有凭据保险库"><Notice>凭据按当前账户、组织和项目绑定并加密保存。页面只能查看引用与状态，没有读取明文接口。支付样本可用 credential_id 引用 HMAC 密钥，避免将密钥另存到样本中。</Notice><form className="sc-commercial-form" onSubmit={event => { event.preventDefault(); void perform(async () => { const value = await mutate(`${path}/credentials`, { name, kind, secret, expires_at: expiry ? new Date(expiry).getTime() / 1000 : null }); setSecret(""); return value; }); }}><label>凭据名称<input required value={name} onChange={e => setName(e.target.value)} maxLength={200} /></label><label>凭据类型<select aria-label="凭据类型" value={kind} onChange={e => setKind(e.target.value)}><option value="hmac_key">离线 HMAC 验签密钥</option><option value="api_key">API Key（托管）</option><option value="bearer">访问令牌（托管）</option><option value="password">密码（托管）</option></select></label><label>密钥内容<input type="password" required autoComplete="new-password" value={secret} onChange={e => setSecret(e.target.value)} maxLength={8192} /></label><label>到期时间（留空则不过期）<input type="datetime-local" value={expiry} onChange={e => setExpiry(e.target.value)} /></label><button className="sc-primary" disabled={busy || !name || !secret}>加密保存凭据</button></form><p>当前执行用途仅接入离线支付验签；其余类型提供托管与撤销，不代表已接入外部服务。</p></Panel><Panel title="凭据引用与撤销"><label className="sc-commercial-label">撤销理由<input value={reason} onChange={e => setReason(e.target.value)} maxLength={1000} /></label>{items(data).map(row => <div className="sc-commercial-record" key={row.id}><strong>{text(row.content?.name || title(row))}</strong><Status value={row.status} /><code>{row.id}</code><button disabled={busy || !row.active || !reason.trim()} onClick={() => { void perform(() => mutate(`/credentials/${id(row.id)}/revoke`, { version: row.version, reason })); }}>撤销</button><details><summary>引用元数据</summary><Data row={row} /></details></div>)}{!items(data).length && <p>没有托管凭据；现有平台模型密钥与授权不会被迁入。</p>}</Panel></>;
}

function Maintenance({ busy, perform, mutate, path, onCleaned }: ActionProps & { onCleaned: () => Promise<void> }) {
  const [plan, setPlan] = useState<Row | null>(null), [password, setPassword] = useState(""), [confirmation, setConfirmation] = useState("");
  return <Panel title="当前私有安全项目的数据清理"><Notice>只清理当前选定的安全项目及明确绑定的私有任务数据。账户、模型、授权、其他项目及普通业务数据保留；加密原始文件、审计和操作回执保留，不是安全擦除或整个平台出厂重置。</Notice><div className="sc-commercial-form"><button disabled={busy} onClick={() => { void perform(async () => { setPlan(await mutate(`${path}/maintenance/preview`, {})); setPassword(""); setConfirmation(""); }, false); }}>生成清理预览</button></div>{plan && <><Data row={plan} />{plan.status === "blocked" ? <Notice error>当前有未结束运行、任务或未核对的副作用，不能清理。请先在运行页面处理，再重新生成预览。</Notice> : <form className="sc-commercial-form" onSubmit={event => { event.preventDefault(); void perform(async () => { await mutate(`${path}/maintenance/reset`, { password, confirmation, project_version: plan.project_version, preview_nonce: plan.preview_nonce, snapshot_digest: plan.snapshot_digest }); setPassword(""); await onCleaned(); }, false); }}><label>再次输入当前账户密码<input type="password" autoComplete="current-password" required value={password} onChange={e => setPassword(e.target.value)} /></label><label>输入：确认清理此项目安全数据<input required value={confirmation} onChange={e => setConfirmation(e.target.value)} /></label><button disabled={busy || !password || confirmation !== "确认清理此项目安全数据"}>验证密码并清理本项目</button></form>}</>}</Panel>;
}
