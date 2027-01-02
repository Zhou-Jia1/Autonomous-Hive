import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { ArrowUpRight, Bot, CalendarDays, Columns3, Download, ExternalLink, FileUp, GitBranch, History, Kanban, LayoutGrid, Link2, List, Map as MapIcon, Paperclip, Plus, Printer, RefreshCw, Search, Share2, Sparkles, Trash2, Upload, X } from "lucide-react";
import { api } from "../../api/client.ts";
import type { ApiClientError } from "../../api/client.ts";
import { toast, useAction, useApi, useUnsaved } from "../../api/hooks.ts";
import { Button, Confirm, Drawer, Dropdown, Empty, ErrorState, FieldValue, fmtDate, LockHint, Modal, optionLabel, Pager, SimTag, Skeleton, SortHead, Tabs, Tag } from "../../ui/kit.tsx";
import { iconFor } from "../../ui/icons.ts";
import { navigate, recordHref, useRoute, useSession } from "../../app/session.tsx";
import type { NavModule } from "../../app/nav.ts";
import { MODULES } from "../../app/nav.ts";
import { entityDef, maybeEntity, API_PREFIX } from "../../core/registry.ts";
import type { EntityDef, FieldDef, Rec, Tone } from "../../core/types.ts";
import { compileCached, evaluate, formulaOrder, test } from "../../core/expr.ts";
import { dec } from "../../core/decimal.ts";
import { PeriodEvidence, AgingReport } from "../biz/Subledger.tsx";
import { BankImport } from "../biz/BankImport.tsx";
import { InvoiceEvidence, SupplierTransfer } from "../biz/SupplierEvidence.tsx";
import { CreditDialog, CreditHistory, InvoiceCredit, RefundDialog, RefundHistory } from "../biz/CustomerEvidence.tsx";
import { AdvancePanel } from "../biz/AdvancePanel.tsx";

export type View = Rec & { _title: string; _titles: Record<string, string>; _via: string; _access: Record<string, string>; _actions?: ActionInfo[]; _editable?: string[]; _can?: Record<string, boolean>; _workflow?: WorkflowInfo | null; _attachments?: number; ext?: Record<string, unknown> };
interface ActionInfo { action: string; label: string; to: string; reason: boolean; sensitive: boolean; confirm: string | null; tone: string; allowed: boolean; blocked_reason: string | null }
interface WorkflowInfo { id: string; name: string; version: number; state: string; history: Array<{ at: string; type: string; node?: string; actor?: string; detail?: string; on_behalf_of?: string | null; evidence?: string }>; tasks: Array<{ id: string; node_name: string; assignee_id: string; state: string; due_at: string | null; comment?: string | null; on_behalf_of: string | null }>; started_by: string; error?: string | null }
interface ListResult { items: View[]; total: number; offset: number; limit: number; state_counts: Record<string, number>; data_scope: string | null }

// ---------------------------------------------------------------- org cache for pickers
interface OrgLite { users: Array<{ id: string; name: string; title: string; color: string; status: string }>; departments: Array<{ id: string; name: string; company_id: string }>; companies: Array<{ id: string; short: string }> }
let orgCache: Promise<OrgLite> | null = null;
let orgUser = "";
export function useOrg(): OrgLite | null {
  const [org, setOrg] = useState<OrgLite | null>(null);
  useEffect(() => {
    const identity = JSON.stringify([api.settings.transport, api.session.user_id, api.session.assignment_id]);
    if (!orgCache || orgUser !== identity) { orgUser = identity; orgCache = api.get<OrgLite>("/org"); }
    let live = true;
    setOrg(null);
    orgCache.then((o) => { if (live && identity === orgUser) setOrg(o); }).catch(() => { if (orgUser === identity) orgCache = null; });
    return () => { live = false; };
  }, [api.settings.transport, api.session.user_id, api.session.assignment_id]);
  return org;
}
export const userName = (org: OrgLite | null, id: unknown) => org?.users.find((u) => u.id === id)?.name ?? String(id ?? "—");
export const deptName = (org: OrgLite | null, id: unknown) => org?.departments.find((d) => d.id === id)?.name ?? String(id ?? "—");

function stateTone(def: EntityDef, state: string): Tone { return def.lifecycle?.states[state]?.tone ?? "neutral"; }
function stateLabel(def: EntityDef, state: string) {
  if (api.settings.transport === "backend" && def.key === "fin.ar_invoice" && state === "paid") return "已结清";
  if (api.settings.transport === "backend" && def.key === "fin.payment") {
    if (state === "executing") return "待复核支出";
    if (state === "executed") return "已付待对账";
    if (state === "failed") return "已登记退回";
  }
  return def.lifecycle?.states[state]?.label ?? (state === "active" ? "生效" : state);
}
export function StateTag({ def, state }: { def: EntityDef; state: string }) {
  return <Tag tone={stateTone(def, state)}>{stateLabel(def, state)}</Tag>;
}

function cellTitle(rec: View, f: FieldDef, org: OrgLite | null): string | undefined {
  if (f.type === "ref") return rec._titles?.[f.key];
  if (f.type === "user") return userName(org, rec[f.key]);
  if (f.type === "dept") return deptName(org, rec[f.key]);
  if (f.type === "company") return org?.companies.find((c) => c.id === rec[f.key])?.short;
  return undefined;
}

