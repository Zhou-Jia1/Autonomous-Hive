import type { SourcingSummary, SupplierQuote } from "./procurement-sourcing-model";

export function QuoteCards({ quotes, selected, onSelect, onOpen, disabled }: { quotes: SupplierQuote[]; selected?: string; onSelect?: (id: string) => void; onOpen: (id: string) => void; disabled?: boolean }) {
  return <div className="sourcing-quotes">{quotes.map((quote) => <article key={quote.id} className="sourcing-quote">
    <h4><button className="ent-button" type="button" disabled={disabled} onClick={() => onOpen(quote.id)}>{quote.title}</button></h4>
    <p>供应商：{quote.supplier.company_name || quote.supplier.title}</p>
    <dl><dt>报价数量</dt><dd>{quote.quantity} {quote.unit}</dd><dt>总价</dt><dd>{quote.total_amount} {quote.currency}</dd><dt>未税金额 / 税费 / 运费</dt><dd>{quote.net_amount} / {quote.tax_amount} / {quote.freight_amount} {quote.currency}</dd><dt>税费口径</dt><dd>{quote.tax_terms}</dd><dt>有效期间</dt><dd>{quote.valid_from} 至 {quote.valid_until}</dd><dt>承诺交期</dt><dd>{quote.delivery_date}</dd><dt>交付条件</dt><dd>{quote.delivery_terms}</dd><dt>付款条件</dt><dd>{quote.payment_terms}</dd></dl>
    {quote.material && <small>报价原件：{quote.material.bytes} 字节 · 摘要 {quote.material.sha256.slice(0, 16)}</small>}
    {!!quote.issues?.length && <p className="ent-warning">{quote.issues.join("；")}</p>}
    {onSelect && <label className="ent-checkbox"><input type="radio" name="selected-sourcing-quote" aria-label={`选定报价：${quote.title}`} disabled={disabled || !quote.eligible} checked={selected === quote.id} onChange={() => onSelect(quote.id)}/>选定此报价</label>}
  </article>)}</div>;
}
export function ProcurementSourcingHistory({ facts, onOpen, disabled }: { facts: SourcingSummary; onOpen: (id: string) => void; disabled: boolean }) {
  return <>
    <div className="sourcing-basis"><h3>当前批准采购口径</h3><p>数量 {facts.effective_purchase.quantity} {facts.effective_purchase.unit} · 预算 {facts.effective_purchase.budget ?? "未知"} {facts.effective_purchase.currency} · {facts.effective_purchase.state === "terminated" ? "已终止" : "有效"}</p></div>
    {facts.needs_revision && <p className="ent-warning" role="status">当前采购口径已变化，原订单待修订。请按新口径报价、生成来源并重新审批；旧版不会被自动改写。</p>}
    <h3>正式采购订单</h3>
    {!facts.current_order && <p className="ent-muted">尚无已发行订单，报价和审批草稿不代表正式订单。</p>}
    {facts.current_order && <p><strong>{facts.current_order.order_number}</strong> · 当前第 {facts.current_order.revision} 版 · {facts.current_order.quantity} {facts.current_order.unit} · {facts.current_order.total_amount} {facts.current_order.currency}</p>}
    {facts.orders.length > 0 && <div className="sourcing-orders">{[...facts.orders].reverse().map((order) => {
      const frozen = order.comparison_snapshot as { quotes?: Array<{ id: string; supplier_content?: string; values?: Partial<SupplierQuote> }> } | undefined;
      const selected = frozen?.quotes?.find((quote) => quote.id === order.selected_quote_id);
      return <article key={order.id}><h4>{order.order_number} · 第 {order.revision} 版{order.id === facts.current_order?.id ? " · 当前版" : " · 历史保留"}</h4><p>{order.quantity} {order.unit} · {order.total_amount} {order.currency} · 发行日期 {order.issue_date}</p><p>未税 {order.net_amount} · 税费 {order.tax_amount} · 运费 {order.freight_amount}</p>
        <dl><dt>本版固定供应商</dt><dd>{order.supplier_name || "请查看本版批准来源"}</dd><dt>本版税费口径</dt><dd>{order.tax_terms || selected?.values?.tax_terms || "请查看本版批准来源"}</dd><dt>本版报价有效期</dt><dd>{selected?.values?.valid_from || "未知"} 至 {selected?.values?.valid_until || "未知"}</dd><dt>本版交期与交付条件</dt><dd>{order.delivery_date} · {order.delivery_terms || selected?.values?.delivery_terms || "请查看本版批准来源"}</dd><dt>本版付款条件</dt><dd>{order.payment_terms || selected?.values?.payment_terms || "请查看本版批准来源"}</dd><dt>本版选定依据</dt><dd>{order.selection_reason || "请查看本版审批来源中的固定比选依据"}</dd>{order.single_source_reason && <><dt>本版单一来源说明</dt><dd>{order.single_source_reason}</dd></>}</dl>
        <button className="ent-button" type="button" disabled={disabled} onClick={() => onOpen(order.source_id)}>查看该版审批与原件</button><button className="ent-button" type="button" disabled={disabled} onClick={() => onOpen(order.selected_quote_id)}>查看选定报价</button>{order.material_sha256 && <p className="ent-muted">发行原件摘要 {order.material_sha256}</p>}</article>;
    })}</div>}
    {facts.mapping && <div className="sourcing-basis"><h3>外部订单号映射</h3><p>{facts.mapping.source_system} · <strong>{facts.mapping.external_order_number}</strong></p><p>{facts.mapping.evidence}</p><p className="ent-muted">人工凭据核对的本地映射；不表示系统已发送订单或供应商已接收。</p></div>}
  </>;
}
