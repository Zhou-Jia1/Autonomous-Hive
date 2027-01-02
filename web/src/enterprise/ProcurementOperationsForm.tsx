import { useState } from "react";
import type { BusinessRecord, Member } from "./api";
import { RevenueRecordPicker } from "./RevenuePicker";
import { fulfillmentMemberId } from "./fulfillment-model";
import { memberEnabled } from "./member-status-model";
import { operationDecimal } from "./procurement-operations-model";
import type { OperationsSummary } from "./procurement-operations-model";
import type { Posting } from "./procurement-model";
import { collectionAmount } from "./revenue-model";
import { compareDecimals, isDecimalString } from "./decimal-model";

export function ProcurementOperationsForm({ purchase, summary, postings, members, disabled, onSubmit, onError }: {
  purchase: BusinessRecord; summary: OperationsSummary; postings: Posting[]; members: Member[]; disabled: boolean;
  onSubmit: (action: string, path: string, body: Record<string, unknown>) => void; onError: (message: string) => void;
}) {
  const [kind, setKind] = useState("return");
  const [postingId, setPostingId] = useState("");
  const [quantity, setQuantity] = useState("");
  const [responsible, setResponsible] = useState("");
  const [budget, setBudget] = useState(summary.effective.budget ?? "");
  const [date, setDate] = useState(summary.effective.delivery_date || "");
  const [changeType, setChangeType] = useState("amend");
  const [returnSource, setReturnSource] = useState<BusinessRecord | null>(null);
  const [costId, setCostId] = useState("");
  const [amount, setAmount] = useState("");
  const [origin, setOrigin] = useState("");
  const [reference, setReference] = useState("");
  const [reason, setReason] = useState("");
  const effectiveReturn = summary.returns.find((item) => item.source_id === returnSource?.id);
  const costs = summary.cost_entries.filter((item) => item.receipt_posting_id === effectiveReturn?.posting_id);
  return <details className="procurement-operation-form"><summary>编制退货、变更或成本贷项审批来源</summary>
    <p className="ent-note">来源创建后先上传真实文件，再从记录详情发起标准审批。批准退货仍须指定人实际确认；变更与成本贷项批准后须显式应用。原采购、验收及成本保留。</p>
    <form onSubmit={(event) => {
      event.preventDefault();
      try {
        if (!reason.trim()) throw new Error("请填写本次业务依据。");
        const base = { purchase_id: purchase.id, version: purchase.version, reason: reason.trim() };
        if (kind === "return") {
          if (!postingId || !responsible || !members.some((member) => memberEnabled(member) && fulfillmentMemberId(member) === responsible)) throw new Error("请选择原合格验收及当前有效的实际退回确认人。");
          onSubmit("return_create", "/returns", { ...base, posting_id: postingId, quantity: operationDecimal(quantity, "退货数量"), unit: summary.effective.unit, responsible_user_id: responsible });
        } else if (kind === "change") {
          onSubmit("change_create", "/changes", { ...base, expected_change_id: summary.effective.change_id, quantity: operationDecimal(quantity, "新批准数量", true), budget: operationDecimal(budget, "新批准承诺金额", true, summary.effective.currency), currency: summary.effective.currency, unit: summary.effective.unit, delivery_date: date || null, change_type: changeType });
        } else {
          const cost = costs.find((item) => item.id === costId);
          if (!effectiveReturn || !cost || !origin.trim() || !reference.trim()) throw new Error("请选择已实际确认的退货及匹配的原成本，并填写贷项资料来源和凭证编号。");
          onSubmit("adjustment_create", "/cost-adjustments", { ...base, return_id: effectiveReturn.id, cost_entry_id: cost.id, amount: collectionAmount(amount, cost.currency), currency: cost.currency, source_system: origin.trim(), source_reference: reference.trim() });
        }
      } catch (cause) { onError((cause as Error).message); }
    }}><fieldset disabled={disabled}>
      <label>新审批来源类别<select aria-label="新审批来源类别" value={kind} onChange={(event) => { setKind(event.target.value); setQuantity(""); setReason(""); }}>
        <option value="return">实际退货方案</option><option value="change">采购变更或终止</option><option value="adjustment" disabled={!summary.project_id}>退货成本贷项或纠错</option>
      </select></label>
      <p>关联原采购：{purchase.title} · 当前版本 v{purchase.version} · 单位 {summary.effective.unit} · 币种 {summary.effective.currency}</p>
      {kind === "return" && <>
        <label>原合格验收登记<select required aria-label="原合格验收登记" value={postingId} onChange={(event) => setPostingId(event.target.value)}><option value="">请选择实际合格登记</option>{postings.filter((item) => isDecimalString(item.accepted_quantity) && compareDecimals(item.accepted_quantity, "0") > 0).map((item, index) => <option key={item.id} value={item.id}>原验收登记 {index + 1} · 合格 {item.accepted_quantity} {summary.effective.unit}{item.created_at ? ` · ${item.created_at.slice(0, 10)}` : ""}</option>)}</select></label>
        <label>退回数量<input required aria-label="退回数量" inputMode="decimal" value={quantity} onChange={(event) => setQuantity(event.target.value)}/></label>
        <label>指定实际退回确认人<select required aria-label="指定实际退回确认人" value={responsible} onChange={(event) => setResponsible(event.target.value)}><option value="">选择当前有效成员</option>{members.filter(memberEnabled).map((member) => <option key={fulfillmentMemberId(member)} value={fulfillmentMemberId(member)}>{member.name}</option>)}</select></label>
        <p className="ent-muted">仅本人可确认实际退回。批准方案或待确认记录均不提前扣减净合格量。</p>
      </>}
      {kind === "change" && <>
        <label>变更方式<select aria-label="变更方式" value={changeType} onChange={(event) => setChangeType(event.target.value)}><option value="amend">修改数量、承诺及交期</option><option value="terminate">终止剩余履约</option></select></label>
        <label>新批准总数量<input required aria-label="新批准总数量" inputMode="decimal" value={quantity} onChange={(event) => setQuantity(event.target.value)}/></label>
        <label>新批准承诺金额<input required aria-label="新批准承诺金额" inputMode="decimal" value={budget} onChange={(event) => setBudget(event.target.value)}/></label>
        <label>新要求交期<input type="date" aria-label="新要求交期" value={date} onChange={(event) => setDate(event.target.value)}/></label>
        <p className="ent-muted">基于当前生效头 {summary.effective.change_id || "原采购"} 编制。终止后停止补验，须另行批准修改才能继续。原承诺仅在应用成功时被继替。</p>
      </>}
      {kind === "adjustment" && <>
        <RevenueRecordPicker objectKey="purchase_return" label="成本贷项退货来源" value={returnSource} referenceOnly refreshToken={summary.purchase_version} onChange={(source) => { if (source?.id !== returnSource?.id) setCostId(""); setReturnSource(source); }}/>
        {returnSource && !effectiveReturn && <p className="ent-error">所选来源尚未实际确认退回，或属于其他采购，不能用于成本贷项。</p>}
        <label>匹配的原成本账项<select required aria-label="匹配的原成本账项" value={costId} onChange={(event) => setCostId(event.target.value)}><option value="">选择同一原验收的有效成本</option>{costs.map((cost) => <option key={cost.id} value={cost.id}>{cost.id} · 原额 {cost.amount} · 当前有效 {cost.effective_amount} {cost.currency}</option>)}</select></label>
        <label>明确成本减少金额<input required aria-label="明确成本减少金额" inputMode="decimal" value={amount} onChange={(event) => setAmount(event.target.value)}/></label>
        <label>贷项或更正资料来源<input required maxLength={100} aria-label="贷项或更正资料来源" value={origin} onChange={(event) => setOrigin(event.target.value)}/></label>
        <label>资料凭证编号<input required maxLength={300} aria-label="资料凭证编号" value={reference} onChange={(event) => setReference(event.target.value)}/></label>
        <p className="ent-muted">金额由真实贷项或纠错资料明确；数量比例不生成金额。成本下降而承诺不变时，待履行承诺可能增加，不能据此认为预算已释放。</p>
      </>}
      <label>本次业务依据<textarea required maxLength={2000} aria-label="本次业务依据" value={reason} onChange={(event) => setReason(event.target.value)}/></label>
      <button className="ent-button primary">保存审批草稿并打开来源</button>
    </fieldset></form>
  </details>;
}