// ---------------------------------------------------------------- workspace
export function EntityWorkspace({ entity, module }: { entity: string; module: NavModule }) {
  const def = entityDef(entity);
  const route = useRoute();
  const { can } = useSession();
  const org = useOrg();
  const [view, setView] = useState<string>(def.views?.[0] ?? "table");
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [states, setStates] = useState<string[]>([]);
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [sort, setSort] = useState<{ sort: string; order: "asc" | "desc" }>({ sort: "updated_at", order: "desc" });
  const [page, setPage] = useState({ offset: 0, limit: view === "table" ? 20 : 100 });
  const [selected, setSelected] = useState<string[]>([]);
  const [open, setOpen] = useState<string | null>(route.query.open ?? null);
  const [creating, setCreating] = useState(route.query.new === "1");
  const [importing, setImporting] = useState(false);
  const [printing, setPrinting] = useState<string[] | null>(null);
  const [aging, setAging] = useState(false);
  const [bankImport, setBankImport] = useState(false);
  useEffect(() => { const t = setTimeout(() => setQuery(search), 300); return () => clearTimeout(t); }, [search]);
  const params = { search: query, state: states, sort: sort.sort, order: sort.order, offset: view === "table" ? page.offset : 0, limit: view === "table" ? page.limit : 200, ...Object.fromEntries(Object.entries(filters).filter(([, v]) => v).map(([k, v]) => [`f.${k}`, v])) };
  const q = useApi<ListResult>(def.path, params, [entity]);
  const Icon = iconFor(def.icon);
  const listFields = def.fields.filter((f) => f.list && f.key !== def.titleField && f.key !== def.codeField).slice(0, 6);
  const filterFields = def.fields.filter((f) => f.filter && (f.type === "enum" || f.type === "dept"));
  const canCreate = can(`${entity}:create`) && !(api.settings.transport === "backend" && entity === "erp.delivery");
  const rows = q.data?.items ?? [];
  const toggleAll = () => setSelected(selected.length === rows.length ? [] : rows.map((r) => r.id));
  const onSort = (f: string) => setSort((s) => ({ sort: f, order: s.sort === f && s.order === "desc" ? "asc" : "desc" }));
  const viewIcons: Record<string, ReactNode> = { table: <List size={14} />, board: <Kanban size={14} />, calendar: <CalendarDays size={14} />, cards: <LayoutGrid size={14} />, map: <MapIcon size={14} />, gantt: <Columns3 size={14} /> };
  const viewLabels: Record<string, string> = { table: "列表", board: "看板", calendar: "日历", cards: "卡片", map: "地图", gantt: "甘特" };

  return (
    <div className="page">
      <div className="crumbs"><a href={`#/m/${module.key}/${module.items[0].key}`}>{module.label}</a><span>/</span><span>{def.name}</span></div>
      <div className="page-head">
        <div className="row gap-3">
          <span className="avatar lg" style={{ background: "var(--primary-soft)", color: "var(--primary)", borderRadius: 10 }}><Icon size={20} /></span>
          <div><h1>{def.name}</h1><div className="sub row wrap" style={{ gap: 6 }}>{def.description ?? `${module.label} · 负责部门 ${def.owners.join("/")}`}{def.master && <Tag tone="info" plain>主数据（唯一权威记录）</Tag>}
            {api.settings.transport === "backend" ? <Tag tone="success" plain>业务数据</Tag> : <SimTag />}
            {q.data?.data_scope && <Tag tone="outline" plain>我的数据范围：{{ self: "本人", department: "本部门", department_tree: "本部门及下级", company: "本公司及下属", tenant: "全集团", custom: "按当前任职" }[q.data.data_scope]}</Tag>}</div></div>
        </div>
        <div className="row wrap">
          {(def.views?.length ?? 0) > 1 && <div className="btn-group" role="group" aria-label="视图">{def.views!.map((v) => <button key={v} className={`btn${view === v ? " on" : ""}`} onClick={() => setView(v)} aria-pressed={view === v}>{viewIcons[v]}<span className="hide-sm">{viewLabels[v]}</span></button>)}</div>}
          {can(`${entity}:export`) && <Button icon={<Download size={14} />} onClick={() => void exportCsv(def, params)}>导出</Button>}
          {def.importable && api.settings.transport !== "backend" && can(`${entity}:import`) && <Button icon={<Upload size={14} />} onClick={() => setImporting(true)}>导入</Button>}
          {entity === "fin.ar_invoice" && api.settings.transport === "backend" &&
            <Button onClick={() => setAging(true)}>应收账龄</Button>}
          {entity === "fin.ap_invoice" && api.settings.transport === "backend" &&
            <Button onClick={() => setAging(true)}>应付账龄</Button>}
          {entity === "fin.bank_statement" && canCreate && api.settings.transport === "backend" &&
            <Button icon={<Upload size={14} />} onClick={() => setBankImport(true)}>导入银行流水</Button>}
          {canCreate && <Button kind="primary" icon={<Plus size={15} />} onClick={() => setCreating(true)}>新建{def.name}</Button>}
        </div>
      </div>
      <div className="card">
        {def.lifecycle && q.data && (
          <div className="toolbar" style={{ paddingBottom: 6 }}>
            <div className="chips">
              <button className={`chip${!states.length ? " on" : ""}`} onClick={() => { setStates([]); setPage((p) => ({ ...p, offset: 0 })); }}>全部 <span className="n">{Object.values(q.data.state_counts).reduce((a, b) => a + b, 0)}</span></button>
              {Object.entries(def.lifecycle.states).filter(([s]) => q.data!.state_counts[s]).map(([s, st]) => <button key={s} className={`chip${states.includes(s) ? " on" : ""}`} onClick={() => { setStates((x) => (x.includes(s) ? x.filter((y) => y !== s) : [...x, s])); setPage((p) => ({ ...p, offset: 0 })); }}>{st.label} <span className="n">{q.data!.state_counts[s]}</span></button>)}
            </div>
          </div>
        )}
        <div className="toolbar">
          <div className="search-box"><Search size={14} /><input className="input" value={search} onChange={(e) => setSearch(e.target.value)} placeholder={`搜索${def.name}编号、名称…`} aria-label={`搜索${def.name}`} /></div>
          {filterFields.map((f) => (
            <select key={f.key} className="select" style={{ width: 150 }} aria-label={`按${f.label}筛选`} value={filters[f.key] ?? ""} onChange={(e) => { setFilters((x) => ({ ...x, [f.key]: e.target.value })); setPage((p) => ({ ...p, offset: 0 })); }}>
              <option value="">{f.label}：全部</option>
              {f.type === "enum" ? f.options?.map((o) => <option key={o.value} value={o.value}>{o.label}</option>) : org?.departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
            </select>
          ))}
          {(Object.values(filters).some(Boolean) || states.length > 0 || search) && <Button kind="ghost" size="sm" icon={<X size={13} />} onClick={() => { setFilters({}); setStates([]); setSearch(""); }}>清除条件</Button>}
          <div className="grow" />
          <Button kind="ghost" icon={<RefreshCw size={14} />} aria-label="刷新" onClick={q.reload} />
        </div>
        {selected.length > 0 && <BulkBar def={def} ids={selected} rows={rows} onClear={() => setSelected([])} onPrint={() => setPrinting(selected)} onDone={() => { setSelected([]); q.reload(); }} />}
        {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton rows={8} height={22} /> : !rows.length ? (
          <Empty title={query || states.length ? "没有符合条件的记录" : `还没有${def.name}`} action={canCreate && !query ? <Button kind="primary" icon={<Plus size={14} />} onClick={() => setCreating(true)}>新建{def.name}</Button> : undefined}>{query || states.length ? "调整筛选条件，或该记录不在你的数据范围内。" : "你可以新建，或通过导入批量建立。"}</Empty>
        ) : view === "board" ? <Board def={def} rows={rows} onOpen={setOpen} /> : view === "calendar" ? <Calendar def={def} rows={rows} onOpen={setOpen} /> : view === "cards" ? <Cards def={def} rows={rows} org={org} onOpen={setOpen} /> : view === "map" ? <GeoMap def={def} rows={rows} onOpen={setOpen} /> : view === "gantt" ? <MiniGantt def={def} rows={rows} onOpen={setOpen} /> : (
          <>
            <div className="table-wrap" style={{ borderRadius: 0 }}>
              <table className="table responsive">
                <thead><tr>
                  <th className="check-cell"><input type="checkbox" aria-label="全选" checked={selected.length === rows.length && rows.length > 0} onChange={toggleAll} /></th>
                  <SortHead label={def.codeField ? "编号 / 名称" : "名称"} field={def.codeField ?? def.titleField} {...sort} onSort={onSort} />
                  {listFields.map((f) => <SortHead key={f.key} label={f.label} field={f.key} {...sort} onSort={onSort} className={["money", "qty", "number", "int", "percent"].includes(f.type) ? "right" : ""} />)}
                  {def.lifecycle && <SortHead label="状态" field="state" {...sort} onSort={onSort} />}
                  <th>负责人</th>
                  <SortHead label="更新" field="updated_at" {...sort} onSort={onSort} />
                </tr></thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.id} className={`clickable${selected.includes(r.id) ? " selected" : ""}`} onClick={() => setOpen(r.id)}>
                      <td className="check-cell" onClick={(e) => e.stopPropagation()}><input type="checkbox" aria-label={`选择 ${r._title}`} checked={selected.includes(r.id)} onChange={() => setSelected((s) => (s.includes(r.id) ? s.filter((x) => x !== r.id) : [...s, r.id]))} /></td>
                      <td data-label="名称"><span className="link">{r._title}</span>{r.ai_generated ? <Tag tone="ai" plain>AI 起草</Tag> : null}</td>
                      {listFields.map((f) => <td key={f.key} data-label={f.label} className={["money", "qty", "number", "int", "percent"].includes(f.type) ? "num" : ""}><FieldValue field={f} value={r[f.key]} title={cellTitle(r, f, org)} currency={String(r.currency ?? "CNY")} /></td>)}
                      {def.lifecycle && <td data-label="状态"><StateTag def={def} state={r.state} /></td>}
                      <td data-label="负责人" className="nowrap">{userName(org, r.owner_id)}</td>
                      <td data-label="更新" className="nowrap muted small">{fmtDate(r.updated_at, true)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pager offset={page.offset} limit={page.limit} total={q.data.total} onChange={(offset, limit) => setPage({ offset, limit })} />
          </>
        )}
      </div>
      {open && <RecordDrawer entity={entity} id={open} onClose={() => setOpen(null)} onChanged={q.reload} />}
      {creating && canCreate && <FormModal def={def} onClose={() => setCreating(false)} onSaved={(r) => { setCreating(false); q.reload(); setOpen(r.id); }} />}
      {importing && <ImportModal def={def} onClose={() => setImporting(false)} onDone={q.reload} />}
      {printing && <PrintPreview def={def} ids={printing} onClose={() => setPrinting(null)} />}
      {aging && <AgingReport key={entity} entity={entity} onClose={() => setAging(false)} />}
      {bankImport && entity === "fin.bank_statement" &&
        <BankImport onClose={() => setBankImport(false)} onDone={q.reload} />}
    </div>
  );
}

async function exportCsv(def: EntityDef, params: Record<string, unknown>) {
  try {
    const query = api.settings.transport === "backend" ? { ...params, download: 1 } : params;
    const r = await api.request<{ filename: string; content: string | Blob; rows: number; masked: string[]; truncated: boolean }>(
      "GET", `${def.path}/export`, { query, retries: 0, timeoutMs: 120000 });
    const blob = r.content instanceof Blob ? r.content : new Blob([r.content], { type: "text/csv;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = r.filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    toast("success", `已导出 ${r.rows} 行`, `${r.masked.length ? `脱敏字段：${r.masked.join("、")}；` : ""}${r.truncated ? "单次最多 200 行，请缩小范围分批导出；" : ""}导出已记录到审计`);
  } catch (e) {
    toast("error", (e as Error).message);
  }
}

function BulkBar({ def, ids, rows, onClear, onPrint, onDone }: { def: EntityDef; ids: string[]; rows: View[]; onClear: () => void; onPrint: () => void; onDone: () => void }) {
  const { can } = useSession();
  const [action, setAction] = useState<{ action: string; label: string; reason: boolean } | null>(null);
  const picked = rows.filter((r) => ids.includes(r.id));
  const common = (def.lifecycle?.transitions ?? []).filter((t) => !t.internal && t.to !== ""
    && (api.settings.transport !== "backend" || (!t.sensitive && !t.confirm && !ACTION_PAYLOAD[`${def.key}:${t.action}`]
      && !(def.key === "fin.bank_statement" && picked.some(r => r.direction === "out"))
      && !(def.key === "fin.ap_invoice" && t.action === "match")
      && !["erp.sales_order:invoice", "crm.quote:send", "crm.quote:accept", "crm.contract:sign", "erp.delivery:deliver", "erp.sales_return:close", "fin.receipt:confirm", "crm.contract:to_order", "erp.purchase_request:to_order"].includes(`${def.key}:${t.action}`)))
    && picked.length === ids.length && picked.every((r) => t.from.includes(r.state)) && can(t.permission ?? `${def.key}:${t.action}`));
  return (
    <div className="bulkbar" role="region" aria-label="批量操作">
      已选择 {ids.length} 条
      {common.map((t) => <Button key={t.action} size="sm" onClick={() => setAction({ action: t.action, label: t.label, reason: !!t.reason })}>批量{t.label}</Button>)}
      {can(`${def.key}:print`) && <Button size="sm" icon={<Printer size={13} />} onClick={onPrint}>批量打印</Button>}
      <Button size="sm" kind="ghost" onClick={onClear}>取消选择</Button>
      {action && (
        <Confirm title={`批量${action.label}（${ids.length} 条）`} reason={action.reason} message="批量操作逐条独立执行并校验权限与状态；部分失败不会影响已成功的记录，结果会逐条反馈。" onClose={() => setAction(null)} onConfirm={async (reason) => {
          let ok = 0;
          const fails: string[] = [];
          for (const r of picked) {
            try { await api.post(`${def.path}/${r.id}/actions/${action.action}`, { version: r.version, reason }); ok++; } catch (e) { fails.push(`${r._title}：${(e as Error).message}`); }
          }
          toast(fails.length ? "warning" : "success", `批量${action.label}：成功 ${ok}，失败 ${fails.length}`, fails.slice(0, 3).join("；"));
          onDone();
        }} />
      )}
    </div>
  );
}

function Board({ def, rows, onOpen }: { def: EntityDef; rows: View[]; onOpen: (id: string) => void }) {
  const lanes = def.boardField && def.boardField !== "state" ? (def.fields.find((f) => f.key === def.boardField)?.options ?? []).map((o) => ({ key: o.value, label: o.label })) : Object.entries(def.lifecycle?.states ?? {}).map(([k, s]) => ({ key: k, label: s.label }));
  const field = def.boardField ?? "state";
  const amountField = def.fields.find((f) => f.type === "money" && f.list);
  return (
    <div className="board">
      {lanes.map((lane) => {
        const items = rows.filter((r) => String(r[field]) === lane.key);
        return (
          <div className="lane" key={lane.key}>
            <div className="hd"><span>{lane.label}</span><span className="muted">{items.length}{amountField ? ` · ${dec.format(dec.sum(items, (r) => String(r[amountField.key] ?? 0)), 0)}` : ""}</span></div>
            <div className="bd">{items.map((r) => <div key={r.id} className="item" role="button" tabIndex={0} onClick={() => onOpen(r.id)} onKeyDown={(e) => { if (e.key === "Enter") onOpen(r.id); }}><b className="small">{r._title}</b>{amountField && <span className="small num" style={{ textAlign: "left" }}>{dec.format(String(r[amountField.key] ?? 0))}</span>}<span className="xs muted">{fmtDate(r.updated_at)}</span></div>)}{!items.length && <span className="xs muted" style={{ padding: 8 }}>无</span>}</div>
          </div>
        );
      })}
    </div>
  );
}

function Calendar({ def, rows, onOpen }: { def: EntityDef; rows: View[]; onOpen: (id: string) => void }) {
  const [month, setMonth] = useState(() => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth(), 1); });
  const field = def.dateField ?? "created_at";
  const start = new Date(month); start.setDate(1 - ((month.getDay() + 6) % 7));
  const days = Array.from({ length: 42 }, (_, i) => new Date(start.getFullYear(), start.getMonth(), start.getDate() + i));
  const key = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const today = key(new Date());
  return (
    <div style={{ padding: 12 }}>
      <div className="row between" style={{ marginBottom: 8 }}><Button size="sm" onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1))}>上月</Button><b>{month.getFullYear()} 年 {month.getMonth() + 1} 月</b><Button size="sm" onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1))}>下月</Button></div>
      <div className="cal">
        {["一", "二", "三", "四", "五", "六", "日"].map((d) => <div key={d} className="h">周{d}</div>)}
        {days.map((d) => { const k = key(d); const items = rows.filter((r) => String(r[field] ?? "").slice(0, 10) === k); return (
          <div key={k} className={`d${d.getMonth() !== month.getMonth() ? " out" : ""}${k === today ? " today" : ""}`}><span className="n">{d.getDate()}</span>{items.slice(0, 3).map((r) => <span key={r.id} className="ev" onClick={() => onOpen(r.id)} title={r._title}>{r._title}</span>)}{items.length > 3 && <span className="xs muted">+{items.length - 3}</span>}</div>
        ); })}
      </div>
    </div>
  );
}

function Cards({ def, rows, org, onOpen }: { def: EntityDef; rows: View[]; org: OrgLite | null; onOpen: (id: string) => void }) {
  const fields = def.fields.filter((f) => f.list && f.key !== def.titleField && f.key !== def.codeField).slice(0, 4);
  return <div className="cards">{rows.map((r) => <div key={r.id} className="c" role="button" tabIndex={0} onClick={() => onOpen(r.id)} onKeyDown={(e) => { if (e.key === "Enter") onOpen(r.id); }}><div className="row between"><b>{r._title}</b>{def.lifecycle && <StateTag def={def} state={r.state} />}</div>{fields.map((f) => <div key={f.key} className="row between small"><span className="muted">{f.label}</span><FieldValue field={f} value={r[f.key]} title={cellTitle(r, f, org)} /></div>)}</div>)}</div>;
}

function GeoMap({ def, rows, onOpen }: { def: EntityDef; rows: View[]; onOpen: (id: string) => void }) {
  const pts = rows.map((r) => { const [lat, lng] = String(r.geo ?? "").split(",").map(Number); return { r, lat, lng }; }).filter((p) => Number.isFinite(p.lat) && Number.isFinite(p.lng));
  if (!pts.length) return <Empty title="没有带坐标的记录" />;
  const [minLat, maxLat, minLng, maxLng] = [Math.min(...pts.map((p) => p.lat)) - 0.5, Math.max(...pts.map((p) => p.lat)) + 0.5, Math.min(...pts.map((p) => p.lng)) - 0.5, Math.max(...pts.map((p) => p.lng)) + 0.5];
  const W = 900, H = 460;
  return (
    <div style={{ padding: 12 }}>
      <div className="callout info"><MapIcon size={16} /><div className="grow">坐标示意图（经纬度投影）。底图瓦片需接入地图服务商（高德/百度，Key 由后端代理），当前未配置，因此不加载外部地图。</div></div>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" style={{ background: "var(--surface-2)", borderRadius: 8, marginTop: 8 }} role="img" aria-label={`${def.name}位置分布`}>
        {pts.map(({ r, lat, lng }) => { const x = ((lng - minLng) / (maxLng - minLng)) * (W - 40) + 20; const y = H - (((lat - minLat) / (maxLat - minLat)) * (H - 40) + 20); return <g key={r.id} style={{ cursor: "pointer" }} onClick={() => onOpen(r.id)}><circle cx={x} cy={y} r={7} fill="var(--primary)" opacity={0.85}><title>{r._title}</title></circle><text x={x + 10} y={y + 4} fontSize="11" fill="var(--text-2)">{r._title.slice(0, 12)}</text></g>; })}
      </svg>
    </div>
  );
}

