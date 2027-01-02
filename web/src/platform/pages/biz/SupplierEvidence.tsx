import { useState } from "react";
import { api } from "../../api/client.ts";
import { useAction } from "../../api/hooks.ts";
import { Button, Confirm, Tag } from "../../ui/kit.tsx";
import type { View } from "../entity/EntityWorkspace.tsx";

const hints: Record<string, string> = {
  approved: "线下转账后，由独立经办人登记银行交易号。此处不会向银行发送付款指令。",
  executing: "等待另一位有权限的人员核对支出流水。请勿重复转账。如银行拒付，请登记退回凭据。",
  executed: "已确认付款，原对账关联已解除。请在银行流水中重新匹配原流水，核销和凭证仍然有效。",
  failed: "已登记银行退回。本次未核销应付，如已另行办理转账，请登记新的交易号。",
  reconciled: "支出流水已核对。相关凭证可在单据链路中查看，过账状态以凭证为准。",
};
const instructions = {
  rejection: {
    label: "登记银行退回", field: "退回凭据编号和原因",
    message: "请先核实银行未扣款。登记退回后释放该笔付款所占的应付余额，不会自动重试。",
  },
  "void-approval": {
    label: "作废未执行付款", field: "作废原因",
    message: "请确认线下尚未转账。作废后释放本次申请占用的余额，再次申请须重新审批。",
  },
};

export function SupplierTransfer({ row, onDone }: { row: View; onDone: () => void }) {
  const [operation, setOperation] = useState<keyof typeof instructions | null>(null);
  const { run, busy } = useAction();
  if (row.type !== "supplier" || !hints[row.state]) return null;
  const submit = async (reason: string) => {
    if (!operation) return;
    await run(() => api.post(`/finance/payments/${row.id}/${operation}`,
      { version: row.version, confirmed: true, reason }), { success: instructions[operation].label + "成功" });
    onDone();
  };
  return <section className="card pad" aria-label="线下付款核验">
    <div className="row wrap between">
      <h3>线下付款核验</h3>
      {row._can?.bank_rejection && <Button size="sm" disabled={busy} onClick={() => setOperation("rejection")}>{instructions.rejection.label}</Button>}
      {row._can?.void_approval && <Button size="sm" disabled={busy} onClick={() => setOperation("void-approval")}>{instructions["void-approval"].label}</Button>}
    </div>
    <p className="small">{hints[row.state]}</p>
    {operation && <Confirm title={instructions[operation].label} reason reasonLabel={instructions[operation].field} danger
      message={instructions[operation].message} confirmLabel={instructions[operation].label} onConfirm={submit} onClose={() => setOperation(null)} />}
  </section>;
}

type Match = { line: number; qty_ok: boolean; price_ok: boolean; issue: string };
export function InvoiceEvidence({ value }: { value: unknown }) {
  const checks = (value as { lines?: Match[] } | null)?.lines;
  if (!Array.isArray(checks)) return <span className="muted">录入票号后执行三单匹配</span>;
  return <div className="col gap-2" aria-label="三单匹配结果">
    {checks.map(check => <div key={check.line} className="row wrap">
      <span>第 {check.line} 行</span>
      <Tag tone={check.qty_ok ? "success" : "danger"}>{check.qty_ok ? "合格数量充足" : "需更正数量或物料"}</Tag>
      {check.qty_ok && <Tag tone={check.price_ok ? "success" : "warning"}>{check.price_ok ? "价格在容差内" : "需审批价差"}</Tag>}
      {check.issue !== "匹配" && <span className="small">{check.issue}</span>}
    </div>)}
  </div>;
}

