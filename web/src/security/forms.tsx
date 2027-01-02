import { useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import { Plus, Upload } from "lucide-react";
import { api, ApiRequestError } from "../zh/api";
import { Modal, Notice } from "./components";
import { command, id, uploadSource } from "./api";
import { ProjectHttpTargets, projectTarget, targetDraft, type TargetDraft } from "./ProjectHttpTargets";
import { ProjectGrantSummary } from "./ProjectDomainApproval";
import { DraftList, DraftReceipt, draftName } from "./ProjectDrafts";
import { checkLabel, checksFrom, grantUsable, items, title } from "./model";
import type { Catalog, Row, Workspace } from "./model";

type FormProps = { busy: boolean; error: string; close: () => void; save: (body: Row) => Promise<void> };
const defaultChecks: Record<string, string[]> = { authorized_http: ["http.configuration", "http.response"], lab: ["lab.http_fixture"], source: ["source.static_candidates"] };
export const projectDomainDeniedMessage = "目标域名超出当前授权。可以保存草稿，或选择覆盖该目标的已有授权。";

type ProjectProps = FormProps & { catalog: Catalog; owner: string; project?: Row; initialDraft?: Row; startWithDrafts?: boolean; onDraftSaved?: (row: Row) => void; failure: (fault: unknown) => void };
export function ProjectForm(props: ProjectProps) {
  const [opened, setOpened] = useState<{revision: number; row?: Row}>({ revision: 0, row: props.initialDraft });
  return <ProjectEditor key={opened.revision} {...props} draft={opened.row} openDraft={row => setOpened(current => ({ revision: current.revision + 1, row }))} />;
}

function ProjectEditor({ catalog, owner, project, startWithDrafts, draft, openDraft, busy, error, close, save, failure, onDraftSaved }: ProjectProps & { draft?: Row; openDraft: (row: Row) => void }) {
  const initial = project || draft;
  const [configure, setConfigure] = useState(!!project), [showDrafts, setShowDrafts] = useState(!!startWithDrafts && !draft);
  const [saved, setSaved] = useState<Row | undefined>(draft), [draftError, setDraftError] = useState(""), [saving, setSaving] = useState(false);
  const [name, setName] = useState<string>(initial?.name || ""), [description, setDescription] = useState<string>(initial?.description || "");
  const [environment, setEnvironment] = useState(initial?.environment || "authorized_http"), [checks, setChecks] = useState<string[]>(project?.allowed_checks || defaultChecks[initial?.environment || "authorized_http"]);
  const [sources, setSources] = useState<Row[]>([]), [sourceError, setSourceError] = useState("");
  const [sourceIds, setSourceIds] = useState<string[]>(project?.source_ids || []), [providerId, setProviderId] = useState<string>(project?.provider_id || "");
  const [sourceUploading, setSourceUploading] = useState(false), [grantId, setGrantId] = useState(project?.grant_id || catalog.grants.filter(grantUsable)[0]?.id || "");
  const sourceAbort = useRef<AbortController | null>(null);
  useEffect(() => () => sourceAbort.current?.abort(), []);
  const [draftTargets, setDraftTargets] = useState<TargetDraft[]>(() => initial?.targets?.length ? initial.targets.map(targetDraft) : [targetDraft()]);
  const targets = useMemo(() => draftTargets.map(projectTarget), [draftTargets]);
  const grants = catalog.grants.filter(grantUsable), registry = checksFrom(catalog.capabilities);
  const selectedGrant = grants.find(grant => grant.id === grantId);
  const domains: string[] = Array.isArray(selectedGrant?.domains) ? selectedGrant.domains : [];
  const formError = error === projectDomainDeniedMessage && (environment !== "authorized_http" || !configure) ? "" : error;
  const alive = useRef(true), lock = useRef(false);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { if (!configure || environment !== "source") return; const controller = new AbortController(); void api("/coding/repositories", { signal: controller.signal }).then(data => { if (!controller.signal.aborted) setSources(items(data)); }).catch(fault => { if (!controller.signal.aborted) { setSourceError((fault as Error).message); failure(fault); } }); return () => controller.abort(); }, [configure, environment, failure]);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const data = new FormData(event.currentTarget);
    if (lock.current || busy) return;
    const recordedTargets = environment === "authorized_http" ? targets.filter(row => row.url) : [];
    if (!configure) {
      lock.current = true; setSaving(true); setDraftError("");
      try {
        const body = { name: name.trim(), description, environment, targets: recordedTargets, ...(saved ? { version: saved.version } : {}) };
        const result = await command(owner, saved ? `/project-drafts/${id(saved.id)}` : "/project-drafts", body, saved ? "PATCH" : "POST");
        if (alive.current) {
          onDraftSaved?.(result);
          setSaved(result); setName(result.name || ""); setDescription(result.description || "");
          if (environment === "authorized_http" && result.targets?.length) setDraftTargets(result.targets.map(targetDraft));
          setShowDrafts(false);
        }
      } catch (fault) {
        if (!alive.current) return;
        if (fault instanceof ApiRequestError && [401,403,404].includes(fault.status)) failure(fault);
        else setDraftError(fault instanceof ApiRequestError && fault.status === 409 ? "草稿已在其他页面更新。请从已保存草稿重新打开后修改。" : (fault as Error).message);
      } finally { lock.current = false; if (alive.current) setSaving(false); }
      return;
    }
    await save({ name: draftName(name, description, recordedTargets, environment), description, grant_id: data.get("grant_id"), environment, targets: recordedTargets, source_ids: environment === "source" ? data.getAll("source_ids") : [], allowed_checks: checks, provider_id: data.get("provider_id") || null, ...(project ? { version: project.version, status: data.get("status") || "active" } : {}) });
  }
  const available: Row[] = registry.length ? registry : Object.entries(defaultChecks).flatMap(([env, ids]) => ids.map(check_id => ({ check_id, environments: [env] })));
  const savedTargets = Array.isArray(saved?.targets) ? saved.targets : [];
  const dirty = !!saved && (name !== saved.name || description !== saved.description || environment !== saved.environment ||
    JSON.stringify(targets.filter(row => row.url && environment === "authorized_http").map(row => [row.url,row.path_prefix,row.include_subdomains])) !==
    JSON.stringify(savedTargets.map((row: Row) => [row.url,row.path_prefix,row.include_subdomains])));
  const dismiss = () => { if (!lock.current) close(); };
  return <Modal title={project ? "项目范围与规则" : saved ? "编辑项目草稿" : "新建安全项目"} close={dismiss} wide>
    {!project && <div className="sc-actions"><button type="button" aria-expanded={showDrafts} disabled={busy || saving || sourceUploading} onClick={() => setShowDrafts(value => !value)}>{showDrafts ? "收起草稿列表" : "打开已保存草稿"}</button></div>}
    {showDrafts && <DraftList openDraft={openDraft} failure={failure} />}
    <form className="sc-form" onSubmit={event => { void submit(event); }}>
    {!project && <label>保存方式<select value={configure ? "project" : "draft"} disabled={busy || saving || sourceUploading} onChange={event => { setConfigure(event.target.value === "project"); setDraftError(""); }}>
      <option value="draft">保存草稿并离线检查配置</option><option value="project">配置已授权项目</option></select></label>}
    {environment === "authorized_http" && <ProjectHttpTargets rows={draftTargets} setRows={setDraftTargets} domains={domains} draft={!configure} editing={!!project} disabled={saving} />}
    <label>测试目标与交付要求<textarea name="description" rows={3} maxLength={10000} value={description} disabled={saving} onChange={event => setDescription(event.target.value)} placeholder="描述你希望核对的事项及交付结果" /></label>
    <details open={project ? true : undefined}><summary>项目名称与测试环境</summary><div className="sc-form-grid">
      <label>项目名称{!project && "（选填）"}<input name="name" required={!!project} maxLength={120} value={name} disabled={saving} onChange={event => setName(event.target.value)} /></label>
      <label>测试环境<select value={environment} disabled={saving || sourceUploading} onChange={event => { const value = event.target.value; setEnvironment(value); setChecks(defaultChecks[value]); }}><option value="authorized_http">HTTP 目标</option><option value="lab">平台隔离实验室</option><option value="source">已上传源码分析</option></select></label></div></details>
    {configure && <>
    {environment === "lab" && <Notice>平台创建固定隔离 HTTP 测试站点。启动结果以真实容器与请求回执为准；缺少 Docker 时运行会明确受阻。</Notice>}
    {environment === "source" && <fieldset><legend>源码快照</legend>{sources.length ? sources.map(source => <label className="sc-checkbox" key={source.id}><input type="checkbox" name="source_ids" value={source.id} checked={sourceIds.includes(source.id)} onChange={event => { const checked = event.target.checked; setSourceIds(ids => checked ? [...ids, source.id] : ids.filter(id => id !== source.id)); }} disabled={source.status && source.status !== "ready"} />{title(source)}<small>{source.status}</small></label>) : <p className="sc-muted">尚无可读取的源码快照。</p>}{sourceError && <Notice error>{sourceError}</Notice>}<label className="sc-source-upload">{sourceUploading ? "正在上传与校验源码 ZIP…" : "使用当前安全授权上传源码 ZIP"}<input type="file" accept=".zip,application/zip" disabled={busy || sourceUploading || !grantId} onChange={event => {
      const file = event.target.files?.[0]; if (!file || sourceUploading) return;
      const controller = new AbortController(); sourceAbort.current?.abort(); sourceAbort.current = controller; setSourceUploading(true); setSourceError("");
      void uploadSource(file, grantId, controller.signal).then(source => { if (!controller.signal.aborted) { setSources(previous => [...previous.filter(row => row.id !== source.id), source]); setSourceIds(previous => [...new Set([...previous, source.id])]); } }).catch(fault => { if (!controller.signal.aborted) { setSourceError((fault as Error).message); failure(fault); } }).finally(() => { if (!controller.signal.aborted) setSourceUploading(false); });
    }} /></label><small className="sc-muted">最大 50 MB。上传后仅作只读分析；源码内容变化需要重新上传。</small><a href="/legacy/coding.html" target="_blank" rel="noreferrer">打开原有编码工作台 ↗</a></fieldset>}
    <div className="sc-form-grid"><label>有效安全执行授权<select name="grant_id" required value={grantId} onChange={event => setGrantId(event.target.value)} disabled={sourceUploading}><option value="" disabled>选择包含 security.* 能力的现有授权</option>{project?.grant_id && !grants.some(grant => grant.id === project.grant_id) && <option value={project.grant_id} disabled>原授权已不可用</option>}{grants.map(grant => <option key={grant.id} value={grant.id}>{title(grant)}</option>)}</select></label><label>蜂巢模型 · 确定性检查可不选<select name="provider_id" value={providerId} onChange={event => setProviderId(event.target.value)}><option value="">不使用模型</option>{catalog.providers.map(provider => <option key={provider.id} value={provider.id}>{title(provider)} · {provider.model}</option>)}</select></label></div>
    {!grants.length && <Notice>当前没有有效的安全检查授权。请在<a href="/legacy/index.html" target="_blank" rel="noreferrer">现有控制台的授权管理</a>配置安全检查执行权限，然后刷新工作区。</Notice>}
    {environment === "authorized_http" && selectedGrant && <details><summary>查看所选授权的域名范围</summary><ProjectGrantSummary domains={domains} editable={!!project} /></details>}
    <fieldset><legend>允许的检查</legend><div className="sc-check-grid">{available.filter(check => check.environments ? check.environments.includes(environment) : !check.asset_types || check.asset_types.some((value: string) => (environment === "authorized_http" ? ["url", "http", "traffic"] : environment === "source" ? ["source", "traffic"] : ["lab", "traffic"]).includes(value))).map(check => { const value = check.check_id || check.id; return <label className="sc-checkbox" key={value}><input type="checkbox" checked={checks.includes(value)} onChange={event => setChecks(previous => event.target.checked ? [...previous, value] : previous.filter(id => id !== value))} />{checkLabel(value)}</label>; })}</div></fieldset>
    {project && <label>项目状态<select name="status" defaultValue={project.status || "active"}><option value="active">有效</option><option value="archived">已归档</option></select></label>}
    <Notice>保存项目后可在工作台手动启动测试。</Notice></>}
    {saved && !configure && <><DraftReceipt draft={saved} />{dirty && <p role="status">当前修改尚未保存，上方为上一次回执。</p>}</>}
    {(draftError || formError) && <Notice error>{draftError || formError}</Notice>}
    <div className="sc-form-footer"><button type="button" disabled={saving} onClick={dismiss}>关闭</button>
      <button className="sc-primary" disabled={busy || saving || sourceUploading || (configure ? !grants.length || !grantId || !checks.length : !description.trim() && !name.trim() && !targets.some(row => environment === "authorized_http" && row.url))}>
        {busy || saving ? "正在保存…" : configure ? "保存项目" : "保存并检查配置"}</button></div></form></Modal>;
}

