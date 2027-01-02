import { useEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties, PointerEvent as RPE, ReactNode } from "react";
import { Barcode as BarcodeIcon, Code2, Copy, Grid3x3, Image as ImageIcon, LayoutTemplate, List, Minus, Monitor, PieChart, Plus, Printer, Rocket, Save, Smartphone, Square, Table2, Tablet, Trash2, Type, Upload } from "lucide-react";
import { api } from "../../api/client.ts";
import { toast, useAction, useApi, useUnsaved } from "../../api/hooks.ts";
import { Button, Empty, Load, Modal, Skeleton, Switch, Tag } from "../../ui/kit.tsx";
import { Bars, Donut } from "../../ui/charts.tsx";
import { Barcode } from "../../ui/barcode.tsx";
import { useRoute } from "../../app/session.tsx";
import { ENTITIES, entityDef, maybeEntity } from "../../core/registry.ts";
import { dec } from "../../core/decimal.ts";

interface Design { id: string; kind: string; key: string; name: string; entity: string | null; version: number; status: string; content: Record<string, unknown>; updated_at: string; history: Array<{ version: number }> }

// ================================================================ layout designer
interface Block { id: string; type: "kpi" | "chart" | "list" | "text" | "image" | "tabs"; x: number; y: number; w: number; h: number; props: Record<string, unknown>; children?: Block[] }
interface LayoutContent { grid: number; blocks: Block[]; theme: { primary: string; radius: number; density: "compact" | "comfortable" } }
const PALETTE: Array<[Block["type"], string, ReactNode]> = [["kpi", "指标卡", <Square size={14} key="k" />], ["chart", "图表", <PieChart size={14} key="c" />], ["list", "数据列表", <List size={14} key="l" />], ["text", "文本", <Type size={14} key="t" />], ["image", "图片", <ImageIcon size={14} key="i" />], ["tabs", "选项卡容器（可嵌套）", <LayoutTemplate size={14} key="tb" />]];
const ROW_H = 56;

