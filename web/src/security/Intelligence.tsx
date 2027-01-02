import { useState } from "react";
import { Data, Notice, Panel } from "./components";
import { items, text, title } from "./model";
import type { Row, Workspace } from "./model";

type Props = {
  data: Row; workspace: Workspace; busy: boolean; path: string;
  perform: (op: () => Promise<Row | void>, reload?: boolean) => Promise<void>;
  mutate: (path: string, body: Row, method?: string) => Promise<Row>;
};
export function metadataRows(value: string): Row[] {
  let result: unknown;
  try { result = JSON.parse(value); } catch { throw new Error("请输入有效的 JSON 数组。"); }
  if (!Array.isArray(result) || !result.length || result.some(item => !item || typeof item !== "object" || Array.isArray(item))) throw new Error("至少需要一条对象记录。");
  return result;
}

export function Intelligence({ data, workspace, busy, path, perform, mutate }: Props) {
  const [source, setSource] = useState("manual"), [url, setUrl] = useState("");
  const [published, setPublished] = useState(""), [modified, setModified] = useState(""), [records, setRecords] = useState("[]");
  const [asset, setAsset] = useState(""), [components, setComponents] = useState("[]");
  const projectVersion = Number(data.project_version || workspace.project.version);
  return <><Notice>导入资料是用户提供的来源快照，尚未联网核验其真实性或最新性。组件关联只产生待核对线索，不代表目标已确认存在漏洞；本功能不抓取来源、不执行 PoC。</Notice>
    <Panel title="导入漏洞情报元数据"><form className="sc-commercial-form" onSubmit={event => { event.preventDefault(); void perform(() => mutate(`${path}/intelligence/imports`, {
      project_version: projectVersion, source_type: source, source_url: url,
      source_published_at: new Date(published).toISOString(),
      ...(modified ? { source_modified_at: new Date(modified).toISOString() } : {}), records: metadataRows(records),
    })); }}><label>来源类型<select aria-label="来源类型" value={source} onChange={e => setSource(e.target.value)}>{[["manual", "人工整理"], ["vendor", "厂商公告快照"], ["nvd", "NVD快照"], ["kev", "KEV快照"], ["ghsa", "GHSA快照"], ["epss", "EPSS快照"]].map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label><label>来源HTTPS引用地址<input type="url" required value={url} onChange={e => setUrl(e.target.value)} placeholder="不含账户信息、查询值和片段" /></label><label>来源发布时间<input type="datetime-local" required value={published} onChange={e => setPublished(e.target.value)} /></label><label>来源更新时间（可选）<input type="datetime-local" value={modified} onChange={e => setModified(e.target.value)} /></label><label className="sc-commercial-wide">公告对象数组（JSON）<textarea aria-label="公告对象数组（JSON）" rows={10} spellCheck={false} value={records} onChange={e => setRecords(e.target.value)} /></label><button className="sc-primary" disabled={busy || !url || !published || records.trim() === "[]"}>校验并导入快照</button></form>
      <details className="sc-commercial-detail"><summary>记录格式与限制</summary><p>每条包含 advisory_id（CVE或GHSA编号）、title、published_at（含时区）。可加入 aliases、cwes、severity、cvss、带日期与来源的 epss/known_exploited，以及 affected 组件的 ecosystem、name 和精确 versions。范围表达式只保留来源，不自动计算。</p><p>支持的匹配生态：{text(data.supported_ecosystems)}。没有默认演示漏洞，不会把空输入当作导入成功。</p></details>
    </Panel>
    <Panel title="将实际资产与组件指纹关联"><form className="sc-commercial-form" onSubmit={event => { event.preventDefault(); void perform(() => mutate(`${path}/intelligence/matches`, { project_version: projectVersion, assets: [{ asset_id: asset, components: metadataRows(components) }] })); }}><label>当前项目资产<select aria-label="当前项目资产" required value={asset} onChange={e => setAsset(e.target.value)}><option value="">选择实际资产</option>{workspace.assets.map(row => <option key={row.id} value={row.id}>{title(row)}</option>)}</select></label><label className="sc-commercial-wide">结构化组件数组（JSON）<textarea aria-label="结构化组件数组（JSON）" rows={6} spellCheck={false} value={components} onChange={e => setComponents(e.target.value)} /></label><button disabled={busy || !asset || components.trim() === "[]"}>生成不可变关联回执</button></form><p>每个组件填写 ecosystem、name、version。缺失版本或未实现的版本范围保持未知，匹配信息不会更新为已确认漏洞。</p></Panel>
    <Panel title="已导入公告与来源版本">{!items(data.advisories).length && <p>尚未导入情报快照。</p>}{items(data.advisories).map((row, i) => <details className="sc-commercial-detail" key={String(row.id || i)}><summary>{text(row.advisory_id || row.id)} · {text(row.title || row.record?.title || row.sources?.[0]?.metadata?.title)}</summary><Data row={row} /></details>)}</Panel>
    <Panel title="导入与匹配时间线"><p>累计 {items(data.imports).length} 份来源快照、{items(data.matches).length} 次组件关联。旧来源会保留历史，未采纳的更新不会覆盖当前版本。</p>{items(data.imports).slice().reverse().map(row => <Snapshot key={row.id} row={row} heading={`来源快照 v${row.source_version} · ${text(row.source?.source_type)}`} />)}{items(data.matches).slice().reverse().map(row => <Snapshot key={row.id} row={row} heading={`组件关联 · ${items(row.results).length} 条线索`} />)}<details className="sc-commercial-detail"><summary>来源版本历史与限制</summary><Data row={{ inventory: data.inventory || {}, history: items(data.history), limitations: data.limitations || [] }} /></details></Panel>
  </>;
}

function Snapshot({ row, heading }: { row: Row; heading: string }) {
  const [opened, setOpened] = useState(false);
  const ignored = items(row.receipts).filter(item => item.action === "ignored_older_source").length;
  return <details className="sc-commercial-detail" onToggle={event => setOpened(event.currentTarget.open)}><summary>{heading}{ignored > 0 ? ` · ${ignored} 条旧版本未采纳` : ""}</summary>{opened && <Data row={row} />}</details>;
}
