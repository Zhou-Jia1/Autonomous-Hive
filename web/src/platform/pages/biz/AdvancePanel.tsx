import { useRef, useState } from "react";
import { api } from "../../api/client.ts";
import { useAction, useApi } from "../../api/hooks.ts";
import { recordHref } from "../../app/session.tsx";
import { dec } from "../../core/decimal.ts";
import { Button, Confirm, ErrorState, fmtMoney, Skeleton, Tag } from "../../ui/kit.tsx";
import type { View } from "../entity/EntityWorkspace.tsx";
import { EntryLink, MoneyGrid, Outdated } from "./CustomerEvidence.tsx";

type Invoice = {
  id: string; code: string; version: number; invoice_date: string; due_date: string;
  available: string; open_amount: string; reserved: string; blocked?: string;
};
type Application = {
  id: string; version: number; code: string; invoice_id: string; invoice_code: string; invoice_version: number;
  amount: string; state: "posted" | "pending" | "withdrawn"; settled_date: string; reason: string;
  reverse_of: string | null; reversible?: string; can_withdraw: boolean; approved_voucher_version?: number;
  voucher_id?: string; voucher_state?: string; withdrawn_reason?: string; withdrawn_at?: string;
};
type Summary = {
  version: number; settled_date: string; allocatable: string; allocated_later: string; allocation_held: string;
  correction_held: string; unposted_credit: string; held: string; invoices: Invoice[]; items: Application[];
  total: number; offset: number; limit: number; query: string;
};
type Mode = { type: "apply" } | { type: "reverse" | "withdraw"; entry: Application };
type Dialog = { path: string; summary: Summary; customer?: string; mode: Mode; close: () => void; refresh: () => void };

const positive = (v?: string) => dec.cmp(v ?? "0", 0) > 0;
const labels = { pending: "待过账", posted: "已过账", withdrawn: "已撤回" };
const money = /^\d+(?:\.\d{1,2})?$/;
const pageSize = 12;

export function AdvancePanel({ row, refresh }: { row: View; refresh: () => void }) {
  const path = "/finance/receipts/" + encodeURIComponent(row.id) + "/allocations";
  const q = useApi<Summary>(path, { limit: pageSize });
  const [mode, setMode] = useState<Mode | null>(null);
  const reload = () => { setMode(null); q.reload(); refresh(); };
  if (q.error) {
    if (["DEPOSIT_UNVERIFIED", "ORIGINAL_NOT_POSTED"].includes(q.error.code)) {
      return <div className="callout row between wrap"><strong>预收核销</strong><span>{q.error.message}</span>
        <Button size="sm" onClick={reload}>刷新核销条件</Button></div>;
    }
    return <ErrorState error={q.error} onRetry={reload} />;
  }
  if (q.loading || !q.data) return <Skeleton rows={2} />;
  const data = q.data;
  if (data.version !== row.version) return <Outdated refresh={reload} />;
  const codes = new Map(data.items.map(item => [item.id, item.code]));
  return <section aria-label="预收核销明细" className="card pad col gap-3 customer-evidence">
    <div className="row between wrap"><h3>预收核销</h3><div className="row wrap">
      <Button size="sm" onClick={reload}>刷新核销状态</Button>
      <Button size="sm" kind="primary" disabled={!positive(data.allocatable)}
        onClick={() => setMode({ type: "apply" })}>申请核销</Button>
    </div></div>
    <MoneyGrid data={[["当前可核销", data.allocatable], ["待核销占用", data.allocation_held],
      ["后续净核销", data.allocated_later], ["待更正金额", data.correction_held]]} />
    <p className="small muted">收款单保留到账时的核销明细。后续核销与更正均在凭证审核、过账后更新应收和客户信用。
      {positive(data.held) && "退款已占用 " + fmtMoney(data.held) + "。"}
      {positive(data.unposted_credit) && "尚有 " + fmtMoney(data.unposted_credit) + " 退货转入金额待过账。"}</p>
    {data.items.map(item => <article key={item.id}>
      <div className="row between wrap">
        <strong>{item.reverse_of ? "更正" : "核销"} {fmtMoney(item.amount)}</strong>
        <Tag tone={item.state === "posted" ? "success" : item.state === "pending" ? "warning" : "neutral"}>
          {labels[item.state]}</Tag>
        <a href={recordHref("fin.ar_invoice", item.invoice_id)}>应收单 {item.invoice_code}</a>
        <EntryLink value={item} />
        {item.can_withdraw && <Button size="sm" onClick={() => setMode({ type: "withdraw", entry: item })}>
          {item.approved_voucher_version ? "撤销已审申请" : "撤回申请"}</Button>}
        {positive(item.reversible) && <Button size="sm" onClick={() => setMode({ type: "reverse", entry: item })}>申请更正</Button>}
      </div>
      <div className="row wrap small muted"><span>{item.code}</span><span>{item.settled_date}</span>
        {item.reverse_of && <span>原核销 {codes.get(item.reverse_of)}</span>}
        {item.reversible != null && <span>可更正 {fmtMoney(item.reversible)}</span>}</div>
      <p className="small">{item.reason}</p>
      {item.withdrawn_reason && <p className="small muted">撤回原因　{item.withdrawn_reason}</p>}
    </article>)}
    {mode && <AdvanceDialog path={path} summary={data} customer={row._titles?.customer}
      mode={mode} close={() => setMode(null)} refresh={reload} />}
  </section>;
}

