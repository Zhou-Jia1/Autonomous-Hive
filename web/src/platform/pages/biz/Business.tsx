import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, PackageSearch, RefreshCw, Search, Sparkles } from "lucide-react";
import { useApi } from "../../api/hooks.ts";
import { api } from "../../api/client.ts";
import { PostingRules, type PostingKind } from "./PostingRules.tsx";
import { SalesCosts } from "./SalesCosts.tsx";
import { Button, Denied, Drawer, Empty, ErrorState, fmtDate, fmtMoney, Load, Progress, SimTag, Skeleton, Tabs, Tag } from "../../ui/kit.tsx";
import { Bars, Donut, Gauge, Line, Spark } from "../../ui/charts.tsx";
import { navigate, recordHref, useRoute, useSession } from "../../app/session.tsx";
import { entityDef, maybeEntity } from "../../core/registry.ts";
import { dec } from "../../core/decimal.ts";
import { userName, useOrg } from "../entity/EntityWorkspace.tsx";
import type { Page, Rec } from "../../core/types.ts";

type Row = Rec & { _titles?: Record<string, string> };
const BUCKET: Array<[string, string]> = [["available", "可用"], ["reserved", "预留"], ["in_transit", "在途"], ["quarantine", "待检/隔离"], ["damaged", "残损"]];
const n = (v: unknown) => Number(v ?? 0) || 0;
const bucketLabel = (b: string | null | undefined) => (!b || b === "outside" ? "外部" : BUCKET.find((x) => x[0] === b)?.[1] ?? b);
const qty = (v: unknown) => dec.format(String(v ?? "0"), 2).replace(/\.00$/, "");

/** Permission-aware list loader; returns null path (and therefore a "denied" state) without read permission. */
function useRows(key: string, query: Record<string, unknown> = {}, deps: unknown[] = []) {
  const { can } = useSession();
  const def = maybeEntity(key);
  const allowed = !!def && can(`${key}:read`);
  const q = useApi<Page<Row>>(allowed ? def!.path : null, { limit: 200, ...query }, [key, ...deps]);
  return { ...q, allowed, rows: q.data?.items ?? [] };
}
const label = (key: string, state: string) => entityDef(key).lifecycle?.states[state]?.label ?? state;
const groupCount = <T,>(rows: T[], fn: (r: T) => string) => Object.entries(rows.reduce<Record<string, number>>((m, r) => { const k = fn(r); m[k] = (m[k] ?? 0) + 1; return m; }, {})).map(([l, v]) => ({ label: l, value: v })).sort((a, b) => b.value - a.value);
const groupSum = <T,>(rows: T[], fn: (r: T) => string, val: (r: T) => number) => Object.entries(rows.reduce<Record<string, number>>((m, r) => { const k = fn(r); m[k] = (m[k] ?? 0) + val(r); return m; }, {})).map(([l, v]) => ({ label: l, value: Math.round(v * 100) / 100 })).sort((a, b) => b.value - a.value);

