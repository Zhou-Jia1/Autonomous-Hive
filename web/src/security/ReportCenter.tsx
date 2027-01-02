import { useEffect, useState } from "react";
import { BookOpen, Download, FilePlus2 } from "lucide-react";
import { id, protectedContent, type ReportFormat } from "./api";
import { Empty, Heading, Notice, Panel, Status } from "./components";
import { checkLabel, rows, stamp, text, title, type Row } from "./model";
import "./report-center.css";

type Props = {
  projectId: string; reports: Row[]; busy: boolean; create: () => void;
  download: (report: Row, format: ReportFormat) => void; failure: (error: unknown) => void;
};

async function readSnapshot(projectId: string, report: Row, signal: AbortSignal): Promise<Row> {
  if (!globalThis.crypto?.subtle) throw new Error("浏览器校验报告摘要需要 HTTPS 或本机 localhost 连接。");
  const { blob } = await protectedContent(`/reports/${id(report.id)}/content`, signal);
  const bytes = await blob.arrayBuffer();
  const sha = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  if (Array.from(sha, v => v.toString(16).padStart(2, "0")).join("") !== report.sha256) {
    throw new Error("报告摘要校验失败，请重新读取。");
  }
  const snapshot = JSON.parse(new TextDecoder().decode(bytes));
  if (snapshot?.project?.id !== projectId) throw new Error("报告与当前项目不一致。");
  return snapshot;
}

export function compareReportFindings(current: Row, previous: Row) {
  const before = new Map(rows(previous.findings).map(f => [f.id, f]));
  const changes: { id: string; title: string; change: string }[] = [];
  for (const finding of rows(current.findings)) {
    const prior = before.get(finding.id);
    before.delete(finding.id);
    const changed: string[] = [];
    if (!prior) changed.push("仅本份收录");
    else {
      for (const [key, label] of [["status", "处置"], ["severity", "严重度"], ["classification", "分类"],
                                  ["title", "标题"], ["description", "说明"], ["state_reason", "处置原因"]]) {
        if (prior[key] !== finding[key]) changed.push(label);
      }
      const refs = (r: Row) => JSON.stringify([...new Set<string>(r.evidence_ids || [])].sort());
      if (refs(prior) !== refs(finding)) changed.push("关联证据");
    }
    if (changed.length) changes.push({ id: finding.id, title: title(finding), change: changed.join("、") });
  }
  for (const [key, finding] of before) changes.push({ id: key, title: title(finding), change: "仅对照报告收录" });
  return changes;
}

function useSnapshot(projectId: string, report: Row, failure: Props["failure"]) {
  const key = JSON.stringify([projectId, report.id, report.sha256]);
  const [state, setState] = useState<{ key: string; snapshot?: Row; error?: string }>();
  const identifier = report.id, sha256 = report.sha256;
  useEffect(() => {
    const controller = new AbortController();
    readSnapshot(projectId, { id: identifier, sha256 }, controller.signal).then(snapshot => {
      if (!controller.signal.aborted) setState({ key, snapshot });
    }).catch(error => {
      if (!controller.signal.aborted) { setState({ key, error: text(error.message) }); failure(error); }
    });
    return () => controller.abort();
  }, [projectId, identifier, sha256, key, failure]);
  return state?.key === key ? state : undefined;
}

function ReportComparison({ projectId, comparison, snapshot, failure }: { projectId: string; comparison: Row; snapshot: Row; failure: Props["failure"] }) {
  const read = useSnapshot(projectId, comparison, failure);
  if (read?.error) return <Notice error>{read.error}</Notice>;
  if (!read?.snapshot) return <p role="status">正在读取对照报告…</p>;
  const changes = compareReportFindings(snapshot, read.snapshot);
  return <><p>按问题编号比对。本份范围为 {snapshot.run_id || "整个项目"}，对照范围为 {read.snapshot.run_id || "整个项目"}。</p>
    {changes.length ? <ul>{changes.map(c => <li key={c.id}>{c.title} · {c.change}</li>)}</ul> : <p>两份快照收录的问题与处置信息一致。</p>}</>;
}

