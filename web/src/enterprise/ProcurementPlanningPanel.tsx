import { useCallback, useEffect, useRef, useState } from "react";
import type { BusinessRecord, FieldDefinition, Member, User } from "./api";
import { enterprise, RequestError } from "./api";
import { fullDomain, fullReadable, localDate } from "./revenue-model";
import type { BusinessMaterial } from "./revenue-model";
import { DomainCommandStatus, makeDomainCommand, useDomainCommand } from "./domain-command";
import { originVersions, planningPrefix, planningResultValid, planningSources } from "./procurement-planning-model";
import type { PlanningSummary } from "./procurement-planning-model";
import { ProcurementAllocationForm } from "./ProcurementAllocationForm";
import { ProcurementPlanningHistory } from "./ProcurementPlanningHistory";
import { ProcurementLotWorkbench } from "./ProcurementLotWorkbench";
import "./procurement-planning.css";

interface Props { record: BusinessRecord; user: User; members: Member[]; installed: boolean; receiptFields: FieldDefinition[]; onOpenRecord: (record: BusinessRecord) => void; onRecordChanged: (record: BusinessRecord) => void; onAccessLost: () => void }
export function ProcurementPlanningPanel(props: Props) {
  if (!["purchase_request", "purchase_receipt"].includes(props.record.object_key) && !planningSources.has(props.record.object_key)) return null;
  return <PlanningDetail key={`${props.user.tenant_id}:${props.user.user_id}:${props.record.id}`} {...props}/>;
}
function PlanningDetail({ record, user, members, installed, receiptFields, onOpenRecord, onRecordChanged, onAccessLost }: Props) {
  const [facts, setFacts] = useState<PlanningSummary | null>(null), [files, setFiles] = useState<BusinessMaterial[]>([]), [loading, setLoading] = useState(false);
  const active = useRef(true), sequence = useRef(0), navigation = useRef(0), callbacks = useRef({ onOpenRecord, onRecordChanged, onAccessLost }); callbacks.current = { onOpenRecord, onRecordChanged, onAccessLost };
  useEffect(() => { active.current = true; return () => { active.current = false; sequence.current++; navigation.current++; }; }, []);
  const clear = () => { setFacts(null); setFiles([]); };
  const load = useCallback(async () => {
    const current = ++sequence.current; setLoading(true); clear();
    try {
      const next = await enterprise<PlanningSummary>(`${planningPrefix}/summary?anchor=${encodeURIComponent(record.id)}`);
      if (!active.current || current !== sequence.current) return;
      if (!next.record || !fullReadable(next.record) || next.visibility === "restricted") { callbacks.current.onAccessLost(); throw new Error("当前无法完整读取原需求、份额与资金，旧内容已隐藏。"); }
      const materials = planningSources.has(next.record.object_key) ? await enterprise<BusinessMaterial[]>(`/records/${encodeURIComponent(next.record.id)}/materials`) : [];
      if (!active.current || current !== sequence.current) return;
      setFacts({ ...next, origins: next.origins.map((origin) => ({ ...origin,
        responsibility_at_apply: origin.responsibility_at_apply ? { ...origin.responsibility_at_apply, name: origin.responsibility_at_apply.name || members.find((member) => (member.user_id || member.id) === origin.responsibility_at_apply?.user_id)?.name } : undefined,
        responsibility_current: origin.responsibility_current ? { ...origin.responsibility_current, name: origin.responsibility_current.name || members.find((member) => (member.user_id || member.id) === origin.responsibility_current?.user_id)?.name } : undefined,
      })) }); setFiles(materials.filter((item) => item.bytes > 0));
      if (next.record.id === record.id && next.record.version !== record.version) callbacks.current.onRecordChanged(next.record);
    } catch (cause) { if (active.current && current === sequence.current) { clear(); if (cause instanceof RequestError && [401, 403].includes(cause.status)) callbacks.current.onAccessLost(); } throw cause; }
    finally { if (active.current && current === sequence.current) setLoading(false); }
  }, [record.id, record.version]);
  const command = useDomainCommand(user, "procurement-planning", record.id, planningPrefix, load, (value) => { const result = value as { record?: BusinessRecord }; if (result.record?.id && result.record.id !== record.id) void open(result.record.id); }, undefined, planningResultValid);
  useEffect(() => { if (installed && fullReadable(record)) void load().catch((cause) => { if (active.current) command.setError(cause.message); }); return () => { sequence.current++; }; }, [load, installed]);
  function error(cause: unknown) { if (cause instanceof RequestError && [401, 403].includes(cause.status)) { clear(); callbacks.current.onAccessLost(); } else command.setError((cause as Error).message); }
  async function open(id: string) { const current = ++navigation.current; try { const next = await enterprise<BusinessRecord>(`/records/${encodeURIComponent(id)}`); if (active.current && current === navigation.current) callbacks.current.onOpenRecord(next); } catch (cause) { if (active.current && current === navigation.current) error(cause); } }
  const disabled = loading || command.busy || !!command.pending;
  const send = (action: string, path: string, body: Record<string, unknown>) => command.execute(makeDomainCommand(planningPrefix, record.id, action, `${planningPrefix}${path}`, body));
  return <section className="ent-panel procurement-planning-panel" aria-label="采购需求合并拆分与批次履约"><h2>需求合并、拆分与批次履约</h2><DomainCommandStatus command={command}/>
    {!installed ? <p className="ent-note">安装“采购需求分配与批次履约”应用后，可按原责任和预算合并或拆分执行。</p> : !fullReadable(record) ? <p className="ent-note">完整读取权限不足，原需求与分配事实保持隐藏。</p> : <>
      <button type="button" className="ent-button" disabled={disabled} onClick={() => void load().catch(error)}>重新核验原需求、份额与权限</button>{loading && <p>正在核对原需求与批次执行事实…</p>}
      {facts && <><ProcurementPlanningHistory facts={facts} onOpen={(id) => void open(id)} disabled={disabled}/>{Object.values(facts.action_reasons || {}).map((reason, index) => <p className="ent-warning" key={index}>{reason}</p>)}
        {facts.record.object_key === "purchase_request" && facts.actions.plan_create && <ProcurementAllocationForm facts={facts} members={members} disabled={disabled} onSubmit={(body) => void send("plan_create", "/plans", body)} onError={error}/>}
        {facts.record.object_key === "procurement_allocation_plan" && facts.actions.plan_apply && fullDomain(facts.record) && <ApplyPlanForm facts={facts} files={files} disabled={disabled} onSubmit={(body) => void send("plan_apply", `/plans/${encodeURIComponent(facts.record.id)}/apply`, body)}/>}
        {facts.record.object_key === "procurement_lot_order_source" && facts.record.status === "approved" && fullDomain(facts.record) && facts.actions.lot_order_issue === true && <IssueLotOrderForm facts={facts} files={files} disabled={disabled} onSubmit={(body) => void send("lot_order_issue", `/lot-orders/${encodeURIComponent(facts.record.id)}/issue`, body)}/>}
        <div className="planning-lots">{facts.lots.map((lot) => <ProcurementLotWorkbench key={lot.id} lot={lot} facts={facts} user={user} disabled={loading} reload={load} onOpen={(id) => void open(id)} onError={error} receiptFields={receiptFields}/>)}</div>
        <p className="ent-muted">{facts.boundary}</p>
      </>}
    </>}
  </section>;
}
function ApplyPlanForm({ facts, files, disabled, onSubmit }: { facts: PlanningSummary; files: BusinessMaterial[]; disabled: boolean; onSubmit: (body: Record<string, unknown>) => void }) {
  const [material, setMaterial] = useState("");
  return <form className="planning-form" onSubmit={(event) => { event.preventDefault(); onSubmit({ version: facts.record.version, origin_versions: originVersions(facts), ...(material ? { material_id: material } : {}) }); }}><h3>应用已批准份额方案</h3><fieldset disabled={disabled}><p>按所有原需求当前版本核对后一起发布分配；旧整单接管或已发覆盖关闭须使用本方案审批前的实际处置原件。</p><label>接管或关闭覆盖的实际依据<select aria-label="份额方案处置原件" value={material} onChange={(event) => setMaterial(event.target.value)}><option value="">无旧覆盖处置；纯新增分配可不选文件</option>{files.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.bytes} 字节</option>)}</select></label><button className="ent-button primary">应用批准分配并保留原资金归属</button></fieldset></form>;
}
function IssueLotOrderForm({ facts, files, disabled, onSubmit }: { facts: PlanningSummary; files: BusinessMaterial[]; disabled: boolean; onSubmit: (body: Record<string, unknown>) => void }) {
  let previousId = "";
  let purchaseIds: string[] = [];
  try { const data = JSON.parse(String(facts.record.values.order_data || "{}")) as { previous_issue_id?: string; origin_ids?: string[]; lines?: Array<{ purchase_id: string }> }; previousId = data.previous_issue_id || ""; purchaseIds = data.origin_ids || data.lines?.map((line) => line.purchase_id) || []; } catch { /* Server action gate independently validates the fixed source. */ }
  const previous = facts.lots.flatMap((lot) => lot.orders).find((order) => order.id === previousId);
  const [number, setNumber] = useState(previous?.order_number || ""), [date, setDate] = useState(localDate), [material, setMaterial] = useState("");
  return <form className="planning-form" onSubmit={(event) => { event.preventDefault(); if (!number.trim() || !material || !purchaseIds.length) return; onSubmit({ version: facts.record.version, origin_versions: originVersions(facts, purchaseIds), order_number: number.trim(), issue_date: date, material_id: material }); }}><h3>发行批准的多行批次订单</h3><fieldset disabled={disabled}><label>批次正式订单编号<input required aria-label="批次正式订单编号" value={number} readOnly={!!previous} maxLength={200} onChange={(event) => setNumber(event.target.value)}/></label><label>实际发行日期<input required type="date" aria-label="批次订单发行日期" value={date} onChange={(event) => setDate(event.target.value)}/></label><label>本版已批准实际订单原件<select required aria-label="批次订单发行原件" value={material} onChange={(event) => setMaterial(event.target.value)}><option value="">选择本来源审批前上传的非空实际文件</option>{files.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.bytes} 字节</option>)}</select></label><p className="ent-muted">本地发行不代表供应商收到、外部系统发送或银行付款，各原需求资金归属不改变。</p><button className="ent-button primary" disabled={!purchaseIds.length}>发行本地多行采购订单</button></fieldset></form>;
}
