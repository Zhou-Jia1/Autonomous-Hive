import { useState } from "react";
import { RefreshCw } from "lucide-react";
import { useApi } from "../../api/hooks.ts";
import { recordHref } from "../../app/session.tsx";
import { costLabels, type CostSummary } from "./SalesCosts.tsx";
import { Button, Drawer, Empty, ErrorState, fmtMoney, Pager, Skeleton, Tag } from "../../ui/kit.tsx";

const labels: Record<string, string> = {
  current: "未逾期", days_1_30: "逾期 1–30 天", days_31_60: "逾期 31–60 天",
  days_61_90: "逾期 61–90 天", over_90: "逾期 90 天以上",
};
type Aging = {
  as_of: string; total: number; offset: number; limit: number;
  open_amount: string; overdue_amount: string; available_amount?: string; reserved_amount?: string;
  buckets: Record<string, { amount: string; count: number }>;
  items: Array<{ id: string; code: string; customer?: string; supplier?: string; due_date: string;
    overdue_days: number; open_amount: string; reserved_amount?: string; available_amount?: string }>;
};

export function AgingReport({ entity, onClose }: { entity: string; onClose: () => void }) {
  const purchase = entity === "fin.ap_invoice";
  const kind = purchase ? "应付" : "应收";
  const balance = purchase ? "未付" : "未收";
  const party = purchase ? "供应商" : "客户";
  const [bucket, setBucket] = useState("");
  const [page, setPage] = useState({ offset: 0, limit: 20 });
  const q = useApi<Aging>(purchase ? "/finance/payables-aging" : "/finance/receivables-aging", { bucket: bucket || undefined, ...page });
  const report = q.data;
  const showPending = purchase && report?.reserved_amount !== undefined;
  return <Drawer wide title={kind + "账龄"} onClose={onClose}>
    <div className="subledger-body col gap-3">
      <div className="row wrap">
        <span className="grow small muted">当前任职可见的本公司人民币{kind}单，按到期日统计。金额以已确认核销为准。</span>
        <Button icon={<RefreshCw size={14} />} onClick={q.reload}>刷新账龄</Button>
      </div>
      {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : q.loading || !report ? <Skeleton /> : <>
        <div className="row wrap">
          <span>截至 {report.as_of}</span>
          <Tag tone="info">{balance} {fmtMoney(report.open_amount)}</Tag>
          <Tag tone={report.overdue_amount === "0.00" ? "muted" : "danger"}>逾期 {fmtMoney(report.overdue_amount)}</Tag>
          {showPending && <>
            <Tag tone="warning">在途 {fmtMoney(report.reserved_amount)}</Tag>
            <Tag tone="success">可申请 {fmtMoney(report.available_amount)}</Tag>
          </>}
        </div>
        {purchase && <p className="small muted">{showPending
          ? "在途包括草稿、审批中、已批准和待复核的申请。可申请金额已扣除在途占用。"
          : "当前任职无法查看完整付款明细，在途及可申请余额已隐藏。"}</p>}
        <div className="row wrap" role="group" aria-label="账龄区间">
          {["", ...Object.keys(labels)].map(k => <button type="button" key={k} className={"chip" + (k === bucket ? " on" : "")}
            aria-pressed={bucket === k} onClick={() => { setBucket(k); setPage({ ...page, offset: 0 }); }}>
            {k ? labels[k] + " · " + fmtMoney(report.buckets[k].amount) : "全部"}
          </button>)}
        </div>
        {!report.items.length ? <Empty title={purchase ? "当前区间没有待付款项" : "当前区间没有待收款项"} /> :
          <div className="table-wrap"><table className="table compact responsive">
            <thead><tr><th>{kind}单号</th><th>{party}</th><th>到期日</th><th>账龄</th><th className="num">{balance}金额</th>
              {showPending && <><th className="num">在途</th><th className="num">可申请</th></>}</tr></thead>
            <tbody>{report.items.map(row => <tr key={row.id}>
              <td data-label={kind + "单号"}><a href={recordHref(entity, row.id)}>{row.code}</a></td>
              <td data-label={party}>{purchase ? row.supplier : row.customer}</td><td data-label="到期日">{row.due_date}</td>
              <td data-label="账龄">{row.overdue_days ? <Tag tone="danger">逾期 {row.overdue_days} 天</Tag> : "未逾期"}</td>
              <td data-label={balance + "金额"} className="num">{fmtMoney(row.open_amount)}</td>
              {showPending && <>
                <td data-label="在途" className="num">{fmtMoney(row.reserved_amount)}</td>
                <td data-label="可申请" className="num">{fmtMoney(row.available_amount)}</td>
              </>}
            </tr>)}</tbody>
          </table></div>}
        <Pager {...page} total={report.total} onChange={(offset, limit) => setPage({ offset, limit })} />
      </>}
    </div>
  </Drawer>;
}

type CloseCheck = {
  costs?: CostSummary;
  checked_at: string; prior_unclosed: number; posted_vouchers: number; unposted_vouchers: number;
  debit: string; credit: string; blocking: boolean;
  sales?: { drafts: number; invoice_total: string; cash_received: string; applied: string; unapplied: string;
    advance_applied?: string; advance_corrected?: string; advance_reserved?: string; advance_pending?: number;
    return_credit?: string; receivable_offset?: string; released_to_advance?: string; pending_returns?: number; quantity_only_returns?: number;
    refunds?: string; refund_held?: string; pending_refunds?: number; unmatched_refunds?: number };
  purchases?: { drafts: number; invoice_total: string; cash_paid: string; unverified_transfers: number; unmatched_payments: number };
  bank?: { income: string; expense: string; matched: number; unmatched: number;
    verified_income: string; verified_expense?: string; receipts_without_statement: number };
};