function ReportReading({ projectId, report, reports, failure }: Pick<Props, "projectId" | "reports" | "failure"> & {report: Row}) {
  const [otherId, setOtherId] = useState("");
  const current = useSnapshot(projectId, report, failure);
  const other = reports.find(r => r.id === otherId && r.id !== report.id);
  if (current?.error) return <Notice error>{current.error}</Notice>;
  const snapshot = current?.snapshot;
  if (!snapshot) return <p role="status">正在读取并校验报告快照…</p>;
  const counts = snapshot.coverage?.summary || {};
  const findings = rows(snapshot.findings), evidence = rows(snapshot.evidence);
  return <Panel title={text(snapshot.title)} extra={<span className="sc-muted">快照摘要已核对</span>}>
    <dl className="sc-reading-counts">{[["已检查", counts.tested], ["未测试", counts.unreviewed], ["观察与问题", findings.length], ["证据", evidence.length]].map(([label, n]) =>
      <div key={label}><dt>{label}</dt><dd>{text(n, "未记录")}</dd></div>)}</dl>
    <details><summary>快照范围与目标</summary><p>{text(snapshot.project?.name)} · {snapshot.run_id ? "运行 " + snapshot.run_id : "整个项目"}</p>
      {rows(snapshot.project?.targets).map((target, index) => <p key={index}>{text(target.url)} · 路径 {text(target.path_prefix, "/")}{target.include_subdomains ? " · 含子域名" : ""}</p>)}</details>
    <h4>观察与问题</h4>
    {findings.length ? findings.map(f => <details key={f.id}><summary>{title(f)}　<Status value={f.status}/></summary>
      <p>{text(f.description, "快照未填写说明")}</p>
      {f.state_reason && <p>处置原因　{text(f.state_reason)}</p>}
      <p>证据编号　{text(f.evidence_ids?.join("、"), "未关联")}</p></details>) : <p>快照未记录问题。</p>}
    <details><summary>检查回执（{rows(snapshot.checks).length}）</summary>
      {rows(snapshot.checks).map(r => <p key={r.id}>{checkLabel(r.check_id)}　<Status value={r.status}/>　{text(r.asset_id)}</p>)}</details>
    {rows(snapshot.offline_verifications).length > 0 && <details><summary>离线核验回执（{rows(snapshot.offline_verifications).length}）</summary>
      {rows(snapshot.offline_verifications).map(r => <p key={r.id}>{checkLabel(r.check_id)} · <Status value={r.status}/> · {text(r.id)}</p>)}</details>}
    <details><summary>证据索引（{evidence.length}）</summary>{evidence.map(e => <p key={e.id}><strong>{e.id}</strong> · {text(e.size_bytes)} 字节<br/><code>{e.sha256}</code></p>)}</details>
    {snapshot.limitations?.length > 0 && <><h4>核验范围与限制</h4><ul>{snapshot.limitations.map((s: string) => <li key={s}>{s}</li>)}</ul></>}
    {reports.length > 1 && <section className="sc-report-compare"><label>对照同项目的另一份报告
      <select value={otherId} onChange={e => setOtherId(e.target.value)}><option value="">选择报告</option>
        {reports.filter(r => r.id !== report.id).map(r => <option key={r.id} value={r.id}>{title(r)} · {stamp(r.created_at)} · {r.id.slice(0, 8)}</option>)}</select></label>
      {other && <ReportComparison key={other.id} projectId={projectId} comparison={other} snapshot={snapshot} failure={failure}/>}</section>}
  </Panel>;
}

export function ReportCenter({ projectId, reports, create, download, busy, failure }: Props) {
  const [selected, setSelected] = useState(""), [format, setFormat] = useState<ReportFormat>("md");
  const available = reports.filter(r => r.project_id === projectId);
  const report = available.find(r => r.id === selected);
  return <div className="sc-report-center"><Heading title="报告与复测" description="阅读已归档的项目或运行报告，核对证据并比较两次记录。">
    <button className="sc-primary" onClick={create} disabled={busy}><FilePlus2 size={15}/>生成报告</button></Heading>
    {!available.length ? <Empty title="尚未生成报告">生成项目报告，或为某次运行单独生成快照。</Empty> : <>
      <label className="sc-report-format">下载格式 <select value={format} onChange={e => setFormat(e.target.value as ReportFormat)}>
        <option value="md">Markdown</option><option value="docx">Word 文档</option>
        <option value="zip">报告与证据索引包（ZIP）</option><option value="json">原始报告快照（JSON）</option></select></label>
      <div className="sc-report-list">{[...available].reverse().map(r => <article key={r.id}>
        <div><h3>{title(r)}</h3><small>{stamp(r.created_at)} · {r.run_id ? "单次运行" : "整个项目"}</small></div>
        <div className="sc-actions"><button type="button" aria-expanded={selected === r.id}
          onClick={() => setSelected(selected === r.id ? "" : r.id)}><BookOpen size={14}/>{selected === r.id ? "收起报告" : "阅读报告"}</button>
          <button type="button" disabled={busy} onClick={() => download(r, format)}><Download size={14}/>下载</button></div>
        {report?.id === r.id && <div className="sc-reading" key={r.id}><ReportReading projectId={projectId} report={r} reports={available} failure={failure}/></div>}
      </article>)}</div></>}
  </div>;
}
