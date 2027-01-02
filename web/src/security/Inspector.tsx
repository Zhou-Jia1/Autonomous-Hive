import { useEffect, useRef, useState } from "react";
import { FileSearch, Pencil } from "lucide-react";
import { id, prefix, protectedContent, request } from "./api";
import { Data, Detail, Notice, RecordButton } from "./components";
import { text, title, type Inspect, type Row, type Workspace } from "./model";

const names = { asset: "资产详情", finding: "问题与复核", evidence: "证据详情", traffic: "流量详情", coverage: "检查覆盖详情", event: "执行事件详情" };

export function relatedRecords(workspace: Workspace, kind: Inspect["kind"], detail: Row) {
  const projectId = workspace.project.id;
  const local = (row: Row) => Boolean(projectId) && row.project_id === projectId;
  if (detail.project_id && !local(detail)) return { assets: [], findings: [], evidence: [], traffic: [] };
  const refs: string[] = Array.isArray(detail.evidence_ids) ? detail.evidence_ids : [];
  const proofIds = new Set([...refs, detail.evidence_id, kind === "evidence" ? detail.id : undefined].filter(Boolean));
  return {
    assets: workspace.assets.filter(r => local(r) && kind !== "asset" && (r.id === detail.asset_id || (kind === "traffic" && r.traffic_id === detail.id))),
    findings: workspace.findings.filter(r => local(r) && kind !== "finding" &&
      (detail.finding_ids?.includes(r.id) || ((kind === "evidence" || kind === "traffic") && r.evidence_ids?.some((key: string) => proofIds.has(key))) || (kind === "asset" && r.asset_id === detail.id))),
    evidence: workspace.evidence.filter(r => local(r) && kind !== "evidence" && (proofIds.has(r.id) || (kind === "asset" && r.asset_id === detail.id))),
    traffic: workspace.traffic.filter(r => local(r) && kind !== "traffic" && (proofIds.has(r.evidence_id) || (kind === "asset" && r.id === detail.traffic_id))),
  };
}

function EvidenceContent({ detail, failure }: { detail: Row; failure: (fault: unknown) => void }) {
  const [content, setContent] = useState<string | null>(null), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  const path = `/evidence/${id(detail.id)}/content`;
  async function open() {
    if (content !== null) { setContent(null); return; }
    const controller = new AbortController();
    active.current?.abort(); active.current = controller; setBusy(true); setError("");
    try {
      const { blob } = await protectedContent(path, controller.signal);
      if (blob.size > 2_000_000) throw new Error("原文超过在线预览大小，请下载归档原文。");
      const raw = await blob.text();
      if (!controller.signal.aborted) setContent(raw);
    } catch (fault) {
      if (!controller.signal.aborted) { setContent(null); setError((fault as Error).message); failure(fault); }
    } finally { if (!controller.signal.aborted) setBusy(false); }
  }
  return <section className="sc-evidence-content"><h4>脱敏证据摘要</h4>
    {detail.projection ? <pre>{JSON.stringify(detail.projection, null, 2)}</pre> : <p>该记录未提供脱敏摘要。</p>}
    <h4>归档原文</h4><p>原文可能含有请求正文或凭证。</p>
    {Number(detail.size_bytes) > 2_000_000
      ? <a href={`/api${prefix}${path}`} download>下载归档原文</a>
      : <button disabled={busy} onClick={() => void open()}><FileSearch size={14}/>{busy ? "正在读取原文…" : content === null ? "查看归档原文" : "收起归档原文"}</button>}
    {error && <Notice error>{error}</Notice>}
    {content !== null && <pre>{content || "（原文为空）"}</pre>}
  </section>;
}

type Props = { selection: Inspect; workspace: Workspace; close: () => void; select: (selection: Inspect) => void; edit: (finding: Row) => void; failure: (fault: unknown) => void };
export function Inspector({ selection, workspace, close, select, edit, failure }: Props) {
  const [verified, setVerified] = useState<Row | null>(null), [error, setError] = useState("");
  const projectId = workspace.project.id, identifier = selection.row.id;
  useEffect(() => {
    if (selection.kind !== "evidence" || !identifier) return;
    const controller = new AbortController();
    request(`/evidence/${id(identifier)}`, { signal: controller.signal }).then(data => {
      if (data.id !== identifier || data.project_id !== projectId) throw new Error("证据与当前项目不一致。");
      if (!controller.signal.aborted) setVerified(data);
    }).catch(fault => { if (!controller.signal.aborted) { setError((fault as Error).message); failure(fault); } });
    return () => controller.abort();
  }, [selection.kind, projectId, identifier, failure]);
  const detail = selection.kind === "evidence" ? verified : selection.row;
  const links = detail && relatedRecords(workspace, selection.kind, detail);
  return <Detail title={names[selection.kind]} close={close}>{error && <Notice error>{error}</Notice>}
    {!detail && !error && <p role="status">正在读取证据…</p>}
    {detail && links && <div className="sc-inspector-content"><h4>{title(detail)}</h4>
      {selection.kind === "finding" && <button className="sc-small" onClick={() => edit(detail)}><Pencil size={13}/>复核与处理状态</button>}
      {selection.kind === "evidence" && <EvidenceContent key={identifier} detail={detail} failure={failure}/>}
      <Data row={detail} omit={["projection"]}/>
      {([["asset", "关联资产", links.assets], ["finding", "关联观察与问题", links.findings], ["evidence", "关联证据", links.evidence], ["traffic", "关联流量记录", links.traffic]] as const)
        .filter(([, , records]) => records.length > 0).map(([kind, label, records]) => <section key={kind}><h4>{label}</h4>
          {records.map(row => <RecordButton key={row.id} row={row} onClick={() => select({ kind, row })}>
            <small>{text(row.sha256 || row.url || row.id)}</small></RecordButton>)}</section>)}
    </div>}</Detail>;
}
