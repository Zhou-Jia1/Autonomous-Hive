import type { BusinessRecord, User } from "./api";
import { compareDecimals, isDecimalString } from "./decimal-model";
import { restoreDomainCommand } from "./domain-command";
import type { DomainCommand } from "./domain-command";

export const operationsPrefix = "/procurement-operations";
export const operationSourceKinds = new Set(["purchase_return", "purchase_change", "purchase_cost_adjustment"]);
export const operationLabels: Record<string, string> = {
  purchase_return: "采购实际退货", purchase_change: "批准采购变更", purchase_cost_adjustment: "退货成本贷项",
  draft: "草稿", pending: "审批中", approved: "已批准", rejected: "已退回", archived: "已归档",
  amend: "修改数量、承诺及交期", terminate: "终止剩余履约", active: "有效", terminated: "已终止", applied: "已应用",
};
export interface OperationLedger {
  id: string; source_id: string; purchase_id: string; posting_id?: string; receipt_id?: string;
  quantity?: string; unit?: string; amount?: string; currency?: string; change_type?: string;
  budget?: string; delivery_date?: string | null; previous_change_id?: string | null;
  responsible_user_id?: string; actor_id?: string; returned_date?: string; recorded_at?: string;
  material_id?: string; material_name?: string; material_sha256?: string; material_bytes?: number;
  material_version?: number; cost_entry_id?: string; project_id?: string; adjustment_id?: string;
  active?: boolean; reason?: string; evidence?: string; source_system?: string; source_reference?: string;
}
export interface OperationCostEntry {
  id: string; project_id: string; source_id: string; purchase_id: string; purchase_receipt_id: string;
  receipt_posting_id: string; amount: string; effective_amount: string; currency: string;
}
export interface OperationsSummary {
  allocation_managed?: boolean; receipt_route_reason?: string;
  record_id: string; purchase_id: string; record_version: number; purchase_version: number;
  project_id: string | null; project_version?: number;
  effective: { quantity: string; budget: string | null; currency: string; unit: string; delivery_date?: string | null; state: string; change_id: string | null };
  gross_accepted_quantity: string; returned_quantity: string; net_accepted_quantity: string;
  returns: OperationLedger[]; changes: OperationLedger[]; cost_adjustments: OperationLedger[];
  adjustment_reversals: OperationLedger[]; cost_entries: OperationCostEntry[];
  source_records?: BusinessRecord[]; boundary: string;
  totals_visibility: "full" | "restricted"; basis_valid: boolean;
}
export function operationDecimal(value: string, label: string, zeroAllowed = false, currency?: string): string {
  if (!isDecimalString(value) || compareDecimals(value, "0") < (zeroAllowed ? 0 : 1))
    throw new Error(`${label}须为${zeroAllowed ? "非负" : "正数"}严格十进制文本，不接受空格、指数、前导零或负零。`);
  if (currency && (value.split(".")[1]?.length || 0) > (currency === "JPY" ? 0 : 2))
    throw new Error(`${label}超出${currency}允许的小数位。`);
  return value;
}
export function operationResultValid(command: { action: string; path?: string; body?: Record<string, unknown> }, value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const result = value as Record<string, unknown>;
  const record = result.record as BusinessRecord | undefined;
  const kind = { return_create: "purchase_return", change_create: "purchase_change", adjustment_create: "purchase_cost_adjustment" }[command.action];
  if (kind) return !!record?.id && Number.isInteger(record.version) && record.version > 0 && record.object_key === kind && record.values?.purchase_id === command.body?.purchase_id && Object.entries(command.body || {}).every(([field, expected]) => ["version", "idempotency_key"].includes(field) || (expected == null ? record.values[field] == null || record.values[field] === "" : record.values[field] === expected));
  const key = { return_confirm: "return", change_apply: "change", adjustment_apply: "adjustment", adjustment_reverse: "reversal" }[command.action];
  if (!key) return false;
  const ledger = result[key] as OperationLedger | undefined;
  const purchase = result.purchase as BusinessRecord | undefined;
  const summary = result.summary as OperationsSummary | undefined;
  const target = command.path?.split("/")[3];
  if (!ledger?.id || !ledger.source_id || !ledger.purchase_id || purchase?.id !== ledger.purchase_id || !Number.isInteger(purchase.version) || summary?.purchase_id !== purchase.id || !Number.isInteger(summary.purchase_version)) return false;
  if (command.action === "adjustment_reverse") return !!ledger.adjustment_id && (!target || decodeURIComponent(target) === ledger.adjustment_id) && ledger.reason === command.body?.reason && isDecimalString(ledger.amount) && !!ledger.cost_entry_id && !!ledger.currency;
  if (!record?.id || record.id !== ledger.source_id || !Number.isInteger(record.version) || (target && decodeURIComponent(target) !== ledger.source_id)) return false;
  if (command.action === "change_apply") return record.object_key === "purchase_change" && isDecimalString(ledger.quantity) && isDecimalString(ledger.budget) && !!ledger.currency && ["quantity", "budget", "currency", "unit", "change_type"].every((field) => ledger[field as keyof OperationLedger] === record.values[field]);
  if (ledger.material_id !== command.body?.material_id || !ledger.material_sha256 || !(Number(ledger.material_bytes) > 0)) return false;
  return command.action === "return_confirm"
    ? record.object_key === "purchase_return" && isDecimalString(ledger.quantity) && ledger.returned_date === command.body?.returned_date && !!ledger.posting_id
    : record.object_key === "purchase_cost_adjustment" && isDecimalString(ledger.amount) && !!ledger.cost_entry_id && ledger.amount === record.values.amount && ledger.cost_entry_id === record.values.cost_entry_id;
}
export function pendingOperations(storage: Pick<Storage, "length" | "key" | "getItem">, user: User): DomainCommand[] {
  const prefix = `hive:procurement-operations:${user.tenant_id}:${user.user_id}:`;
  const result: DomainCommand[] = [];
  for (let index = 0; index < storage.length; index++) {
    const key = storage.key(index);
    if (!key?.startsWith(prefix)) continue;
    const command = restoreDomainCommand(storage.getItem(key), key.slice(prefix.length), operationsPrefix);
    if (command) result.push(command);
  }
  return result;
}