export function LayoutPage() {
  const designs = useApi<Design[]>("/designs", { kind: "layout" });
  const [id, setId] = useState<string | null>(null);
  const design = designs.data?.find((d) => d.id === id) ?? designs.data?.[0];
  const [content, setContent] = useState<LayoutContent | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [device, setDevice] = useState<"desktop" | "tablet" | "mobile">("desktop");
  const [dirty, setDirty] = useState(false);
  const [code, setCode] = useState(false);
  const [creating, setCreating] = useState(false);
  const { run, busy } = useAction();
  useUnsaved(dirty);
  useEffect(() => { if (design) { setContent(structuredClone(design.content as unknown as LayoutContent)); setDirty(false); setSel(null); } }, [design?.id, design?.updated_at]);
  const canvas = useRef<HTMLDivElement>(null);
  const update = (bid: string, patch: Partial<Block>) => { setContent((c) => c && { ...c, blocks: mapBlocks(c.blocks, bid, patch) }); setDirty(true); };
  const drop = (type: Block["type"], x: number, y: number) => {
    const b: Block = { id: `b${Date.now().toString(36)}`, type, x, y, w: type === "kpi" ? 3 : 6, h: type === "kpi" ? 2 : 4, props: defaults(type), children: type === "tabs" ? [] : undefined };
    setContent((c) => c && { ...c, blocks: [...c.blocks, b] }); setSel(b.id); setDirty(true);
  };
  const cellFromEvent = (clientX: number, clientY: number) => { const r = canvas.current!.getBoundingClientRect(); const colW = r.width / (content?.grid ?? 12); return { x: Math.max(0, Math.min((content?.grid ?? 12) - 1, Math.floor((clientX - r.left) / colW))), y: Math.max(0, Math.floor((clientY - r.top + canvas.current!.scrollTop) / ROW_H)) }; };
  const dragBlock = (e: RPE, b: Block, mode: "move" | "resize") => {
    e.preventDefault(); e.stopPropagation();
    setSel(b.id);
    const start = cellFromEvent(e.clientX, e.clientY);
    const orig = { ...b };
    const move = (ev: PointerEvent) => { const c = cellFromEvent(ev.clientX, ev.clientY); if (mode === "move") update(b.id, { x: Math.max(0, Math.min((content!.grid) - orig.w, orig.x + c.x - start.x)), y: Math.max(0, orig.y + c.y - start.y) }); else update(b.id, { w: Math.max(1, Math.min(content!.grid - orig.x, orig.w + c.x - start.x)), h: Math.max(1, orig.h + c.y - start.y) }); };
    const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  };
  const save = (publish: boolean) => run(async () => { await api.put(`/designs/${design!.id}`, { content, base_updated_at: design!.updated_at }); if (publish) await api.post(`/designs/${design!.id}/publish`, { note: "布局设计器发布" }); }, { success: publish ? "已发布" : "草稿已保存" }).then(() => { setDirty(false); designs.reload(); });
  const selected = content ? findBlock(content.blocks, sel) : null;
  const width = device === "desktop" ? "100%" : device === "tablet" ? 768 : 375;
  const overlaps = content ? overlapping(content.blocks) : [];
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>页面布局设计器</h1><div className="sub">拖放组件到 12 列栅格；拖动移动、右下角拖动调整大小；组件绑定业务对象并按访问者权限取数；主题、响应式预览、模板版本与代码导出</div></div>
        <div className="row wrap"><select className="select" style={{ width: 200 }} value={design?.id ?? ""} onChange={(e) => setId(e.target.value)} aria-label="选择页面">{designs.data?.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</select><Button icon={<Plus size={14} />} onClick={() => setCreating(true)}>新页面</Button>
          {design && <Tag tone={design.status === "published" ? "success" : "warning"}>{design.status === "published" ? `已发布 v${design.version}` : "草稿"}</Tag>}
          <div className="btn-group">{([["desktop", <Monitor size={14} key="d" />], ["tablet", <Tablet size={14} key="t" />], ["mobile", <Smartphone size={14} key="m" />]] as const).map(([d, ic]) => <button key={d} className={`btn${device === d ? " on" : ""}`} onClick={() => setDevice(d)} aria-label={d}>{ic}</button>)}</div>
          <Button icon={<Code2 size={14} />} onClick={() => setCode(true)}>导出代码</Button><Button icon={<Save size={14} />} loading={busy} onClick={() => void save(false)}>保存</Button><Button kind="primary" icon={<Rocket size={14} />} loading={busy} disabled={!!overlaps.length} onClick={() => void save(true)}>发布</Button></div></div>
      {overlaps.length > 0 && <div className="callout warn" style={{ marginBottom: 10 }}><Grid3x3 size={16} /><div className="grow small">组件重叠：{overlaps.join("、")}（发布前需调整）</div></div>}
      {!content ? <Skeleton /> : (
        <div className="designer">
          <aside><div className="palette">{PALETTE.map(([t, l, ic]) => <div key={t} className="p-item" draggable onDragStart={(e) => e.dataTransfer.setData("block", t)} onDoubleClick={() => drop(t, 0, Math.max(0, ...content.blocks.map((b) => b.y + b.h)))} title="拖到画布，或双击添加到底部">{ic}{l}</div>)}</div>
            <div className="prop-group"><h4>主题</h4><div className="field"><label>主色</label><input type="color" className="input" style={{ padding: 2, width: 60 }} value={content.theme.primary} onChange={(e) => { setContent({ ...content, theme: { ...content.theme, primary: e.target.value } }); setDirty(true); }} /></div><div className="field"><label>圆角 {content.theme.radius}px</label><input type="range" min={0} max={20} value={content.theme.radius} onChange={(e) => { setContent({ ...content, theme: { ...content.theme, radius: Number(e.target.value) } }); setDirty(true); }} /></div><div className="field"><label>密度</label><select className="select" value={content.theme.density} onChange={(e) => { setContent({ ...content, theme: { ...content.theme, density: e.target.value as "compact" } }); setDirty(true); }}><option value="compact">紧凑</option><option value="comfortable">宽松</option></select></div></div>
          </aside>
          <main style={{ padding: 16 }}>
            <div ref={canvas} className="canvas-grid" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { const t = e.dataTransfer.getData("block") as Block["type"]; if (t) { const c = cellFromEvent(e.clientX, e.clientY); drop(t, c.x, c.y); } }} onClick={() => setSel(null)}
              style={{ position: "relative", width, margin: "0 auto", minHeight: (Math.max(8, ...content.blocks.map((b) => b.y + b.h)) + 2) * ROW_H, ["--primary" as string]: content.theme.primary, ["--r-lg" as string]: `${content.theme.radius}px`, background: "var(--bg)", border: "1px dashed var(--line-strong)", borderRadius: 8 } as CSSProperties}>
              {(device === "mobile" ? content.blocks.slice().sort((a, b) => a.y - b.y || a.x - b.x) : content.blocks).map((b, i) => {
                const style: CSSProperties = device === "mobile" ? { position: "relative", width: "100%", height: b.h * ROW_H - 8, marginBottom: 8 } : { position: "absolute", left: `calc(${(b.x / content.grid) * 100}% + 4px)`, top: b.y * ROW_H + 4, width: `calc(${(b.w / content.grid) * 100}% - 8px)`, height: b.h * ROW_H - 8 };
                return (
                  <div key={b.id} className={`card${sel === b.id ? " sel-outline" : ""}`} style={{ ...style, overflow: "hidden", cursor: "move", padding: content.theme.density === "compact" ? 8 : 14 }} onPointerDown={(e) => device !== "mobile" && dragBlock(e, b, "move")} onClick={(e) => { e.stopPropagation(); setSel(b.id); }} data-index={i}>
                    <BlockView b={b} />
                    {device !== "mobile" && <span onPointerDown={(e) => dragBlock(e, b, "resize")} style={{ position: "absolute", right: 2, bottom: 2, width: 12, height: 12, cursor: "nwse-resize", borderRight: "2px solid var(--primary)", borderBottom: "2px solid var(--primary)" }} aria-label="调整大小" />}
                  </div>
                );
              })}
              {!content.blocks.length && <div style={{ padding: 40 }}><Empty title="从左侧拖入组件" /></div>}
            </div>
          </main>
          <aside className="right">{selected ? <BlockProps b={selected} onChange={(p) => update(selected.id, p)} onDelete={() => { setContent({ ...content, blocks: removeBlock(content.blocks, selected.id) }); setSel(null); setDirty(true); }} /> : <div className="prop-group"><span className="small muted">选中组件编辑属性与数据绑定</span></div>}</aside>
        </div>
      )}
      {code && content && <Modal size="wide" title="导出 React 代码" onClose={() => setCode(false)} footer={<Button icon={<Copy size={14} />} onClick={() => { void navigator.clipboard?.writeText(layoutCode(design!.name, content)); toast("success", "已复制"); }}>复制</Button>}><pre className="code-view">{layoutCode(design!.name, content)}</pre></Modal>}
      {creating && <NewDesign kind="layout" onClose={() => setCreating(false)} onCreated={(d) => { setCreating(false); designs.reload(); setId(d.id); }} initial={{ grid: 12, blocks: [], theme: { primary: "#3651d4", radius: 10, density: "compact" } }} />}
    </div>
  );
}

