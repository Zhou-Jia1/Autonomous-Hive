import { useRef, useState } from "react";
import type { BusinessRecord } from "./api";
import { enterprise } from "./api";
import { RevenueRecordPicker } from "./RevenuePicker";
import type { QuoteComparison, SourcingSummary } from "./procurement-sourcing-model";
import { sourcingPrefix } from "./procurement-sourcing-model";
import { QuoteCards } from "./ProcurementSourcingHistory";

export function ProcurementSourcingForm({ facts, disabled, onSubmit, onOpen, onError }: { facts: SourcingSummary; disabled: boolean; onSubmit: (body: Record<string, unknown>) => unknown; onOpen: (id: string) => void; onError: (cause: unknown) => void }) {
  const [candidate, setCandidate] = useState<BusinessRecord | null>(null), [chosen, setChosen] = useState<BusinessRecord[]>([]);
  const [comparison, setComparison] = useState<QuoteComparison | null>(null), [selected, setSelected] = useState("");
  const [reason, setReason] = useState(""), [singleReason, setSingleReason] = useState(""), [busy, setBusy] = useState(false);
  const sequence = useRef(0);
  function change(items: BusinessRecord[]) { sequence.current++; setChosen(items); setComparison(null); setSelected(""); }
  async function compare() {
    if (!chosen.length) return;
    const request = ++sequence.current; setBusy(true); setComparison(null); setSelected("");
    try {
      const result = await enterprise<QuoteComparison>(`${sourcingPrefix}/compare`, { method: "POST", body: JSON.stringify({ purchase_id: facts.purchase.id, quote_ids: chosen.map((item) => item.id) }) });
      if (request === sequence.current) setComparison(result);
    } catch (cause) { if (request === sequence.current) onError(cause); }
    finally { if (request === sequence.current) setBusy(false); }
  }
  const single = comparison && new Set(comparison.quotes.map((quote) => quote.supplier.id)).size === 1;
  return <details className="sourcing-form"><summary>{facts.current_order ? "按当前批准口径编制订单修订" : "比较供应商报价并编制采购订单"}</summary>
    <p className="ent-note">先在业务记录中创建报价，上传并选择报价原件，完成标准审批。这里保留全部税费、有效期及付款交付条款，按当前批准采购口径核对，不自动换汇或代替采购决策。</p>
    <fieldset disabled={disabled || busy}>
      <RevenueRecordPicker objectKey="supplier_quote" label="加入比选的已批准报价" value={candidate} referenceOnly required={false} refreshToken={facts.purchase.version} onChange={setCandidate}/>
      <button type="button" className="ent-button" disabled={!candidate || chosen.some((item) => item.id === candidate.id)} onClick={() => { if (candidate) { change([...chosen, candidate]); setCandidate(null); } }}>加入本次比较</button>
      {chosen.map((item) => <p className="sourcing-picked" key={item.id}><span>{item.title}</span><button className="ent-button" type="button" onClick={() => change(chosen.filter((other) => other.id !== item.id))}>移出比较</button></p>)}
      <div className="sourcing-actions"><button className="ent-button" disabled={!chosen.length} type="button" onClick={() => void compare()}>{busy ? "正在核验报价原件和当前口径…" : "核验并比较所选报价"}</button></div>
    </fieldset>
    {comparison && <div className="sourcing-comparison"><h3>{comparison.comparable ? "报价可直接比较" : "报价条件存在差异，请逐项核对"}</h3>{comparison.comparison_notes.map((note, index) => <p key={index} className="ent-note">{note}</p>)}<QuoteCards quotes={comparison.quotes} selected={selected} onSelect={setSelected} onOpen={onOpen} disabled={disabled || busy}/>
      <form onSubmit={(event) => { event.preventDefault(); if (!selected || !reason.trim() || (single && !singleReason.trim())) return; onSubmit({ purchase_id: facts.purchase.id, version: facts.purchase.version, quote_ids: comparison.quotes.map((quote) => quote.id), selected_quote_id: selected, selection_reason: reason.trim(), single_source_reason: singleReason.trim(), previous_issue_id: facts.current_order?.id || null }); }}><fieldset disabled={disabled || busy}>
        <label>选定报价依据<textarea required aria-label="选定报价依据" value={reason} maxLength={4000} onChange={(event) => setReason(event.target.value)}/></label>
        {single && <label>单一供应商采购说明<textarea required aria-label="单一供应商采购说明" value={singleReason} maxLength={4000} onChange={(event) => setSingleReason(event.target.value)}/></label>}
        <p className="ent-muted">生成后固定本次报价和批准采购口径；先上传订单原件并发起审批，批准后再办理正式发行。</p>
        <button className="ent-button primary" disabled={!selected}>{facts.current_order ? "生成修订审批来源" : "生成订单审批来源"}</button>
      </fieldset></form>
    </div>}
  </details>;
}