// ---------------------------------------------------------------- stock
interface StockRow { key: string; company_id: string; warehouse: string; item: string; lot: string; available: string; reserved: string; in_transit: string; quarantine: string; damaged: string; item_title: string; warehouse_title: string; safety_stock: string; updated_at: string }
export function StockPage() {
  const q = useApi<StockRow[]>("/inventory/stock");
  const [search, setSearch] = useState("");
  const [low, setLow] = useState(false);
  const [open, setOpen] = useState<StockRow | null>(null);
  const rows = (q.data ?? []).filter((r) => (!search || `${r.item_title} ${r.warehouse_title} ${r.lot}`.toLowerCase().includes(search.toLowerCase())));
  // Safety stock applies to the item total across warehouses/lots.
  const totals = useMemo(() => { const m = new Map<string, string>(); for (const r of q.data ?? []) m.set(r.item, dec.add(m.get(r.item) ?? "0", r.available)); return m; }, [q.data]);
  const shown = low ? rows.filter((r) => dec.lt(totals.get(r.item) ?? "0", r.safety_stock || "0")) : rows;
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>库存查询</h1><div className="sub">按 物料 × 仓库 × 批次 展示五类库存：可用 / 预留 / 在途 / 待检隔离 / 残损。可用 = 在库合格 − 预留；所有变动均有流水，可追溯到单据。</div></div></div>
      <Load q={q}>{(all) => (
        <>
          <div className="grid g4" style={{ marginBottom: 16 }}>{BUCKET.slice(0, 4).map(([b, l]) => <div key={b} className="card stat"><div className="label">{l}（数量合计）</div><div className="value">{qty(dec.sum(all, (r) => String(r[b as keyof StockRow] ?? "0")))}</div></div>)}</div>
          <div className="card">
            <div className="toolbar row wrap"><div className="search"><Search size={14} /><input className="input" placeholder="物料、仓库、批次" value={search} onChange={(e) => setSearch(e.target.value)} /></div><label className="row small"><input type="checkbox" checked={low} onChange={(e) => setLow(e.target.checked)} />仅低于安全库存</label><span className="grow" /><span className="small muted">{shown.length} 行</span></div>
            {!shown.length ? <Empty title="没有符合条件的库存" /> : <div className="table-wrap"><table className="table compact responsive"><thead><tr><th>物料</th><th>仓库</th><th>批次</th>{BUCKET.map(([, l]) => <th key={l} className="num">{l}</th>)}<th className="num">安全库存</th><th>更新</th></tr></thead><tbody>{shown.map((r) => { const short = dec.lt(totals.get(r.item) ?? "0", r.safety_stock || "0"); return <tr key={r.key} className="clickable" onClick={() => setOpen(r)}><td data-label="物料">{r.item_title}{short && <Tag tone="warning" plain>低于安全库存</Tag>}</td><td data-label="仓库">{r.warehouse_title}</td><td data-label="批次" className="mono xs">{r.lot || "—"}</td>{BUCKET.map(([b]) => <td key={b} data-label={b} className="num" style={{ color: b === "damaged" && n(r[b as keyof StockRow]) ? "var(--danger)" : undefined }}>{qty(r[b as keyof StockRow])}</td>)}<td data-label="安全库存" className="num muted">{qty(r.safety_stock)}</td><td data-label="更新" className="xs muted">{fmtDate(r.updated_at, true)}</td></tr>; })}</tbody></table></div>}
          </div>
        </>
      )}</Load>
      {open && <MovesDrawer row={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

function MovesDrawer({ row, onClose }: { row: StockRow; onClose: () => void }) {
  const q = useApi<Array<{ id: string; at: string; from: string | null; to: string | null; qty: string; lot: string; warehouse: string; warehouse_title: string; doc: { entity: string; id: string; code: string }; reason: string; reversal_of?: string | null }>>("/inventory/moves", { item: row.item });
  return (
    <Drawer wide title={`库存流水 · ${row.item_title}`} onClose={onClose}><div style={{ padding: 16 }}><Load q={q} empty={(d) => !d.length}>{(moves) => <table className="table compact"><thead><tr><th>时间</th><th>仓库</th><th>批次</th><th>从</th><th>到</th><th className="num">数量</th><th>单据</th><th>原因</th></tr></thead><tbody>{moves.map((m) => <tr key={m.id}><td className="xs nowrap">{fmtDate(m.at, true)}</td><td className="small">{m.warehouse_title}</td><td className="mono xs">{m.lot}</td><td className="small">{bucketLabel(m.from)}</td><td className="small">{bucketLabel(m.to)}</td><td className="num">{qty(m.qty)}</td><td><a className="mono xs" href={recordHref(m.doc.entity, m.doc.id)}>{m.doc.code}</a></td><td className="xs">{m.reason}{m.reversal_of && <Tag tone="warning" plain>冲回</Tag>}</td></tr>)}</tbody></table>}</Load></div></Drawer>
  );
}

// ---------------------------------------------------------------- costing
export function CostingPage() {
  const wo = useRows("mes.work_order");
  const issues = useRows("mes.issue", { state: "posted" });
  const reports = useRows("mes.report");
  const items = useRows("mdm.item");
  const [laborRate, setLaborRate] = useState("90");
  const [overheadPct, setOverheadPct] = useState("35");
  const costOf = (id: unknown) => String(items.rows.find((i) => i.id === id)?.cost ?? "0");
  const rows = useMemo(() => wo.rows.filter((w) => n(w.completed_qty) > 0 || n(w.issued_sets) > 0).map((w) => {
    const material = dec.sum(issues.rows.filter((i) => i.work_order === w.id).flatMap((i) => i.lines ?? []), (l) => dec.mul(String(l.qty ?? "0"), costOf(l.item)));
    const minutes = dec.sum(reports.rows.filter((r) => r.work_order === w.id && r.state !== "cancelled"), (r) => String(r.minutes ?? "0"));
    const labor = dec.round(dec.div(dec.mul(minutes, laborRate || "0"), "60"), 2);
    const overhead = dec.round(dec.div(dec.mul(labor, overheadPct || "0"), "100"), 2);
    const actual = dec.add(dec.add(material, labor), overhead);
    const good = String(w.completed_qty ?? "0");
    const standard = dec.mul(costOf(w.item), good);
    const unit = dec.isZero(good) ? null : dec.round(dec.div(actual, good), 2);
    const variance = dec.sub(actual, standard);
    return { w, material, labor, overhead, actual, standard, unit, variance, minutes, scrap: String(w.scrap_qty ?? "0") };
  }), [wo.rows, issues.rows, reports.rows, items.rows, laborRate, overheadPct]); // eslint-disable-line react-hooks/exhaustive-deps
  const loading = [wo, issues, reports, items].some((x) => x.allowed && !x.data && !x.error);
  const denied = [wo, issues, reports, items].filter((x) => !x.allowed).length;
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>成本核算</h1><div className="sub">工单实际成本 = 直接材料（已过账领料 × 标准单价）+ 直接人工（报工工时 × 费率）+ 制造费用（人工 × 分摊率），与标准成本（物料标准成本 × 完工数）对比。全部为十进制精确计算。</div></div><SimTag label="分析计算，不生成凭证" /></div>
      <div className="card pad row wrap" style={{ marginBottom: 12 }}><span className="small">假设参数：</span><label className="row small">人工费率（元/小时）<input className="input sm" style={{ width: 90 }} value={laborRate} onChange={(e) => dec.valid(e.target.value) && setLaborRate(e.target.value)} /></label><label className="row small">制造费用分摊率 %<input className="input sm" style={{ width: 80 }} value={overheadPct} onChange={(e) => dec.valid(e.target.value) && setOverheadPct(e.target.value)} /></label><span className="xs muted">正式结转需财务确认费率并在期末由后端生成成本结转凭证。</span></div>
      {denied > 0 && <div className="callout warn small" style={{ marginBottom: 12 }}><AlertTriangle size={14} />你缺少 {denied} 个相关对象的查看权限，结果不完整。</div>}
      {loading ? <Skeleton /> : !rows.length ? <Empty title="没有已领料或已完工的工单" /> : (
        <div className="col gap-4">
          <div className="grid g4">
            <div className="card stat"><div className="label">实际成本合计</div><div className="value">{fmtMoney(dec.sum(rows, (r) => r.actual))}</div></div>
            <div className="card stat"><div className="label">标准成本合计</div><div className="value">{fmtMoney(dec.sum(rows, (r) => r.standard))}</div></div>
            <div className="card stat"><div className="label">成本差异</div><div className="value" style={{ color: dec.gt(dec.sum(rows, (r) => r.variance), "0") ? "var(--danger)" : "var(--success)" }}>{fmtMoney(dec.sum(rows, (r) => r.variance))}</div><div className="delta muted">正数为超支</div></div>
            <div className="card stat"><div className="label">报废数量</div><div className="value">{qty(dec.sum(rows, (r) => r.scrap))}</div></div>
          </div>
          <div className="card"><div className="table-wrap"><table className="table compact responsive"><thead><tr><th>工单</th><th>产品</th><th className="num">完工</th><th className="num">直接材料</th><th className="num">直接人工</th><th className="num">制造费用</th><th className="num">实际成本</th><th className="num">单位成本</th><th className="num">标准成本</th><th className="num">差异</th></tr></thead><tbody>{rows.map((r) => <tr key={r.w.id}><td data-label="工单"><a className="mono xs" href={recordHref("mes.work_order", r.w.id)}>{String(r.w.code)}</a><div className="xs muted">{label("mes.work_order", r.w.state)}</div></td><td data-label="产品" className="small">{r.w._titles?.item}</td><td data-label="完工" className="num">{qty(r.w.completed_qty)}</td><td data-label="材料" className="num">{fmtMoney(r.material)}</td><td data-label="人工" className="num">{fmtMoney(r.labor)}<div className="xs muted">{qty(r.minutes)} 分钟</div></td><td data-label="制造费用" className="num">{fmtMoney(r.overhead)}</td><td data-label="实际" className="num"><b>{fmtMoney(r.actual)}</b></td><td data-label="单位" className="num">{r.unit ? fmtMoney(r.unit) : "—"}</td><td data-label="标准" className="num">{fmtMoney(r.standard)}</td><td data-label="差异" className="num" style={{ color: dec.gt(r.variance, "0") ? "var(--danger)" : "var(--success)" }}>{fmtMoney(r.variance)}{!dec.isZero(r.standard) && <div className="xs">{dec.format(dec.mul(dec.div(r.variance, r.standard), "100"), 1)}%</div>}</td></tr>)}</tbody></table></div></div>
          <p className="xs muted">总账提示：完工入库按标准成本贷记“生产成本”，而人工与制造费用的分摊凭证尚未自动生成，因此“生产成本”科目可能出现负余额；期末成本结转（分摊 + 差异结转）属于后端待实现功能。口径说明：未完工工单的材料已发生但完工为 0，单位成本不计算（在制品）；返工工时计入人工；报废损失已体现在实际成本中，不单独冲减。</p>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- MES monitor
export function MesMonitorPage() {
  const eq = useRows("mdm.equipment");
  const dp = useRows("mes.datapoint", { sort: "at", order: "desc" });
  const wo = useRows("mes.work_order", { state: ["released", "in_progress"] });
  const insp = useRows("mes.inspection");
  const [auto, setAuto] = useState(true);
  useEffect(() => { if (!auto) return; const t = setInterval(() => { eq.reload(); dp.reload(); wo.reload(); }, 15000); return () => clearInterval(t); }, [auto]); // eslint-disable-line react-hooks/exhaustive-deps
  const series = (equipment: string, metric: string) => dp.rows.filter((d) => d.equipment === equipment && d.metric === metric).slice(0, 20).reverse().map((d) => n(d.value));
  const passRate = (() => { const done = insp.rows.filter((i) => n(i.accepted_qty) + n(i.rejected_qty) > 0); const a = done.reduce((s, i) => s + n(i.accepted_qty), 0); const t = done.reduce((s, i) => s + n(i.accepted_qty) + n(i.rejected_qty), 0); return t ? a / t : null; })();
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>生产监控</h1><div className="sub">设备状态与采集数据（PLC/扫码/人工）、在制工单进度、质量合格率。采集数据由设备网关写入 mes.datapoint；契约模拟中为种子数据。</div></div><div className="row"><SimTag label="设备数据为模拟" /><label className="row small"><input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} />每 15 秒刷新</label><Button size="sm" icon={<RefreshCw size={13} />} onClick={() => { eq.reload(); dp.reload(); wo.reload(); insp.reload(); }}>刷新</Button></div></div>
      {!eq.allowed ? <Denied message="需要设备台账查看权限" /> : eq.error ? <ErrorState error={eq.error} onRetry={eq.reload} /> : !eq.data ? <Skeleton /> : (
        <div className="col gap-4">
          <div className="grid g4">
            {(["running", "idle", "maintenance", "fault"] as const).map((s) => <div key={s} className="card stat"><div className="label">{{ running: "运行", idle: "待机", maintenance: "保养", fault: "故障" }[s]}</div><div className="value" style={{ color: s === "fault" && eq.rows.some((e) => e.status === s) ? "var(--danger)" : undefined }}>{eq.rows.filter((e) => e.status === s).length}</div></div>)}
          </div>
          <div className="grid g3">{eq.rows.map((e) => { const temp = series(e.id, "temperature"); const speed = series(e.id, "speed"); return <div key={e.id} className="card pad col gap-2" style={{ borderColor: e.status === "fault" ? "var(--danger)" : undefined }}><div className="row between"><a href={recordHref("mdm.equipment", e.id)}><b>{String(e.name)}</b></a><Tag tone={e.status === "running" ? "success" : e.status === "fault" ? "danger" : e.status === "maintenance" ? "warning" : "neutral"}>{{ running: "运行", idle: "待机", maintenance: "保养", fault: "故障" }[String(e.status)] ?? String(e.status)}</Tag></div><div className="row between small"><span className="muted">{String(e.code)} · {e._titles?.workshop ?? ""}</span><span>OEE <b>{e.oee != null ? `${Math.round(n(e.oee))}%` : "—"}</b></span></div><div className="row between xs"><span>温度 {temp.length ? `${temp[temp.length - 1]}℃` : "无数据"}</span>{temp.length > 1 && <Spark values={temp} color="var(--warning)" />}</div><div className="row between xs"><span>转速 {speed.length ? `${speed[speed.length - 1]} rpm` : "无数据"}</span>{speed.length > 1 && <Spark values={speed} />}</div>{e.next_maintenance ? <span className="xs muted">下次保养 {String(e.next_maintenance)}</span> : null}</div>; })}</div>
          <div className="grid g2">
            <div className="card"><div className="hd"><h3>在制工单</h3></div>{!wo.allowed ? <Denied /> : <Load q={wo} empty={(d) => !d.items.length}>{(d) => <table className="table compact"><tbody>{d.items.map((w) => <tr key={w.id} className="clickable" onClick={() => navigate(recordHref("mes.work_order", w.id))}><td className="mono xs">{String(w.code)}</td><td className="small">{w._titles?.item}</td><td style={{ width: 160 }}><Progress value={n(w.progress) / 100} /></td><td className="small num">{qty(w.completed_qty)}/{qty(w.qty)}</td><td className="xs">{String(w.due_date ?? "")}{String(w.due_date ?? "9999") < new Date().toISOString().slice(0, 10) && <Tag tone="danger" plain>逾期</Tag>}</td></tr>)}</tbody></table>}</Load>}</div>
            <div className="card"><div className="hd"><h3>质量</h3></div><div className="bd row" style={{ justifyContent: "space-around" }}>{passRate === null ? <span className="small muted">暂无检验数据</span> : <Gauge value={passRate} label={`检验合格率 ${(passRate * 100).toFixed(1)}%`} />}<Donut title="检验结论" data={groupCount(insp.rows, (i) => String(({ pass: "合格", fail: "不合格", concession: "让步接收" } as Record<string, string>)[String(i.result)] ?? i.result ?? "待检"))} /></div></div>
          </div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- lot trace
interface Trace { lot: string; work_order: { id: string; code: string; item: string; bom?: string } | null; consumed: Array<{ item: string; lots: string; qty: string; issue: string }>; inspections: Array<{ code: string; type: string; result: string; accepted: string; rejected: string; state: string }>; shipped: Array<{ delivery: string; qty: string; at: string; customer: string }>; moves: Array<{ at: string; from: string | null; to: string | null; qty: string; doc: string; reason: string }> }
export function TracePage() {
  const wo = useRows("mes.work_order");
  const route = useRoute();
  const [lot, setLot] = useState(route.query.lot ?? "");
  const [stack, setStack] = useState<string[]>(route.query.lot ? [route.query.lot] : []);
  const current = stack[stack.length - 1] ?? "";
  const q = useApi<Trace>(current ? "/inventory/trace" : null, { lot: current }, [current]);
  const lots = wo.rows.map((w) => String(w.lot_no ?? "")).filter(Boolean);
  const go = (l: string) => { if (l.trim()) setStack((s) => [...s, l.trim()]); };
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>生产追溯</h1><div className="sub">正向：原料批次 → 工单 → 成品批次 → 发货客户；反向：成品批次 → 所用原料批次 → 来料检验/供应商。点击原料批次可继续向上追溯。</div></div></div>
      <div className="card pad row wrap" style={{ marginBottom: 12 }}><PackageSearch size={16} /><input className="input" style={{ maxWidth: 260 }} list="lots" placeholder="输入或扫描批次号" value={lot} onChange={(e) => setLot(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") go(lot); }} /><datalist id="lots">{lots.map((l) => <option key={l} value={l} />)}</datalist><Button kind="primary" onClick={() => go(lot)}>追溯</Button>{stack.length > 0 && <span className="xs muted row">路径：{stack.map((s, i) => <button key={i} className="btn ghost sm" onClick={() => setStack(stack.slice(0, i + 1))}>{s}</button>)}</span>}</div>
      {!current ? <div className="card"><Empty title="输入批次号开始追溯">{lots.length ? <div className="chips mt-2">{lots.slice(0, 8).map((l) => <button key={l} className="chip" onClick={() => go(l)}>{l}</button>)}</div> : null}</Empty></div> : q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton /> : (
        <div className="col gap-4">
          <div className="flow-lane">
            <div className="flow-step"><span className="dept">原料批次</span>{q.data.consumed.length ? q.data.consumed.map((c, i) => <div key={i} className="small">{c.item} × {qty(c.qty)}<div className="row wrap" style={{ gap: 4 }}>{c.lots.split(",").filter(Boolean).map((entry) => { const [l, q] = entry.split(":"); return <button key={entry} className="chip" title="继续追溯该批次" onClick={() => go(l)}>{l}{q && <span className="n">×{q}</span>}</button>; })}</div><span className="xs muted">{c.issue}</span></div>) : <span className="small muted">无领料记录（可能为外购批次）</span>}</div>
            <div className="flow-step"><span className="dept">工单</span>{q.data.work_order ? <><a href={recordHref("mes.work_order", q.data.work_order.id)} className="mono">{q.data.work_order.code}</a><span className="small">{q.data.work_order.item}</span><span className="xs muted">BOM {q.data.work_order.bom ?? "—"}</span></> : <span className="small muted">该批次不是成品批次</span>}</div>
            <div className="flow-step"><span className="dept">检验</span>{q.data.inspections.length ? q.data.inspections.map((i) => <div key={i.code} className="small">{i.code} <Tag tone={i.result === "pass" ? "success" : i.result === "fail" ? "danger" : "warning"} plain>{i.result ?? i.state}</Tag><div className="xs muted">合格 {qty(i.accepted)} / 不合格 {qty(i.rejected)}</div></div>) : <span className="small muted">无检验记录</span>}</div>
            <div className="flow-step"><span className="dept">发货客户</span>{q.data.shipped.length ? q.data.shipped.map((s, i) => <div key={i} className="small">{s.customer} × {qty(s.qty)}<div className="xs muted">{s.delivery} · {fmtDate(s.at)}</div></div>) : <span className="small muted">尚未发货</span>}</div>
          </div>
          <div className="card"><div className="hd"><h3>批次流水</h3></div>{q.data.moves.length ? <table className="table compact"><thead><tr><th>时间</th><th>从</th><th>到</th><th className="num">数量</th><th>单据</th><th>原因</th></tr></thead><tbody>{q.data.moves.map((m, i) => <tr key={i}><td className="xs">{fmtDate(m.at, true)}</td><td className="small">{bucketLabel(m.from)}</td><td className="small">{bucketLabel(m.to)}</td><td className="num">{qty(m.qty)}</td><td className="mono xs">{m.doc}</td><td className="xs">{m.reason}</td></tr>)}</tbody></table> : <Empty title="没有该批次的库存流水" />}</div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- ledger & statements
interface Bal { account_id?: string; account: string; name: string; type: string; direction: string; opening: string; debit: string; credit: string; closing: string }
export function LedgerPage() {
  const { me, can } = useSession();
  const [posting, setPosting] = useState<PostingKind | null>(null);
  const [costs, setCosts] = useState(false);
  const org = useOrg();
  const periods = useRows("fin.period", { sort: "code", order: "desc" });
  const accounts = useRows("fin.account", { sort: "code", order: "asc" });
  const [company, setCompany] = useState(me?.context.company_id ?? "");
  const [period, setPeriod] = useState("");
  const tb = useApi<{ company: string; period?: string; rows: Bal[]; statements: { revenue: string; expense: string; profit: string; assets: string; liabilities: string; equity: string; balanced: boolean } }>("/finance/trial-balance", { company, period: period || undefined }, [company, period]);
  const [acct, setAcct] = useState<Bal | null>(null);
  const [tab, setTab] = useState<"tb" | "is" | "bs">("tb");
  const companies = org?.companies ?? [];
  const totals = tb.data && !tb.loading && !tb.error ? { debit: dec.sum(tb.data.rows, (r) => r.debit), credit: dec.sum(tb.data.rows, (r) => r.credit) } : null;
  const accountId = (code: string) => accounts.rows.find((a) => a.code === code && a.company_id === company)?.id;
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>账簿与报表</h1><div className="sub">科目余额表、利润表和资产负债表。点击科目查看明细账及来源凭证。</div></div>
        {api.settings.transport === "backend" && company === me?.context.company_id && can("fin.posting_rule:update") &&
          <div className="row wrap">
            <Button onClick={() => setPosting("sales")}>销售记账规则</Button>
            <Button onClick={() => setPosting("purchase")}>采购记账规则</Button>
            <Button onClick={() => setCosts(true)} disabled={!period} title={period ? undefined : "请先选择会计期间"}>销售成本结转</Button>
          </div>}
      </div>
      {posting && <PostingRules kind={posting} onClose={() => setPosting(null)} />}
      {costs && period && company === me?.context.company_id &&
        <SalesCosts key={company + period} period={period} changed={tb.reload} onClose={() => setCosts(false)} />}
      <div className="card pad row wrap" style={{ marginBottom: 12 }}>
        <select className="select" style={{ width: 200 }} value={company} onChange={(e) => { setAcct(null); setCompany(e.target.value); setPeriod(""); }} aria-label="公司">{companies.map((c) => <option key={c.id} value={c.id}>{c.short}</option>)}</select>
        <select className="select" style={{ width: 160 }} value={period} onChange={(e) => { setAcct(null); setPeriod(e.target.value); }} aria-label="期间"><option value="">全部期间（累计）</option>{periods.rows.filter((p) => p.company_id === company || !p.company_id).map((p) => <option key={p.id} value={String(p.code)}>{String(p.code)} · {label("fin.period", p.state)}</option>)}</select>
        {totals && <Tag tone={dec.eq(totals.debit, totals.credit) ? "success" : "danger"}>{dec.eq(totals.debit, totals.credit) ? "借贷平衡" : "借贷不平"}</Tag>}
        {totals && tb.data && <Tag tone={tb.data.statements.balanced ? "success" : "danger"}>{tb.data.statements.balanced ? "资产 = 负债 + 权益" : "报表不平"}</Tag>}
      </div>
      {tb.error ? <ErrorState error={tb.error} onRetry={tb.reload} /> : tb.loading || !tb.data ? <Skeleton /> : (
        <div className="card">
          <Tabs value={tab} onChange={setTab} items={[{ id: "tb", label: "科目余额表" }, { id: "is", label: "利润表" }, { id: "bs", label: "资产负债表" }]} />
          {tab === "tb" && <div className="table-wrap"><table className="table compact"><thead><tr><th>科目</th><th>名称</th><th>方向</th><th className="num">期初</th><th className="num">本期借方</th><th className="num">本期贷方</th><th className="num">期末</th></tr></thead><tbody>{tb.data.rows.filter((r) => !dec.isZero(r.opening) || !dec.isZero(r.debit) || !dec.isZero(r.credit) || !dec.isZero(r.closing)).map((r) => <tr key={r.account} className="clickable" onClick={() => setAcct(r)}><td className="mono">{r.account}</td><td>{r.name}</td><td>{r.direction === "debit" ? "借" : "贷"}</td><td className="num">{fmtMoney(r.opening)}</td><td className="num">{fmtMoney(r.debit)}</td><td className="num">{fmtMoney(r.credit)}</td><td className="num"><b>{fmtMoney(r.closing)}</b></td></tr>)}</tbody><tfoot><tr><td colSpan={4}><b>合计</b></td><td className="num"><b>{fmtMoney(totals!.debit)}</b></td><td className="num"><b>{fmtMoney(totals!.credit)}</b></td><td /></tr></tfoot></table></div>}
          {tab === "is" && <div className="bd"><table className="table" style={{ maxWidth: 520 }}><tbody><tr><td>营业收入</td><td className="num">{fmtMoney(tb.data.statements.revenue)}</td></tr><tr><td>减：成本与费用</td><td className="num">{fmtMoney(tb.data.statements.expense)}</td></tr><tr><td><b>利润</b></td><td className="num"><b style={{ color: dec.lt(tb.data.statements.profit, "0") ? "var(--danger)" : undefined }}>{fmtMoney(tb.data.statements.profit)}</b></td></tr></tbody></table><Bars title="收入与成本费用" data={[{ label: "收入", value: n(tb.data.statements.revenue) }, { label: "成本费用", value: n(tb.data.statements.expense) }, { label: "利润", value: n(tb.data.statements.profit) }]} /></div>}
          {tab === "bs" && <div className="bd"><table className="table" style={{ maxWidth: 520 }}><tbody><tr><td>资产合计</td><td className="num">{fmtMoney(tb.data.statements.assets)}</td></tr><tr><td>负债合计</td><td className="num">{fmtMoney(tb.data.statements.liabilities)}</td></tr><tr><td>所有者权益（含本期利润）</td><td className="num">{fmtMoney(tb.data.statements.equity)}</td></tr><tr><td><b>负债和权益合计</b></td><td className="num"><b>{fmtMoney(dec.add(tb.data.statements.liabilities, tb.data.statements.equity))}</b></td></tr></tbody></table></div>}
        </div>
      )}
      {acct && <LedgerDrawer bal={acct} accountId={acct.account_id ?? accountId(acct.account)} company={company} period={period} onClose={() => setAcct(null)} />}
    </div>
  );
}

function LedgerDrawer({ bal, accountId, company, period, onClose }: { bal: Bal; accountId?: string; company: string; period: string; onClose: () => void }) {
  const q = useApi<Array<{ date: string; voucher: string; voucher_id: string; summary: string; debit: string; credit: string; source?: string }>>(accountId ? "/finance/ledger" : null, { account: accountId, company, period: period || undefined }, [accountId, company, period]);
  let running = bal.opening;
  return (
    <Drawer wide title={`明细账 · ${bal.account} ${bal.name}`} onClose={onClose}><div style={{ padding: 16 }}>{!accountId ? <Empty title="未找到科目（需要科目表查看权限）" /> : <Load q={q} empty={(d) => !d.length}>{(lines) => <table className="table compact"><thead><tr><th>日期</th><th>凭证</th><th>摘要</th><th className="num">借方</th><th className="num">贷方</th><th className="num">余额</th></tr></thead><tbody>{lines.map((l, i) => { running = bal.direction === "debit" ? dec.add(running, dec.sub(l.debit || "0", l.credit || "0")) : dec.add(running, dec.sub(l.credit || "0", l.debit || "0")); return <tr key={i}><td className="small">{l.date}</td><td><a className="mono xs" href={recordHref("fin.voucher", l.voucher_id)}>{l.voucher}</a></td><td className="small"><span>{l.summary}</span>{l.source && <div className="xs muted">{l.source === "manual" ? "手工凭证" : l.source}</div>}</td><td className="num">{fmtMoney(l.debit)}</td><td className="num">{fmtMoney(l.credit)}</td><td className="num">{fmtMoney(running)}</td></tr>; })}</tbody></table>}</Load>}<p className="xs muted mt-2">{api.settings.transport === "backend" && period ? `${period} · 期初余额 ${fmtMoney(bal.opening)}，按所选期间已过账凭证逐笔累计。` : "按全部已过账凭证逐笔累计。"}</p></div></Drawer>
  );
}

// ---------------------------------------------------------------- customer 360
export function ProfilePage() {
  const customers = useRows("mdm.customer", { sort: "name", order: "asc" });
  const [sel, setSel] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const list = customers.rows.filter((c) => !search || String(c.name).includes(search) || String(c.code).includes(search));
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>客户画像</h1><div className="sub">客户主数据为唯一来源；商机、合同、订单、发票、回款、服务均引用同一客户 ID。各板块按你的权限独立加载，无权的板块显示“无权查看”。</div></div></div>
      <div className="grid" style={{ gridTemplateColumns: "260px minmax(0,1fr)", alignItems: "start" }}>
        <div className="card" style={{ maxHeight: "78vh", overflow: "auto" }}><div style={{ padding: 8 }}><input className="input" placeholder="搜索客户" value={search} onChange={(e) => setSearch(e.target.value)} /></div>{!customers.allowed ? <Denied /> : <Load q={customers} empty={(d) => !d.items.length}>{() => <div className="col" style={{ padding: 6, gap: 2 }}>{list.map((c) => <button key={c.id} className="btn ghost" style={{ justifyContent: "space-between", background: sel === c.id ? "var(--primary-soft)" : undefined }} onClick={() => setSel(c.id)}><span className="small truncate">{String(c.name)}</span><Tag tone="outline" plain>{String(c.level ?? "")}</Tag></button>)}</div>}</Load>}</div>
        {sel ? <Profile key={sel} id={sel} /> : <div className="card"><Empty title="选择客户查看 360° 画像" /></div>}
      </div>
    </div>
  );
}

function Profile({ id }: { id: string }) {
  const c = useApi<Row>(`${entityDef("mdm.customer").path}/${id}`);
  const opp = useRows("crm.opportunity", { "f.customer": id });
  const con = useRows("crm.contract", { "f.customer": id });
  const so = useRows("erp.sales_order", { "f.customer": id });
  const ar = useRows("fin.ar_invoice", { "f.customer": id });
  const tk = useRows("svc.ticket", { "f.customer": id });
  const fu = useRows("crm.followup", { "f.customer": id, sort: "date" });
  const org = useOrg();
  const today = new Date().toISOString().slice(0, 10);
  const open = ar.rows.filter((r) => !["cancelled", "draft"].includes(r.state));
  const openAmt = dec.sum(open, (r) => String(r.open_amount ?? "0"));
  const overdue = dec.sum(open.filter((r) => String(r.due_date ?? "9999") < today), (r) => String(r.open_amount ?? "0"));
  const section = (title: string, q: ReturnType<typeof useRows>, key: string, cols: Array<[string, (r: Row) => React.ReactNode]>) => (
    <div className="card"><div className="hd"><h3>{title}</h3>{q.allowed && q.data && <span className="small muted">{q.data.total}</span>}</div>{!q.allowed ? <div className="bd small muted">无权查看</div> : <Load q={q} rows={2} empty={(d) => !d.items.length}>{(d) => <table className="table compact"><tbody>{d.items.slice(0, 6).map((r) => <tr key={r.id} className="clickable" onClick={() => navigate(recordHref(key, r.id))}>{cols.map(([k, f]) => <td key={k} className="small">{f(r)}</td>)}<td><Tag plain tone="outline">{label(key, r.state)}</Tag></td></tr>)}</tbody></table>}</Load>}</div>
  );
  return (
    <Load q={c}>{(cust) => (
      <div className="col gap-4">
        <div className="card"><div className="bd row wrap between"><div><h2>{String(cust.name)}</h2><div className="small muted">{String(cust.code)} · {cust.industry ? String(cust.industry) : ""} · {String(cust.region ?? "")} · 负责人 {userName(org, cust.sales_owner)}</div><div className="chips mt-2">{(Array.isArray(cust.tags) ? cust.tags : []).map((t) => <span key={String(t)} className="chip">{String(t)}</span>)}</div></div><div className="row"><Gauge value={n(cust.credit_limit) ? Math.min(1, n(cust.credit_used) / n(cust.credit_limit)) : 0} label={`信用占用 ${fmtMoney(cust.credit_used)} / ${fmtMoney(cust.credit_limit)}`} size={110} /><Button kind="ai" icon={<Sparkles size={14} />} onClick={() => navigate(`#/m/ai/ai.chat?prompt=${encodeURIComponent(`分析客户“${String(cust.name)}”的应收与服务风险`)}`)}>AI 分析</Button></div></div></div>
        <div className="grid g4">
          <div className="card stat"><div className="label">订单金额（可见）</div><div className="value">{so.allowed ? fmtMoney(dec.sum(so.rows, (r) => String(r.total ?? "0"))) : "—"}</div></div>
          <div className="card stat"><div className="label">未收款</div><div className="value">{ar.allowed ? fmtMoney(openAmt) : "—"}</div><div className="delta" style={{ color: dec.gt(overdue, "0") ? "var(--danger)" : undefined }}>{ar.allowed ? `逾期 ${fmtMoney(overdue)}` : ""}</div></div>
          <div className="card stat"><div className="label">进行中商机</div><div className="value">{opp.allowed ? opp.rows.filter((o) => !["won", "lost"].includes(o.state)).length : "—"}</div></div>
          <div className="card stat"><div className="label">未结服务工单</div><div className="value">{tk.allowed ? tk.rows.filter((t) => !["closed", "cancelled", "settled"].includes(t.state)).length : "—"}</div></div>
        </div>
        <div className="grid g2">
          {section("商机", opp, "crm.opportunity", [["name", (r) => String(r.name)], ["amount", (r) => fmtMoney(r.amount)]])}
          {section("合同", con, "crm.contract", [["code", (r) => <span className="mono xs">{String(r.code ?? "")}</span>], ["amount", (r) => fmtMoney(r.amount ?? r.total)]])}
          {section("销售订单", so, "erp.sales_order", [["code", (r) => <span className="mono xs">{String(r.code)}</span>], ["total", (r) => fmtMoney(r.total)]])}
          {section("应收发票", ar, "fin.ar_invoice", [["code", (r) => <span className="mono xs">{String(r.code)}</span>], ["open", (r) => <>{fmtMoney(r.open_amount)}{String(r.due_date ?? "9999") < today && n(r.open_amount) > 0 && <Tag tone="danger" plain>逾期</Tag>}</>]])}
          {section("服务工单", tk, "svc.ticket", [["subject", (r) => String(r.subject)], ["priority", (r) => String(r.priority)]])}
          {section("跟进记录", fu, "crm.followup", [["subject", (r) => String(r.subject)], ["date", (r) => fmtDate(r.date)]])}
        </div>
      </div>
    )}</Load>
  );
}

// ---------------------------------------------------------------- sales analytics
export function SalesAnalyticsPage() {
  const org = useOrg();
  const opp = useRows("crm.opportunity");
  const so = useRows("erp.sales_order");
  if (!opp.allowed) return <div className="page"><Denied /></div>;
  const stages = ["qualification", "needs_analysis", "proposal", "negotiation", "won", "lost"];
  const won = opp.rows.filter((o) => o.state === "won");
  const lost = opp.rows.filter((o) => o.state === "lost");
  const openOpp = opp.rows.filter((o) => !["won", "lost"].includes(o.state));
  const weighted = dec.sum(openOpp, (o) => dec.div(dec.mul(String(o.amount ?? "0"), String(o.probability ?? "0")), "100"));
  const months = [...new Set(so.rows.map((r) => String(r.order_date ?? "").slice(0, 7)).filter(Boolean))].sort().slice(-9);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>销售分析</h1><div className="sub">统计口径：仅包含你数据范围内可见的记录（本人/本部门/本公司/集团），与列表一致；金额为单据币种原值汇总（演示数据均为人民币）。</div></div></div>
      {opp.error ? <ErrorState error={opp.error} onRetry={opp.reload} /> : !opp.data ? <Skeleton /> : (
        <div className="col gap-4">
          <div className="grid g4">
            <div className="card stat"><div className="label">进行中商机</div><div className="value">{openOpp.length}</div><div className="delta muted">{fmtMoney(dec.sum(openOpp, (o) => String(o.amount ?? "0")))}</div></div>
            <div className="card stat"><div className="label">加权管道</div><div className="value">{fmtMoney(weighted)}</div><div className="delta muted">金额 × 赢单率</div></div>
            <div className="card stat"><div className="label">赢单率</div><div className="value">{won.length + lost.length ? `${Math.round((won.length / (won.length + lost.length)) * 100)}%` : "—"}</div><div className="delta muted">赢 {won.length} / 输 {lost.length}</div></div>
            <div className="card stat"><div className="label">订单金额</div><div className="value">{so.allowed ? fmtMoney(dec.sum(so.rows, (r) => String(r.total ?? "0"))) : "无权"}</div></div>
          </div>
          <div className="grid g2">
            <div className="card"><div className="hd"><h3>销售漏斗（金额）</h3></div><div className="bd"><Bars horizontal title="阶段金额" data={stages.map((s) => ({ label: label("crm.opportunity", s), value: n(dec.sum(opp.rows.filter((o) => o.state === s), (o) => String(o.amount ?? "0"))) }))} format={(v) => `${(v / 10000).toFixed(1)} 万`} /></div></div>
            <div className="card"><div className="hd"><h3>月度订单金额</h3></div><div className="bd">{so.allowed && months.length > 1 ? <Line title="订单金额" labels={months} series={[{ name: "订单金额", values: months.map((m) => n(dec.sum(so.rows.filter((r) => String(r.order_date ?? "").startsWith(m)), (r) => String(r.total ?? "0")))) }]} format={(v) => `${(v / 10000).toFixed(1)}万`} /> : <Empty title={so.allowed ? "数据不足" : "无订单查看权限"} />}</div></div>
            <div className="card"><div className="hd"><h3>负责人业绩（赢单金额）</h3></div><div className="bd"><Bars horizontal title="负责人" data={groupSum(won, (o) => userName(org, o.owner_id), (o) => n(o.amount))} format={(v) => `${(v / 10000).toFixed(1)} 万`} /></div></div>
            <div className="card"><div className="hd"><h3>商机来源 / 输单原因</h3></div><div className="bd row" style={{ justifyContent: "space-around", alignItems: "flex-start" }}><Donut title="来源" data={groupCount(opp.rows, (o) => String(entityDef("crm.opportunity").fields.find((f) => f.key === "source")?.options?.find((x) => x.value === o.source)?.label ?? o.source ?? "未填"))} /><div style={{ minWidth: 200 }}>{lost.length ? <Bars horizontal title="输单原因" data={groupCount(lost, (o) => String(o.lost_reason || "未填写"))} /> : <span className="small muted">暂无输单</span>}</div></div></div>
          </div>
          <div className="card"><div className="hd"><h3>即将到期的商机（30 天内预计成交）</h3></div>{(() => { const soon = openOpp.filter((o) => { const d = String(o.expected_close ?? ""); return d && d <= new Date(Date.now() + 30 * 86400000).toISOString().slice(0, 10); }); return soon.length ? <table className="table compact"><tbody>{soon.map((o) => <tr key={o.id} className="clickable" onClick={() => navigate(recordHref("crm.opportunity", o.id))}><td>{String(o.name)}</td><td className="small">{o._titles?.customer}</td><td className="num">{fmtMoney(o.amount)}</td><td className="small">{String(o.expected_close)}</td><td><Tag plain tone="outline">{label("crm.opportunity", o.state)}</Tag></td><td className="small">{userName(org, o.owner_id)}</td></tr>)}</tbody></table> : <Empty title="没有 30 天内预计成交的商机" />; })()}</div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- service analysis
export function ServiceAnalysisPage() {
  const org = useOrg();
  const tk = useRows("svc.ticket");
  const faults = useRows("svc.fault");
  if (!tk.allowed) return <div className="page"><Denied /></div>;
  const now = new Date().toISOString();
  const closedStates = ["resolved", "settled", "closed", "cancelled"];
  const breached = tk.rows.filter((t) => t.sla_due && (closedStates.includes(t.state) ? String(t.resolved_at ?? t.updated_at) > String(t.sla_due) : now > String(t.sla_due)) && t.state !== "cancelled");
  const rated = tk.rows.filter((t) => n(t.rating) > 0);
  const opts = (k: string) => entityDef("svc.ticket").fields.find((f) => f.key === k)?.options ?? [];
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>故障与服务分析</h1><div className="sub">SLA 达成、故障分布（帕累托）、工程师负荷与满意度。SLA 判定：已解决工单按解决时间、未解决工单按当前时间与 SLA 截止比较。</div></div></div>
      {tk.error ? <ErrorState error={tk.error} onRetry={tk.reload} /> : !tk.data ? <Skeleton /> : (
        <div className="col gap-4">
          <div className="grid g4">
            <div className="card stat"><div className="label">工单总数</div><div className="value">{tk.rows.length}</div><div className="delta muted">未结 {tk.rows.filter((t) => !closedStates.includes(t.state)).length}</div></div>
            <div className="card stat"><div className="label">SLA 达成率</div><div className="value" style={{ color: breached.length ? "var(--warning)" : "var(--success)" }}>{tk.rows.length ? `${Math.round((1 - breached.length / tk.rows.length) * 100)}%` : "—"}</div><div className="delta muted">超时 {breached.length}</div></div>
            <div className="card stat"><div className="label">平均满意度</div><div className="value">{rated.length ? (rated.reduce((s, t) => s + n(t.rating), 0) / rated.length).toFixed(1) : "—"}</div><div className="delta muted">{rated.length} 条评分</div></div>
            <div className="card stat"><div className="label">平均修复工时（故障库）</div><div className="value">{faults.rows.length ? (faults.rows.reduce((s, f) => s + n(f.avg_hours), 0) / faults.rows.length).toFixed(1) : "—"}</div><div className="delta muted">小时</div></div>
          </div>
          <div className="grid g2">
            <div className="card"><div className="hd"><h3>故障代码帕累托</h3></div><div className="bd">{(() => { const data = groupCount(tk.rows.filter((t) => t.fault), (t) => t._titles?.fault ?? String(t.fault)); const total = data.reduce((s, d) => s + d.value, 0); let cum = 0; return data.length ? <table className="table compact"><tbody>{data.map((d) => { cum += d.value; return <tr key={d.label}><td className="small">{d.label}</td><td style={{ width: "45%" }}><Progress value={d.value / data[0].value} /></td><td className="num">{d.value}</td><td className="num xs muted">累计 {Math.round((cum / total) * 100)}%</td></tr>; })}</tbody></table> : <Empty title="尚无带故障代码的工单" />; })()}</div></div>
            <div className="card"><div className="hd"><h3>类别 / 优先级</h3></div><div className="bd row" style={{ justifyContent: "space-around" }}><Donut title="类别" data={groupCount(tk.rows, (t) => opts("category").find((o) => o.value === t.category)?.label ?? String(t.category))} /><Donut title="优先级" data={groupCount(tk.rows, (t) => String(t.priority))} /></div></div>
            <div className="card"><div className="hd"><h3>工程师负荷（未结）</h3></div><div className="bd"><Bars horizontal title="未结工单" data={groupCount(tk.rows.filter((t) => !closedStates.includes(t.state) && t.engineer), (t) => userName(org, t.engineer))} /></div></div>
            <div className="card"><div className="hd"><h3>SLA 超时工单</h3></div>{breached.length ? <table className="table compact"><tbody>{breached.slice(0, 10).map((t) => <tr key={t.id} className="clickable" onClick={() => navigate(recordHref("svc.ticket", t.id))}><td className="mono xs">{String(t.code)}</td><td className="small">{String(t.subject)}</td><td><Tag tone="danger" plain>{String(t.priority)}</Tag></td><td className="xs">截止 {fmtDate(t.sla_due, true)}</td></tr>)}</tbody></table> : <Empty title="没有超时工单" />}</div>
          </div>
        </div>
      )}
    </div>
  );
}