export function CloseSummary({ check }: { check: CloseCheck }) {
  return <section className="card pad" aria-label="月结核对">
    <div className="row wrap"><h3>月结核对</h3><Tag tone={check.blocking ? "danger" : "success"}>
      {check.blocking ? "尚有待处理项目" : "内部核对通过"}</Tag></div>
    <p className="small muted">检查时间 {new Date(check.checked_at).toLocaleString("zh-CN")}，正式结账时会再次核对。</p>
    <div className="kv mt-2">{[
      ["已过账凭证", check.posted_vouchers], ["未过账凭证", check.unposted_vouchers], ["以前未结期间", check.prior_unclosed],
      ["借方合计", fmtMoney(check.debit)], ["贷方合计", fmtMoney(check.credit)],
      ...(check.costs ? [["成本结转", costLabels[check.costs.status]]] : []),
      ...(check.costs?.enabled ? [["待核价单据", check.costs.unvalued],
        ["净销售成本", check.costs.net_cost === null ? "待核价" : fmtMoney(check.costs.net_cost)],
        ["退货报废损失", fmtMoney(check.costs.disposal_loss)]] : []),
      ...(check.purchases ? [["待处理应付发票", check.purchases.drafts], ["应付价税合计", fmtMoney(check.purchases.invoice_total)],
        ["已核销供应商付款", fmtMoney(check.purchases.cash_paid)], ["待复核转账", check.purchases.unverified_transfers],
        ["待重新对账付款", check.purchases.unmatched_payments]] : []),
      ...(check.bank?.verified_expense ? [["已核实支出", fmtMoney(check.bank.verified_expense)]] : []),
      ...(check.bank ? [["流水收入", fmtMoney(check.bank.income)], ["流水支出", fmtMoney(check.bank.expense)],
        ["已核实收入", fmtMoney(check.bank.verified_income)], ["已匹配流水", check.bank.matched],
        ["待核对流水", check.bank.unmatched], ["缺流水的银行收款", check.bank.receipts_without_statement]] : []),
      ...(check.sales ? [["应收、收款草稿", check.sales.drafts], ["应收价税合计", fmtMoney(check.sales.invoice_total)],
        ["已登记到账", fmtMoney(check.sales.cash_received)], ["到账时已核销", fmtMoney(check.sales.applied)],
        ["到账时未核销", fmtMoney(check.sales.unapplied)]] : []),
      ...(check.sales?.advance_applied != null ? [["预收后续核销", fmtMoney(check.sales.advance_applied)],
        ["预收核销更正", fmtMoney(check.sales.advance_corrected)], ["核销占用金额", fmtMoney(check.sales.advance_reserved)],
        ["待过账核销及更正", check.sales.advance_pending]] : []),
      ...(check.sales?.return_credit != null ? [["退货抵减", fmtMoney(check.sales.return_credit)],
        ["冲减应收", fmtMoney(check.sales.receivable_offset)], ["转入客户余额", fmtMoney(check.sales.released_to_advance)],
        ["待核对退货", check.sales.pending_returns]] : []),
      ...(check.sales?.quantity_only_returns ? [["仅登记数量的退货", check.sales.quantity_only_returns]] : []),
      ...(check.sales?.refunds != null ? [["已确认客户退款", fmtMoney(check.sales.refunds)],
        ["待确认退款金额", fmtMoney(check.sales.refund_held)], ["待确认退款", check.sales.pending_refunds],
        ["待重新对账退款", check.sales.unmatched_refunds]] : []),
    ].map(([label, value]) => <div key={label}><div className="k">{label}</div><div className="v">{value}</div></div>)}</div>
    {!!check.sales?.pending_returns && <p className="small">请到销售退货单逐笔核对已开票退货及抵减凭证。</p>}
    {!!(check.sales?.pending_refunds || check.sales?.unmatched_refunds) &&
      <p className="small">客户退款待复核，请在银行流水中核对原支出，或由登记人撤回有误的待核对记录。</p>}
    {check.purchases && (check.purchases.unmatched_payments > 0 || check.purchases.unverified_transfers > 0) &&
      <p className="small">请先核对待确认转账或重新匹配已解除关联的支出流水，完成后再关闭期间。</p>}
    {check.costs?.blocking && <p className="small">请到“账簿与报表”选中本期，复核销售成本结转及对应凭证。</p>}
    {check.costs?.status === "disabled" && <p className="small muted">本期未启用销售成本结转，内部核对未包含此项。</p>}
    {check.bank && !check.blocking && (check.bank.unmatched > 0 || check.bank.receipts_without_statement > 0) &&
      <p className="small">仍有银行流水或收款待核对。该提醒不阻止内部关账，关账后如需调整请先重新开放期间。</p>}
  </section>;
}

export function PeriodEvidence({ value }: { value: unknown }) {
  if (!value || typeof value !== "object" || !("checked_at" in value)) return null;
  return <CloseSummary check={value as CloseCheck} />;
}

