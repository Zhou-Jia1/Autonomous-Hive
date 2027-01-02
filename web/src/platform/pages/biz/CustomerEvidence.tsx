import { useState } from "react";
import { api } from "../../api/client.ts";
import { useAction, useApi } from "../../api/hooks.ts";
import { recordHref } from "../../app/session.tsx";
import { dec } from "../../core/decimal.ts";
import { Button, Confirm, ErrorState, fmtMoney, Modal, Skeleton, Tag } from "../../ui/kit.tsx";
import type { View } from "../entity/EntityWorkspace.tsx";

type Entry = { voucher_id?: string; voucher_state?: string };
type Refund = Entry & {
  id: string; code: string; version: number; amount: string; state: "pending" | "matched" | "paid" | "withdrawn";
  requested_on: string; settled_date?: string; reference?: string; can_withdraw: boolean;
};
type Balances = {
  version: number; advance: string; released: string; held: string; refunded: string; available: string;
  allocated_later?: string; allocation_held?: string; correction_held?: string;
  unposted_credit: string; items: Refund[];
};
type Split = Entry & {
  version: number; credit_amount: string; settled: boolean;
} & ({ requires_credit: false } | {
  requires_credit: true; invoice: { id: string; code: string }; settled_date: string;
  amount: string; net: string; tax: string; released: string; offset: string; preview?: string;
  allocations: Array<{ receipt_id: string; code: string; amount: string }>;
});
type ActionProps = {
  row: View; onClose: () => void; refresh: () => void;
  onRun: (reason: string, payload: Record<string, unknown>) => Promise<void>;
};

const path = (id: string) => "/finance/receipts/" + encodeURIComponent(id) + "/refunds";
const creditPath = (id: string) => "/finance/returns/" + encodeURIComponent(id) + "/credit";
const refundLabels = { pending: "待核对支出", matched: "已匹配支出", paid: "已退待重新对账", withdrawn: "已撤回" };
const states: Record<string, string> = {
  draft: "待提交", pending_approval: "待审核", approved: "待过账", posted: "已过账", rejected: "已退回", withdrawn: "已撤回", cancelled: "已作废",
};

export function EntryLink({ value }: { value: Entry }) {
  if (!value.voucher_id) return null;
  return <a href={recordHref("fin.voucher", value.voucher_id)}>查看凭证 · {states[value.voucher_state ?? ""] ?? "查看状态"}</a>;
}

export function MoneyGrid({ data }: { data: [string, string][] }) {
  return <dl className="adjustment-totals">{data.map(([label, amount]) =>
    <div key={label}><dt>{label}</dt><dd className="num">{fmtMoney(amount)}</dd></div>)}</dl>;
}

function BalanceSummary({ data }: { data: Balances }) {
  return <>
    <MoneyGrid data={[["可登记退款", data.available], ["待核对支出", data.held], ["已确认退款", data.refunded],
      ["原始预收", data.advance], ["退货转入", data.released]]} />
    {(dec.cmp(data.allocated_later ?? 0, 0) > 0 || dec.cmp(data.allocation_held ?? 0, 0) > 0) &&
      <p className="small muted">可退余额已扣除后续净核销 {fmtMoney(data.allocated_later)} 和待核销占用 {fmtMoney(data.allocation_held)}。
        {dec.cmp(data.correction_held ?? 0, 0) > 0 && "更正过账后才会释放余额。"}</p>}
    {dec.cmp(data.unposted_credit, 0) > 0 &&
      <div className="callout warn">退货转入中有 {fmtMoney(data.unposted_credit)} 尚未过账。可先登记，核对这部分支出前需完成抵减凭证过账。</div>}
  </>;
}