function defaults(type: Block["type"]): Record<string, unknown> {
  switch (type) {
    case "kpi": return { title: "指标", source: "erp.sales_order", measure: "count" };
    case "chart": return { title: "图表", source: "crm.opportunity", group: "state", kind: "bar" };
    case "list": return { title: "列表", source: "oa.notice", limit: 5 };
    case "text": return { text: "说明文字" };
    case "image": return { url: "", alt: "图片" };
    default: return { tabs: ["概览", "明细"] };
  }
}
function mapBlocks(list: Block[], id: string, patch: Partial<Block>): Block[] { return list.map((b) => (b.id === id ? { ...b, ...patch } : b.children ? { ...b, children: mapBlocks(b.children, id, patch) } : b)); }
function removeBlock(list: Block[], id: string): Block[] { return list.filter((b) => b.id !== id).map((b) => (b.children ? { ...b, children: removeBlock(b.children, id) } : b)); }
function findBlock(list: Block[], id: string | null): Block | null { for (const b of list) { if (b.id === id) return b; const c = b.children ? findBlock(b.children, id) : null; if (c) return c; } return null; }
function overlapping(list: Block[]): string[] { const out: string[] = []; for (let i = 0; i < list.length; i++) for (let j = i + 1; j < list.length; j++) { const a = list[i], b = list[j]; if (a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h) out.push(`${String(a.props.title ?? a.type)}×${String(b.props.title ?? b.type)}`); } return out; }

function BlockView({ b }: { b: Block }) {
  const source = typeof b.props.source === "string" ? maybeEntity(b.props.source) : undefined;
  const q = useApi<{ items: Array<Record<string, unknown> & { _title: string; state: string }>; total: number; state_counts: Record<string, number> }>(source ? source.path : null, { limit: b.type === "list" ? Number(b.props.limit ?? 5) : 200, state: b.props.filter ? String(b.props.filter) : undefined });
  const title = <div className="row between" style={{ marginBottom: 4 }}><b className="small">{String(b.props.title ?? "")}</b>{source && <span className="xs muted">{source.name}</span>}</div>;
  if (b.type === "text") return <div className="small">{String(b.props.text ?? "")}</div>;
  if (b.type === "image") return b.props.url ? <img src={String(b.props.url)} alt={String(b.props.alt ?? "")} style={{ maxWidth: "100%", maxHeight: "100%" }} /> : <div className="state"><ImageIcon size={20} /><span className="xs">未设置图片地址</span></div>;
  if (b.type === "tabs") return <div><div className="tabs" style={{ padding: 0 }}>{((b.props.tabs as string[]) ?? []).map((t, i) => <button key={t} className={i === 0 ? "on" : ""}>{t}</button>)}</div><div className="xs muted" style={{ padding: 8 }}>{b.children?.length ? `${b.children.length} 个嵌套组件` : "容器：在右侧属性中添加嵌套组件"}{b.children?.map((c) => <div key={c.id} className="panel mt-2"><BlockView b={c} /></div>)}</div></div>;
  if (!source) return <>{title}<span className="xs muted">未绑定数据源</span></>;
  if (q.error) return <>{title}<span className="xs" style={{ color: "var(--warning)" }}>{q.error.status === 403 ? "访问者无权查看该数据源（组件按访问者权限取数）" : q.error.message}</span></>;
  if (!q.data) return <>{title}<div className="skeleton" style={{ height: 20 }} /></>;
  if (b.type === "kpi") { const [agg, field] = String(b.props.measure ?? "count").split(":"); const v = agg === "sum" && field ? dec.format(dec.sum(q.data.items, (r) => String(r[field] ?? 0)), 0) : q.data.total; return <>{title}<div style={{ fontSize: 26, fontWeight: 700, color: "var(--primary)" }}>{v}</div></>; }
  if (b.type === "chart") { const group = String(b.props.group ?? "state"); const counts = new Map<string, number>(); for (const r of q.data.items) { const k = group === "state" ? source.lifecycle?.states[r.state]?.label ?? r.state : String(r[group] ?? "—"); counts.set(k, (counts.get(k) ?? 0) + 1); } const data = [...counts].map(([label, value]) => ({ label, value })); return <>{title}{b.props.kind === "donut" ? <Donut title={String(b.props.title)} data={data} size={110} /> : <Bars title={String(b.props.title)} data={data} height={Math.max(60, b.h * ROW_H - 90)} />}</>; }
  return <>{title}<div className="col" style={{ gap: 2 }}>{q.data.items.map((r) => <span key={String(r.id)} className="small truncate">• {r._title}</span>)}{!q.data.items.length && <span className="xs muted">无数据</span>}</div></>;
}