function MiniGantt({ def, rows, onOpen }: { def: EntityDef; rows: View[]; onOpen: (id: string) => void }) {
  const s = def.fields.find((f) => ["start", "start_date"].includes(f.key))?.key ?? "start";
  const e = def.fields.find((f) => ["end", "end_date", "due_date"].includes(f.key))?.key ?? "end";
  const items = rows.filter((r) => r[s] && r[e]);
  if (!items.length) return <Empty title="没有带起止日期的记录" />;
  const min = Math.min(...items.map((r) => Date.parse(String(r[s]))));
  const max = Math.max(...items.map((r) => Date.parse(String(r[e])))) + 86400000;
  const pct = (t: number) => ((t - min) / (max - min)) * 100;
  return (
    <div className="gantt" style={{ padding: 12 }}>
      <div className="today" style={{ left: `calc(260px + (100% - 260px) * ${pct(Date.now()) / 100})` }} />
      {items.map((r) => <div className="row-g" key={r.id}><div className="label" title={r._title}>{r._title}</div><div className="lane"><div className="bar" onClick={() => onOpen(r.id)} style={{ left: `${pct(Date.parse(String(r[s])))}%`, width: `${Math.max(1, pct(Date.parse(String(r[e])) + 86400000) - pct(Date.parse(String(r[s]))))}%`, background: `var(--${stateTone(def, r.state) === "success" ? "success" : stateTone(def, r.state) === "danger" ? "danger" : "primary"})` }}><span className="pg" style={{ width: `${Number(r.progress ?? 0)}%` }} />{fmtDate(r[s])}</div></div></div>)}
    </div>
  );
}

// ---------------------------------------------------------------- record detail
export function RecordDrawer({ entity, id, onClose, onChanged }: { entity: string; id: string; onClose: () => void; onChanged?: () => void }) {
  return (
    <Drawer wide title={<span className="row">{entityDef(entity).name}<a href={recordHref(entity, id)} className="small row" style={{ gap: 4 }} onClick={onClose}>全屏打开 <ArrowUpRight size={12} /></a></span>} onClose={onClose}>
      <RecordView entity={entity} id={id} onChanged={onChanged} />
    </Drawer>
  );
}

export function RecordPage({ entity, id }: { entity: string; id: string }) {
  const def = maybeEntity(entity);
  if (!def) return <div className="page"><Empty title="业务对象不存在" /></div>;
  const module = MODULES.find((m) => m.items.some((i) => i.entity === entity));
  return (
    <div className="page">
      <div className="crumbs">{module && <><a href={`#/m/${module.key}/${module.items.find((i) => i.entity === entity)!.key}`}>{module.label} / {def.name}</a><span>/</span></>}<span>详情</span></div>
      <div className="card"><RecordView entity={entity} id={id} /></div>
    </div>
  );
}

const ACTION_PAYLOAD: Record<string, Array<{ key: string; label: string; type: "datetime" | "bool" | "money" }>> = {
  "mes.work_order:release": [{ key: "allow_partial", label: "允许部分齐套下达（缺料部分等待到料后补领）", type: "bool" }],
  "svc.ticket:schedule": [{ key: "start", label: "预约开始", type: "datetime" }, { key: "end", label: "预约结束", type: "datetime" }],
  "fin.receipt:refund": [{ key: "amount", label: "退款金额", type: "money" }],
  "erp.subcontract:receive": [{ key: "qty", label: "本次收回数量", type: "money" }],
};

export function RecordView({ entity, id, onChanged }: { entity: string; id: string; onChanged?: () => void }) {
  const def = entityDef(entity);
  const q = useApi<View>(`${def.path}/${id}`);
  const org = useOrg();
  const [tab, setTab] = useState<"detail" | "lines" | "flow" | "links" | "files" | "share" | "history" | "api">("detail");
  const [editing, setEditing] = useState(false);
  const [receiving, setReceiving] = useState(false);
  const [preview, setPreview] = useState(false);
  const { can } = useSession();
  const [doing, setDoing] = useState<ActionInfo | null>(null);
  const [deleting, setDeleting] = useState(false);
  const { run, busy } = useAction();
  if (q.error) return <ErrorState error={q.error} onRetry={q.reload} />;
  if (!q.data || q.data.id !== id || q.data.entity !== entity) return <Skeleton rows={10} />;
  const r = q.data;
  const reload = () => { q.reload(); onChanged?.(); };
  const execute = async (a: ActionInfo, reason: string, payload: Record<string, unknown> = {}) => {
    if (api.settings.transport === "backend") {
      // Server commands take flat, explicit parameters. A sensitive command
      // gets confirmation only from ActionDialog, never from the list view.
      const saved = await run(() => api.post<View>(`${def.path}/${r.id}/actions/${a.action}`, {
        version: r.version, reason, ...payload, ...(a.sensitive ? { confirm: true } : {}),
      }), { pending: `${a.label}…` });
      if (!saved) return;
      const linked = (saved.links ?? []).filter(link => !r.links?.some(old => old.entity === link.entity && old.id === link.id));
      if (a.action === "invoice" && entity === "erp.sales_order") {
        toast("success", "已生成应收草稿", "请核对价税合计和到期日，当前没有向税控系统开具发票。");
      } else if (a.action === "invoice" && entity === "erp.purchase_order") {
        toast("success", "已生成应付草稿", "请录入实际发票号码、核对票面明细，再执行三单匹配。");
      } else if (entity === "fin.receipt" && a.action === "refund") {
        toast("success", "退款已登记，等待复核", "已占用对应余额，请由另一人核对银行支出流水。");
      } else if (entity === "erp.sales_return" && a.action === "close" && payload.credit_preview) {
        toast("success", "已完成退货核对", linked.some(item => item.entity === "fin.voucher")
          ? "请在退货结算记录中查看待审核凭证。" : "可在退货结算记录中查看抵减明细。");
      } else {
        toast("success", `${a.label}已完成`, `当前状态为${stateLabel(def, saved.state)}`);
      }
      reload();
      if (linked.length === 1 && ["ship", "invoice", "pay", "accept", "to_order", "receive", "create_receipt"].includes(a.action)) {
        navigate(recordHref(linked[0].entity, linked[0].id));
      }
      return;
    }
    const res = await run(() => api.post<{ record: View; result: Record<string, unknown> }>(`${def.path}/${r.id}/actions/${a.action}`, { version: r.version, reason, payload }), { pending: `${a.label}…` });
    if (!res) return;
    const created = res.result.created as { entity: string; id: string; code: string } | Array<{ entity: string; id: string; code: string }> | undefined;
    const list = Array.isArray(created) ? created : created ? [created] : [];
    toast(res.result.async ? "pending" : "success", `${a.label}：完成`, [res.result.warning, (res.result.async as { message?: string })?.message, res.result.message, list.length ? `已生成 ${list.map((c) => c.code ?? c.id).join("、")}` : ""].filter(Boolean).join("；") || `状态：${def.lifecycle?.states[res.record.state]?.label ?? res.record.state}`);
    if (list.length === 1) setTimeout(() => navigate(recordHref(list[0].entity, list[0].id)), 600);
    reload();
  };
  const actions = r._actions ?? [];
  const real = api.settings.transport === "backend";
  const evidenceKey = JSON.stringify([api.session.user_id, api.session.assignment_id, entity, id, r.version]);
  const dialog = doing && {
    row: r, onClose: () => setDoing(null), refresh: () => { setDoing(null); reload(); },
    onRun: (reason: string, payload: Record<string, unknown>) => execute(doing, reason, payload),
  };
  return (
    <div>
      <div className="detail-head">
        <div className="title">
          <div className="row wrap"><h2>{r._title}</h2>{def.lifecycle && <StateTag def={def} state={r.state} />}{r.ai_generated ? <Tag tone="ai">AI 起草（已由用户确认保存）</Tag> : null}</div>
          <div className="small muted row wrap" style={{ gap: 10 }}><span>负责人 {userName(org, r.owner_id)}</span><span>{org?.companies.find((c) => c.id === r.company_id)?.short} · {deptName(org, r.dept_id)}</span><span>v{r.version}</span><span>更新于 {fmtDate(r.updated_at, true)}</span><Tag tone="outline" plain title="你能看到这条记录的原因">可见依据：{r._via}</Tag></div>
          {def.lifecycle && (api.settings.transport === "backend"
            ? <StateHistory def={def} row={r} /> : <LifecycleBar def={def} state={r.state} />)}
        </div>
        <div className="actions">
          {actions.map((a) => <Button key={a.action} size="sm" kind={a.tone === "primary" ? "primary" : a.tone === "danger" ? "danger" : "default"} disabled={!a.allowed || busy || q.loading} title={a.blocked_reason ?? undefined} onClick={() => (a.reason || a.sensitive || a.confirm || ACTION_PAYLOAD[`${entity}:${a.action}`] || chooseWarehouse(entity, a.action) ? setDoing(a) : void execute(a, "").catch(() => { /* reported by useAction */ }))}>{a.label}{!a.allowed && <LockHint title={a.blocked_reason ?? ""} />}</Button>)}
          {api.settings.transport === "backend" && entity === "fin.ar_invoice" && ["issued", "partially_paid"].includes(r.state)
            && can("fin.receipt:create") && r._access?.customer === "write" && r._access?.open_amount === "write"
            && <Button size="sm" kind="primary" onClick={() => setReceiving(true)}>登记收款</Button>}
          {r._editable?.length ? <Button size="sm" onClick={() => setEditing(true)}>编辑</Button> : null}
          <Dropdown label="更多" align="right">{(close) => <>
            {r._can?.print && <button onClick={() => { close(); if (api.settings.transport === "backend") setPreview(true);
              else window.open(`#/m/studio/print?entity=${entity}&id=${r.id}`, "_self"); }}><Printer size={14} />{api.settings.transport === "backend" ? "打印预览" : "打印 / 套打"}</button>}
            <button onClick={() => { close(); navigator.clipboard?.writeText(location.origin + location.pathname + recordHref(entity, r.id)); toast("success", "链接已复制", "对方打开时仍按其本人权限校验"); }}><Link2 size={14} />复制链接</button>
            {r._can?.delete && <button onClick={() => { close(); setDeleting(true); }} style={{ color: "var(--danger)" }}><Trash2 size={14} />删除草稿</button>}
          </>}</Dropdown>
        </div>
      </div>
      {actions.some((a) => !a.allowed) && <div className="callout" style={{ margin: "10px 20px 0" }}><LockHint title="" /><div className="grow small">部分操作不可用：{actions.filter((a) => !a.allowed).map((a) => `${a.label}（${a.blocked_reason}）`).join("；")}</div></div>}
      <Tabs value={tab} onChange={setTab} items={[{ id: "detail", label: "详情" }, { id: "lines", label: real && entity === "fin.receipt" ? "到账时核销明细" : def.lines?.label ?? "明细", count: r.lines?.length, hidden: !def.lines }, { id: "flow", label: "审批流程", hidden: !r._workflow }, { id: "links", label: "单据链路", count: (r.links?.length ?? 0) || undefined }, { id: "files", label: "附件", count: r._attachments || undefined, hidden: def.attachments === false || api.settings.transport === "backend" }, { id: "share", label: "共享", hidden: api.settings.transport === "backend" && !r.shares?.length, count: (r.shares?.filter((s) => !s.revoked_at).length ?? 0) || undefined }, { id: "history", label: "变更历史" }, { id: "api", label: "接口" }]} />
      <div style={{ padding: 20 }}>
        {tab === "detail" && entity === "fin.payment" && api.settings.transport === "backend" &&
          <SupplierTransfer key={r.id + ":" + r.version} row={r} onDone={reload} />}
        {tab === "detail" && real && entity === "fin.receipt" && r._can?.advance_history &&
          <AdvancePanel key={"advance:" + evidenceKey} row={r} refresh={reload} />}
        {tab === "detail" && real && entity === "fin.receipt" && r._can?.refund_history &&
          <RefundHistory key={evidenceKey} row={r} refresh={reload} />}
        {tab === "detail" && real && entity === "erp.sales_return" && r._can?.credit_history &&
          <CreditHistory key={evidenceKey} row={r} refresh={reload} />}
        {tab === "detail" && real && entity === "fin.ar_invoice" && <InvoiceCredit row={r} />}
        {tab === "detail" && <Detail def={def} r={r} org={org} />}
        {tab === "detail" && entity === "fin.period" && api.settings.transport === "backend" && <PeriodEvidence value={r.close_checks} />}
        {tab === "lines" && def.lines && <LinesView def={def} r={r} />}
        {tab === "flow" && r._workflow && <WorkflowView wf={r._workflow} org={org} />}
        {tab === "links" && <LinksView def={def} r={r} />}
        {tab === "files" && <Attachments def={def} r={r} onChanged={reload} />}
        {tab === "share" && <Shares def={def} r={r} org={org} onChanged={reload} />}
        {tab === "history" && <div className="col gap-4">
          {api.settings.transport === "backend" && <BusinessActivity
            key={JSON.stringify([api.session.user_id, api.session.assignment_id, def.key, r.id, r.version])}
            def={def} id={r.id} />}
          <HistoryView def={def} id={r.id} org={org} />
        </div>}
        {tab === "api" && <ApiView def={def} r={r} />}
      </div>
      {preview && <PrintPreview def={def} ids={[r.id]} onClose={() => setPreview(false)} />}
      {receiving && <FormModal def={entityDef("fin.receipt")}
        initial={{ customer: r.customer, amount: r.open_amount, lines: [{ invoice: r.id, amount: r.open_amount }] }}
        onClose={() => setReceiving(false)} onSaved={receipt => { setReceiving(false); navigate(recordHref("fin.receipt", receipt.id)); }} />}
      {editing && <FormModal def={def} record={r} onClose={() => setEditing(false)} onSaved={() => { setEditing(false); reload(); }} />}
      {doing && dialog && (real && entity === "fin.receipt" && doing.action === "refund"
        ? <RefundDialog key={evidenceKey} {...dialog} />
        : real && entity === "erp.sales_return" && doing.action === "close"
          ? <CreditDialog key={evidenceKey} {...dialog} />
          : <ActionDialog entity={entity} a={doing} onClose={dialog.onClose} onRun={dialog.onRun} />)}
      {deleting && <Confirm title="删除草稿" danger message="只能删除未提交且没有下游引用的草稿；删除会记入审计。" onClose={() => setDeleting(false)} onConfirm={() => run(() => api.del(`${def.path}/${r.id}`, { version: r.version }), { success: "已删除" }).then(() => { onChanged?.(); history.back(); })} />}
    </div>
  );
}

