import type { BusinessRecord } from "./api";
import type { DomainCommand } from "./domain-command";

export const financePrefix = "/procurement-settlement";
export const financeSources = new Set([
  "buyer_finance_profile", "supplier_finance_profile", "supplier_account_change",
  "purchase_invoice_source", "purchase_invoice_match_source", "purchase_legacy_receipt_link",
  "purchase_economic_coverage_source", "order_invoice_capacity_change_source", "payable_payment_plan_source",
  "purchase_payment_request_source", "purchase_payment_evidence_source", "purchase_settlement_match_source",
  "purchase_settlement_correction_source", "payment_identity_correction_source", "purchase_advance_source",
  "purchase_purpose_correction_source",
]);
export interface FinanceEnvelope {
  format_version: 1; protocol: "procurement_settlement_v1";
  record_ids: string[]; fact_refs: Array<{ kind: string; id: string }>; data: Record<string, unknown>;
}
export function financeEnvelope(value: unknown): FinanceEnvelope | null {
  try {
    const body = typeof value === "string" ? JSON.parse(value) : value;
    if (!body || typeof body !== "object" || body.format_version !== 1 || body.protocol !== "procurement_settlement_v1"
      || !Array.isArray(body.record_ids) || body.record_ids.some((id: unknown) => typeof id !== "string" || !id)
      || !Array.isArray(body.fact_refs) || body.fact_refs.some((ref: { kind?: unknown; id?: unknown }) => !ref || typeof ref.kind !== "string" || typeof ref.id !== "string")
      || !body.data || typeof body.data !== "object" || Array.isArray(body.data)) return null;
    return body as FinanceEnvelope;
  } catch { return null; }
}
export function financeResultValid(_command: DomainCommand, value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const result = value as { record?: BusinessRecord; result?: { id?: string }; result_kind?: string; replayed?: boolean };
  if (!result.record?.id || !Number.isInteger(result.record.version) || !financeSources.has(result.record.object_key)) return false;
  return _command.action.endsWith("_create") || (!!result.result?.id && typeof result.result_kind === "string" && result.result_kind.startsWith("enterprise_") && result.result_kind !== "enterprise_records");
}
export interface FinanceItem { id: string; source_id?: string; title?: string; label?: string; legal_name?: string; legal_identity?: string; official_identity?: string; currency?: string; version?: number; epoch?: number; kind?: string; [key: string]: unknown }
export interface FinanceOptions {
  record: BusinessRecord; anchor: { kind: string; id: string; record_id: string };
  actions: Record<string, boolean>; action_reasons?: Record<string, string>; reasons?: Record<string, string>;
  buyers?: FinanceItem[]; supplier_profiles?: FinanceItem[]; invoices?: FinanceItem[];
  accounts?: FinanceItem[]; payables?: FinanceItem[]; schedules?: FinanceItem[]; requests?: FinanceItem[];
  payments?: FinanceItem[]; advances?: FinanceItem[]; cases?: FinanceItem[];
  orders?: FinanceItem[]; receipts?: FinanceItem[]; costs?: FinanceItem[];
  legacy_receipts?: FinanceItem[]; settlement_lines?: FinanceItem[]; execution_observations?: FinanceItem[];
  coverages?: FinanceItem[]; coverage_releases?: FinanceItem[]; adjustments?: FinanceItem[];
  origin_versions?: Record<string, number>; visibility?: string; boundary?: string;
  financial_floor?: unknown;
}
export function financeLabel(item: FinanceItem): string {
  if (item.label) return item.label;
  const text = item.legal_name || item.official_identity || (typeof item.mask === "string" ? item.mask : "") || (typeof item.source_reference === "string" ? item.source_reference : "") || (typeof item.description === "string" ? item.description : "") || item.title || item.legal_identity || "已核验的业务来源";
  const amount = [item.current_amount, item.effective_amount, item.debt_amount, item.amount].find((value) => typeof value === "string");
  return `${text}${typeof amount === "string" ? ` · ${amount}` : ""}${item.currency ? ` ${item.currency}` : ""}`;
}
export function financeMoney(value: unknown): string { return typeof value === "string" ? value : "待核对"; }
export function positiveFinanceAmount(value: unknown): value is string { return typeof value === "string" && /^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$/.test(value) && /[1-9]/.test(value); }
export function ordinaryFinancePayments(items: FinanceItem[]): FinanceItem[] { return items.filter((item) => !item.advance_id); }
export function financePaymentsForAdvance(items: FinanceItem[], advanceId: string): FinanceItem[] { return advanceId ? items.filter((item) => item.advance_id === advanceId) : []; }
export function availableFinancePayments(items: FinanceItem[]): FinanceItem[] { return items.filter((item) => positiveFinanceAmount(item.available_amount)).map((item) => ({ ...item, label: `${financeLabel(item)} · 未分配本金 ${item.available_amount} ${item.currency || ""}` })); }
export function transferableFinanceAdvances(items: FinanceItem[]): FinanceItem[] { return items.filter((item) => positiveFinanceAmount(item.remaining_amount)).map((item) => ({ ...item, label: `${financeLabel(item)} · 未核转本金 ${item.remaining_amount} ${item.currency || ""}` })); }
export function ordinaryReversibleFinanceLines(items: FinanceItem[]): FinanceItem[] { return items.filter((item) => item.ordinary_reversal_supported === true && !item.reversed); }
export function financeAction(facts: FinanceOptions, action: string): boolean { return facts.actions?.[action] === true; }
export function normalizeInvoiceOptions(facts: FinanceOptions): FinanceOptions {
  return { ...facts,
    orders: (facts.orders || []).map((item) => ({ ...item, id: item.id || `${(item.order_ref as Record<string, string>)?.issue_id || ""}:${(item.order_ref as Record<string, string>)?.order_line_id || "legacy"}` })),
    receipts: [...new Map((facts.receipts || []).map((item) => {
      const id = item.id || `${item.posting_id || ""}:${item.binding_id || item.legacy_link_id || ""}`;
      return [id, { ...item, id }] as const;
    })).values()],
  };
}
export function financeReceiptsForOrder(facts: FinanceOptions, selectedId: string): FinanceItem[] {
  const order = facts.orders?.find((item) => item.id === selectedId);
  const ref = order?.order_ref as Record<string, string> | undefined;
  if (!ref) return [];
  const scope = order?.scope as { allocation_id?: string } | undefined;
  return (facts.receipts || []).filter((receipt) => {
    const candidate = receipt.order_ref as Record<string, string> | undefined;
    if (!candidate || candidate.kind !== ref.kind || candidate.order_id !== ref.order_id) return false;
    if (ref.kind === "legacy") return candidate.issue_id === ref.issue_id;
    const boundOrder = facts.orders?.find((item) => {
      const current = item.order_ref as Record<string, string> | undefined;
      return current?.issue_id === candidate.issue_id && current?.order_line_id === candidate.order_line_id;
    });
    return !!scope?.allocation_id && (boundOrder?.scope as { allocation_id?: string } | undefined)?.allocation_id === scope.allocation_id;
  });
}