function BlockProps({ b, onChange, onDelete }: { b: Block; onChange: (p: Partial<Block>) => void; onDelete: () => void }) {
  const p = b.props;
  const set = (k: string, v: unknown) => onChange({ props: { ...p, [k]: v } });
  const src = typeof p.source === "string" ? maybeEntity(p.source) : undefined;
  return (
    <>
      <div className="prop-group"><h4>{PALETTE.find((x) => x[0] === b.type)?.[1]}</h4>
        <div className="grid g2">{(["x", "y", "w", "h"] as const).map((k) => <div className="field" key={k}><label>{{ x: "列", y: "行", w: "宽（列）", h: "高（行）" }[k]}</label><input className="input" type="number" min={k === "w" || k === "h" ? 1 : 0} max={k === "x" || k === "w" ? 12 : undefined} value={b[k]} onChange={(e) => onChange({ [k]: Number(e.target.value) })} /></div>)}</div>
        {"title" in p && <div className="field"><label>标题</label><input className="input" value={String(p.title ?? "")} onChange={(e) => set("title", e.target.value)} /></div>}
      </div>
      {["kpi", "chart", "list"].includes(b.type) && <div className="prop-group"><h4>数据绑定</h4>
        <div className="field"><label>业务对象</label><select className="select" value={String(p.source ?? "")} onChange={(e) => set("source", e.target.value)}>{ENTITIES.map((d) => <option key={d.key} value={d.key}>{d.name}</option>)}</select></div>
        {b.type === "kpi" && <div className="field"><label>指标</label><select className="select" value={String(p.measure ?? "count")} onChange={(e) => set("measure", e.target.value)}><option value="count">记录数</option>{src?.fields.filter((f) => f.type === "money" || f.type === "qty").map((f) => <option key={f.key} value={`sum:${f.key}`}>合计：{f.label}</option>)}</select></div>}
        {b.type === "chart" && <><div className="field"><label>分组字段</label><select className="select" value={String(p.group ?? "state")} onChange={(e) => set("group", e.target.value)}><option value="state">状态</option>{src?.fields.filter((f) => f.type === "enum").map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}</select></div><div className="field"><label>图形</label><select className="select" value={String(p.kind ?? "bar")} onChange={(e) => set("kind", e.target.value)}><option value="bar">柱状</option><option value="donut">环形</option></select></div></>}
        {src?.lifecycle && <div className="field"><label>状态过滤</label><select className="select" value={String(p.filter ?? "")} onChange={(e) => set("filter", e.target.value || undefined)}><option value="">全部</option>{Object.entries(src.lifecycle.states).map(([k, s]) => <option key={k} value={k}>{s.label}</option>)}</select></div>}
        <span className="xs muted">运行时按访问者的权限与数据范围取数，无权时组件显示提示而不是数据。</span>
      </div>}
      {b.type === "text" && <div className="prop-group"><textarea className="textarea" value={String(p.text ?? "")} onChange={(e) => set("text", e.target.value)} /></div>}
      {b.type === "image" && <div className="prop-group"><div className="field"><label>图片地址（同源附件链接）</label><input className="input" value={String(p.url ?? "")} onChange={(e) => set("url", e.target.value)} /></div><div className="field"><label>替代文本</label><input className="input" value={String(p.alt ?? "")} onChange={(e) => set("alt", e.target.value)} /></div></div>}
      {b.type === "tabs" && <div className="prop-group"><div className="field"><label>选项卡（逗号分隔）</label><input className="input" value={((p.tabs as string[]) ?? []).join(",")} onChange={(e) => set("tabs", e.target.value.split(",").filter(Boolean))} /></div><div className="row wrap">{PALETTE.filter(([t]) => t !== "tabs").map(([t, l]) => <Button key={t} size="sm" icon={<Plus size={12} />} onClick={() => onChange({ children: [...(b.children ?? []), { id: `c${Date.now().toString(36)}`, type: t, x: 0, y: 0, w: 12, h: 2, props: defaults(t) }] })}>{l}</Button>)}</div>{b.children?.map((c) => <div key={c.id} className="seg-row small">{c.type}<span className="grow" /><Button kind="ghost" size="sm" icon={<Trash2 size={11} />} aria-label="移除" onClick={() => onChange({ children: b.children!.filter((x) => x.id !== c.id) })} /></div>)}</div>}
      <div className="prop-group"><Button kind="danger" size="sm" icon={<Trash2 size={12} />} onClick={onDelete}>删除组件</Button></div>
    </>
  );
}

function layoutCode(name: string, c: LayoutContent): string {
  const render = (b: Block, indent: string): string => `${indent}<Block type="${b.type}" grid={{ x: ${b.x}, y: ${b.y}, w: ${b.w}, h: ${b.h} }} props={${JSON.stringify(b.props)}}${b.children?.length ? `>\n${b.children.map((x) => render(x, indent + "  ")).join("\n")}\n${indent}</Block>` : " />"}`;
  return `// ${name} —— 由布局设计器导出；运行时组件按访问者权限取数\nimport { GridLayout, Block } from "@/platform/lowcode/runtime";\n\nexport default function Page() {\n  return (\n    <GridLayout columns={${c.grid}} rowHeight={${ROW_H}} theme={${JSON.stringify(c.theme)}}>\n${c.blocks.map((b) => render(b, "      ")).join("\n")}\n    </GridLayout>\n  );\n}\n`;
}

function NewDesign({ kind, onClose, onCreated, initial, entity }: { kind: string; onClose: () => void; onCreated: (d: Design) => void; initial: Record<string, unknown>; entity?: string }) {
  const [name, setName] = useState("");
  const [key, setKey] = useState("");
  const [ent, setEnt] = useState(entity ?? "erp.sales_order");
  const { run, busy } = useAction();
  return <Modal title="新建设计" onClose={onClose} footer={<><Button onClick={onClose}>取消</Button><Button kind="primary" loading={busy} disabled={!name || !/^[a-z][a-z0-9_.]{2,60}$/.test(key)} onClick={() => void run(() => api.post<Design>("/designs", { kind, key, name, entity: kind === "print" ? ent : null, content: initial }), { success: "已创建草稿" }).then((d) => d && onCreated(d))}>创建</Button></>}><div className="col gap-3"><div className="field"><label>名称</label><input className="input" value={name} onChange={(e) => setName(e.target.value)} /></div><div className="field"><label>标识</label><input className="input mono" value={key} onChange={(e) => setKey(e.target.value)} placeholder="如 portal.finance" /></div>{kind === "print" && <div className="field"><label>业务对象</label><select className="select" value={ent} onChange={(e) => setEnt(e.target.value)}>{ENTITIES.map((d) => <option key={d.key} value={d.key}>{d.name}</option>)}</select></div>}</div></Modal>;
}