export function RunForm({ project, assets, busy, error, close, save }: FormProps & { project: Row; assets: Row[] }) {
  const [mode, setMode] = useState("deterministic"), [localError, setLocalError] = useState("");
  return <Modal title="启动安全测试" close={close}><form className="sc-form" onSubmit={event => { event.preventDefault(); const data = new FormData(event.currentTarget); if (!data.getAll("check_ids").length) { setLocalError("请至少选择一项检查。"); return; } setLocalError(""); void save({ execution: mode, goal: data.get("goal") || project.description || project.name, checks: data.getAll("check_ids"), assets: data.getAll("asset_ids") }); }}><label>本次目标<textarea name="goal" defaultValue={project.description || ""} rows={3} placeholder="本次希望确认什么？" /></label><label>执行方式<select value={mode} onChange={event => setMode(event.target.value)}><option value="deterministic">确定性检查 · 无模型费用</option><option value="hive" disabled={!project.provider_id}>蜂巢探索 · 需要可用模型</option><option value="hybrid" disabled={!project.provider_id}>混合探索 · 需要可用模型</option></select></label><fieldset><legend>本次检查 · 项目允许范围内</legend>{(project.allowed_checks || []).map((check: string) => <label className="sc-checkbox" key={check}><input type="checkbox" name="check_ids" value={check} defaultChecked />{checkLabel(check)}</label>)}</fieldset>{assets.length > 0 && <fieldset><legend>限定本次资产 · 留空使用项目当前资产</legend>{assets.map(asset => <label key={asset.id} className="sc-checkbox"><input name="asset_ids" type="checkbox" value={asset.id} />{title(asset)}</label>)}</fieldset>}<Notice>运行生成独立任务与证据目录。切换到普通助理后，本次后台运行继续保留。</Notice>{(error || localError) && <Notice error>{error || localError}</Notice>}<div className="sc-form-footer"><button type="button" onClick={close}>取消</button><button className="sc-primary" disabled={busy || !(project.allowed_checks || []).length}>{busy ? "正在提交…" : "启动测试"}</button></div></form></Modal>;
}

