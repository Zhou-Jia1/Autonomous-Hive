import { useState } from "react";
import type { BusinessRecord, User } from "./api";
import { compareDecimals, isDecimalString } from "./decimal-model";
import { DomainCommandStatus, makeDomainCommand, useDomainCommand } from "./domain-command";
import { localDate } from "./revenue-model";
import { operationDecimal } from "./procurement-operations-model";
import type { OperationsSummary } from "./procurement-operations-model";

export function replenishmentNumber(value: string): number {
  operationDecimal(value, "验收数量", true);
  const quantity = Number(value), represented = String(quantity);
  if (!Number.isFinite(quantity) || !isDecimalString(represented) || compareDecimals(value, represented) !== 0)
    throw new Error("现有验收使用数值字段，此数量无法无损表示；请使用可准确表示的数量，不进行自动舍入。");
  return quantity;
}
export function replenishmentResultValid(command: { body?: Record<string, unknown> }, value: unknown) {
  const envelope = value as { record?: BusinessRecord } | undefined;
  const record = envelope?.record || value as BusinessRecord | undefined;
  return !!record?.id && Number.isInteger(record.version) && record.object_key === "purchase_receipt" && record.values?.request_id === (command.body?.values as Record<string, unknown> | undefined)?.request_id;
}
export function ProcurementReplenishmentForm({ purchase, facts, user, disabled, onOpenRecord }: {
  purchase: BusinessRecord; facts: OperationsSummary; user: User; disabled: boolean; onOpenRecord: (record: BusinessRecord) => void;
}) {
  const [title, setTitle] = useState(""); const [accepted, setAccepted] = useState(""); const [rejected, setRejected] = useState("0");
  const [date, setDate] = useState(localDate); const [evidence, setEvidence] = useState("");
  const command = useDomainCommand(user, "procurement-replenishment", purchase.id, "/record-create", async () => {}, (result) => {
    if (result && typeof result === "object" && "id" in result) onOpenRecord(result as BusinessRecord);
  }, undefined, replenishmentResultValid);
  return <details className="procurement-operation-form"><summary>新建真实补货验收来源</summary>
    <p className="ent-muted">原采购固定为“{purchase.title}”。创建后上传真实验收资料，正常审批通过后，在验收详情登记新的实际验收。创建草稿不改变数量。现有验收数值字段不补回旧记录已丢失的精度。</p>
    <DomainCommandStatus command={command}/>
    {facts.allocation_managed && <p className="ent-note">{facts.receipt_route_reason || "此需求已纳入采购分配，请从执行批次统一办理。"} 在原批次登记退回后，按当前可履约份额准备补货验收；原请求恢复入口继续保留。</p>}
    {facts.effective.state === "terminated" && <p className="ent-note">当前采购已终止，须先应用新的批准修改才能继续补验。</p>}
    <form onSubmit={(event) => { event.preventDefault(); try {
      if (facts.allocation_managed) throw new Error(facts.receipt_route_reason || "此需求已纳入采购分配，请从执行批次统一办理。");
      void command.execute(makeDomainCommand("/record-create", purchase.id, "create", "/records", {
        object_key: "purchase_receipt", title: title.trim(), scope: purchase.scope,
        values: { request_id: purchase.id, accepted_quantity: replenishmentNumber(accepted), rejected_quantity: replenishmentNumber(rejected), received_date: date, evidence: evidence.trim() },
      }));
    } catch (cause) { command.setError((cause as Error).message); } }}><fieldset disabled={disabled || command.busy || !!command.pending || facts.allocation_managed || facts.effective.state === "terminated"}>
      <label>补货验收标题<input required maxLength={200} aria-label="补货验收标题" value={title} onChange={(event) => setTitle(event.target.value)}/></label>
      <label>本次实际合格数量<input required aria-label="本次实际合格数量" inputMode="decimal" value={accepted} onChange={(event) => setAccepted(event.target.value)}/></label>
      <label>本次拒收数量<input required aria-label="本次拒收数量" inputMode="decimal" value={rejected} onChange={(event) => setRejected(event.target.value)}/></label>
      <label>补货实际验收日期<input required type="date" aria-label="补货实际验收日期" value={date} onChange={(event) => setDate(event.target.value)}/></label>
      <label>补货验收依据<textarea required maxLength={2000} aria-label="补货验收依据" value={evidence} onChange={(event) => setEvidence(event.target.value)}/></label>
      <button className="ent-button">保存新验收草稿并打开审批入口</button>
    </fieldset></form>
  </details>;
}