function AdvanceDialog({ path, summary, customer, mode, close, refresh }: Dialog) {
  const { run } = useAction();
  const [typed, setTyped] = useState("");
  const [query, setQuery] = useState({ q: "", offset: 0, limit: pageSize });
  const [selected, setSelected] = useState("");
  const [amount, setAmount] = useState("");
  const retries = useRef<{ fingerprint: string; key: string } | null>(null);
  const applying = mode.type === "apply", withdrawing = mode.type === "withdraw";
  const entry = mode.type === "apply" ? null : mode.entry;
  const approved = withdrawing && !!entry?.approved_voucher_version;
  const page = useApi<Summary>(applying ? path : null, query);
  const data = page.data;
  const current = !page.loading && !page.error && data?.offset === query.offset && data.query === query.q
    && data.version === summary.version;
  const invoice = current ? data.invoices.find(i => i.id === selected && !i.blocked) : null;
  const ceiling = applying ? invoice && dec.cmp(summary.allocatable, invoice.available) < 0
    ? summary.allocatable : invoice?.available ?? "0" : entry?.reversible ?? "0";
  const search = (q: string, offset: number) => {
    setQuery({ q, offset, limit: pageSize });
    setSelected("");
    setAmount("");
    if (q === query.q && offset === query.offset) page.reload();
  };
  const value = amount.trim();
  const valid = money.test(value) && positive(value) && dec.cmp(value, ceiling) <= 0;
  const title = approved ? "撤销已审申请" : withdrawing ? "撤回核销申请" : applying ? "申请预收核销" : "更正已过账核销";
  const message = approved ? "这张凭证已审核，尚未过账。撤销后将作废凭证并保留审批记录。"
    : withdrawing ? "撤回后将作废待处理凭证并解除申请占用。"
    : applying ? "申请将同时占用预收余额和应收余额，待凭证审核、过账后生效。"
    : "更正会生成反向凭证。过账后恢复对应的应收金额和预收余额，不会向客户转账。";

  const submit = async (reason: string) => {
    if (reason.length > 500) throw new Error("请将依据控制在 500 字以内");
    if (applying && (!current || !invoice || query.q !== typed.trim())) {
      throw new Error("请先查询并选择一张可用的应收单");
    }
    if (!withdrawing && !valid) throw new Error("金额须大于零、不超过本次上限，最多两位小数");
    const target = entry ? path + "/" + encodeURIComponent(entry.id) + "/" + mode.type : path;
    const body = {
      version: summary.version, invoice_id: entry?.invoice_id ?? invoice?.id,
      invoice_version: entry?.invoice_version ?? invoice?.version, confirmed: true, reason,
      ...(withdrawing ? { application_version: entry?.version, approved_voucher_version: entry?.approved_voucher_version }
        : { amount: value }),
    };
    // Keep the same key for a retry after an ambiguous response. Changing a
    // reason, target or amount is a different command.
    const fingerprint = JSON.stringify([target, body]);
    if (retries.current?.fingerprint !== fingerprint) retries.current = { fingerprint, key: api.newKey() };
    const idempotencyKey = retries.current.key;
    const result = await run(() => api.post<View>(target, body, { idempotencyKey }), {
      success: withdrawing ? "申请已撤回，凭证已作废" : "已生成待提交凭证，过账后生效",
    });
    if (result) refresh();
  };

  return <Confirm title={title} reason reasonLabel={withdrawing ? "撤回原因" : applying ? "核销依据" : "更正依据"}
    validationKey={JSON.stringify([amount, typed, selected, query])}
    message={message} onClose={close} onConfirm={submit} danger={!applying}
    confirmLabel={approved ? "作废未过账凭证" : withdrawing ? "确认撤回" : "生成待审凭证"}
    extra={<div className="col gap-3 customer-evidence">
      {customer && <div className="row wrap small muted">客户　{customer}</div>}
      {entry && <div className="row wrap between"><strong>应收单 {entry.invoice_code}</strong>
        <span>{entry.code}</span><strong>{fmtMoney(entry.amount)}</strong></div>}
      {applying && <>
        <div className="field"><label htmlFor="advance-search">应收单号</label>
          <div className="row">
            <input id="advance-search" className="input grow" maxLength={160} value={typed}
              placeholder="输入单号查询，留空显示全部" onChange={e => { setTyped(e.target.value); setSelected(""); setAmount(""); }}
              onKeyDown={e => { if (e.key === "Enter" && !e.nativeEvent.isComposing) { e.preventDefault(); search(typed.trim(), 0); } }} />
            <Button size="sm" onClick={() => search(typed.trim(), 0)}>查询</Button>
          </div>
        </div>
        {page.error ? <ErrorState error={page.error} onRetry={page.reload} />
          : data && data.version !== summary.version ? <Outdated refresh={refresh} />
          : typed.trim() !== query.q ? <p className="small muted">点击查询或按回车更新结果。</p>
          : !current ? <Skeleton rows={2} />
          : !data.invoices.length ? <p className="callout">当前客户没有匹配的未结清应收单。</p>
          : <>
            <div className="field"><label htmlFor="advance-invoice">选择应收单</label>
              <select className="select" id="advance-invoice" value={selected}
                onChange={e => { setSelected(e.target.value); setAmount(""); }}>
                <option value="">请选择</option>
                {data.invoices.map(i => <option key={i.id} value={i.id} disabled={!!i.blocked || !positive(i.available)}>
                  {i.code} · {i.blocked ?? "可核销 " + fmtMoney(i.available)}</option>)}
              </select>
            </div>
            {data.total > pageSize && <div className="row between wrap">
              <Button size="sm" disabled={!data.offset} onClick={() => search(query.q, query.offset - pageSize)}>上一页</Button>
              <span className="small muted">{data.offset + 1} 至 {data.offset + data.invoices.length}，共 {data.total} 张</span>
              <Button size="sm" disabled={data.offset + pageSize >= data.total}
                onClick={() => search(query.q, query.offset + pageSize)}>下一页</Button>
            </div>}
          </>}
        {invoice && <div className="row wrap small muted">
          <span>到期日 {invoice.due_date}</span><span>应收未结 {fmtMoney(invoice.open_amount)}</span>
          <span>其中待核销 {fmtMoney(invoice.reserved)}</span></div>}
      </>}
      {!withdrawing && <>
        <div className="field"><label htmlFor="advance-amount">{applying ? "核销金额（元）" : "更正金额（元）"}</label>
          <div className="row">
            <input className="input grow" id="advance-amount" value={amount} maxLength={28} inputMode="decimal"
              placeholder="0.00" onChange={e => setAmount(e.target.value)} />
            <Button size="sm" disabled={!positive(ceiling)} onClick={() => setAmount(ceiling)}>填入上限</Button>
          </div>
        </div>
        <div className="row wrap between small" aria-live="polite"><span>本次上限 {fmtMoney(ceiling)}</span>
          {valid && <strong>过账后可核销 {fmtMoney(applying ? dec.sub(summary.allocatable, value)
            : dec.add(summary.allocatable, value))}</strong>}
        </div>
      </>}
    </div>} />;
}


