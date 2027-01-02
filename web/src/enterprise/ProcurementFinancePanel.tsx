import { useCallback, useEffect, useRef, useState } from "react";
import { enterprise, RequestError } from "./api";
import type { BusinessRecord, FieldDefinition, Member, Schema, User } from "./api";
import { fullDomain, fullReadable } from "./revenue-model";
import type { BusinessMaterial } from "./revenue-model";
import { DomainCommandStatus, makeDomainCommand, useDomainCommand } from "./domain-command";
import { financeEnvelope, financeLabel, financeMoney, financePrefix, financeResultValid, financeSources, normalizeInvoiceOptions } from "./procurement-finance-model";
import type { FinanceItem, FinanceOptions } from "./procurement-finance-model";
import { ProcurementFinanceProfiles } from "./ProcurementFinanceProfiles";
import { ProcurementInvoiceForm } from "./ProcurementInvoiceForm";
import { ProcurementInvoiceMatching } from "./ProcurementInvoiceMatching";
import { ProcurementPaymentForms } from "./ProcurementPaymentForms";
import { ProcurementFinanceCorrections } from "./ProcurementFinanceCorrections";
import { ProcurementEconomicForm } from "./ProcurementEconomicForm";
import { ProcurementAdvanceForms } from "./ProcurementAdvanceForms";
import { ProcurementAdvanceHistory } from "./ProcurementAdvanceHistory";
import { ProcurementPurposeCorrections } from "./ProcurementPurposeCorrections";
import { FinanceValues } from "./ProcurementFinanceSourceValue";
import "./procurement-finance.css";
import { createAccessReadGuard } from "./enterprise-refresh";

