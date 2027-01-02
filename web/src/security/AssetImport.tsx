import { useEffect, useRef, useState } from "react";
import { Upload } from "lucide-react";
import { Modal, Notice } from "./components";
import type { Row } from "./model";

function csvRows(value: string): string[][] {
  const result: string[][] = []; let row: string[] = [], field = "", quoted = false;
  for (let index = 0; index < value.length; index += 1) {
    const character = value[index];
    if (character === '"') {
      if (quoted && value[index + 1] === '"') { field += '"'; index += 1; }
      else quoted = !quoted;
    } else if (character === "," && !quoted) { row.push(field.trim()); field = ""; }
    else if ((character === "\n" || character === "\r") && !quoted) {
      if (character === "\r" && value[index + 1] === "\n") index += 1;
      row.push(field.trim()); if (row.some(Boolean)) result.push(row); row = []; field = "";
    } else field += character;
  }
  if (quoted) throw new Error("CSV 引号没有闭合，请检查导出格式。");
  row.push(field.trim()); if (row.some(Boolean)) result.push(row);
  return result;
}

export function parseAssets(source: string): Row[] {
  const value = source.replace(/^\uFEFF/, "").trim();
  if (!value) throw new Error("请粘贴 URL 清单或选择 JSON / CSV 文件。");
  let assets: Row[];
  if (value.startsWith("[") || value.startsWith("{")) {
    const data = JSON.parse(value); assets = Array.isArray(data) ? data : data.assets;
    if (!Array.isArray(assets)) throw new Error("JSON 需要是数组，或包含 assets 数组。");
  } else {
    const records = csvRows(value), header = records[0]?.map(column => column.toLowerCase());
    const urlIndex = header?.indexOf("url") ?? -1, labelIndex = header?.findIndex(column => ["label", "name", "名称"].includes(column)) ?? -1;
    assets = (urlIndex >= 0 ? records.slice(1) : records).map(row => ({ url: row[urlIndex >= 0 ? urlIndex : 0], label: row[labelIndex >= 0 ? labelIndex : 1] || "" }));
  }
  if (!assets.length || assets.length > 1000) throw new Error("每次导入 1 至 1000 项资产。");
  return assets.map((row, index) => {
    const data = typeof row === "string" ? { url: row } : row;
    if (!data || typeof data.url !== "string") throw new Error(`第 ${index + 1} 项缺少 URL。`);
    const url = data.url.trim(); let parsed: URL;
    try { parsed = new URL(url); } catch { throw new Error(`第 ${index + 1} 项 URL 格式不正确。`); }
    if (!["http:", "https:"].includes(parsed.protocol) || parsed.username || parsed.password || parsed.search) throw new Error(`第 ${index + 1} 项需要不含账号与查询值的 HTTP / HTTPS 资产 URL。`);
    return { asset_type: "url", url, label: typeof data.label === "string" ? data.label.slice(0, 200) : typeof data.name === "string" ? data.name.slice(0, 200) : "" };
  });
}

export function AssetImport({ busy, error, close, save }: { busy: boolean; error: string; close: () => void; save: (body: Row) => Promise<void> }) {
  const [source, setSource] = useState(""), [filename, setFilename] = useState(""), [localError, setLocalError] = useState("");
  const generation = useRef(0);
  useEffect(() => () => { generation.current += 1; }, []);
  return <Modal title="导入授权资产" close={close}><form className="sc-form" onSubmit={event => {
    event.preventDefault(); try { const assets = parseAssets(source); setLocalError(""); void save({ assets }); } catch (fault) { setLocalError((fault as Error).message); }
  }}><label>URL 清单、CSV 或 JSON<textarea value={source} onChange={event => { generation.current += 1; setSource(event.target.value); setFilename(""); }} rows={7} placeholder={'url,label\nhttps://authorized.example/portal,客户门户'} /></label><label><span><Upload size={13} /> {filename || "或选择 .json / .csv 文件"}</span><input type="file" accept=".csv,.json,text/csv,application/json" onChange={event => {
    const file = event.target.files?.[0], revision = ++generation.current; if (!file) return;
    setLocalError(""); setFilename(file.name); setSource("");
    if (file.size > 2_000_000) { setLocalError("文件超过 2 MB，请分批导入。"); return; }
    void file.text().then(value => { if (revision === generation.current) setSource(value); }).catch(fault => { if (revision === generation.current) setLocalError((fault as Error).message); });
  }} /></label><Notice>每项资产分别核对当前授权并规范化去重。若中途失败，已登记的项保留，重试会继续完成剩余登记。</Notice>{(error || localError) && <Notice error>{error || localError}</Notice>}<div className="sc-form-footer"><button type="button" onClick={close}>取消</button><button className="sc-primary" disabled={busy || !source}>{busy ? "正在逐项登记…" : "导入资产"}</button></div></form></Modal>;
}