// ================================================================ print designer
interface PrintEl { id: string; type: "text" | "field" | "table" | "barcode" | "image" | "line"; x: number; y: number; w: number; h: number; text?: string; bind?: string; label?: string; columns?: Array<{ bind: string; label: string; w: number }>; font?: { size?: number; weight?: number; family?: string }; src?: string }
interface PrintContent { paper: { size: "A4" | "A5" | "custom"; orientation: "portrait" | "landscape"; margin: number[]; width?: number; height?: number }; watermark?: { text: string; opacity: number }; preprinted?: boolean; offset?: { x: number; y: number }; background?: string; elements: PrintEl[] }
const PAPERS = { A4: [210, 297], A5: [148, 210] } as const;
const MM = 3.78;

export function PrintPage() {
  const route = useRoute();
  const designs = useApi<Design[]>("/designs", { kind: "print" });
  const [id, setId] = useState<string | null>(null);
  const design = designs.data?.find((d) => d.id === id) ?? designs.data?.find((d) => d.entity === route.query.entity) ?? designs.data?.[0];
  const [c, setC] = useState<PrintContent | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [zoom, setZoom] = useState(1);
  const [records, setRecords] = useState<string[]>(route.query.id ? [route.query.id] : []);
  const [previewing, setPreviewing] = useState(false);
  const [creating, setCreating] = useState(false);
  const [dirty, setDirty] = useState(false);
  const { run, busy } = useAction();
  useUnsaved(dirty);
  useEffect(() => { if (design) { setC(structuredClone(design.content as unknown as PrintContent)); setDirty(false); } }, [design?.id, design?.updated_at]);
  const entity = design?.entity ? maybeEntity(design.entity) : undefined;
  const list = useApi<{ items: Array<{ id: string; _title: string }> }>(entity ? entity.path : null, { limit: 30 });
  if (!designs.data) return <div className="page"><Skeleton /></div>;
  if (!design || !c) return <div className="page"><Empty title="还没有打印模板" action={<Button kind="primary" onClick={() => setCreating(true)}>新建模板</Button>} />{creating && <NewDesign kind="print" entity={route.query.entity} onClose={() => setCreating(false)} onCreated={(d) => { setCreating(false); designs.reload(); setId(d.id); }} initial={{ paper: { size: "A4", orientation: "portrait", margin: [10, 10, 10, 10] }, elements: [] }} />}</div>;
  const [pw, ph] = c.paper.size === "custom" ? [c.paper.width ?? 210, c.paper.height ?? 297] : c.paper.orientation === "landscape" ? [PAPERS[c.paper.size][1], PAPERS[c.paper.size][0]] : PAPERS[c.paper.size];
  const upd = (eid: string, patch: Partial<PrintEl>) => { setC({ ...c, elements: c.elements.map((e) => (e.id === eid ? { ...e, ...patch } : e)) }); setDirty(true); };
  const add = (type: PrintEl["type"]) => { const el: PrintEl = { id: `e${Date.now().toString(36)}`, type, x: 15, y: 15, w: type === "table" ? 180 : type === "barcode" ? 60 : 60, h: type === "table" ? 50 : type === "barcode" ? 16 : type === "line" ? 1 : 8, ...(type === "text" ? { text: "文本" } : {}), ...(type === "field" ? { bind: entity?.titleField ?? "code", label: "" } : {}), ...(type === "barcode" ? { bind: entity?.codeField ?? "code" } : {}), ...(type === "table" ? { bind: "lines", columns: (entity?.lines?.fields ?? []).slice(0, 3).map((f) => ({ bind: f.key, label: f.label, w: 50 })) } : {}), font: { size: 11 } }; setC({ ...c, elements: [...c.elements, el] }); setSel(el.id); setDirty(true); };
  const drag = (e: RPE, el: PrintEl) => {
    e.preventDefault(); setSel(el.id);
    const sx = e.clientX, sy = e.clientY, ox = el.x, oy = el.y;
    const move = (ev: PointerEvent) => upd(el.id, { x: Math.max(0, Math.round((ox + (ev.clientX - sx) / (MM * zoom)) * 2) / 2), y: Math.max(0, Math.round((oy + (ev.clientY - sy) / (MM * zoom)) * 2) / 2) });
    const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  };
  const el = c.elements.find((x) => x.id === sel);
  const fields = entity ? [...entity.fields.map((f) => ({ key: f.key, label: f.label })), { key: "state", label: "状态" }] : [];
  const save = (publish: boolean) => run(async () => { await api.put(`/designs/${design.id}`, { content: c, base_updated_at: design.updated_at }); if (publish) await api.post(`/designs/${design.id}/publish`, { note: "打印模板发布" }); }, { success: publish ? "已发布" : "已保存" }).then(() => { setDirty(false); designs.reload(); });
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>打印模板设计器</h1><div className="sub">纸张与边距、字体、水印、条码、图片、明细表；数据绑定；套打（预印纸背景与偏移校准）；真实数据预览与批量打印</div></div>
        <div className="row wrap"><select className="select" style={{ width: 220 }} value={design.id} onChange={(e) => setId(e.target.value)} aria-label="模板">{designs.data.map((d) => <option key={d.id} value={d.id}>{d.name}（{maybeEntity(d.entity ?? "")?.name}）</option>)}</select><Button icon={<Plus size={14} />} onClick={() => setCreating(true)}>新模板</Button><Tag tone={design.status === "published" ? "success" : "warning"}>{design.status === "published" ? `已发布 v${design.version}` : "草稿"}</Tag>
          <Button icon={<Save size={14} />} loading={busy} onClick={() => void save(false)}>保存</Button><Button kind="primary" icon={<Rocket size={14} />} loading={busy} onClick={() => void save(true)}>发布</Button><Button icon={<Printer size={14} />} disabled={!records.length} onClick={() => setPreviewing(true)}>预览/打印（{records.length}）</Button></div></div>
      <div className="designer">
        <aside>
          <div className="palette">{([["text", "固定文本", <Type size={14} key="t" />], ["field", "数据字段", <Square size={14} key="f" />], ["table", "明细表", <Table2 size={14} key="tb" />], ["barcode", "条码", <BarcodeIcon size={14} key="b" />], ["image", "图片", <ImageIcon size={14} key="i" />], ["line", "线条", <Minus size={14} key="l" />]] as const).map(([t, l, ic]) => <button key={t} className="p-item" style={{ cursor: "pointer" }} onClick={() => add(t)}>{ic}{l}</button>)}</div>
          <div className="prop-group"><h4>纸张</h4>
            <div className="grid g2"><div className="field"><label>规格</label><select className="select" value={c.paper.size} onChange={(e) => { setC({ ...c, paper: { ...c.paper, size: e.target.value as "A4" } }); setDirty(true); }}><option>A4</option><option>A5</option><option value="custom">自定义</option></select></div><div className="field"><label>方向</label><select className="select" value={c.paper.orientation} onChange={(e) => { setC({ ...c, paper: { ...c.paper, orientation: e.target.value as "portrait" } }); setDirty(true); }}><option value="portrait">纵向</option><option value="landscape">横向</option></select></div></div>
            {c.paper.size === "custom" && <div className="grid g2"><div className="field"><label>宽 mm</label><input className="input" type="number" value={c.paper.width ?? 210} onChange={(e) => setC({ ...c, paper: { ...c.paper, width: Number(e.target.value) } })} /></div><div className="field"><label>高 mm</label><input className="input" type="number" value={c.paper.height ?? 297} onChange={(e) => setC({ ...c, paper: { ...c.paper, height: Number(e.target.value) } })} /></div></div>}
            <div className="field"><label>边距 mm（上 右 下 左）</label><input className="input" value={c.paper.margin.join(" ")} onChange={(e) => { setC({ ...c, paper: { ...c.paper, margin: e.target.value.split(/\s+/).map(Number) } }); setDirty(true); }} /></div>
            <div className="field"><label>缩放 {Math.round(zoom * 100)}%</label><input type="range" min={0.5} max={1.5} step={0.1} value={zoom} onChange={(e) => setZoom(Number(e.target.value))} /></div>
          </div>
          <div className="prop-group"><h4>水印</h4><input className="input" placeholder="水印文字" value={c.watermark?.text ?? ""} onChange={(e) => { setC({ ...c, watermark: { text: e.target.value, opacity: c.watermark?.opacity ?? 0.08 } }); setDirty(true); }} /><input type="range" min={0.02} max={0.3} step={0.02} value={c.watermark?.opacity ?? 0.08} onChange={(e) => setC({ ...c, watermark: { text: c.watermark?.text ?? "", opacity: Number(e.target.value) } })} aria-label="水印透明度" /></div>
          <div className="prop-group"><h4>套打</h4><label className="row small"><Switch on={!!c.preprinted} onChange={(v) => { setC({ ...c, preprinted: v }); setDirty(true); }} label="套打模式" />预印纸套打（只打印数据）</label>
            {c.preprinted && <><label className="btn sm" style={{ cursor: "pointer" }}><Upload size={12} />上传预印纸扫描件<input type="file" accept="image/*" hidden onChange={async (e) => { const f = e.target.files?.[0]; if (f) { const r = new FileReader(); r.onload = () => { setC({ ...c, background: String(r.result) }); setDirty(true); }; r.readAsDataURL(f); } }} /></label><div className="grid g2"><div className="field"><label>X 偏移 mm</label><input className="input" type="number" step={0.5} value={c.offset?.x ?? 0} onChange={(e) => setC({ ...c, offset: { x: Number(e.target.value), y: c.offset?.y ?? 0 } })} /></div><div className="field"><label>Y 偏移 mm</label><input className="input" type="number" step={0.5} value={c.offset?.y ?? 0} onChange={(e) => setC({ ...c, offset: { x: c.offset?.x ?? 0, y: Number(e.target.value) } })} /></div></div><span className="xs muted">偏移用于校准不同打印机的进纸误差；背景图仅设计时显示，不会打印。</span></>}
          </div>
        </aside>
        <main style={{ padding: 16, overflow: "auto" }}>
          <div className="paper" style={{ width: pw * MM * zoom, height: ph * MM * zoom, backgroundImage: c.preprinted && c.background ? `url(${c.background})` : undefined, backgroundSize: "100% 100%" }} onClick={() => setSel(null)}>
            <div style={{ position: "absolute", inset: 0, border: "1px dashed #c7cfdd", margin: `${c.paper.margin[0] * MM * zoom}px ${c.paper.margin[1] * MM * zoom}px ${c.paper.margin[2] * MM * zoom}px ${c.paper.margin[3] * MM * zoom}px`, pointerEvents: "none" }} />
            {c.watermark?.text && <Watermark text={c.watermark.text} opacity={c.watermark.opacity} />}
            {c.elements.map((e) => <div key={e.id} className={sel === e.id ? "sel-outline" : ""} onPointerDown={(ev) => drag(ev, e)} onClick={(ev) => { ev.stopPropagation(); setSel(e.id); }} style={{ position: "absolute", left: e.x * MM * zoom, top: e.y * MM * zoom, width: e.w * MM * zoom, height: Math.max(2, e.h * MM * zoom), cursor: "move", outlineColor: "#3651d4", fontSize: (e.font?.size ?? 11) * zoom, fontWeight: e.font?.weight ?? 400, fontFamily: e.font?.family }}><PrintElement el={e} data={null} entity={entity?.key} /></div>)}
          </div>
        </main>
        <aside className="right">
          {el ? <div className="prop-group"><h4>{el.type}</h4>
            <div className="grid g2">{(["x", "y", "w", "h"] as const).map((k) => <div className="field" key={k}><label>{k} (mm)</label><input className="input" type="number" step={0.5} value={el[k]} onChange={(e) => upd(el.id, { [k]: Number(e.target.value) })} /></div>)}</div>
            {el.type === "text" && <div className="field"><label>文本</label><input className="input" value={el.text ?? ""} onChange={(e) => upd(el.id, { text: e.target.value })} /></div>}
            {(el.type === "field" || el.type === "barcode") && <div className="field"><label>绑定字段</label><select className="select" value={el.bind ?? ""} onChange={(e) => upd(el.id, { bind: e.target.value })}>{fields.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}</select></div>}
            {el.type === "field" && <div className="field"><label>标签前缀</label><input className="input" value={el.label ?? ""} onChange={(e) => upd(el.id, { label: e.target.value })} /></div>}
            {el.type === "table" && <div className="field"><label>列（字段:名称:宽mm）</label><textarea className="textarea mono" rows={4} value={(el.columns ?? []).map((c2) => `${c2.bind}:${c2.label}:${c2.w}`).join("\n")} onChange={(e) => upd(el.id, { columns: e.target.value.split("\n").filter(Boolean).map((l) => { const [bind, label, w] = l.split(":"); return { bind, label: label ?? bind, w: Number(w ?? 40) }; }) })} /><span className="help">可用：{entity?.lines?.fields.map((f) => f.key).join("、") ?? "该对象无明细"}</span></div>}
            {el.type === "image" && <label className="btn sm" style={{ cursor: "pointer" }}><Upload size={12} />选择图片<input type="file" accept="image/png,image/jpeg" hidden onChange={(e) => { const f = e.target.files?.[0]; if (f) { if (f.size > 500_000) { toast("error", "图片不能超过 500KB"); return; } const r = new FileReader(); r.onload = () => upd(el.id, { src: String(r.result) }); r.readAsDataURL(f); } }} /></label>}
            {el.type !== "line" && el.type !== "image" && <div className="grid g2"><div className="field"><label>字号 pt</label><input className="input" type="number" value={el.font?.size ?? 11} onChange={(e) => upd(el.id, { font: { ...el.font, size: Number(e.target.value) } })} /></div><div className="field"><label>字重</label><select className="select" value={el.font?.weight ?? 400} onChange={(e) => upd(el.id, { font: { ...el.font, weight: Number(e.target.value) } })}><option value={400}>常规</option><option value={700}>粗体</option></select></div><div className="field span-2" style={{ gridColumn: "1 / -1" }}><label>字体</label><select className="select" value={el.font?.family ?? ""} onChange={(e) => upd(el.id, { font: { ...el.font, family: e.target.value || undefined } })}><option value="">默认（黑体/雅黑）</option><option value="SimSun, serif">宋体</option><option value="KaiTi, serif">楷体</option><option value="monospace">等宽</option></select></div></div>}
            <Button kind="danger" size="sm" icon={<Trash2 size={12} />} onClick={() => { setC({ ...c, elements: c.elements.filter((x) => x.id !== el.id) }); setSel(null); setDirty(true); }}>删除</Button>
          </div> : <div className="prop-group"><span className="small muted">选中元素编辑；拖动移动（0.5mm 吸附）</span></div>}
          <div className="prop-group"><h4>预览数据（选择记录，可多选批量打印）</h4>
            <Load q={list} rows={3}>{(d) => <div className="col" style={{ maxHeight: 240, overflow: "auto", gap: 2 }}>{d.items.map((r) => <label key={r.id} className="check small"><input type="checkbox" checked={records.includes(r.id)} onChange={() => setRecords((x) => (x.includes(r.id) ? x.filter((y) => y !== r.id) : [...x, r.id]))} />{r._title}</label>)}</div>}</Load>
          </div>
        </aside>
      </div>
      {previewing && entity && <PrintRun c={c} pw={pw} ph={ph} entity={entity.key} ids={records} onClose={() => setPreviewing(false)} />}
      {creating && <NewDesign kind="print" entity={route.query.entity} onClose={() => setCreating(false)} onCreated={(d) => { setCreating(false); designs.reload(); setId(d.id); }} initial={{ paper: { size: "A4", orientation: "portrait", margin: [10, 10, 10, 10] }, elements: [] }} />}
    </div>
  );
}