function chooseWarehouse(entity: string, action: string) {
  return api.settings.transport === "backend" && action === "to_order" && ["crm.contract", "erp.purchase_request"].includes(entity);
}

function ActionDialog({ entity, a, onClose, onRun }: { entity: string; a: ActionInfo; onClose: () => void; onRun: (reason: string, payload: Record<string, unknown>) => Promise<void> }) {
  const extra = ACTION_PAYLOAD[`${entity}:${a.action}`] ?? [];
  const sourceReversal = api.settings.transport === "backend" && a.action === "reverse"
    && ["fin.ar_invoice", "fin.ap_invoice", "fin.receipt"].includes(entity);
  const message = a.confirm ?? (a.sensitive ? "这是受控操作，执行结果和原因将记录到审计日志。" : undefined);
  const [payload, setPayload] = useState<Record<string, unknown>>({});
  return (
    <Confirm title={a.label} reason={a.reason} danger={a.tone === "danger"} confirmLabel={a.label}
      message={sourceReversal ? [message, "已过账的关联凭证会按原记账日期冲回，原期间须处于开放状态。"].filter(Boolean).join(" ") : message}
      reasonLabel={entity === "fin.payment" && a.action === "execute" ? "银行交易参考号" : undefined}
      extra={chooseWarehouse(entity, a.action) ? <div className="field">
        <label htmlFor="target-warehouse">仓库（只有一个可用仓时可留空）</label>
        <RefPicker id="target-warehouse" f={{ key: "warehouse", label: "仓库", type: "ref", ref: "mdm.warehouse" }}
          value={String(payload.warehouse ?? "")} onChange={id => setPayload(id ? { warehouse: id } : {})} />
      </div> : extra.length ? <div className="col gap-3">{extra.map((f) => <div className="field" key={f.key}><label>{f.label}</label>{f.type === "bool" ? <label className="check"><input type="checkbox" checked={!!payload[f.key]} onChange={(e) => setPayload((p) => ({ ...p, [f.key]: e.target.checked }))} />是</label> : <input className="input" type={f.type === "datetime" ? "datetime-local" : "number"} onChange={(e) => setPayload((p) => ({ ...p, [f.key]: f.type === "datetime" ? new Date(e.target.value).toISOString() : e.target.value }))} />}</div>)}</div> : undefined}
      onConfirm={(reason) => onRun(reason, payload)} onClose={onClose} />
  );
}

function StateHistory({ def, row }: { def: EntityDef; row: View }) {
  const states = row._state_history;
  if (!Array.isArray(states) || states.length < 2 || states.at(-1) !== row.state) return null;
  return <ol className="actual-steps" aria-label="最近状态变更">{states.map((state, index) =>
    <li key={index} aria-current={index === states.length - 1 ? "step" : undefined}>
      {stateLabel(def, String(state))}
    </li>)}</ol>;
}

function LifecycleBar({ def, state }: { def: EntityDef; state: string }) {
  const states = Object.entries(def.lifecycle!.states).filter(([, s]) => !["cancelled", "rejected", "withdrawn", "lost", "reversed", "failed", "terminated", "declined", "expired", "missed", "suspended", "on_hold", "frozen", "void"].includes(Object.keys(def.lifecycle!.states).find((k) => def.lifecycle!.states[k] === s)!));
  const idx = states.findIndex(([k]) => k === state);
  const off = idx < 0;
  return (
    <div className="stepper" aria-label="生命周期">
      {states.slice(0, 8).map(([k, s], i) => <span key={k} style={{ display: "contents" }}>{i > 0 && <span className="bar" />}<span className={`st${!off && i < idx ? " done" : ""}${k === state ? " cur" : ""}`}><span className="b">{!off && i < idx ? "✓" : i + 1}</span>{s.label}</span></span>)}
      {off && <><span className="bar" /><span className="st bad cur"><span className="b">!</span>{def.lifecycle!.states[state]?.label ?? state}</span></>}
    </div>
  );
}

const activityLabels: Record<string, string> = {
  "platform.workflow.started": "审批流程已发起",
  "platform.workflow.completed": "审批流程已结束",
  "erp.inventory.moved": "库存流水已入账",
  create: "创建单据", created: "创建单据", update: "更新单据", updated: "更新单据",
  submit: "提交审批", approve: "审批通过", reject: "审批退回", withdraw: "撤回审批",
  post: "收货过账", reverse: "冲销", cancel: "撤销单据", complete: "办理完成",
  to_po: "生成采购订单", create_receipt: "生成收货单",
  ap_confirmed: "确认采购应付", ap_reversed: "冲销采购应付", check: "三单匹配",
  supplier_payment: "核销供应商付款", pay: "生成付款申请", execute: "登记银行交易号",
  mark_failed: "登记银行退回", void_approved: "作废未执行付款", confirm_paid: "确认付款结果",
  bank_match: "匹配银行流水", bank_unmatch: "解除银行匹配", subledger_draft: "生成凭证草稿",
  return_credited: "抵减退货金额", advance_released: "退货转入客户余额", refund_pending: "登记客户退款",
  refund_settled: "核实客户退款", refund_withdrawn: "撤回退款登记",
  advance_pending: "预收核销待过账", advance_applied: "预收核销过账", advance_corrected: "核销更正过账",
  advance_withdrawn: "撤回预收核销", advance_approval_cancelled: "作废已审核核销凭证",
  cost_draft: "生成成本凭证草稿", cost_reversal: "撤销销售成本结转",
};

function BusinessActivity({ def, id }: { def: EntityDef; id: string }) {
  const [offset, setOffset] = useState(0);
  const limit = 10;
  const { data, loading, error, reload } = useApi<{
    items: Array<{ created_at: string; topic: string }>; has_more: boolean;
  }>(`/activity/${encodeURIComponent(def.key)}/${encodeURIComponent(id)}`, { offset, limit });
  return (
    <section className="panel col gap-2" aria-label="业务动态" aria-busy={loading}>
      <div className="row between wrap">
        <h4>业务动态</h4>
        <Button size="sm" icon={<RefreshCw size={14} />} disabled={loading}
          onClick={() => offset ? setOffset(0) : reload()}>刷新动态</Button>
      </div>
      {loading ? <Skeleton rows={3} /> : error ? <ErrorState error={error} onRetry={reload} /> :
        !data?.items.length ? <p className="muted small">暂无已同步的业务动态</p> :
        data.items.map((item, i) => {
          const action = item.topic.slice(def.key.length + 1);
          const label = activityLabels[item.topic] || activityLabels[action] ||
            def.lifecycle?.transitions.find(t => t.action === action)?.label || "单据状态已更新";
          return <div key={i} className="row wrap between" style={{ gap: 8 }}>
            <span className="row gap-2"><History size={14} aria-hidden="true" />{label}</span>
            <time className="small muted" dateTime={item.created_at}>{fmtDate(item.created_at, true)}</time>
          </div>;
        })}
      {!error && (offset > 0 || data?.has_more) && <div className="row gap-2">
        <Button size="sm" disabled={loading || !offset} onClick={() => setOffset(offset - limit)}>上一页</Button>
        <Button size="sm" disabled={loading || !data?.has_more} onClick={() => setOffset(offset + limit)}>下一页</Button>
      </div>}
    </section>
  );
}

function Detail({ def, r, org }: { def: EntityDef; r: View; org: OrgLite | null }) {
  const ext = useApi<Array<{ id: string; entity: string; kind: string; history: Array<{ version: number; content: { fields: Array<{ key: string; label: string; type: string; options?: Array<{ value: string; label: string }> }> } }> }>>(api.settings.transport === "backend" ? null : "/designs", { kind: "form" });
  const design = ext.data?.find((d) => d.entity === def.key && d.history.length);
  const fields = def.fields.filter((f) => !(f.showIf && !test(f.showIf, r)));
  return (
    <div className="col gap-4">
      <div className="kv">
        {fields.map((f) => {
          const access = r._access?.[f.key];
          if (api.settings.transport === "backend" && def.key === "fin.ap_invoice" && f.key === "match_detail"
              && (access === "read" || access === "write")) {
            return <div key={f.key} className="span-3"><div className="k">匹配明细</div><InvoiceEvidence value={r[f.key]} /></div>;
          }
          if (access === "none") return <div key={f.key}><div className="k">{f.label}<LockHint title="无权查看此字段" /></div><div className="v muted">无权查看</div></div>;
          const label = api.settings.transport === "backend" && def.key === "fin.receipt"
            ? f.key === "unapplied" ? "到账时未核销" : f.key === "applied_amount" ? "到账时已核销" : f.label
            : f.label;
          return <div key={f.key} className={f.span === 3 || f.type === "textarea" || f.type === "json" ? "span-3" : ""}><div className="k">{label}{f.formula && <span className="pill" title={f.formula}>公式</span>}{f.system && <span className="pill">系统</span>}{access === "mask" && <LockHint title="已脱敏" />}</div><div className={`v${access === "mask" ? " masked" : ""}`}><FieldValue field={f} value={r[f.key]} title={cellTitle(r, f, org)} currency={String(r.currency ?? "CNY")} /></div></div>;
        })}
      </div>
      {design && r.ext && (
        <div className="panel"><div className="row between"><h4>扩展属性（无代码配置）</h4><Tag tone="outline" plain>设计版本 v{String(r.ext_version ?? design.history.at(-1)!.version)}</Tag></div>
          <div className="kv mt-2">{design.history.at(-1)!.content.fields.map((f) => <div key={f.key}><div className="k">{f.label}</div><div className="v">{f.options ? optionLabel(f.options, r.ext![f.key]) || "—" : r.ext![f.key] === undefined || r.ext![f.key] === null ? "—" : String(r.ext![f.key])}</div></div>)}</div>
        </div>
      )}
    </div>
  );
}

function LinesView({ def, r }: { def: EntityDef; r: View }) {
  const lines = r.lines ?? [];
  const fields = def.lines!.fields;
  if (!lines.length) return <Empty title="没有明细" />;
  return (
    <div className="table-wrap card">
      <table className="table compact"><thead><tr><th>#</th>{fields.map((f) => <th key={f.key} className={["money", "qty"].includes(f.type) ? "right" : ""}>{f.label}{f.system && <span className="pill" style={{ marginLeft: 4 }}>系统</span>}</th>)}</tr></thead>
        <tbody>{lines.map((l, i) => <tr key={i}><td>{i + 1}</td>{fields.map((f) => <td key={f.key} className={["money", "qty"].includes(f.type) ? "num" : ""}><FieldValue field={f} value={l[f.key]} title={f.type === "ref" ? r._titles?.[`${f.ref}:${l[f.key]}`] : undefined} /></td>)}</tr>)}</tbody>
        <tfoot><tr><td>合计</td>{fields.map((f) => <td key={f.key} className="num">{["money", "qty"].includes(f.type) && !f.key.includes("price") ? <FieldValue field={f} value={dec.sum(lines, (l) => String(l[f.key] ?? 0))} /> : null}</td>)}</tr></tfoot>
      </table>
    </div>
  );
}