export function RefundHistory({ row, refresh }: { row: View; refresh: () => void }) {
  const q = useApi<Balances>(path(row.id));
  const { run, busy } = useAction();
  const [active, setActive] = useState<Refund | null>(null);
  if (q.error) return <ErrorState error={q.error} onRetry={q.reload} />;
  if (q.loading || !q.data) return <Skeleton rows={2} />;
  const data = q.data;
  if (data.version !== row.version) return <Outdated refresh={refresh} />;
  const withdraw = async (reason: string) => {
    if (!active) return;
    await run(() => api.post(path(row.id) + "/" + encodeURIComponent(active.id) + "/withdraw", {
      version: data.version, request_version: active.version, confirmed: true, reason,
    }), { success: "已撤回登记并释放对应余额" });
    refresh();
  };
  return <section className="card pad col gap-3 customer-evidence" aria-label="客户退款明细">
    <div className="row between wrap"><h3>退款与可用余额</h3>
      <Button size="sm" disabled={busy} onClick={() => { q.reload(); refresh(); }}>刷新退款状态</Button></div>
    <BalanceSummary data={data} />
    {data.items.map(item => <article key={item.id}>
      <div className="row between wrap">
        <strong>{fmtMoney(item.amount)}</strong>
        <Tag tone={item.state === "matched" ? "success" : item.state === "withdrawn" ? "neutral" : "warning"}>{refundLabels[item.state]}</Tag>
        <EntryLink value={item} />
        {item.can_withdraw && <Button size="sm" disabled={busy} onClick={() => setActive(item)}>撤回登记</Button>}
      </div>
      <div className="row wrap small muted"><span>{item.code}</span>{item.reference && <span>支出流水 {item.reference}</span>}
        <span>登记 {item.requested_on}</span>{item.settled_date && <span>银行记账 {item.settled_date}</span>}</div>
    </article>)}
    {data.items.some(item => item.state === "pending") &&
      <p className="small">请由另一位有复核权限的同事在银行流水中，核对支出流水号、客户户名和金额。</p>}
    {active && <Confirm title="撤回退款登记" reason reasonLabel="撤回原因" danger confirmLabel="确认撤回"
      message={"将释放 " + fmtMoney(active.amount) + " 的登记额度。撤回不会撤销银行转账，请先核实实际支出。"}
      onClose={() => setActive(null)} onConfirm={withdraw} />}
  </section>;
}

export function Outdated({ refresh }: { refresh: () => void }) {
  return <div className="callout warn row wrap">单据已有变化，请获取最新金额。
    <Button size="sm" onClick={refresh}>刷新单据</Button></div>;
}

export function RefundDialog({ row, onRun, onClose, refresh }: ActionProps) {
  const q = useApi<Balances>(path(row.id));
  const [amount, setAmount] = useState("");
  const [reference, setReference] = useState("");
  const data = q.data;
  if (q.loading || q.error || !data || data.version !== row.version || dec.cmp(data.available, 0) <= 0) {
    return <Modal title="登记客户退款" onClose={onClose}>
      {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : q.loading || !data ? <Skeleton rows={3} />
        : data.version !== row.version ? <Outdated refresh={refresh} />
        : <><BalanceSummary data={data} /><p>当前没有可登记的余额。已登记待核对的支出请在银行流水中复核。</p></>}
    </Modal>;
  }
  const submit = async (reason: string) => {
    const value = amount.trim();
    if (!/^\d+(?:\.\d{1,2})?$/.test(value) || dec.cmp(value, 0) <= 0 || dec.cmp(value, data.available) > 0)
      throw new Error("请填写大于零且不超过可登记余额的金额，最多两位小数");
    if (!reference.trim()) throw new Error("请填写银行支出流水号");
    await onRun(reason, { amount: value, bank_ref: reference.trim(), confirm: true });
  };
  return <Confirm title="登记客户退款" reason reasonLabel="退款依据" confirmLabel="确认登记" onClose={onClose}
    validationKey={JSON.stringify([amount, reference])}
    message="只登记已在银行办理的退款，不会发起转账。登记金额将暂时占用可退余额，待另一人核对支出。"
    extra={<>
      <BalanceSummary data={data} />
      <div className="field"><label htmlFor="refund-amount">退款金额（元）</label>
        <input id="refund-amount" inputMode="decimal" className="input" maxLength={28}
          placeholder="0.00" value={amount} onChange={e => setAmount(e.target.value)} /></div>
      <div className="field"><label htmlFor="refund-bank">银行支出流水号</label>
        <input id="refund-bank" className="input" maxLength={128} autoComplete="off" value={reference}
          onChange={e => setReference(e.target.value)} /></div>
    </>} onConfirm={submit} />;
}

