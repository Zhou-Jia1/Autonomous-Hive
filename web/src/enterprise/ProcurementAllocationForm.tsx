import { useEffect, useRef, useState } from "react";
import { enterprise } from "./api";
import type { BusinessRecord, Member } from "./api";
import { RevenueRecordPicker } from "./RevenuePicker";
import { planningPrefix, planBody, planningOriginId } from "./procurement-planning-model";
import type { AllocationDraft, LotDraft, OriginDraft, PlanningSummary, ReleaseDraft } from "./procurement-planning-model";

export function PlanningDecimal({ label, value, onChange, required = true }: { label: string; value: string; onChange: (value: string) => void; required?: boolean }) {
  return <label>{label}<input aria-label={label} required={required} inputMode="decimal" autoComplete="off" maxLength={80} pattern="(?:0|[1-9][0-9]*)(?:\.[0-9]+)?" value={value} onChange={(event) => onChange(event.target.value)}/></label>;
}
export function ProcurementAllocationForm({ facts, members = [], disabled, onSubmit, onError }: { facts: PlanningSummary; members?: Member[]; disabled: boolean; onSubmit: (body: Record<string, unknown>) => unknown; onError: (cause: unknown) => void }) {
  const [origins, setOrigins] = useState<OriginDraft[]>(() => facts.origins.map((state) => ({ state, retained_amount: state.balance.retained_amount || "0", retained_reason: "", adopt: false })));
  const [candidate, setCandidate] = useState<BusinessRecord | null>(null), [lots, setLots] = useState<LotDraft[]>([{ key: "first", title: "执行批次一" }]);
  const [lines, setLines] = useState<AllocationDraft[]>([]), [releases, setReleases] = useState<ReleaseDraft[]>([]);
  const [reason, setReason] = useState(""), [preview, setPreview] = useState<{ valid: boolean; origins: PlanningSummary["origins"]; balances: Array<{ purchase_id: string; unallocated: string; unallocated_amount_cap: string }> } | null>(null), [previewBody, setPreviewBody] = useState("");
  const [busy, setBusy] = useState(false), [notice, setNotice] = useState(""); const active = useRef(true), sequence = useRef(0);
  useEffect(() => { active.current = true; return () => { active.current = false; sequence.current++; }; }, []);
  const body = planBody(origins, lots, lines, releases, reason), serialized = JSON.stringify(body);
  const validPreview = preview?.valid === true && previewBody === serialized;
  const changeOrigin = (id: string, patch: Partial<OriginDraft>) => setOrigins((old) => old.map((item) => item.state.id === id ? { ...item, ...patch } : item));
  async function refreshOrigin(recordId: string, add = false) {
    const request = ++sequence.current; setBusy(true); setPreview(null); setNotice("");
    try {
      const next = await enterprise<PlanningSummary>(`${planningPrefix}/summary?anchor=${encodeURIComponent(recordId)}`);
      if (!active.current || request !== sequence.current) return;
      const state = next.origins.find((item) => item.id === recordId); if (!state) throw new Error("服务未返回所选原需求的完整责任和资金依据。");
      if (add) { setOrigins((old) => old.some((item) => item.state.id === state.id) ? old : [...old, { state, retained_amount: state.balance.retained_amount || "0", retained_reason: "", adopt: false }]); setCandidate(null); }
      else setOrigins((old) => old.map((item) => item.state.id === state.id ? { ...item, state } : item));
      setNotice("已重新核验原需求。现有矩阵输入保留，提交前请重新预览。");
    } catch (cause) { if (active.current && request === sequence.current) onError(cause); }
    finally { if (active.current && request === sequence.current) setBusy(false); }
  }
  async function validate() {
    const request = ++sequence.current; setBusy(true); setPreview(null);
    try {
      const result = await enterprise<NonNullable<typeof preview>>(`${planningPrefix}/preview`, { method: "POST", body: JSON.stringify({ ...body, idempotency_key: crypto.randomUUID() }) });
      if (active.current && request === sequence.current) { setPreview(result); setPreviewBody(serialized); }
    } catch (cause) { if (active.current && request === sequence.current) onError(cause); }
    finally { if (active.current && request === sequence.current) setBusy(false); }
  }
  const unavailable = disabled || busy;
  return <details className="planning-form"><summary>编制需求合并、拆分或份额修订方案</summary>
    <p className="ent-note">每条份额保留原需求责任、预算和项目，不新增资金占用。数量与金额直接输入完整十进制，余额和合计由服务核算。已有整单须明确本地覆盖接管；不表示外部订单已取消。</p>
    {notice && <p className="ent-note">{notice}</p>}
    <fieldset disabled={unavailable}>
      <RevenueRecordPicker objectKey="purchase_request" label="加入分配的原采购需求" referenceOnly required={false} value={candidate} refreshToken={facts.record.version} onChange={setCandidate}/>
      <button type="button" className="ent-button" disabled={!candidate || origins.some((item) => item.state.id === candidate.id)} onClick={() => candidate && void refreshOrigin(candidate.id, true)}>加入原需求并核验资金</button>
      <div className="planning-origins">{origins.map((origin) => <article key={origin.state.id}>
        <h4>{origin.state.title}</h4><p>批准 {origin.state.effective.quantity} {origin.state.effective.unit} · {origin.state.effective.budget} {origin.state.effective.currency}</p>
        <p>当前责任：{origin.state.responsibility_current?.name || members.find((member) => (member.user_id || member.id) === origin.state.responsibility_current?.user_id)?.name || "原记录当前责任人"} · 预算 {origin.state.funding.budget_title || origin.state.funding.department || "已核验的原资金预算"}{origin.state.funding.project_title && ` · 项目 ${origin.state.funding.project_title}`}</p>
        <p>已净履约 {origin.state.balance.net_fulfilled} · 开放分配 {origin.state.balance.open_allocated} · 当前可分配 {origin.state.balance.allocatable}</p>
        <PlanningDecimal label={`保留给旧履约的金额：${origin.state.title}`} value={origin.retained_amount} onChange={(value) => changeOrigin(origin.state.id, { retained_amount: value })}/>
        <label>保留额及旧履约处理依据<textarea aria-label={`保留额说明：${origin.state.title}`} value={origin.retained_reason} onChange={(event) => changeOrigin(origin.state.id, { retained_reason: event.target.value })}/></label>
        {origin.state.legacy_order && <div className="ent-warning"><p>旧整单 {origin.state.legacy_order.order_number} · 第 {origin.state.legacy_order.revision} 版 · 待交覆盖 {origin.state.balance.open_legacy_coverage}</p><label className="ent-checkbox"><input type="checkbox" checked={origin.adopt} onChange={(event) => changeOrigin(origin.state.id, { adopt: event.target.checked })}/>明确将当前旧整单的本地待交覆盖转入此方案，保留旧收退货；应用前提交实际转移依据并审批</label></div>}
        <div className="planning-actions"><button type="button" className="ent-button" onClick={() => void refreshOrigin(origin.state.id)}>重新核验此原需求</button><button type="button" className="ent-button" onClick={() => { setOrigins(origins.filter((item) => item.state.id !== origin.state.id)); setLines(lines.filter((line) => line.purchase_id !== origin.state.id)); }}>移出此方案</button></div>
      </article>)}</div>
      <h3>执行批次</h3><p className="ent-muted">仅释放旧份额时，可移除全部新批次；新增份额前先增加执行批次。</p>{lots.map((lot, index) => <div className="planning-picked" key={lot.key}><label>批次 {index + 1} 名称<input required value={lot.title} onChange={(event) => setLots(lots.map((item) => item.key === lot.key ? { ...item, title: event.target.value } : item))}/></label><button type="button" className="ent-button" onClick={() => { setLots(lots.filter((item) => item.key !== lot.key)); setLines(lines.filter((line) => line.lot_key !== lot.key)); }}>移除批次</button></div>)}
      <button type="button" className="ent-button" onClick={() => setLots([...lots, { key: crypto.randomUUID(), title: `执行批次 ${lots.length + 1}` }])}>增加执行批次</button>
      <h3>逐行数量与金额份额</h3><p className="ent-muted">不同物品、单位或币种不混算。选择原需求和批次，分别明确每行数量、金额上限及物品说明。</p>
      <div className="planning-lines">{lines.map((line, index) => <article key={line.key}><h4>份额 {index + 1}</h4>
        <label>原需求<select aria-label={`份额${index + 1}原需求`} required value={line.purchase_id} onChange={(event) => setLines(lines.map((item) => item.key === line.key ? { ...item, purchase_id: event.target.value } : item))}><option value="">选择已核验原需求</option>{origins.map((item) => <option key={item.state.id} value={item.state.id}>{item.state.title} · {item.state.effective.unit} · {item.state.effective.currency}</option>)}</select></label>
        <label>执行批次<select aria-label={`份额${index + 1}执行批次`} value={line.lot_key} onChange={(event) => setLines(lines.map((item) => item.key === line.key ? { ...item, lot_key: event.target.value } : item))}>{lots.map((lot) => <option key={lot.key} value={lot.key}>{lot.title}</option>)}</select></label>
        <label>物品或规格说明<input required aria-label={`份额${index + 1}物品说明`} value={line.item_label} onChange={(event) => setLines(lines.map((item) => item.key === line.key ? { ...item, item_label: event.target.value } : item))}/></label>
        <PlanningDecimal label={`份额${index + 1}数量`} value={line.quantity} onChange={(value) => setLines(lines.map((item) => item.key === line.key ? { ...item, quantity: value } : item))}/>
        <PlanningDecimal label={`份额${index + 1}金额上限`} value={line.amount_cap} onChange={(value) => setLines(lines.map((item) => item.key === line.key ? { ...item, amount_cap: value } : item))}/>
        <button type="button" className="ent-button" onClick={() => setLines(lines.filter((item) => item.key !== line.key))}>移除份额</button>
      </article>)}</div>
      <button type="button" className="ent-button" disabled={!origins.length || !lots.length} onClick={() => setLines([...lines, { key: crypto.randomUUID(), purchase_id: origins[0]?.state.id || "", lot_key: lots[0].key, quantity: "", amount_cap: "", item_label: "" }])}>增加原需求到批次的份额</button>
      <ReleaseEditor facts={facts} origins={origins} releases={releases} setReleases={setReleases}/>
      <label>方案及覆盖处理依据<textarea required aria-label="分配方案依据" value={reason} maxLength={10000} onChange={(event) => setReason(event.target.value)}/></label>
      <button type="button" className="ent-button" disabled={!origins.length || (!lines.length && !releases.length) || !reason.trim()} onClick={() => void validate()}>服务端预览份额与资金守恒</button>
    </fieldset>
    {preview && <div className="ent-note" role="status"><h4>服务端预览已完成</h4>{preview.balances?.map((balance) => { const origin = preview.origins.find((item) => item.id === balance.purchase_id); return <p key={balance.purchase_id}>{origin?.title || "原需求"} · 提议后未分配数量 {balance.unallocated} {origin?.effective.unit} · 未分配金额 {balance.unallocated_amount_cap} {origin?.effective.currency}</p>; })}{!validPreview && <p className="ent-warning">输入已改变，须重新预览；矩阵输入已保留。</p>}</div>}
    <button type="button" className="ent-button primary" disabled={unavailable || !validPreview} onClick={() => onSubmit(body)}>生成分配审批来源</button>
  </details>;
}
function ReleaseEditor({ facts, origins, releases, setReleases }: { facts: PlanningSummary; origins: OriginDraft[]; releases: ReleaseDraft[]; setReleases: (items: ReleaseDraft[]) => void }) {
  const allocations = facts.lots.flatMap((lot) => lot.allocations.map((line) => ({ ...line, lot })) ).filter((line) => origins.some((origin) => origin.state.id === planningOriginId(line)));
  if (!allocations.length) return null;
  return <details><summary>明确释放旧份额或处置已发行的本地覆盖</summary><p className="ent-note">仅释放尚未履约的数量和明确金额；已发行覆盖须选定整份本地订单的关闭处置，并在方案审批前提交实际凭据。</p>{allocations.map((line) => {
    const value = releases.find((item) => item.allocation_id === line.id);
    const update = (patch: Partial<ReleaseDraft>) => setReleases(releases.map((item) => item.allocation_id === line.id ? { ...item, ...patch } : item));
    return <article className="planning-line" key={line.id}><label className="ent-checkbox"><input type="checkbox" checked={!!value} onChange={(event) => setReleases(event.target.checked ? [...releases, { allocation_id: line.id, quantity: "", amount: "" }] : releases.filter((item) => item.allocation_id !== line.id))}/>{line.lot.title} · {line.origin_title || "原需求份额"} · {line.quantity} {line.unit} / {line.amount_cap} {line.currency}</label>{value && <><PlanningDecimal label="本次释放未履约数量" value={value.quantity} onChange={(quantity) => update({ quantity })}/><PlanningDecimal label="本次释放金额上限" value={value.amount} onChange={(amount) => update({ amount })}/><label>关联本地订单关闭处置<select value={value.close_order_id || ""} onChange={(event) => update({ close_order_id: event.target.value })}><option value="">尚未下单，无需关闭订单</option>{line.lot.orders.map((order) => <option key={order.id} value={order.id}>{order.order_number} · 第 {order.revision} 版</option>)}</select></label></>}</article>;
  })}</details>;
}