interface Props { record: BusinessRecord; user: User; members: Member[]; schemas: Schema[]; installed: boolean; onOpenRecord: (record: BusinessRecord) => void; onRecordChanged: (record: BusinessRecord) => void; onAccessLost: () => void }
export function ProcurementFinancePanel(props: Props) {
  if (!financeSources.has(props.record.object_key) && !["supplier", "purchase_request", "purchase_receipt", "expense"].includes(props.record.object_key)) return null;
  return <Detail key={`${props.user.tenant_id}:${props.user.user_id}:${props.record.id}`} {...props}/>;
}
function Detail({ record, user, members, schemas, installed, onOpenRecord, onRecordChanged, onAccessLost }: Props) {
  const [facts, setFacts] = useState<FinanceOptions | null>(null), [files, setFiles] = useState<BusinessMaterial[]>([]), [loading, setLoading] = useState(false);
  const active = useRef(true), sequence = useRef(0), navigation = useRef(0), callbacks = useRef({ onOpenRecord, onRecordChanged, onAccessLost }); callbacks.current = { onOpenRecord, onRecordChanged, onAccessLost };
  useEffect(() => { active.current = true; return () => { active.current = false; sequence.current++; navigation.current++; }; }, []);
  function clear() { setFacts(null); setFiles([]); }
  const load = useCallback(async () => {
    const request = ++sequence.current; setLoading(true); clear();
    const access=createAccessReadGuard(()=>active.current&&request===sequence.current,()=>{sequence.current++;clear();callbacks.current.onAccessLost();});
    try {
      const query = `?anchor=${encodeURIComponent(record.id)}`;
      const result = await Promise.allSettled([enterprise<FinanceOptions>(`${financePrefix}/summary${query}`), enterprise<FinanceOptions>(`${financePrefix}/invoice-options${query}`), enterprise<FinanceOptions>(`${financePrefix}/payment-options${query}`), enterprise<FinanceOptions>(`${financePrefix}/economic-options${query}`)].map(read=>access.watch(read)));
      if (!active.current || request !== sequence.current) return;
      const rejected = result.find((item): item is PromiseRejectedResult => item.status === "rejected");
      if (rejected) throw rejected.reason;
      const [summary, invoices, payments, economic] = result.map((item) => (item as PromiseFulfilledResult<FinanceOptions>).value);
      if (!summary.record || summary.record.id!==record.id || !fullReadable(summary.record) || summary.visibility === "restricted") throw new RequestError("财务依据当前不能完整读取，旧内容已隐藏。", 403);
      if (summary.record.version < record.version) throw new Error("读取到的财务来源版本已过期，请重新核验当前批准状态。");
      const next = normalizeInvoiceOptions({ ...invoices, ...payments, ...economic, ...summary,
        invoices: invoices.invoices, orders: invoices.orders, receipts: invoices.receipts,
        costs: [...new Map([...(invoices.costs || []), ...(economic.costs || [])].map((item) => [item.id, item])).values()],
        coverages: economic.coverages, coverage_releases: economic.coverage_releases, adjustments: economic.adjustments,
        origin_versions: invoices.origin_versions, buyers: payments.buyers || invoices.buyers, supplier_profiles: payments.supplier_profiles || invoices.supplier_profiles,
        actions: { ...invoices.actions, ...payments.actions, ...economic.actions, ...summary.actions },
        action_reasons: { ...invoices.action_reasons, ...payments.action_reasons, ...economic.action_reasons, ...summary.action_reasons } });
      const materials = financeSources.has(record.object_key) ? await enterprise<BusinessMaterial[]>(`/records/${encodeURIComponent(record.id)}/materials`) : [];
      if (!active.current || request !== sequence.current) return;
      setFacts(next); setFiles(materials.filter((file) => file.bytes > 0));
      if (next.record.version > record.version) callbacks.current.onRecordChanged(next.record);
    } catch (cause) { if (active.current && request === sequence.current) { clear(); if (cause instanceof RequestError && [401, 403].includes(cause.status)) callbacks.current.onAccessLost(); } throw cause; }
    finally { if (active.current && request === sequence.current) setLoading(false); }
  }, [record.id, record.version]);
  async function open(id: string) { const request = ++navigation.current; try { const next = await enterprise<BusinessRecord>(`/records/${encodeURIComponent(id)}`); if (active.current && request === navigation.current) callbacks.current.onOpenRecord(next); } catch (cause) { error(cause); } }
  const command = useDomainCommand(user, "procurement-settlement", record.id, financePrefix, load, (value) => { const result = value as { record?: BusinessRecord; id?: string; object_key?: string }; const next = result.record || (result.object_key ? result as BusinessRecord : undefined); if (next?.id && next.id !== record.id) void open(next.id); }, undefined, financeResultValid, () => { sequence.current++; navigation.current++; clear(); callbacks.current.onAccessLost(); });
  useEffect(() => { if (installed && fullReadable(record)) void load().catch((cause) => { if (active.current) command.setError(cause.message); }); return () => { sequence.current++; }; }, [load, installed]);
  function error(cause: unknown) { if (!active.current) return; if (cause instanceof RequestError && [401, 403].includes(cause.status)) { sequence.current++; navigation.current++; clear(); callbacks.current.onAccessLost(); } else command.setError((cause as Error).message); }
  const send = (action: string, path: string, body: Record<string, unknown>) => { try { void command.execute(makeDomainCommand(financePrefix, record.id, action, `${financePrefix}${path}`, body)); } catch (cause) { error(cause); } };
  const disabled = loading || command.busy || !!command.pending, fields = (key: string): FieldDefinition[] => schemas.find((item) => item.key === key)?.fields || [];
  return <section className="ent-panel procurement-finance-panel" aria-label="采购发票应付与结算"><h2>采购发票、应付与结算</h2><DomainCommandStatus command={command}/>
    {!installed ? <p className="ent-note">安装“采购发票与结算”应用后，可从真实订单和验收继续办理。</p> : !fullReadable(record) ? <p>完整读取权限不足，财务事实保持隐藏。</p> : <><p className="ent-note">发票登记、应付、申请、人工付款来源、本地匹配及外部账务分别核对。原预算与项目责任保留，人工凭据不代表银行或财务系统最终成功。</p><button className="ent-button" type="button" disabled={disabled} onClick={() => void load().catch(error)}>重新核验财务依据、余额与权限</button>{loading && <p>正在核对真实来源与原始引用权限…</p>}
      {facts && <>{Object.entries(facts.action_reasons || {}).filter(([, reason]) => !!reason).map(([action, reason]) => <p className="ent-warning" key={action}>{reason}</p>)}
        {facts.financial_floor && <details className="finance-form" open><summary>原资金范围的独立金融下限</summary><p className="ent-note">每个原采购与份额分别核对 C + D + A − X = F。这里的债务不会因付款下降，付款和供应商信用另列；经济重叠只采用明确批准的覆盖。</p><FinanceValues value={facts.financial_floor}/></details>}
        <FinanceApply record={facts.record} facts={facts} files={files} disabled={disabled} send={send}/>
        <ProcurementFinanceProfiles record={facts.record} facts={facts} user={user} members={members} fields={fields} disabled={disabled} send={send} onError={error}/>
        {facts.actions.invoice_create && <ProcurementInvoiceForm record={facts.record} facts={facts} fields={fields("purchase_invoice_source")} disabled={disabled} onSubmit={(body) => send("invoice_create", "/invoices", body)}/>}
        {record.object_key === "purchase_invoice_source" && facts.actions.invoice_match_create && <ProcurementInvoiceMatching facts={{ ...facts, invoices: facts.invoices?.filter((item) => item.source_id === record.id) }} fields={fields("purchase_invoice_match_source")} disabled={disabled} onError={error} onSubmit={(body) => send("invoice_match_create", "/invoice-matches", body)}/>}
        <ProcurementPaymentForms record={facts.record} facts={facts} fields={fields} disabled={disabled} send={send}/>
        <ProcurementAdvanceForms record={facts.record} facts={facts} fields={fields} disabled={disabled} send={send} onError={error}/>
        {facts.actions.economic_transition_create && <ProcurementEconomicForm record={facts.record} facts={facts} fields={fields("purchase_economic_coverage_source")} disabled={disabled} send={send} onError={error}/>}
        <ProcurementFinanceCorrections record={facts.record} facts={facts} user={user} members={members} fields={fields} disabled={disabled} reload={load} send={send} onError={error}/>
        {fields("purchase_purpose_correction_source").length ? <ProcurementPurposeCorrections record={facts.record} facts={facts} user={user} fields={fields("purchase_purpose_correction_source")} files={files} disabled={disabled} reload={load} onError={error} openSource={(id)=>void open(id)}/> : <p className="ent-note">安装“付款用途更正与额度恢复”应用后，可预览专用的原申请保留恢复与预付逆核转。</p>}
        <FinanceHistory facts={facts} disabled={disabled} open={(id) => void open(id)}/>
      </>}
    </>}
  </section>;
}
export function financeApplyAction(record: BusinessRecord): { action: string; path: string; title: string } | null {
  const data = financeEnvelope(record.values.finance_data)?.data || {};
  const types: Record<string, [string, string, string]> = {
    buyer_finance_profile: ["buyer_apply", "buyer-profiles", "激活已批准买方主体"], supplier_finance_profile: ["supplier_profile_apply", "supplier-profiles", "激活已批准供应商财务档案"], supplier_account_change: ["account_apply", "accounts", "激活独立复核的收款账户"], purchase_economic_coverage_source: ["economic_transition_apply", "economic-transitions", "同步应用批准成本及经济覆盖更正"],
    purchase_invoice_source: ["invoice_register", "invoices", "登记已批准发票原件"], purchase_invoice_match_source: ["invoice_match_apply", "invoice-matches", "应用批准核对并确认本地应付"], purchase_legacy_receipt_link: ["legacy_link_apply", "legacy-links", "应用明确的历史验收订单关联"], order_invoice_capacity_change_source: ["capacity_apply", "invoice-capacities", "应用批准的稳定订单容量更正"],
    payable_payment_plan_source: ["schedule_apply", "schedules", "激活批准到期安排"], purchase_payment_request_source: ["payment_request_apply", "payment-requests", "保留本次批准付款申请余额"], purchase_payment_evidence_source: ["manual_payment_apply", "manual-payments", "登记实际人工付款来源"], purchase_settlement_match_source: [data.operation === "advance_transfer" ? "advance_transfer_apply" : "settlement_apply", data.operation === "advance_transfer" ? "advance-transfers" : "settlements", "应用明确的本地结算分配"], payment_identity_correction_source: ["payment_correction_apply", "corrections", "应用批准同笔付款身份纠正"], purchase_advance_source: ["advance_apply", "advances", "保留有实际条款的预付义务"],
    purchase_purpose_correction_source: ["purpose_correction_apply", "purpose-corrections", "应用已批准的完整用途更正"],
  };
  let entry = types[record.object_key];
  if (record.object_key === "purchase_settlement_correction_source") entry = data.type === "invoice_match_correction" ? ["invoice_correction_apply", "invoice-corrections", "应用批准发票匹配更正"] : data.state ? ["execution_observation_apply", "execution-observations", "保存批准执行观察，保留实际边界"] : ["payment_correction_apply", "corrections", "应用批准本地付款纠正"];
  if (!entry) return null;
  return { action: entry[0], path: `/${entry[1]}/${encodeURIComponent(record.id)}/${entry[0] === "invoice_register" ? "register" : "apply"}`, title: entry[2] };
}
function FinanceApply({ record, facts, files, disabled, send }: { record: BusinessRecord; facts: FinanceOptions; files: BusinessMaterial[]; disabled: boolean; send: (action: string, path: string, body: Record<string, unknown>) => void }) {
  const [material, setMaterial] = useState(""); const action = financeApplyAction(record);
  // Purpose corrections keep their dedicated status and replay route in the purpose panel.
  if (record.object_key === "purchase_purpose_correction_source") return null;
  if (!action || facts.actions[action.action] !== true || !fullDomain(record)) return null;
  return <form className="finance-form" onSubmit={(event) => { event.preventDefault(); if (!material) return; const body: Record<string, unknown> = { version: record.version, material_id: material }; if (action.action === "invoice_match_apply") { const request = financeEnvelope(record.values.finance_data)?.data.request as { origin_versions?: Record<string, number> } | undefined; const keys = Object.keys(request?.origin_versions || {}); if (!keys.length || keys.some((id) => !facts.origin_versions?.[id])) return; body.origin_versions = Object.fromEntries(keys.map((id) => [id, facts.origin_versions![id]])); } send(action.action, action.path, body); }}><h3>{action.title}</h3><fieldset disabled={disabled}><label>本来源标准审批前的真实非空原件<select required aria-label="财务来源实际批准原件" value={material} onChange={(event) => setMaterial(event.target.value)}><option value="">选择已上传并核验的实际文件</option>{files.map((file) => <option key={file.id} value={file.id}>{file.name} · {file.bytes} 字节</option>)}</select></label><p className="ent-note">服务会重新核对真实审批、原件、引用权限、当前版本及各端余额；不会把本地应用改称外部支付成功。</p><button className="ent-button primary">{action.title}</button></fieldset></form>;
}
function FinanceHistory({ facts, disabled, open }: { facts: FinanceOptions; disabled: boolean; open: (id: string) => void }) {
  const sections: Array<[string, FinanceItem[]]> = [["已登记发票", facts.invoices || []], ["本地应付与独立余额", facts.payables || []], ["批准付款申请", facts.requests || []], ["实际付款来源与本地分配", facts.payments || []], ["预付款义务与原始来源", facts.advances || []]];
  return <div>{sections.map(([label, items]) => <details className="finance-form" key={label} open={label === "本地应付与独立余额"}><summary>{label} · {items.length}</summary>{!items.length ? <p className="ent-muted">当前没有可完整读取的对应事实。</p> : items.map((item, index) => <article className="finance-line" key={item.id}><h4>{financeLabel(item)} · {index + 1}</h4>{label === "本地应付与独立余额" ? <><div className="finance-totals">{[["本地债务", item.debt_amount], ["本地结算", item.settled_amount], ["待匹配", item.open_amount], ["供应商信用", item.credit_amount], ["付款保留", item.reserved_amount], ["可申请", item.available_to_request]].map(([name, amount]) => <article key={String(name)}>{String(name)}<strong>{financeMoney(amount)} {item.currency}</strong></article>)}</div>{item.aging == null ? <p className="ent-note">账龄未确定：尚无明确分期或实际结算归属，不用当前余额猜历史账龄。</p> : <FinanceValues value={item.aging}/>}</> : label === "预付款义务与原始来源" ? <ProcurementAdvanceHistory item={item} disabled={disabled} openSource={open}/> : <FinanceValues value={item}/>}<p className="ent-muted">外部银行结果和来源账务状态须由实际连接回执核对；当前本地事实不代替外部成功。</p>{item.source_id && <button type="button" className="ent-button" disabled={disabled} onClick={() => open(item.source_id!)}>查看实际原件、审批与来源</button>}</article>)}</details>)}</div>;
}