function CreditDetail({ data }: { data: Split }) {
  if (!data.requires_credit) return <p>退货金额为 {fmtMoney(data.credit_amount)}，本次未涉及已开票批次。核对后将释放对应授信。</p>;
  return <div className="col gap-2 customer-evidence">
    <div className="row wrap between">
      <a href={recordHref("fin.ar_invoice", data.invoice.id)}>原应收单 {data.invoice.code}</a>
      <span className="small muted">结算日 {data.settled_date}</span>
    </div>
    <MoneyGrid data={[["已开票抵减", data.amount], ["冲减应收", data.offset], ["转入可退余额", data.released],
      ["不含税金额", data.net], ["税额", data.tax], ["本次退货合计", data.credit_amount]]} />
    {dec.eq(data.amount, 0) && <p className="small muted">本次已开票部分按累计数量分摊到分，金额为零。只登记数量变化，不生成零金额凭证。</p>}
    {data.allocations.length > 0 && <div className="col gap-2">
      <strong>退回到原收款单</strong>
      {data.allocations.map(part => <div className="row between wrap" key={part.receipt_id}>
        <a href={recordHref("fin.receipt", part.receipt_id)}>{part.code}</a><span className="num">{fmtMoney(part.amount)}</span>
      </div>)}
      <span className="small muted">先冲减未收部分，余款从最近的核销开始逐笔转回。银行退款需另行登记。</span>
    </div>}
    <EntryLink value={data} />
  </div>;
}

export function CreditDialog({ row, onRun, onClose, refresh }: ActionProps) {
  const q = useApi<Split>(creditPath(row.id));
  const data = q.data;
  if (q.loading || q.error || !data || data.version !== row.version || data.settled) {
    return <Modal title="财务核对退货" onClose={onClose}>
      {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : q.loading || !data ? <Skeleton rows={4} />
        : <Outdated refresh={refresh} />}
    </Modal>;
  }
  const monetary = data.requires_credit && dec.cmp(data.amount, 0) > 0;
  return <Confirm title="财务核对退货" reason reasonLabel="财务复核依据"
    confirmLabel={monetary ? "确认抵减并关闭退货单" : "确认关闭退货单"} onClose={onClose}
    message={monetary ? "确认后将更新应收、核销及授信，生成待审核凭证。原票面保持不变，不会开具税务红票或发起退款。" : undefined}
    extra={<CreditDetail data={data} />}
    onConfirm={async reason => {
      if (data.requires_credit && !data.preview) throw new Error("缺少结算依据，请重新打开退货单");
      await onRun(reason, data.requires_credit ? { credit_preview: data.preview, confirm: true } : {});
    }} />;
}

export function CreditHistory({ row, refresh }: { row: View; refresh: () => void }) {
  const q = useApi<Split>(creditPath(row.id));
  if (q.error) return <ErrorState error={q.error} onRetry={q.reload} />;
  if (q.loading || !q.data) return <Skeleton rows={3} />;
  if (!q.data.settled || q.data.version !== row.version) return <Outdated refresh={refresh} />;
  return <section className="card pad" aria-label="退货结算记录"><h3>退货结算记录</h3>
    <CreditDetail data={q.data} /></section>;
}

export function InvoiceCredit({ row }: { row: View }) {
  if (!dec.valid(row.credited_amount) || !dec.valid(row.total)) return null;
  const credited = String(row.credited_amount);
  return <section className="card pad" aria-label="应收抵减">
    <h3>应收抵减</h3>
    <MoneyGrid data={[["原价税合计", String(row.total)], ["累计退货抵减", credited], ["抵减后应收", dec.sub(String(row.total), credited)]]} />
    <p className="small muted">已收金额仅计入当前仍用于本单的收款。已转入客户余额的部分可在对应收款单中查看。</p>
  </section>;
}