export function AssetForm({ project, busy, error, close, save }: FormProps & { project: Row }) {
  const source = project.environment === "source";
  return <Modal title="登记授权资产" close={close}><form className="sc-form" onSubmit={event => { event.preventDefault(); const data = new FormData(event.currentTarget); void save({ ...(source ? { asset_type: "source", source_id: data.get("source_id") } : { url: data.get("url"), asset_type: "url" }), label: data.get("name") || "" }); }}>
    {source ? <label>项目绑定的源码快照<select name="source_id" required>{(project.source_ids || []).map((sourceId: string) => <option key={sourceId} value={sourceId}>{sourceId}</option>)}</select></label> : <label>资产 URL<input name="url" type="url" required placeholder="https://已授权的目标/路径" /></label>}<label>资产名称<input name="name" maxLength={200} /></label><Notice>登记资产需要在项目与当前授权的交集内。新发现不会自动成为允许测试的范围。</Notice>{error && <Notice error>{error}</Notice>}<div className="sc-form-footer"><button type="button" onClick={close}>取消</button><button className="sc-primary" disabled={busy}><Plus size={14} />{busy ? "登记中…" : "登记资产"}</button></div></form></Modal>;
}

export function FindingForm({ workspace, finding, busy, error, close, save }: FormProps & { workspace: Workspace; finding?: Row }) {
  const [classification, setClassification] = useState(finding?.classification || "observation");
  return <Modal title={finding ? "复核问题" : "登记观察与候选"} close={close} wide><form className="sc-form" onSubmit={event => {
    event.preventDefault(); const data = new FormData(event.currentTarget);
    void save({ title: data.get("title"), description: data.get("description"), severity: classification === "observation" ? "info" : data.get("severity"), evidence_ids: data.getAll("evidence_ids"), ...(finding ? { version: finding.version, ...(data.get("status") !== "confirmed" ? { status: data.get("status") } : {}), reason: data.get("reason") } : { classification, run_id: data.get("run_id") || null, asset_id: data.get("asset_id") || null }) });
  }}><label>标题<input name="title" required maxLength={250} defaultValue={finding?.title || ""} /></label><label>观察、复现前提与建议<textarea name="description" rows={5} defaultValue={finding?.description || ""} required /></label><div className="sc-form-grid">
    <label>证据等级<select name="classification" disabled={!!finding} value={classification} onChange={event => setClassification(event.target.value)}>{finding?.classification === "vulnerability" && <option value="vulnerability">已验证漏洞 · 独立回执</option>}<option value="observation">配置观察</option><option value="candidate">漏洞候选 · 未确认</option></select></label><label>严重程度<select name="severity" disabled={classification === "observation"} defaultValue={finding?.severity || "info"}><option value="info">信息</option><option value="low">低危</option><option value="medium">中危</option><option value="high">高危</option><option value="critical">严重</option></select></label>
    {finding ? <label>处理状态<select name="status" defaultValue={finding.status || "open"}>{finding.status === "confirmed" && <option value="confirmed" disabled>已确认 · 保留独立验证状态</option>}<option value="open">待处理</option><option value="risk_accepted">风险接受</option><option value="fixed">已修复 · 需要复测</option><option value="false_positive">已排除</option></select></label> : <><label>关联运行<select name="run_id"><option value="">未关联运行</option>{workspace.runs.map(run => <option value={run.id} key={run.id}>{title(run)}</option>)}</select></label><label>关联资产<select name="asset_id"><option value="">未关联资产</option>{workspace.assets.map(asset => <option value={asset.id} key={asset.id}>{title(asset)}</option>)}</select></label></>}
    </div><fieldset><legend>关联实际证据</legend>{workspace.evidence.length ? workspace.evidence.map(evidence => <label className="sc-checkbox" key={evidence.id}><input type="checkbox" name="evidence_ids" value={evidence.id} defaultChecked={finding?.evidence_ids?.includes(evidence.id)} />{title(evidence)}</label>) : <p className="sc-muted">项目尚无证据。手工登记会保留为未确认的观察或候选。</p>}</fieldset>{finding && <label>本次复核依据<textarea name="reason" required rows={2} placeholder="说明风险接受、修复或排除的依据" /></label>}<Notice>确认漏洞需要独立验证回执。风险接受、标记修复与复测分别记录，不会把未执行或失败的检查标成安全。</Notice>{error && <Notice error>{error}</Notice>}<div className="sc-form-footer"><button type="button" onClick={close}>取消</button><button className="sc-primary" disabled={busy}>{busy ? "正在保存…" : "保存复核记录"}</button></div></form></Modal>;
}