function WorkflowView({ wf, org }: { wf: WorkflowInfo; org: OrgLite | null }) {
  const icon: Record<string, Tone> = { approve: "success", reject: "danger", end: "success", error: "danger", ai: "info", reassign: "warning", escalate: "warning", remind: "warning", withdraw: "warning" };
  return (
    <div className="grid" style={{ gridTemplateColumns: "minmax(0,1fr) minmax(0,1fr)" }}>
      <div>
        <div className="row between"><h4>{wf.name} <span className="muted small">v{wf.version}（实例按启动时版本执行）</span></h4><Tag tone={wf.state === "approved" ? "success" : wf.state === "rejected" ? "danger" : wf.state === "error" ? "danger" : "progress"}>{{ running: "进行中", approved: "已通过", rejected: "未通过", cancelled: "已撤回", error: "异常" }[wf.state] ?? wf.state}</Tag></div>
        {wf.error && <div className="callout danger mt-2">{wf.error}</div>}
        <div className="timeline mt-3">
          {wf.history.filter((h) => h.type !== "enter").map((h, i) => (
            <div className="item" key={i}>
              <span className={`dot ${h.actor === "ai" ? "ai" : icon[h.type] ?? ""}`}>{h.actor === "ai" ? <Bot size={10} /> : <GitBranch size={10} />}</span>
              <div className="small"><div><b>{{ start: "发起", task: "生成任务", approve: "批准", reject: "驳回", route: "路由", join: "汇聚", ai: "AI 评估", notify: "抄送", end: "结束", error: "异常", reassign: "转交", escalate: "超时升级", remind: "催办", withdraw: "撤回", cancel: "取消", subprocess: "子流程", skip: "职责分离转交", migrate: "版本迁移" }[h.type] ?? h.type}</b>{h.actor && h.actor !== "ai" && <span> · {userName(org, h.actor)}</span>}{h.on_behalf_of && <Tag tone="info">代 {userName(org, h.on_behalf_of)}</Tag>}<span className="muted xs"> · {fmtDate(h.at, true)}</span></div>{h.detail && <div className="muted">{h.detail}</div>}{h.evidence && <div className="xs muted mono">证据：{h.evidence}</div>}</div>
            </div>
          ))}
        </div>
      </div>
      <div>
        <h4>审批任务</h4>
        <table className="table compact mt-2"><thead><tr><th>节点</th><th>处理人</th><th>状态</th><th>意见</th></tr></thead><tbody>{wf.tasks.map((t) => <tr key={t.id}><td>{t.node_name}</td><td>{userName(org, t.assignee_id)}{t.on_behalf_of && <div className="xs muted">代 {userName(org, t.on_behalf_of)}</div>}</td><td><Tag tone={t.state === "approved" ? "success" : t.state === "rejected" ? "danger" : t.state === "open" ? "progress" : "muted"}>{{ open: "待处理", waiting: "排队", approved: "同意", rejected: "驳回", reassigned: "已转交", cancelled: "已取消" }[t.state]}</Tag></td><td className="small">{t.comment ?? (t.due_at ? `时限 ${fmtDate(t.due_at, true)}` : "")}</td></tr>)}</tbody></table>
      </div>
    </div>
  );
}

function LinksView({ def, r }: { def: EntityDef; r: View }) {
  const links = r.links ?? [];
  return (
    <div className="col gap-4">
      {links.length ? <div className="col">{links.map((l) => { const d = maybeEntity(l.entity); return <a key={`${l.entity}-${l.id}`} href={recordHref(l.entity, l.id)} className="row panel" style={{ textDecoration: "none" }}><Tag tone={l.relation === "source" ? "info" : "success"} plain>{l.relation === "source" ? "上游来源" : l.relation === "derived" ? "下游生成" : "关联"}</Tag><b>{d?.name}</b><span>{l.code}</span><ExternalLink size={13} /></a>; })}</div> : <Empty title="没有上下游单据">由本单据生成的下游单据（如订单→发货→发票）会自动建立链路。</Empty>}
      {def.relations?.map((rel) => <RelatedList key={rel.entity} entity={rel.entity} field={rel.field} label={rel.label} id={r.id} />)}
    </div>
  );
}

function RelatedList({ entity, field, label, id }: { entity: string; field: string; label: string; id: string }) {
  const { can } = useSession();
  const def = entityDef(entity);
  const q = useApi<ListResult>(can(`${entity}:read`) ? def.path : null, { [`f.${field}`]: id, limit: 10 });
  if (!can(`${entity}:read`)) return <div className="panel small muted">{label}：无权查看</div>;
  return (
    <div className="card"><div className="hd"><h4>{label}</h4><span className="small muted">{q.data?.total ?? ""}</span></div>
      {q.error ? <ErrorState error={q.error} /> : !q.data ? <Skeleton rows={2} /> : !q.data.items.length ? <div className="bd small muted">无（或不在你的数据范围内）</div> : <table className="table compact"><tbody>{q.data.items.map((x) => <tr key={x.id}><td><a href={recordHref(entity, x.id)}>{x._title}</a></td><td>{def.lifecycle && <StateTag def={def} state={x.state} />}</td><td className="muted small">{fmtDate(x.updated_at)}</td></tr>)}</tbody></table>}
    </div>
  );
}

function Attachments({ def, r, onChanged }: { def: EntityDef; r: View; onChanged: () => void }) {
  const q = useApi<Array<{ id: string; name: string; classification: string; versions: Array<{ v: number; name: string; size: number; at: string; uploaded_by: string; note?: string }>; retention_until: string }>>(`${def.path}/${r.id}/attachments`);
  const input = useRef<HTMLInputElement>(null);
  const [replace, setReplace] = useState<string | null>(null);
  const [confidential, setConfidential] = useState(false);
  const { run, busy } = useAction();
  const upload = async (file: File) => {
    const text = file.type.startsWith("text/") && file.size < 200_000 ? await file.text() : undefined;
    await run(() => api.post(`${def.path}/${r.id}/attachments`, { name: file.name, size: file.size, mime: file.type || "application/octet-stream", content: text, classification: confidential ? "confidential" : "internal", replaces: replace ?? undefined }), { success: replace ? "已上传新版本" : "已上传" });
    setReplace(null);
    q.reload();
    onChanged();
  };
  return (
    <div className="col gap-3">
      <div className="row wrap"><input ref={input} type="file" hidden onChange={(e) => { const f = e.target.files?.[0]; if (f) void upload(f); e.target.value = ""; }} /><Button icon={<Paperclip size={14} />} loading={busy} disabled={!r._can?.attach} onClick={() => input.current?.click()}>上传附件</Button><label className="check small"><input type="checkbox" checked={confidential} onChange={(e) => setConfidential(e.target.checked)} />标记为机密（仅上传人与可编辑人可见）</label><span className="xs muted">允许：图片/PDF/Office/文本，≤50MB；拒绝可执行文件。生产环境需病毒扫描与对象存储签名 URL。</span></div>
      {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton rows={2} /> : !q.data.length ? <Empty title="暂无附件" /> : (
        <table className="table"><thead><tr><th>文件</th><th>密级</th><th>版本</th><th>最近上传</th><th>保留至</th><th /></tr></thead><tbody>{q.data.map((a) => <tr key={a.id}><td><Paperclip size={13} /> {a.name}</td><td><Tag tone={a.classification === "confidential" ? "danger" : "neutral"}>{a.classification === "confidential" ? "机密" : "内部"}</Tag></td><td>v{a.versions.length}<div className="xs muted">{a.versions.map((v) => `v${v.v} ${(v.size / 1024).toFixed(1)}KB`).join(" · ")}</div></td><td className="small">{fmtDate(a.versions.at(-1)!.at, true)}</td><td className="small">{a.retention_until}</td><td><Button size="sm" onClick={() => { setReplace(a.id); input.current?.click(); }}>上传新版本</Button></td></tr>)}</tbody></table>
      )}
    </div>
  );
}

function Shares({ def, r, org, onChanged }: { def: EntityDef; r: View; org: OrgLite | null; onChanged: () => void }) {
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ type: "user", id: "", access: "read", reason: "", expires_at: "" });
  const { run } = useAction();
  const shares = r.shares ?? [];
  return (
    <div className="col gap-3">
      <div className="callout info"><Share2 size={16} /><div className="grow">跨部门/跨公司协作需显式共享：必须填写业务原因，可设置到期日，随时撤销，全部记入审计。共享不扩大对方的其他权限。</div></div>
      {r._can?.share && <div><Button icon={<Plus size={14} />} onClick={() => setAdding(true)}>添加共享</Button></div>}
      {!shares.length ? <Empty title="未共享" /> : <table className="table"><thead><tr><th>对象</th><th>权限</th><th>原因</th><th>授权人</th><th>到期</th><th>状态</th><th /></tr></thead><tbody>{shares.map((s) => <tr key={s.id}><td>{s.to.type === "user" ? userName(org, s.to.id) : s.to.type === "department" ? deptName(org, s.to.id) : s.to.id}<span className="xs muted"> （{{ user: "人员", department: "部门", company: "公司", role: "角色" }[s.to.type]}）</span></td><td>{{ read: "只读", comment: "可评论", edit: "可编辑" }[s.access]}</td><td className="small">{s.reason}</td><td>{userName(org, s.granted_by)}</td><td>{s.expires_at ?? "长期"}</td><td>{s.revoked_at ? <Tag tone="muted">已撤销</Tag> : <Tag tone="success">有效</Tag>}</td><td>{!s.revoked_at && r._can?.share && <Button size="sm" kind="danger" onClick={() => void run(() => api.del(`${def.path}/${r.id}/shares/${s.id}`), { success: "已撤销共享" }).then(onChanged)}>撤销</Button>}</td></tr>)}</tbody></table>}
      {adding && (
        <Modal title="添加共享" onClose={() => setAdding(false)} footer={<><Button onClick={() => setAdding(false)}>取消</Button><Button kind="primary" onClick={() => void run(() => api.post(`${def.path}/${r.id}/shares`, { to: { type: form.type, id: form.id }, access: form.access, reason: form.reason, expires_at: form.expires_at || null }), { success: "已共享" }).then(() => { setAdding(false); onChanged(); })}>共享</Button></>}>
          <div className="form-grid" style={{ gridTemplateColumns: "1fr 1fr" }}>
            <div className="field"><label>对象类型</label><select className="select" value={form.type} onChange={(e) => setForm({ ...form, type: e.target.value, id: "" })}><option value="user">人员</option><option value="department">部门</option><option value="company">公司</option></select></div>
            <div className="field"><label>对象</label><select className="select" value={form.id} onChange={(e) => setForm({ ...form, id: e.target.value })}><option value="">请选择</option>{form.type === "user" ? org?.users.map((u) => <option key={u.id} value={u.id}>{u.name}（{u.title}）</option>) : form.type === "department" ? org?.departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>) : org?.companies.map((c) => <option key={c.id} value={c.id}>{c.short}</option>)}</select></div>
            <div className="field"><label>权限</label><select className="select" value={form.access} onChange={(e) => setForm({ ...form, access: e.target.value })}><option value="read">只读</option><option value="comment">可评论</option><option value="edit">可编辑</option></select></div>
            <div className="field"><label>到期日</label><input className="input" type="date" value={form.expires_at} onChange={(e) => setForm({ ...form, expires_at: e.target.value })} /></div>
            <div className="field span-2" style={{ gridColumn: "1 / -1" }}><label>业务原因 <span className="req">*</span></label><input className="input" value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} placeholder="例如：交付计划需要查看合同交期" /></div>
          </div>
        </Modal>
      )}
    </div>
  );
}

