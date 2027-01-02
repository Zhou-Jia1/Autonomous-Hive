import { useCallback, useEffect, useRef, useState } from "react";
import type { BusinessRecord, Member, User } from "./api";
import { enterprise, RequestError } from "./api";
import type { BusinessMaterial } from "./revenue-model";
import { fullDomain, fullReadable, localDate } from "./revenue-model";
import type { ProcurementSummary } from "./procurement-model";
import { DomainCommandStatus, makeDomainCommand, useDomainCommand } from "./domain-command";
import { operationsPrefix, operationSourceKinds, operationLabels, operationResultValid } from "./procurement-operations-model";
import type { OperationLedger, OperationsSummary } from "./procurement-operations-model";
import { ProcurementOperationsForm } from "./ProcurementOperationsForm";
import { ProcurementOperationsHistory } from "./ProcurementOperationsHistory";
import { ProcurementReplenishmentForm } from "./ProcurementReplenishmentForm";
import "./procurement-operations.css";

type Props = { record: BusinessRecord; user: User; members: Member[]; installed: boolean;
  onRecordChanged: (record: BusinessRecord) => void; onOpenRecord: (record: BusinessRecord) => void; onAccessLost: () => void };
export function ProcurementOperationsPanel(props: Props) {
  if (props.record.object_key !== "purchase_request" && !operationSourceKinds.has(props.record.object_key)) return null;
  return <OperationsDetail key={`${props.user.tenant_id}:${props.user.user_id}:${props.record.id}`} {...props}/>;
}
function OperationsDetail({ record, user, members, installed, onRecordChanged, onOpenRecord, onAccessLost }: Props) {
  const [source, setSource] = useState<BusinessRecord | null>(null);
  const [purchase, setPurchase] = useState<BusinessRecord | null>(null);
  const [facts, setFacts] = useState<OperationsSummary | null>(null);
  const [legacyFacts, setLegacyFacts] = useState<ProcurementSummary | null>(null);
  const [materials, setMaterials] = useState<BusinessMaterial[]>([]);
  const [loading, setLoading] = useState(false);
  const [reverse, setReverse] = useState<OperationLedger | null>(null);
  const [reverseReason, setReverseReason] = useState("");
  const active = useRef(true), sequence = useRef(0), navigation = useRef(0);
  const callbacks = useRef({ onRecordChanged, onOpenRecord, onAccessLost }); callbacks.current = { onRecordChanged, onOpenRecord, onAccessLost };
  useEffect(() => { active.current = true; return () => { active.current = false; sequence.current++; navigation.current++; }; }, []);
  const load = useCallback(async () => {
    const request = ++sequence.current;
    setLoading(true); setFacts(null); setSource(null); setPurchase(null); setMaterials([]); setLegacyFacts(null); setReverse(null);
    try {
      const [next, summary] = await Promise.all([
        enterprise<BusinessRecord>(`/records/${encodeURIComponent(record.id)}`),
        enterprise<OperationsSummary>(`${operationsPrefix}/summary?record_id=${encodeURIComponent(record.id)}`),
      ]);
      if (!active.current || request !== sequence.current) return;
      if (!fullReadable(next)) { callbacks.current.onAccessLost(); throw new Error("当前来源完整读取权限已变化，已隐藏原页面资料。"); }
      if (summary.totals_visibility !== "full" || !summary.basis_valid || !summary.effective) { setFacts(summary); return; }
      const parent = next.object_key === "purchase_request" ? next : await enterprise<BusinessRecord>(`/records/${encodeURIComponent(summary.purchase_id)}`);
      const [procurement, files] = await Promise.all([
        enterprise<ProcurementSummary>(`/procurement/summary?record_id=${encodeURIComponent(parent.id)}`),
        operationSourceKinds.has(next.object_key) ? enterprise<BusinessMaterial[]>(`/records/${encodeURIComponent(next.id)}/materials`) : Promise.resolve([]),
      ]);
      if (!active.current || request !== sequence.current) return;
      if (!fullReadable(next) || !fullReadable(parent)) throw new Error("完整业务读取权限不足，当前事实保持未知。");
      setSource(next); setPurchase(parent); setFacts(summary); setLegacyFacts(procurement); setMaterials(files.filter((file) => file.bytes > 0));
      if (next.version !== record.version) callbacks.current.onRecordChanged(next);
    } catch (cause) {
      if (active.current && request === sequence.current && cause instanceof RequestError && [401, 403].includes(cause.status)) callbacks.current.onAccessLost();
      throw cause;
    } finally { if (active.current && request === sequence.current) setLoading(false); }
  }, [record.id, record.version]);
  const commandRecordId = record.object_key === "purchase_request" ? record.id : String(record.values.purchase_id || record.id);
  const command = useDomainCommand(user, "procurement-operations", commandRecordId, operationsPrefix, load, (result) => {
    const created = result && typeof result === "object" && "record" in result ? (result as { record: BusinessRecord }).record : null;
    if (created?.id && created.id !== record.id && operationSourceKinds.has(created.object_key)) void open(created.id);
  }, undefined, operationResultValid);
  useEffect(() => {
    if (installed && fullReadable(record)) void load().catch((cause) => { if (active.current) command.setError(cause.message); });
    return () => { sequence.current++; };
  }, [load, installed]);
  async function open(id: string) {
    const request = ++navigation.current;
    try {
      const next = await enterprise<BusinessRecord>(`/records/${encodeURIComponent(id)}`);
      if (active.current && request === navigation.current) callbacks.current.onOpenRecord(next);
    } catch (cause) {
      if (!active.current || request !== navigation.current) return;
      if (cause instanceof RequestError && [401, 403].includes(cause.status)) { setFacts(null); setSource(null); setPurchase(null); setMaterials([]); callbacks.current.onAccessLost(); }
      else command.setError((cause as Error).message);
    }
  }
  function send(action: string, path: string, body: Record<string, unknown>) { return command.execute(makeDomainCommand(operationsPrefix, commandRecordId, action, `${operationsPrefix}${path}`, body)); }
  const disabled = loading || command.busy || !!command.pending || !facts;
  const manage = !!purchase && fullDomain(purchase) && purchase.status === "approved" && !purchase.active_process_id;
  const completed = source && facts && (source.object_key === "purchase_return" ? facts.returns : source.object_key === "purchase_change" ? facts.changes : facts.cost_adjustments).some((entry) => entry.source_id === source.id);
  return <section className="ent-panel procurement-operations-panel" aria-label="采购退货与批准变更">
    <h2>采购退货、补验与批准变更</h2>
    <DomainCommandStatus command={command}/>
    {!installed ? <p className="ent-note">请先安装“采购退货与变更”应用。</p> : !fullReadable(record) ? <p className="ent-note">完整读取权限不足，净数量、承诺与成本未知。</p> : <>
      <button className="ent-button" type="button" disabled={loading || command.busy} onClick={() => void load().catch((cause) => command.setError(cause.message))}>刷新当前事实与权限</button>
      {loading && <p>正在核对当前来源、材料与完整关联权限…</p>}
      {facts?.totals_visibility === "restricted" && <p className="ent-note">完整关联依据不可读取或已失效，净数量、当前承诺、成本和来源详情均保持未知。请核对权限及批准依据后刷新。</p>}
      {source && purchase && facts && <>
        <p>当前采购版本 v{purchase.version} · 当前页面来源版本 v{source.version}</p>
        {source.object_key !== "purchase_request" && <div className="ent-note"><p>{operationLabels[source.object_key]}审批来源 · {operationLabels[source.status] || source.status} · {completed ? "已形成实际事实" : "尚未形成实际事实"}</p><p>批准来源只读。请在上方业务材料区上传实际文件，再发起标准审批；上传文件会更新版本，办理前请刷新。</p><button className="ent-button" type="button" onClick={() => void open(purchase.id)}>返回原采购：{purchase.title}</button></div>}
        {source.status === "approved" && !source.active_process_id && source.object_key !== "purchase_request" && !completed && <OperationSourceAction key={`${source.id}:${source.version}:${purchase.version}`} source={source} purchase={purchase} facts={facts} user={user} materials={materials} disabled={disabled} onSubmit={send} onError={command.setError}/>}
        <ProcurementOperationsHistory summary={facts} purchase={purchase} members={members} disabled={disabled} onOpen={(id) => void open(id)} onReverse={manage ? (entry) => { setReverse(entry); setReverseReason(""); } : undefined}/>
        {reverse && <form className="procurement-operation-confirm" onSubmit={(event) => { event.preventDefault(); if (!reverseReason.trim()) return; void send("adjustment_reverse", `/cost-adjustments/${encodeURIComponent(reverse.id)}/reverse`, { version: facts.project_version, purchase_version: purchase.version, reason: reverseReason.trim() }); }}><fieldset disabled={disabled}><p>撤销贷项 {reverse.id} 将恢复对应有效成本，重新核对预算与项目余额；原成本、原贷项及其资料继续保留。</p><label>成本贷项撤销原因<textarea required aria-label="成本贷项撤销原因" maxLength={2000} value={reverseReason} onChange={(event) => setReverseReason(event.target.value)}/></label><button className="ent-button danger">确认追加贷项撤销事实</button><button className="ent-button" type="button" onClick={() => setReverse(null)}>取消</button></fieldset></form>}
        {source.object_key === "purchase_request" && manage && <>
          <ProcurementOperationsForm key={`${purchase.version}:${facts.effective.change_id}`} purchase={purchase} summary={facts} postings={legacyFacts?.postings || []} members={members} disabled={disabled} onError={command.setError} onSubmit={(action, path, body) => void send(action, path, body)}/>
          <ProcurementReplenishmentForm purchase={purchase} facts={{ ...facts, allocation_managed: facts.allocation_managed || legacyFacts?.allocation_managed, receipt_route_reason: facts.receipt_route_reason || legacyFacts?.receipt_route_reason }} user={user} disabled={disabled} onOpenRecord={(next) => { if (active.current) callbacks.current.onOpenRecord(next); }}/>
        </>}
        {(facts.source_records || []).length > 0 && <details><summary>退货、变更与成本贷项审批来源</summary>{facts.source_records!.map((item) => <p key={item.id}><button className="ent-button" onClick={() => void open(item.id)}>{item.title} · {operationLabels[item.status] || item.status} · v{item.version}</button></p>)}</details>}
        <p className="ent-muted">{facts.boundary}</p><p className="ent-muted">库存未核验；没有自动供应商确认、外部结算、银行付款或专业会计入账。</p>
      </>}
    </>}
  </section>;
}
function OperationSourceAction({ source, purchase, facts, user, materials, disabled, onSubmit, onError }: {
  source: BusinessRecord; purchase: BusinessRecord; facts: OperationsSummary; user: User; materials: BusinessMaterial[]; disabled: boolean;
  onSubmit: (action: string, path: string, body: Record<string, unknown>) => unknown; onError: (message: string) => void;
}) {
  const [material, setMaterial] = useState(""); const [date, setDate] = useState(localDate); const [evidence, setEvidence] = useState("");
  const returning = source.object_key === "purchase_return", changing = source.object_key === "purchase_change";
  const canAct = returning ? source.values.responsible_user_id === user.user_id && fullReadable(source) : fullDomain(source) && fullDomain(purchase);
  if (!canAct) return <p className="ent-note">{returning ? "等待指定确认人本人办理实际退回；管理员不能代签。" : "应用批准来源需要相应领域权限。"}</p>;
  return <div className="procurement-operation-confirm"><h3>{returning ? "本人确认真实实物退回" : changing ? "应用批准的采购变更" : "应用明确成本贷项"}</h3>
    <form onSubmit={(event) => { event.preventDefault(); try {
      if (!changing && (!material || !evidence.trim())) throw new Error("请选择审批前已上传的实际文件并填写本次实际依据。");
      const action = returning ? "return_confirm" : changing ? "change_apply" : "adjustment_apply";
      const path = `/${returning ? "returns" : changing ? "changes" : "cost-adjustments"}/${encodeURIComponent(source.id)}/${returning ? "confirm" : "apply"}`;
      onSubmit(action, path, { version: source.version, purchase_version: purchase.version, ...(!changing ? { material_id: material, evidence: evidence.trim() } : {}), ...(returning ? { returned_date: date } : !changing ? { project_version: facts.project_version } : {}) });
    } catch (cause) { onError((cause as Error).message); } }}><fieldset disabled={disabled}>
      {!changing && <><label>实际依据文件<select required aria-label="实际依据文件" value={material} onChange={(event) => setMaterial(event.target.value)}><option value="">选择本批准来源的真实非空文件</option>{materials.map((file) => <option key={file.id} value={file.id}>{file.name} · {file.bytes} 字节 · {file.sha256.slice(0, 12)}</option>)}</select></label>{materials.length === 0 && <p className="ent-error">没有可用实际文件。须在来源草稿阶段先上传，再经正常审批。</p>}
        {returning && <label>实际退回日期<input required type="date" aria-label="实际退回日期" value={date} onChange={(event) => setDate(event.target.value)}/></label>}
        <label>本次实际办理依据<textarea required aria-label="本次实际办理依据" maxLength={2000} value={evidence} onChange={(event) => setEvidence(event.target.value)}/></label></>}
      <button className="ent-button primary" disabled={!changing && !materials.length}>{returning ? "本人确认已实际退回" : changing ? "应用批准变更并原子更新承诺" : "应用批准成本贷项"}</button>
    </fieldset></form>
  </div>;
}