function Watermark({ text, opacity }: { text: string; opacity: number }) {
  return <div aria-hidden style={{ position: "absolute", inset: 0, overflow: "hidden", pointerEvents: "none", display: "grid", gridTemplateColumns: "repeat(3, 1fr)", alignContent: "space-around", opacity }}>{Array.from({ length: 9 }, (_, i) => <span key={i} style={{ transform: "rotate(-30deg)", fontSize: 22, color: "#000", textAlign: "center", whiteSpace: "nowrap" }}>{text}</span>)}</div>;
}

function PrintElement({ el, data, entity }: { el: PrintEl; data: (Record<string, unknown> & { _titles?: Record<string, string> }) | null; entity?: string }) {
  const def = entity ? maybeEntity(entity) : undefined;
  const value = (bind?: string) => {
    if (!bind) return "";
    if (!data) return `{${def?.fields.find((f) => f.key === bind)?.label ?? bind}}`;
    if (data._titles?.[bind]) return data._titles[bind];
    if (bind === "state") return def?.lifecycle?.states[String(data.state)]?.label ?? String(data.state);
    const v = data[bind];
    const f = def?.fields.find((x) => x.key === bind);
    if (f?.type === "money" && v != null) return dec.format(String(v));
    if (f?.type === "enum") return f.options?.find((o) => o.value === v)?.label ?? String(v ?? "");
    return v === null || v === undefined ? "" : String(v);
  };
  switch (el.type) {
    case "text": return <span>{el.text}</span>;
    case "field": return <span>{el.label ? `${el.label}：` : ""}{value(el.bind)}</span>;
    case "line": return <div style={{ borderTop: "1px solid #000", width: "100%" }} />;
    case "image": return el.src ? <img src={el.src} alt="" style={{ width: "100%", height: "100%", objectFit: "contain" }} /> : <div style={{ border: "1px dashed #999", height: "100%", display: "grid", placeItems: "center", fontSize: 10 }}>图片</div>;
    case "barcode": return data ? <Barcode value={value(el.bind)} height={Math.max(20, el.h * MM - 16)} moduleWidth={1.2} /> : <div style={{ border: "1px dashed #999", height: "100%", display: "grid", placeItems: "center", fontSize: 10 }}>条码 {`{${el.bind}}`}</div>;
    case "table": {
      const rows = (data?.lines as Array<Record<string, unknown>> | undefined) ?? [];
      const lineDef = def?.lines?.fields ?? [];
      return (
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.9em" }}>
          <thead><tr>{el.columns?.map((col) => <th key={col.bind} style={{ border: "1px solid #333", padding: 2, width: `${col.w * MM}px`, textAlign: "left" }}>{col.label}</th>)}</tr></thead>
          <tbody>{(data ? rows : [{}, {}]).map((r, i) => <tr key={i}>{el.columns?.map((col) => { const f = lineDef.find((x) => x.key === col.bind); const v = r[col.bind]; return <td key={col.bind} style={{ border: "1px solid #333", padding: 2 }}>{!data ? `{${col.label}}` : f?.type === "ref" ? data._titles?.[`${f.ref}:${v}`] ?? String(v ?? "") : String(v ?? "")}</td>; })}</tr>)}</tbody>
        </table>
      );
    }
  }
}