export function TrafficForm({ workspace, busy, error, close, save }: FormProps & { workspace: Workspace }) {
  const [har, setHar] = useState<Row | null>(null), [localError, setLocalError] = useState(""), [filename, setFilename] = useState("");
  const generation = useRef(0);
  useEffect(() => () => { generation.current += 1; }, []);
  return <Modal title="导入 HAR 流量证据" close={close}><form className="sc-form" onSubmit={event => { event.preventDefault(); const data = new FormData(event.currentTarget); if (har) void save({ har, run_id: data.get("run_id") || null }); }}><label className="sc-upload"><Upload size={24} /><strong>{filename || "选择 .har / JSON 文件"}</strong><input type="file" accept=".har,.json,application/json" required onChange={event => { const file = event.target.files?.[0], revision = ++generation.current; setHar(null); setLocalError(""); if (!file) return; setFilename(file.name); if (file.size > 20_000_000) { setLocalError("文件超过 20 MB，请先分批导出。"); return; } void file.text().then(value => { const parsed = JSON.parse(value); if (!Array.isArray(parsed.log?.entries)) throw new Error("文件需要包含 HAR log.entries。"); if (revision === generation.current) setHar(parsed); }).catch(fault => { if (revision === generation.current) setLocalError((fault as Error).message); }); }} /></label><label>关联运行<select name="run_id"><option value="">独立导入证据</option>{workspace.runs.map(run => <option value={run.id} key={run.id}>{title(run)}</option>)}</select></label><Notice>请导入已获授权的请求记录。服务端会脱敏敏感请求值、计算摘要并保留来源；导入不会自动确认漏洞。</Notice>{(error || localError) && <Notice error>{error || localError}</Notice>}<div className="sc-form-footer"><button type="button" onClick={close}>取消</button><button className="sc-primary" disabled={busy || !har}>{busy ? "正在导入…" : "导入证据"}</button></div></form></Modal>;
}

export function ReportForm({ workspace, busy, error, close, save }: FormProps & { workspace: Workspace }) {
  return <Modal title="生成测试报告" close={close}><form className="sc-form" onSubmit={event => { event.preventDefault(); const data = new FormData(event.currentTarget); void save({ title: data.get("title") || `${workspace.project.name} · 安全测试报告`, run_id: data.get("run_id") || null }); }}><label>报告标题<input name="title" defaultValue={`${workspace.project.name} · 安全测试报告`} maxLength={200} /></label><label>报告范围<select name="run_id"><option value="">整个项目</option>{workspace.runs.map(run => <option value={run.id} key={run.id}>{title(run)}</option>)}</select></label><Notice>报告保留失败、跳过、未知和未验证项。下载时重新检查当前账户权限。</Notice>{error && <Notice error>{error}</Notice>}<div className="sc-form-footer"><button type="button" onClick={close}>取消</button><button className="sc-primary" disabled={busy}>{busy ? "正在生成…" : "生成报告"}</button></div></form></Modal>;
}