function HistoryView({ def, id, org }: { def: EntityDef; id: string; org: OrgLite | null }) {
  type Change = { id: string; at: string; actor_id: string; on_behalf_of?: string | null;
    via?: string; action: string; outcome?: string; detail?: string; changed_fields?: string[];
    reason?: string; version?: number; changes?: Record<string, { from: unknown; to: unknown }> };
  const [offset, setOffset] = useState(0);
  const limit = 20;
  const q = useApi<Change[] | { items: Change[]; total: number }>(
    `${def.path}/${id}/history`, api.settings.transport === "backend" ? { limit, offset } : undefined);
  const rows = Array.isArray(q.data) ? q.data : q.data?.items;
  const total = Array.isArray(q.data) ? 0 : q.data?.total ?? 0;
  return q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : q.loading || !rows ? <Skeleton /> : !rows.length ? <Empty title="暂无记录" /> : (
    <div className="timeline">
      {rows.map((h) => (
        <div className="item" key={h.id}>
          <span className={`dot ${!h.outcome || h.outcome === "success" ? "success" : "danger"}`}><History size={10} /></span>
          <div className="small"><div><b>{userName(org, h.actor_id)}</b>{h.via && h.via !== "user" && <Tag tone={h.via === "ai" ? "ai" : "outline"} plain>{{ ai: "经 AI 助手", system: "系统/流程", delegation: "委托", integration: "集成" }[h.via] ?? h.via}</Tag>}{h.on_behalf_of && <Tag tone="info">代 {userName(org, h.on_behalf_of)}</Tag>} <span className="mono xs">{activityLabels[h.action] ?? def.lifecycle?.transitions.find(t => t.action === h.action)?.label ?? h.action}</span> <span className="muted xs">{fmtDate(h.at, true)}</span></div>
            {h.version && <span className="muted small">版本 {h.version}</span>}
            {(h.detail || h.reason) && <div className="muted">{h.detail || h.reason}</div>}
            {!!h.changed_fields?.length && <div className="xs muted">{h.changed_fields.map(k =>
              def.fields.find(f => f.key === k)?.label ?? k).join("、")}</div>}
            {h.changes && <div className="xs muted">{Object.entries(h.changes).map(([k, v]) => `${def.fields.find((f) => f.key === k)?.label ?? k}: ${short(v.from)} → ${short(v.to)}`).join("；")}</div>}
          </div>
        </div>
      ))}
      {total > limit && <div className="row gap-2">
        <Button size="sm" disabled={!offset} onClick={() => setOffset(offset - limit)}>较新记录</Button>
        <Button size="sm" disabled={offset + limit >= total} onClick={() => setOffset(offset + limit)}>较早记录</Button>
      </div>}
    </div>
  );
}
const short = (v: unknown) => { const s = typeof v === "object" ? JSON.stringify(v) : String(v ?? "空"); return s.length > 40 ? `${s.slice(0, 40)}…` : s; };

function ApiView({ def, r }: { def: EntityDef; r: View }) {
  const base = `${API_PREFIX}${def.path}`;
  const rows = [["GET", base, `${def.key}:read`, "分页列表（search/state/f.字段/sort/order/offset/limit）"], ["POST", base, `${def.key}:create`, "新建（Idempotency-Key 必填）"], ["GET", `${base}/${r.id}`, `${def.key}:read`, "详情（含可执行动作、可编辑字段、字段访问级别）"], ["PATCH", `${base}/${r.id}`, `${def.key}:update`, "更新 {version, values}，版本不符返回 409"], ...(def.lifecycle?.transitions.filter((t) => !t.internal).map((t) => ["POST", `${base}/${r.id}/actions/${t.action}`, t.permission ?? `${def.key}:${t.action}`, `${t.label}：${t.from.join("/")} → ${t.to || "（不变）"}`]) ?? [])];
  return (
    <div className="col gap-3">
      <div className="callout"><Sparkles size={16} /><div className="grow">由元数据生成的接口契约（完整 OpenAPI 见“交付与追溯 / 接口契约”）。每个接口在后端必须独立校验权限、数据范围与字段权限。</div></div>
      <table className="table compact"><thead><tr><th>方法</th><th>路径</th><th>权限码</th><th>说明</th></tr></thead><tbody>{rows.map(([m, p, perm, d]) => <tr key={m + p}><td><Tag tone={m === "GET" ? "info" : m === "POST" ? "success" : "warning"} plain>{m}</Tag></td><td className="mono">{p}</td><td className="mono xs">{perm}</td><td className="small">{d}</td></tr>)}</tbody></table>
      <details><summary className="small">当前记录的响应示例（已按你的字段权限投影）</summary><pre className="code-view mt-2">{JSON.stringify(r, null, 2)}</pre></details>
    </div>
  );
}

// ---------------------------------------------------------------- form
export function FormModal({ def, record, onClose, onSaved, initial }: { def: EntityDef; record?: View; onClose: () => void; onSaved: (r: View) => void; initial?: Record<string, unknown> }) {
  const [dirty, setDirty] = useState(false);
  const close = () => { if (dirty && !window.confirm("有未保存的修改，确定放弃吗？")) return; onClose(); };
  return (
    <Modal size="xwide" title={record ? `编辑 ${record._title}` : `新建${def.name}`} onClose={close}>
      <RecordForm def={def} record={record} initial={initial} onDirty={setDirty} onSaved={onSaved} onCancel={close} />
    </Modal>
  );
}

interface ExtField { key: string; label: string; type: string; options?: Array<{ value: string; label: string }>; required?: boolean; requiredIf?: string; showIf?: string; formula?: string; min?: number; max?: number; pattern?: string }

export function RecordForm({ def, record, initial, onDirty, onSaved, onCancel }: { def: EntityDef; record?: View; initial?: Record<string, unknown>; onDirty?: (d: boolean) => void; onSaved: (r: View) => void; onCancel: () => void }) {
  const { me } = useSession();
  const editable = new Set(record?._editable ?? def.fields.filter((f) => !f.system && !f.formula).map((f) => f.key));
  const [values, setValues] = useState<Record<string, unknown>>(() => {
    const base: Record<string, unknown> = {};
    for (const f of def.fields) {
      if (record) base[f.key] = record[f.key];
      else if (f.default !== undefined) base[f.key] = f.default;
      else if (f.defaultExpr) { try { base[f.key] = evaluate(f.defaultExpr, { $user: { id: me?.user.id }, $now: new Date().toISOString() }); } catch { /* ignore */ } }
    }
    if (def.lines) base.lines = record?.lines?.map((l) => ({ ...l })) ?? [];
    return { ...base, ...(initial ?? {}) };
  });
  const [ext, setExt] = useState<Record<string, unknown>>(() => ({ ...(record?.ext ?? {}) }));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [touched, setTouched] = useState(false);
  const [aiOpen, setAiOpen] = useState(false);
  const [aiFilled, setAiFilled] = useState<string[]>([]);
  const idemKey = useRef(api.newKey());
  const designs = useApi<Array<{ entity: string; history: Array<{ version: number; content: { fields: ExtField[] } }> }>>(api.settings.transport === "backend" ? null : "/designs", { kind: "form" });
  const extFields = designs.data?.find((d) => d.entity === def.key && d.history.length)?.history.at(-1)?.content.fields ?? [];
  const { run, busy } = useAction();
  const markSaved = useUnsaved(touched);
  useEffect(() => { onDirty?.(touched); }, [touched, onDirty]);

  // Live formulas mirror server computation (server remains authoritative).
  const computed = useMemo(() => {
    const out: Record<string, unknown> = { ...values };
    if (def.lines && Array.isArray(out.lines)) out.lines = (out.lines as Array<Record<string, unknown>>).map((l) => { const c = { ...l }; for (const f of def.lines!.fields) if (f.formula) { try { c[f.key] = evaluate(f.formula, { ...c, $parent: out }); } catch { c[f.key] = null; } } return c; });
    const formulas = Object.fromEntries(def.fields.filter((f) => f.formula).map((f) => [f.key, f.formula!]));
    try { for (const k of formulaOrder(formulas)) { try { out[k] = evaluate(formulas[k], { ...out, $now: new Date().toISOString() }); } catch { out[k] = null; } } } catch { /* cycle reported by server */ }
    return out;
  }, [values, def]);
  const extComputed = useMemo(() => { const out = { ...ext }; for (const f of extFields.filter((x) => x.formula)) { try { out[f.key] = evaluate(f.formula!, { ...computed, ...out }); } catch { out[f.key] = null; } } return out; }, [ext, extFields, computed]);

  const set = (k: string, v: unknown) => { setValues((x) => ({ ...x, [k]: v })); setTouched(true); setErrors((e) => { const n = { ...e }; delete n[k]; return n; }); setAiFilled((a) => a.filter((x) => x !== k)); };
  const visible = (f: FieldDef) => !f.showIf || test(f.showIf, computed);
  const validate = (): Record<string, string> => {
    const errs: Record<string, string> = {};
    for (const f of def.fields) {
      if (!visible(f) || f.system || f.formula || !editable.has(f.key)) continue;
      const v = computed[f.key];
      const required = f.required || (f.requiredIf && test(f.requiredIf, computed));
      if (v === undefined || v === null || v === "") { if (required) errs[f.key] = "必填"; continue; }
      if (f.pattern && typeof v === "string" && !new RegExp(f.pattern).test(v)) errs[f.key] = f.patternMsg ?? "格式不正确";
      if (f.min !== undefined && ["money", "qty", "int", "number", "percent", "rating"].includes(f.type) && Number(v) < Number(f.min)) errs[f.key] = `不能小于 ${f.min}`;
      if (f.max !== undefined && ["money", "qty", "int", "number", "percent", "rating"].includes(f.type) && Number(v) > Number(f.max)) errs[f.key] = `不能大于 ${f.max}`;
    }
    if (def.lines && (computed.lines as unknown[]).length < (def.lines.min ?? 0)) errs.lines = `至少 ${def.lines.min} 行`;
    for (const f of extFields) {
      if (f.formula || (f.showIf && !test(f.showIf, { ...computed, ...extComputed }))) continue;
      const v = extComputed[f.key];
      if ((f.required || (f.requiredIf && test(f.requiredIf, { ...computed, ...extComputed }))) && (v === undefined || v === null || v === "")) errs[`ext.${f.key}`] = "必填";
      else if (f.pattern && typeof v === "string" && v && !new RegExp(f.pattern).test(v)) errs[`ext.${f.key}`] = "格式不正确";
    }
    return errs;
  };
  const submit = async () => {
    const errs = validate();
    setErrors(errs);
    if (Object.keys(errs).length) { toast("warning", `有 ${Object.keys(errs).length} 处需要修正`); return; }
    const payload: Record<string, unknown> = {};
    for (const f of def.fields) if (editable.has(f.key) && !f.system && !f.formula && visible(f) && (!record || JSON.stringify(record[f.key] ?? null) !== JSON.stringify(values[f.key] ?? null))) payload[f.key] = values[f.key] === "" ? null : values[f.key];
    if (def.lines && (!record || JSON.stringify(record.lines) !== JSON.stringify(values.lines))) payload.lines = values.lines;
    if (extFields.length) payload.ext = Object.fromEntries(extFields.filter((f) => !f.formula).map((f) => [f.key, ext[f.key] ?? null]));
    try {
      const saved = await run(() => (record ? api.patch<View>(`${def.path}/${record.id}`, { version: record.version, values: payload }) : api.post<View>(def.path, payload, { idempotencyKey: idemKey.current })), { success: record ? "已保存" : `已创建${def.name}`, pending: "保存中…" });
      if (saved) { markSaved(); setTouched(false); onSaved(saved); }
    } catch (e) {
      const err = e as ApiClientError;
      if (err.fields?.length) setErrors(Object.fromEntries(err.fields.map((f) => [f.field, f.message])));
      if (err.code === "VERSION_CONFLICT") toast("warning", "数据已被他人修改", "请关闭后刷新，再基于最新版本重新修改；你的输入未提交。");
    }
  };
  const groups = def.fields.filter((f) => (!f.system || record) && !(api.settings.transport === "backend"
    && def.key === "fin.ar_invoice" && ["golden_tax_no", "service_ticket", "project", "sales_order"].includes(f.key) && !record?.[f.key]));
  return (
    <div className="col gap-4">
      {!record && <div className="row between wrap"><span className="small muted">带 <span className="req" style={{ color: "var(--danger)" }}>*</span> 为必填；编号由编码规则自动生成；公式字段实时预览，以服务端计算为准。</span><Button kind="ai" size="sm" icon={<Bot size={14} />} onClick={() => setAiOpen(true)}>AI 智能填单</Button></div>}
      {aiFilled.length > 0 && <div className="callout ai"><Sparkles size={16} /><div className="grow">已用描述预填 {aiFilled.length} 个字段（紫色标记），请逐项核对；未保存前不会生效。</div><Button size="sm" onClick={() => { setAiFilled([]); }}>我已核对</Button></div>}
      <div className="form-grid">
        {groups.map((f) => {
          if (!visible(f)) return null;
          const access = record?._access?.[f.key] ?? "write";
          const locked = !!record && !editable.has(f.key);
          const ro = f.system || !!f.formula || locked || access !== "write";
          const span = f.span === 3 || f.type === "textarea" || f.type === "json" ? "span-3" : f.span === 2 ? "span-2" : "";
          const required = f.required || (f.requiredIf && test(f.requiredIf, computed));
          return (
            <div key={f.key} className={`field ${span}`} style={aiFilled.includes(f.key) ? { outline: "2px dashed var(--ai)", outlineOffset: 4, borderRadius: 6 } : undefined}>
              <label htmlFor={`f-${f.key}`}>{f.label}{required && !ro && <span className="req">*</span>}{f.formula && <span className="pill" title={f.formula}>公式</span>}{ro && !f.formula && !f.system && <LockHint title={access !== "write" ? "字段权限：只读" : "当前状态不可修改"} />}</label>
              <FieldInput id={`f-${f.key}`} f={f} value={ro && f.formula ? computed[f.key] : values[f.key]} onChange={(v) => set(f.key, v)} readOnly={ro} invalid={!!errors[f.key]} title={record ? cellTitleLite(record, f) : undefined} />
              {errors[f.key] ? <span className="err" role="alert">{errors[f.key]}</span> : f.help && <span className="help">{f.help}</span>}
            </div>
          );
        })}
      </div>
      {def.lines && <LinesEditor def={def} lines={(computed.lines as Array<Record<string, unknown>>) ?? []} raw={(values.lines as Array<Record<string, unknown>>) ?? []} readOnly={!!record && (api.settings.transport === "backend" ? !editable.has("lines") : !editable.size)} titles={record?._titles} onChange={(l) => set("lines", l)} error={errors.lines} lineErrors={errors} />}
      {extFields.length > 0 && (
        <div className="panel"><div className="row between"><h4>扩展属性</h4><span className="xs muted">由无代码表单设计器配置并发布</span></div>
          <div className="form-grid mt-2">{extFields.map((f) => {
            if (f.showIf && !test(f.showIf, { ...computed, ...extComputed })) return null;
            const fd: FieldDef = { key: f.key, label: f.label, type: f.type === "number" ? "number" : f.type === "bool" ? "bool" : f.type === "date" ? "date" : f.type === "enum" ? "enum" : "text", options: f.options, formula: f.formula };
            const req = f.required || (f.requiredIf && test(f.requiredIf, { ...computed, ...extComputed }));
            return <div className="field" key={f.key}><label htmlFor={`x-${f.key}`}>{f.label}{req && <span className="req">*</span>}{f.formula && <span className="pill">公式</span>}</label><FieldInput id={`x-${f.key}`} f={fd} value={f.formula ? extComputed[f.key] : ext[f.key]} readOnly={!!f.formula} invalid={!!errors[`ext.${f.key}`]} onChange={(v) => { setExt((x) => ({ ...x, [f.key]: v })); setTouched(true); }} />{errors[`ext.${f.key}`] && <span className="err">{errors[`ext.${f.key}`]}</span>}</div>;
          })}</div>
        </div>
      )}
      <div className="row end"><Button onClick={onCancel} disabled={busy}>取消</Button><Button kind="primary" loading={busy} onClick={() => void submit()}>{record ? "保存修改" : `创建${def.name}`}</Button></div>
      {aiOpen && <AiFill def={def} onClose={() => setAiOpen(false)} onApply={(vals) => { setValues((x) => ({ ...x, ...vals })); setAiFilled(Object.keys(vals)); setTouched(true); }} />}
    </div>
  );
}