function PrintRun({ c, pw, ph, entity, ids, onClose }: { c: PrintContent; pw: number; ph: number; entity: string; ids: string[]; onClose: () => void }) {
  const def = entityDef(entity);
  const [rows, setRows] = useState<Array<Record<string, unknown>> | null>(null);
  const [error, setError] = useState("");
  useEffect(() => { Promise.all(ids.map((id) => api.get<Record<string, unknown>>(`${def.path}/${id}`))).then(setRows).catch((e) => setError(e.message)); }, [ids, def.path]);
  const css = useMemo(() => `@page { size: ${pw}mm ${ph}mm; margin: 0; } @media print { body * { visibility: hidden; } .print-pages, .print-pages * { visibility: visible; } .print-pages { position: absolute; left: 0; top: 0; } .print-page { page-break-after: always; box-shadow: none !important; margin: 0 !important; background-image: none !important; } }`, [pw, ph]);
  return (
    <Modal size="xwide" title={`打印预览（${ids.length} 张）`} onClose={onClose} footer={<><span className="small muted grow">{c.preprinted ? "套打模式：只打印数据，背景不打印；已应用偏移" : "打印动作会记入审计（后端生成 PDF 时由服务端校验打印权限）"}</span><Button onClick={onClose}>关闭</Button><Button kind="primary" icon={<Printer size={14} />} disabled={!rows} onClick={() => window.print()}>打印</Button></>}>
      <style>{css}</style>
      {error ? <div className="callout danger">{error}</div> : !rows ? <Skeleton /> : (
        <div className="print-pages col gap-3" style={{ alignItems: "center" }}>
          {rows.map((r, i) => (
            <div key={i} className="paper print-page" style={{ width: `${pw}mm`, height: `${ph}mm`, margin: 0 }}>
              {c.watermark?.text && <Watermark text={c.watermark.text} opacity={c.watermark.opacity} />}
              {c.elements.map((e) => <div key={e.id} style={{ position: "absolute", left: `${e.x + (c.preprinted ? c.offset?.x ?? 0 : 0)}mm`, top: `${e.y + (c.preprinted ? c.offset?.y ?? 0 : 0)}mm`, width: `${e.w}mm`, height: `${e.h}mm`, fontSize: `${e.font?.size ?? 11}pt`, fontWeight: e.font?.weight ?? 400, fontFamily: e.font?.family, overflow: "hidden" }}><PrintElement el={e} data={r as never} entity={entity} /></div>)}
            </div>
          ))}
        </div>
      )}
    </Modal>
  );
}
