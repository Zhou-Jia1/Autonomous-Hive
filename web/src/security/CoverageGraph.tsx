import { Database, FileCheck2, FlaskConical, ShieldAlert } from "lucide-react";
import { Empty, Heading, Status } from "./components";
import { checkLabel, coverageRows, text, title } from "./model";
import type { Inspect, Row, Workspace } from "./model";

export function CoverageGraph({ workspace, inspect, selected }: { workspace: Workspace; inspect: (value: Inspect) => void; selected?: Inspect | null }) {
  const assets = [...workspace.assets].sort((a, b) => String(a.id).localeCompare(String(b.id)));
  const receipts = coverageRows(workspace.coverage);
  const checks = receipts.length ? receipts : assets.flatMap(asset => (workspace.project.allowed_checks || []).map((check_id: string) => ({ id: `${asset.id}:${check_id}`, asset_id: asset.id, check_id, status: "untested", evidence_ids: [], finding_ids: [] })));
  const evidence = [...workspace.evidence].sort((a, b) => String(a.id).localeCompare(String(b.id))), findings = [...workspace.findings].sort((a, b) => String(a.id).localeCompare(String(b.id)));
  const height = Math.max(2, assets.length, checks.length, evidence.length, findings.length) * 82 + 65;
  const positions = [assets, checks, evidence, findings];
  const links: { from: number; to: number; source: number; target: number; key: string }[] = [];
  checks.forEach((check, index) => {
    const asset = assets.findIndex(asset => asset.id === check.asset_id);
    if (asset >= 0) links.push({ from: 0, to: 1, source: asset, target: index, key: `a:${index}` });
    (check.evidence_ids || []).forEach((identifier: string) => { const target = evidence.findIndex(row => row.id === identifier); if (target >= 0) links.push({ from: 1, to: 2, source: index, target, key: `e:${index}:${identifier}` }); });
    (check.finding_ids || []).forEach((identifier: string) => { const target = findings.findIndex(row => row.id === identifier); if (target >= 0) links.push({ from: 1, to: 3, source: index, target, key: `f:${index}:${identifier}` }); });
  });
  findings.forEach((finding, index) => (finding.evidence_ids || []).forEach((identifier: string) => { const source = evidence.findIndex(row => row.id === identifier); if (source >= 0) links.push({ from: 2, to: 3, source, target: index, key: `ef:${index}:${identifier}` }); }));
  const columns = [{ name: "资产", icon: Database, kind: "asset" }, { name: "检查回执", icon: FlaskConical, kind: "coverage" }, { name: "持久证据", icon: FileCheck2, kind: "evidence" }, { name: "观察与问题", icon: ShieldAlert, kind: "finding" }] as const;
  return <section className="sc-coverage"><Heading title="探索覆盖图" description="固定分栏呈现实际关联 · 点击节点核对来源" /><div className="sc-legend"><Status value="passed" /><Status value="observed" /><Status value="candidate" /><Status value="failed" /><Status value="untested" /></div>{!assets.length && !receipts.length ? <Empty title="尚无资产与检查回执">添加授权资产或启动一次运行后，这里会显示实际关联。未知覆盖不会标记为通过。</Empty> : <div className="sc-graph-scroll"><div className="sc-graph" style={{ height }}>
    <svg className="sc-graph-lines" viewBox={`0 0 1000 ${height}`} preserveAspectRatio="none" aria-hidden="true">{links.map(link => { const start = 225 + link.from * 250, end = 25 + link.to * 250, sy = 82 + link.source * 82, ty = 82 + link.target * 82; return <path key={link.key} d={`M ${start} ${sy} C ${start + 35} ${sy}, ${end - 35} ${ty}, ${end} ${ty}`} />; })}</svg>
    {columns.map((column, index) => <div className="sc-graph-column" key={column.kind} style={{ left: `${index * 25}%` }}><div className="sc-graph-label"><column.icon size={14} />{column.name}<span>{positions[index].length}</span></div>{positions[index].map((row: Row, nodeIndex: number) => <button className={`sc-graph-node ${selected?.kind === column.kind && (selected.row.id || `${selected.row.asset_id}:${selected.row.check_id}`) === (row.id || `${row.asset_id}:${row.check_id}`) ? "selected" : ""}`} key={row.id || `${row.asset_id}:${row.check_id}:${nodeIndex}`} style={{ top: 48 + nodeIndex * 82 }} onClick={() => inspect({ kind: column.kind, row })}><strong>{column.kind === "coverage" ? checkLabel(row.check_id) : title(row)}</strong><small>{column.kind === "coverage" ? title(assets.find(asset => asset.id === row.asset_id) || { id: row.asset_id }) : column.kind === "evidence" ? text(row.sha256 || row.digest || row.id).slice(0, 32) : text(row.asset_type || row.classification || row.id)}</small><Status value={row.classification || row.status || row.scope_status || "unknown"} /></button>)}</div>)}
  </div></div>}<p className="sc-footnote">检查通过仅代表该项检查的回执；已完成运行和配置观察不等于目标没有漏洞。</p></section>;
}
