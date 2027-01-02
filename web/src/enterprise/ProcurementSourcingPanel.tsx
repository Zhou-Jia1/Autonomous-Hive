import { useCallback, useEffect, useRef, useState } from "react";
import type { BusinessRecord, User } from "./api";
import { enterprise, RequestError } from "./api";
import type { BusinessMaterial } from "./revenue-model";
import { fullReadable, fullDomain, localDate } from "./revenue-model";
import { permitted } from "./permission-model";
import { DomainCommandStatus, makeDomainCommand, useDomainCommand } from "./domain-command";
import { sourcingPrefix, sourcingSourceKinds, sourcingResultValid } from "./procurement-sourcing-model";
import type { SourcingSummary } from "./procurement-sourcing-model";
import { ProcurementSourcingHistory } from "./ProcurementSourcingHistory";
import { ProcurementSourcingForm } from "./ProcurementSourcingForm";
import "./procurement-sourcing.css";

type Props = { record: BusinessRecord; user: User; installed: boolean; onOpenRecord: (record: BusinessRecord) => void; onRecordChanged: (record: BusinessRecord) => void; onAccessLost: () => void };
export function ProcurementSourcingPanel(props: Props) {
  if (props.record.object_key !== "purchase_request" && !sourcingSourceKinds.has(props.record.object_key)) return null;
  return <SourcingDetail key={`${props.user.tenant_id}:${props.user.user_id}:${props.record.id}`} {...props}/>;
}
function SourcingDetail({ record, user, installed, onOpenRecord, onRecordChanged, onAccessLost }: Props) {
  const [source, setSource] = useState<BusinessRecord | null>(null), [facts, setFacts] = useState<SourcingSummary | null>(null);
  const [files, setFiles] = useState<BusinessMaterial[]>([]), [loading, setLoading] = useState(false), [quoteBusy, setQuoteBusy] = useState(false);
  const [quoteMaterial, setQuoteMaterial] = useState(""), [loadNotice, setLoadNotice] = useState("");
  const active = useRef(true), sequence = useRef(0), navigation = useRef(0);
  const callbacks = useRef({ onOpenRecord, onRecordChanged, onAccessLost }); callbacks.current = { onOpenRecord, onRecordChanged, onAccessLost };
  useEffect(() => { active.current = true; return () => { active.current = false; sequence.current++; navigation.current++; }; }, []);
  function clear() { setFacts(null); setSource(null); setFiles([]); setQuoteMaterial(""); }
  const load = useCallback(async () => {
    const request = ++sequence.current; setLoading(true); clear(); setLoadNotice("");
    try {
      const next = await enterprise<BusinessRecord>(`/records/${encodeURIComponent(record.id)}`);
      if (!active.current || request !== sequence.current) return;
      if (!fullReadable(next)) { callbacks.current.onAccessLost(); throw new Error("当前记录完整读取权限已变化，原页面资料已隐藏。"); }
      const materials = sourcingSourceKinds.has(next.object_key) ? await enterprise<BusinessMaterial[]>(`/records/${encodeURIComponent(next.id)}/materials`) : [];
      if (!active.current || request !== sequence.current) return;
      setSource(next); setFiles(materials.filter((file) => file.bytes > 0)); setQuoteMaterial(String(next.values.material_id || ""));
      try {
        const summary = await enterprise<SourcingSummary>(`${sourcingPrefix}/summary?record_id=${encodeURIComponent(record.id)}`);
        if (!active.current || request !== sequence.current) return;
        setFacts(summary);
      } catch (cause) {
        if (cause instanceof RequestError && [401, 403].includes(cause.status)) throw cause;
        if (next.object_key !== "supplier_quote") throw cause;
        if (active.current && request === sequence.current) setLoadNotice((cause as Error).message);
      }
      if (active.current && request === sequence.current && next.version !== record.version) callbacks.current.onRecordChanged(next);
    } catch (cause) {
      if (active.current && request === sequence.current) { clear(); if (cause instanceof RequestError && [401, 403].includes(cause.status)) callbacks.current.onAccessLost(); }
      throw cause;
    } finally { if (active.current && request === sequence.current) setLoading(false); }
  }, [record.id, record.version]);
  const anchor = record.object_key === "purchase_request" ? record.id : String(record.values.purchase_id || record.id);
  const command = useDomainCommand(user, "procurement-sourcing", anchor, sourcingPrefix, load, (result) => {
    const value = result as { record?: BusinessRecord; object_key?: string; id?: string } | null;
    const next = value?.record || (value?.object_key ? value as BusinessRecord : null);
    if (next?.object_key === "purchase_order_source" && next.id !== record.id) void open(next.id);
  }, undefined, sourcingResultValid);
  useEffect(() => { if (installed && fullReadable(record)) void load().catch((cause) => { if (active.current) command.setError(cause.message); }); return () => { sequence.current++; }; }, [load, installed]);
  function error(cause: unknown) { if (cause instanceof RequestError && [401, 403].includes(cause.status)) { clear(); callbacks.current.onAccessLost(); } else command.setError((cause as Error).message); }
  async function open(id: string) {
    const request = ++navigation.current;
    try { const next = await enterprise<BusinessRecord>(`/records/${encodeURIComponent(id)}`); if (active.current && request === navigation.current) callbacks.current.onOpenRecord(next); }
    catch (cause) { if (active.current && request === navigation.current) error(cause); }
  }
  async function bindQuote() {
    if (!source || !quoteMaterial) return; setQuoteBusy(true);
    try {
      const next = await enterprise<BusinessRecord>(`/records/${encodeURIComponent(source.id)}`, { method: "PATCH", body: JSON.stringify({ version: source.version, values: { ...source.values, material_id: quoteMaterial } }) });
      if (active.current) callbacks.current.onRecordChanged(next);
    } catch (cause) { if (active.current) error(cause); } finally { if (active.current) setQuoteBusy(false); }
  }
  const disabled = loading || command.busy || !!command.pending || quoteBusy;
  function send(action: string, path: string, body: Record<string, unknown>) { return command.execute(makeDomainCommand(sourcingPrefix, anchor, action, `${sourcingPrefix}${path}`, body)); }
  return <section className="ent-panel procurement-sourcing-panel" aria-label="采购询比价与正式订单"><h2>供应商询比价与采购订单</h2><DomainCommandStatus command={command}/>
    {!installed ? <p className="ent-note">请先安装“采购询比价与正式订单”应用。</p> : !fullReadable(record) ? <p className="ent-note">完整读取权限不足，报价和订单依据保持未知。</p> : <>
      <button className="ent-button" type="button" disabled={disabled} onClick={() => void load().catch(error)}>刷新报价、订单及权限</button>
      {loading && <p>正在核对报价、原件与批准采购口径…</p>}{loadNotice && <p className="ent-note">{loadNotice}</p>}
      {source?.object_key === "supplier_quote" && <><p className="ent-note">报价草稿建档后，先上传实际供应商报价文件，选择该原件并保存，再发起标准审批。批准报价才进入正式比选。批次数量报价请从执行批次核验；整需求比选仅接受整需求数量。</p>
        {["draft", "rejected"].includes(source.status) && !source.active_process_id && permitted(source, "update") && (!source.access || source.access.writable_fields.includes("material_id")) && <div className="sourcing-form"><label>本报价实际原件<select aria-label="本报价实际原件" value={quoteMaterial} onChange={(event) => setQuoteMaterial(event.target.value)} disabled={disabled}><option value="">选择本报价已上传的非空文件</option>{files.map((file) => <option key={file.id} value={file.id}>{file.name} · {file.bytes} 字节 · {file.sha256.slice(0, 12)}</option>)}</select></label><button className="ent-button" type="button" disabled={disabled || !quoteMaterial || quoteMaterial === source.values.material_id} onClick={() => void bindQuote()}>保存选定的报价原件</button></div>}
        <button className="ent-button" type="button" disabled={disabled} onClick={() => void open(String(source.values.purchase_id))}>前往关联采购进行比选</button>
      </>}
      {facts && source && <>
        <ProcurementSourcingHistory facts={facts} onOpen={(id) => void open(id)} disabled={disabled}/>
        {Object.entries(facts.action_reasons || {}).map(([action, reason]) => <p className="ent-warning" key={action}>{action === "issue" ? "暂不能发行订单" : "当前操作受阻"}：{reason}</p>)}
        {source.object_key !== "purchase_request" && <button className="ent-button" type="button" disabled={disabled} onClick={() => void open(facts.purchase.id)}>返回原采购：{facts.purchase.title}</button>}
        {source.object_key === "purchase_request" && facts.actions.create_order && <ProcurementSourcingForm key={`${facts.purchase.version}:${facts.current_order?.id || "initial"}`} facts={facts} disabled={disabled} onSubmit={(body) => void send("order_create", "/orders", body)} onOpen={(id) => void open(id)} onError={error}/>}
        {source.object_key === "purchase_order_source" && <><p className="ent-note">本来源的比选内容已固定。上传订单依据后发起标准审批；批准后办理发行。同一采购各版沿用原订单编号。</p>
          {source.status === "approved" && !source.active_process_id && fullDomain(source) && fullDomain(facts.purchase) && <OrderActions key={`${source.id}:${source.version}:${facts.purchase.version}`} source={source} facts={facts} files={files} disabled={disabled} onSubmit={send}/>}
        </>}
        <p className="ent-muted">{facts.boundary}</p>
      </>}
    </>}
  </section>;
}
function OrderActions({ source, facts, files, disabled, onSubmit }: { source: BusinessRecord; facts: SourcingSummary; files: BusinessMaterial[]; disabled: boolean; onSubmit: (action: string, path: string, body: Record<string, unknown>) => unknown }) {
  const [number, setNumber] = useState(facts.current_order?.order_number || ""), [date, setDate] = useState(localDate), [material, setMaterial] = useState("");
  const [system, setSystem] = useState(""), [external, setExternal] = useState(""), [evidence, setEvidence] = useState("");
  return <>
    {facts.actions.issue && <form className="sourcing-form" onSubmit={(event) => { event.preventDefault(); if (!number.trim() || !material) return; onSubmit("order_issue", `/orders/${encodeURIComponent(source.id)}/issue`, { version: source.version, purchase_version: facts.purchase.version, order_number: number.trim(), issue_date: date, material_id: material }); }}><h3>发行采购订单{facts.current_order ? "新版本" : ""}</h3><fieldset disabled={disabled}>
      <label>采购订单编号<input required aria-label="采购订单编号" maxLength={160} value={number} readOnly={!!facts.current_order} onChange={(event) => setNumber(event.target.value)}/></label>
      <label>实际发行日期<input required aria-label="实际发行日期" type="date" max={localDate()} value={date} onChange={(event) => setDate(event.target.value)}/></label>
      <MaterialSelect files={files} value={material} onChange={setMaterial} label="订单发行原件"/>
      <p className="ent-muted">核对实际订单原件、完整报价和批准采购口径。发行不代表供应商已收单，也不自动占用新预算或登记库存。</p>
      <button className="ent-button primary">确认发行批准订单</button>
    </fieldset></form>}
    {facts.actions.map_external && <form className="sourcing-form" onSubmit={(event) => { event.preventDefault(); if (!system.trim() || !external.trim() || !evidence.trim() || !material) return; onSubmit("order_map", `/orders/${encodeURIComponent(source.id)}/external-mapping`, { version: source.version, purchase_version: facts.purchase.version, source_system: system.trim(), external_order_number: external.trim(), material_id: material, evidence: evidence.trim() }); }}><h3>核对并绑定外部订单号</h3><fieldset disabled={disabled}>
      <label>外部订单系统名称<input required aria-label="外部订单系统名称" maxLength={100} value={system} onChange={(event) => setSystem(event.target.value)}/></label>
      <label>外部订单编号<input required aria-label="外部订单编号" maxLength={300} value={external} onChange={(event) => setExternal(event.target.value)}/></label>
      <MaterialSelect files={files} value={material} onChange={setMaterial} label="外部订单核对凭据"/>
      <label>人工核对依据<textarea required aria-label="人工核对依据" maxLength={4000} value={evidence} onChange={(event) => setEvidence(event.target.value)}/></label>
      <p className="ent-muted">一订单链绑定一个外部订单号，不能静默重绑。本操作只保存已核对的本地映射。</p>
      <button className="ent-button primary">确认保存外部订单号映射</button>
    </fieldset></form>}
  </>;
}
function MaterialSelect({ files, value, onChange, label }: { files: BusinessMaterial[]; value: string; onChange: (value: string) => void; label: string }) {
  return <label>{label}<select required aria-label={label} value={value} onChange={(event) => onChange(event.target.value)}><option value="">选择本来源审批前已上传的实际非空文件</option>{files.map((file) => <option key={file.id} value={file.id}>{file.name} · {file.bytes} 字节 · {file.sha256.slice(0, 12)}</option>)}</select>{!files.length && <small>请先在本记录资料区上传真实文件，再完成标准审批。</small>}</label>;
}