function cellTitleLite(r: View, f: FieldDef) { return f.type === "ref" ? r._titles?.[f.key] : undefined; }

/** Rule-based extraction (simulated AI): visible as a draft until the user confirms. */
function AiFill({ def, onClose, onApply }: { def: EntityDef; onClose: () => void; onApply: (v: Record<string, unknown>) => void }) {
  const [text, setText] = useState("");
  const [preview, setPreview] = useState<Record<string, unknown> | null>(null);
  const extract = () => {
    const out: Record<string, unknown> = {};
    const today = new Date();
    const dates = [...text.matchAll(/(\d{4})[-年/.](\d{1,2})[-月/.](\d{1,2})/g)].map((m) => `${m[1]}-${m[2].padStart(2, "0")}-${m[3].padStart(2, "0")}`);
    if (/明天/.test(text)) dates.unshift(new Date(today.getTime() + 86400000).toISOString().slice(0, 10));
    const money = text.match(/(\d+(?:\.\d+)?)\s*(万|元|块)/);
    const phone = text.match(/1[3-9]\d{9}/);
    const email = text.match(/[\w.+-]+@[\w-]+\.[\w.]+/);
    let di = 0;
    for (const f of def.fields) {
      if (f.system || f.formula) continue;
      if (f.type === "date" && dates[di]) out[f.key] = dates[di++];
      if (f.type === "money" && money && out[f.key] === undefined && f.required) out[f.key] = String(Number(money[1]) * (money[2] === "万" ? 10000 : 1));
      if (f.type === "phone" && phone) out[f.key] = phone[0];
      if (f.type === "email" && email) out[f.key] = email[0];
      if (f.type === "enum" && f.options) { const o = f.options.find((x) => text.includes(x.label.replace(/\s.*/, ""))); if (o) out[f.key] = o.value; }
      if ((f.key === "title" || f.key === "subject" || f.key === "name") && !out[f.key]) out[f.key] = text.split(/[，。,.\n]/)[0].slice(0, 40);
      if ((f.type === "textarea") && f.required && !out[f.key]) out[f.key] = text;
    }
    setPreview(out);
  };
  return (
    <Modal title="AI 智能填单（模拟：规则抽取）" onClose={onClose} footer={<><Button onClick={onClose}>取消</Button>{preview ? <Button kind="primary" onClick={() => { onApply(preview); onClose(); }}>填入表单（仍需核对后保存）</Button> : <Button kind="ai" onClick={extract} disabled={!text.trim()}>识别</Button>}</>}>
      <div className="col gap-3">
        <div className="callout sim"><Bot size={16} /><div className="grow">当前为契约模拟：使用确定性规则识别日期、金额、电话、邮箱、选项和标题，不调用大模型。联机后由模型网关生成，并同样只作为草稿。</div></div>
        <textarea className="textarea" rows={4} value={text} onChange={(e) => { setText(e.target.value); setPreview(null); }} placeholder={`用一句话描述，例如：“${def.name === "请假" ? "明天请事假一天，家里有事" : def.name === "费用报销" ? "苏州出差差旅费 1860 元，11 月 8 日" : "华东客户，联系人电话 00000003004，预计金额 20 万"}”`} />
        {preview && (Object.keys(preview).length ? <table className="table compact"><thead><tr><th>字段</th><th>识别值</th></tr></thead><tbody>{Object.entries(preview).map(([k, v]) => <tr key={k}><td>{def.fields.find((f) => f.key === k)?.label}</td><td>{String(v)}</td></tr>)}</tbody></table> : <div className="callout warn">没有识别出可填写的字段</div>)}
      </div>
    </Modal>
  );
}

export function FieldInput({ id, f, value, onChange, readOnly, invalid, title }: { id?: string; f: FieldDef; value: unknown; onChange: (v: unknown) => void; readOnly?: boolean; invalid?: boolean; title?: string }) {
  const cls = (base: string) => `${base}${invalid ? " invalid" : ""}`;
  const common = { id, disabled: readOnly, "aria-invalid": invalid || undefined, "aria-label": f.label };
  switch (f.type) {
    case "textarea": return <textarea className={cls("textarea")} value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} {...common} />;
    case "bool": return <label className="check"><input type="checkbox" checked={!!value} onChange={(e) => onChange(e.target.checked)} {...common} />是</label>;
    case "enum": return <select className={cls("select")} value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} {...common}><option value="">请选择</option>{f.options?.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</select>;
    case "multi": return <div className="chips">{f.options?.map((o) => { const arr = Array.isArray(value) ? (value as string[]) : []; const on = arr.includes(o.value); return <button type="button" key={o.value} disabled={readOnly} className={`chip${on ? " on" : ""}`} onClick={() => onChange(on ? arr.filter((x) => x !== o.value) : [...arr, o.value])}>{o.label}</button>; })}</div>;
    case "date": return <input type="date" className={cls("input")} value={String(value ?? "").slice(0, 10)} onChange={(e) => onChange(e.target.value)} {...common} />;
    case "datetime": return <input type="datetime-local" className={cls("input")} value={value ? toLocal(String(value)) : ""} onChange={(e) => onChange(e.target.value ? new Date(e.target.value).toISOString() : "")} {...common} />;
    case "time": return <input type="time" className={cls("input")} value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} {...common} />;
    case "int": case "number": case "percent": case "rating": return <input type="number" className={cls("input")} value={value === null || value === undefined ? "" : String(value)} min={f.min as number} max={f.max as number} step={f.type === "int" || f.type === "rating" ? 1 : "any"} onChange={(e) => onChange(e.target.value === "" ? "" : Number(e.target.value))} {...common} />;
    case "money": case "qty": case "rate": return <input inputMode="decimal" className={cls("input")} style={{ textAlign: "right" }} value={value === null || value === undefined ? "" : String(value)} onChange={(e) => onChange(e.target.value.replace(/[^\d.-]/g, ""))} {...common} />;
    case "ref": return <RefPicker f={f} value={value as string} onChange={onChange} readOnly={readOnly} invalid={invalid} title={title} id={id} />;
    case "user": case "dept": case "company": return <OrgPicker f={f} value={value as string} onChange={onChange} readOnly={readOnly} invalid={invalid} id={id} />;
    case "tags": return <input className={cls("input")} value={Array.isArray(value) ? (value as string[]).join("，") : String(value ?? "")} onChange={(e) => onChange(e.target.value.split(/[,，]/).map((s) => s.trim()).filter(Boolean))} placeholder="以逗号分隔" {...common} />;
    case "json": return <textarea className={cls("textarea")} value={typeof value === "string" ? value : JSON.stringify(value ?? {}, null, 2)} onChange={(e) => { try { onChange(JSON.parse(e.target.value)); } catch { onChange(e.target.value); } }} {...common} />;
    case "color": return <input type="color" className="input" style={{ padding: 2, width: 60 }} value={String(value ?? "#3651d4")} onChange={(e) => onChange(e.target.value)} {...common} />;
    default: return <input className={cls("input")} type={f.type === "email" ? "email" : f.type === "phone" ? "tel" : f.type === "url" ? "url" : "text"} value={String(value ?? "")} maxLength={f.maxLength} onChange={(e) => onChange(e.target.value)} placeholder={f.placeholder} {...common} />;
  }
}

function toLocal(iso: string) { const d = new Date(iso); if (Number.isNaN(d.getTime())) return ""; const p = (n: number) => String(n).padStart(2, "0"); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`; }

function RefPicker({ f, value, onChange, readOnly, invalid, title, id }: { f: FieldDef; value: string; onChange: (v: unknown) => void; readOnly?: boolean; invalid?: boolean; title?: string; id?: string }) {
  const target = entityDef(f.ref!);
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [label, setLabel] = useState(title ?? "");
  const selected = useApi<View>(api.settings.transport === "backend" && value && !title && !label && !readOnly ? target.path + "/" + encodeURIComponent(value) : null);
  const q = useApi<ListResult>(open ? target.path : null, { search: text, limit: 15, state: target.master && target.lifecycle?.states.active ? ["active"] : undefined }, [open, text]);
  useEffect(() => { if (title) setLabel(title); }, [title]);
  if (readOnly) return <input className="input" disabled value={label || value || ""} aria-label={f.label} />;
  return (
    <div style={{ position: "relative" }}>
      <input id={id} className={`input${invalid ? " invalid" : ""}`} role="combobox" aria-expanded={open} aria-label={f.label} value={open ? text : label || (selected.data?.id === value ? selected.data._title : value || "")} placeholder={`搜索${target.name}`} onFocus={() => { setOpen(true); setText(""); }} onBlur={() => setTimeout(() => setOpen(false), 180)} onChange={(e) => setText(e.target.value)} />
      {value && !open && <button type="button" className="btn ghost icon sm" style={{ position: "absolute", right: 3, top: 3 }} aria-label="清除" onClick={() => { onChange(null); setLabel(""); }}><X size={12} /></button>}
      {open && (
        <div className="menu" style={{ left: 0, right: 0, top: "calc(100% + 2px)", maxHeight: 260, overflow: "auto" }} role="listbox">
          {q.error ? <div className="hd">{q.error.message}</div> : !q.data ? <div className="hd">加载中…</div> : !q.data.items.length ? <div className="hd">没有可选的{target.name}{target.master ? "（仅显示生效状态）" : ""}</div> : q.data.items.map((r) => <button type="button" key={r.id} role="option" aria-selected={r.id === value} onMouseDown={(e) => { e.preventDefault(); onChange(r.id); setLabel(r._title); setOpen(false); }}>{r._title}{target.lifecycle && <span className="xs muted" style={{ marginLeft: "auto" }}>{target.lifecycle.states[r.state]?.label}</span>}</button>)}
        </div>
      )}
    </div>
  );
}

function OrgPicker({ f, value, onChange, readOnly, invalid, id }: { f: FieldDef; value: string; onChange: (v: unknown) => void; readOnly?: boolean; invalid?: boolean; id?: string }) {
  const org = useOrg();
  const options = f.type === "user" ? org?.users.filter((u) => u.status === "active").map((u) => ({ value: u.id, label: `${u.name}（${u.title}）` })) : f.type === "dept" ? org?.departments.map((d) => ({ value: d.id, label: d.name })) : org?.companies.map((c) => ({ value: c.id, label: c.short }));
  return <select id={id} className={`select${invalid ? " invalid" : ""}`} disabled={readOnly} value={value ?? ""} aria-label={f.label} onChange={(e) => onChange(e.target.value || null)}><option value="">请选择</option>{options?.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</select>;
}

function LinesEditor({ def, lines, raw, onChange, readOnly, titles, error, lineErrors }: { def: EntityDef; lines: Array<Record<string, unknown>>; raw: Array<Record<string, unknown>>; onChange: (l: Array<Record<string, unknown>>) => void; readOnly?: boolean; titles?: Record<string, string>; error?: string; lineErrors: Record<string, string> }) {
  const fields = def.lines!.fields.filter((f) => !f.system);
  const sys = def.lines!.fields.filter((f) => f.system);
  const update = (i: number, k: string, v: unknown) => onChange(raw.map((l, j) => (j === i ? { ...l, [k]: v } : l)));
  return (
    <div className="card">
      <div className="hd"><h4>{def.lines!.label}{error && <span className="err small" style={{ color: "var(--danger)", marginLeft: 8 }}>{error}</span>}</h4>{!readOnly && <Button size="sm" icon={<Plus size={13} />} onClick={() => onChange([...raw, Object.fromEntries(fields.filter((f) => f.default !== undefined).map((f) => [f.key, f.default]))])}>添加行</Button>}</div>
      <div className="table-wrap" style={{ borderRadius: 0 }}>
        <table className="table compact">
          <thead><tr><th>#</th>{fields.map((f) => <th key={f.key} style={{ minWidth: f.type === "ref" ? 200 : 100 }}>{f.label}{f.required && !f.formula && <span style={{ color: "var(--danger)" }}>*</span>}</th>)}{sys.map((f) => <th key={f.key} className="right">{f.label}</th>)}{!readOnly && <th />}</tr></thead>
          <tbody>
            {!lines.length && <tr><td colSpan={fields.length + sys.length + 2} className="muted small" style={{ textAlign: "center" }}>暂无明细</td></tr>}
            {lines.map((l, i) => (
              <tr key={i}>
                <td>{i + 1}</td>
                {fields.map((f) => <td key={f.key}>{f.formula ? <span className="num" style={{ display: "block" }}>{l[f.key] === null || l[f.key] === undefined ? "—" : dec.valid(l[f.key]) ? dec.format(String(l[f.key])) : String(l[f.key])}</span> : <FieldInput f={f} value={raw[i]?.[f.key]} onChange={(v) => update(i, f.key, v)} readOnly={readOnly} invalid={!!lineErrors[`lines[${i}].${f.key}`]} title={f.type === "ref" ? titles?.[`${f.ref}:${raw[i]?.[f.key]}`] : undefined} />}</td>)}
                {sys.map((f) => <td key={f.key} className="num muted">{String(l[f.key] ?? "—")}</td>)}
                {!readOnly && <td><Button kind="ghost" size="sm" aria-label={`删除第 ${i + 1} 行`} icon={<Trash2 size={13} />} onClick={() => onChange(raw.filter((_, j) => j !== i))} /></td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- import & print
export function ImportModal({ def, onClose, onDone }: { def: EntityDef; onClose: () => void; onDone: () => void }) {
  const fields = def.fields.filter((f) => !f.system && !f.formula && ["text", "textarea", "enum", "money", "int", "number", "date", "email", "phone", "qty", "percent", "user", "dept", "bool"].includes(f.type));
  const [csv, setCsv] = useState("");
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [result, setResult] = useState<{ mode: string; summary: { total: number; ok: number; errors: number; duplicates: number }; results: Array<{ row: number; status: string; message?: string }> } | null>(null);
  const { run, busy } = useAction();
  const parsed = useMemo(() => { const lines = csv.trim().split(/\r?\n/).filter(Boolean); if (!lines.length) return { header: [] as string[], rows: [] as string[][] }; const split = (s: string) => s.split(/,(?=(?:[^"]*"[^"]*")*[^"]*$)/).map((c) => c.replace(/^"|"$/g, "").trim()); return { header: split(lines[0]), rows: lines.slice(1).map(split) }; }, [csv]);
  useEffect(() => { setMapping(Object.fromEntries(parsed.header.map((h) => [h, fields.find((f) => f.label === h || f.key === h)?.key ?? ""]))); }, [parsed.header.join("|")]); // eslint-disable-line react-hooks/exhaustive-deps
  const rows = parsed.rows.map((r) => Object.fromEntries(parsed.header.map((h, i) => [mapping[h], r[i]]).filter(([k, v]) => k && v !== "").map(([k, v]) => { const f = fields.find((x) => x.key === k)!; if (f.type === "enum") return [k, f.options?.find((o) => o.label === v || o.value === v)?.value ?? v]; if (f.type === "bool") return [k, v === "是" || v === "true"]; if (["int", "number", "percent"].includes(f.type)) return [k, Number(v)]; return [k, v]; })));
  const go = (mode: "preview" | "commit") => run(() => api.post<typeof result>(`${def.path}/import`, { rows, mode, on_duplicate: "skip" }), mode === "commit" ? { success: (r) => (r?.mode === "committed" ? `已导入 ${r.summary.ok} 条` : "存在错误，未导入任何数据") } : {}).then((r) => { if (r) setResult(r); if (mode === "commit" && r?.mode === "committed") onDone(); });
  const template = () => { const blob = new Blob([`﻿${fields.map((f) => f.label).join(",")}\n`], { type: "text/csv" }); const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = `${def.name}-导入模板.csv`; a.click(); };
  return (
    <Modal size="wide" title={`导入${def.name}`} onClose={onClose} footer={<><Button onClick={template} icon={<Download size={14} />}>下载模板</Button><div className="grow" /><Button onClick={onClose}>关闭</Button><Button disabled={!rows.length} loading={busy} onClick={() => void go("preview")}>校验预览</Button><Button kind="primary" disabled={!result || result.summary.errors > 0 || busy} onClick={() => void go("commit")}>确认导入</Button></>}>
      <div className="col gap-3">
        <div className="callout info"><FileUp size={16} /><div className="grow">先校验预览：每一行都走与界面相同的字段、唯一性、查重和权限校验；全部通过才允许提交，提交在一个事务中完成（任一行失败整体回滚）。重复数据默认跳过并在报告中列出。</div></div>
        <div className="row"><input type="file" accept=".csv,text/csv" onChange={async (e) => { const f = e.target.files?.[0]; if (f) setCsv(await f.text()); setResult(null); }} /><span className="small muted">或直接粘贴 CSV</span></div>
        <textarea className="textarea" rows={5} value={csv} onChange={(e) => { setCsv(e.target.value); setResult(null); }} placeholder={fields.slice(0, 4).map((f) => f.label).join(",")} />
        {parsed.header.length > 0 && <div><h4>字段映射</h4><div className="grid g3 mt-2">{parsed.header.map((h) => <div key={h} className="field"><label>{h}</label><select className="select" value={mapping[h] ?? ""} onChange={(e) => setMapping((m) => ({ ...m, [h]: e.target.value }))}><option value="">（忽略）</option>{fields.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}</select></div>)}</div></div>}
        {result && <div><div className="row wrap"><Tag tone="info">共 {result.summary.total}</Tag><Tag tone="success">可导入 {result.summary.ok}</Tag><Tag tone="danger">错误 {result.summary.errors}</Tag><Tag tone="warning">重复 {result.summary.duplicates}</Tag><Tag tone="outline">{result.mode === "preview" ? "仅预览，未写入" : result.mode === "committed" ? "已写入" : "已拒绝"}</Tag></div>
          <table className="table compact mt-2"><thead><tr><th>行</th><th>结果</th><th>说明</th></tr></thead><tbody>{result.results.filter((r) => r.status !== "ok").slice(0, 50).map((r) => <tr key={r.row}><td>{r.row}</td><td><Tag tone={r.status === "duplicate" ? "warning" : "danger"}>{r.status === "duplicate" ? "重复" : "错误"}</Tag></td><td className="small">{r.message}</td></tr>)}</tbody></table></div>}
      </div>
    </Modal>
  );
}

function PrintPreview({ def, ids, onClose }: { def: EntityDef; ids: string[]; onClose: () => void }) {
  if (api.settings.transport === "backend") return <LivePrint def={def} ids={ids} onClose={onClose} />;
  return (
    <Modal size="xwide" title={`批量打印（${ids.length} 张）`} onClose={onClose} footer={<><Button onClick={onClose}>关闭</Button><Button kind="primary" icon={<Printer size={14} />} onClick={() => window.print()}>打印</Button></>}>
      <div className="callout"><Printer size={16} /><div className="grow">使用已发布的打印模板（若无则用标准版式）。每张单据分页；打印动作记入审计（生产环境由后端生成 PDF 并校验打印权限）。<a href={`#/m/studio/print?entity=${def.key}`}>设计模板 →</a></div></div>
      <div className="col gap-3 mt-3 print-area">{ids.map((id) => <PrintSheet key={id} def={def} id={id} />)}</div>
    </Modal>
  );
}

function PrintSheet({ def, id }: { def: EntityDef; id: string }) {
  const q = useApi<View>(`${def.path}/${id}`);
  if (!q.data) return <Skeleton rows={3} />;
  return <Sheet def={def} r={q.data} />;
}

function LivePrint({ def, ids, onClose }: { def: EntityDef; ids: string[]; onClose: () => void }) {
  const [report, setReport] = useState<{ items: View[]; manifest_id: string }>();
  const [error, setError] = useState("");
  const scope = JSON.stringify([api.session.user_id, api.session.assignment_id, def.path, ids]);
  useEffect(() => {
    const controller = new AbortController();
    setReport(undefined);
    setError("");
    const task = setTimeout(() => {
      api.request<{ items: View[]; manifest_id: string }>("POST", def.path + "/print-preview",
        { body: { ids }, retries: 0, signal: controller.signal }).then(result => {
          if (!controller.signal.aborted) setReport(result);
        }).catch(e => { if (!controller.signal.aborted) setError((e as Error).message); });
    }, 0);
    return () => { clearTimeout(task); controller.abort(); };
  }, [scope]);
  return <Modal size="xwide" title={`打印预览（${ids.length} 张）`} onClose={onClose}
    footer={<><Button onClick={onClose}>关闭</Button><Button kind="primary" disabled={!report}
      icon={<Printer size={14} />} onClick={() => window.print()}>打印</Button></>}>
    {error ? <div role="alert" className="callout">{error}</div> : !report ? <Skeleton rows={4} /> :
      <><div className="small muted">已按当前任职核对单据及字段权限。标准版式，预览记录 {report.manifest_id.slice(0, 12)}。</div>
        <div className="col gap-3 mt-3 print-area">{report.items.map(r => <Sheet key={r.id} def={def} r={r} />)}</div></>}
  </Modal>;
}

function Sheet({ def, r }: { def: EntityDef; r: View }) {
  return (
    <div className="paper" style={{ width: "100%", padding: 24, pageBreakAfter: "always", margin: 0 }}>
      <div className="row between"><h2 style={{ color: "#111" }}>{def.name}</h2><span className="mono">{String(r.code ?? r.id)}</span></div>
      <div className="kv mt-3" style={{ color: "#111" }}>{def.fields.filter((f) => f.list && r._access?.[f.key] !== "none").map((f) => <div key={f.key}><div className="k">{f.label}</div><div className="v"><FieldValue field={f} value={r[f.key]} title={r._titles?.[f.key]} /></div></div>)}</div>
      {def.lines && r.lines?.length ? <table className="table compact mt-3"><thead><tr>{def.lines.fields.slice(0, 5).map((f) => <th key={f.key}>{f.label}</th>)}</tr></thead><tbody>{r.lines.map((l, i) => <tr key={i}>{def.lines!.fields.slice(0, 5).map((f) => <td key={f.key}>{f.type === "ref" ? r._titles?.[`${f.ref}:${l[f.key]}`] ?? String(l[f.key]) : String(l[f.key] ?? "")}</td>)}</tr>)}</tbody></table> : null}
    </div>
  );
}

