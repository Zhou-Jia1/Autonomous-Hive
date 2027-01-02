import type { BusinessRecord, User } from "./api";
import type { DomainCommand } from "./domain-command";
import { restoreDomainCommand } from "./domain-command";

export const planningPrefix = "/procurement-planning";
export const planningSources = new Set(["procurement_allocation_plan", "procurement_lot_order_source"]);
export interface PlanningOrigin {
  id: string; title: string; version: number; epoch: number;
  effective: { quantity: string; unit: string; budget: string; currency: string; change_id?: string | null; delivery_date?: string | null };
  funding: { budget_id: string; budget_title?: string; department?: string; project_id?: string | null; project_title?: string; reservation_id?: string };
  responsibility_at_apply?: { user_id: string; name?: string; captured_at?: string };
  responsibility_current?: { user_id: string; name?: string };
  balance: { net_fulfilled: string; legacy_net_received: string; open_allocated: string; unallocated: string; allocatable: string; allocated_amount_cap: string; unallocated_amount_cap: string; retained_amount: string; open_legacy_coverage: string };
  legacy_order?: { id?: string; issue_id?: string; order_number: string; revision: number; adoption_state?: string; unreceived_coverage?: string } | null;
  actions?: Record<string, boolean>; action_reasons?: Record<string, string>;
}
export interface PlanningAllocation {
  id: string; line_key?: string; key?: string; origin_purchase_id?: string; purchase_id?: string;
  origin_title?: string; quantity: string; unit: string; amount_cap: string; currency: string;
  net_received?: string; returned?: string; ordered_open?: string; remaining?: string; remaining_quantity?: string;
  unspent_amount_cap?: string; released_quantity?: string; released_amount?: string;
  active_quantity?: string; active_amount_cap?: string; available_to_order?: string; current_cost?: string;
  responsibility_at_apply?: { user_id: string; name?: string }; responsibility_current?: { user_id: string; name?: string };
}
export interface PlanningOrderLine {
  id: string; allocation_id: string; purchase_id?: string; origin_purchase_id?: string; origin_title?: string;
  quantity: string; unit: string; currency: string; total_amount: string; net_amount?: string; tax_amount?: string;
  freight_amount?: string; delivery_date?: string; delivery_terms?: string; payment_terms?: string; tax_terms?: string;
  quote_id?: string; net_received?: string; remaining_quantity?: string;
}
export interface PlanningOrder {
  id: string; order_id?: string; source_id: string; order_number: string; revision: number; version: number;
  origin_ids?: string[];
  lines: PlanningOrderLine[]; total_amount?: string; currency?: string; state?: string; status?: string;
  supplier_name?: string; material_sha256?: string;
  closed?: boolean; actions?: Record<string, boolean>; action_reasons?: Record<string, string>;
}
export interface PlanningReceiptChild {
  receipt_id: string; allocation_id?: string; order_line_id: string; purchase_id?: string; origin_title?: string;
  record?: BusinessRecord; version?: number; status?: string; accepted_quantity: string; rejected_quantity: string;
  posting_id?: string; material_ids?: string[]; has_materials?: boolean;
}
export interface PlanningReceiptBatch {
  id: string; version: number; order_id: string; state?: string; status?: string;
  posted?: boolean;
  lines?: PlanningReceiptChild[]; receipts?: PlanningReceiptChild[]; children?: PlanningReceiptChild[];
  actions?: Record<string, boolean>; action_reasons?: Record<string, string>;
}
export interface PlanningLot {
  id: string; title: string; version: number; state: string; allocations: PlanningAllocation[];
  current_order: PlanningOrder | null; orders: PlanningOrder[]; receipts: PlanningReceiptBatch[];
  current_orders?: PlanningOrder[];
  returns?: Array<Record<string, unknown>>; actions?: Record<string, boolean>; action_reasons?: Record<string, string>;
  totals_by_currency?: Record<string, string>;
}
export interface PlanningSummary {
  record: BusinessRecord; anchor: { kind: string; id: string; record_id: string };
  plan?: { id?: string; source_id?: string; application_id?: string; version?: number; state?: string } | null;
  origins: PlanningOrigin[]; lots: PlanningLot[];
  applications?: Array<Record<string, unknown>>; releases?: Array<Record<string, unknown>>; adoptions?: Array<Record<string, unknown>>;
  actions: Record<string, boolean>; action_reasons?: Record<string, string>; visibility?: string; boundary: string;
}
export interface OriginDraft { state: PlanningOrigin; retained_amount: string; retained_reason: string; adopt: boolean }
export interface LotDraft { key: string; title: string }
export interface AllocationDraft { key: string; purchase_id: string; lot_key: string; quantity: string; amount_cap: string; item_label: string }
export interface ReleaseDraft { allocation_id: string; quantity: string; amount: string; close_order_id?: string }
export function planningOriginId(line: PlanningAllocation) { return line.origin_purchase_id || line.purchase_id || ""; }
export function originVersions(facts: PlanningSummary, ids?: string[]) { return Object.fromEntries(facts.origins.filter((origin) => !ids || ids.includes(origin.id)).map((origin) => [origin.id, origin.version])); }
export function receiptChildren(batch: PlanningReceiptBatch) { return batch.lines || batch.receipts || batch.children || []; }
export function planBody(origins: OriginDraft[], lots: LotDraft[], lines: AllocationDraft[], releases: ReleaseDraft[], reason: string) {
  return { version: origins[0]?.state.version, origins: origins.map((origin) => ({ purchase_id: origin.state.id, version: origin.state.version, expected_epoch: origin.state.epoch, retained_amount: origin.retained_amount, retained_reason: origin.retained_reason.trim(), ...(origin.adopt && origin.state.legacy_order ? { adopt_issue_id: origin.state.legacy_order.issue_id || origin.state.legacy_order.id } : {}) })), lots, lines, releases: releases.map(({ close_order_id, ...line }) => ({ ...line, ...(close_order_id ? { close_order_id } : {}) })), reason: reason.trim() };
}
export function planningResultValid(command: DomainCommand, value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const result = value as { record?: BusinessRecord; plan?: { id?: string }; application?: { id?: string }; order?: PlanningOrder; batch?: PlanningReceiptBatch; receipts?: BusinessRecord[]; postings?: Array<{ id?: string; receipt_id?: string }>; bindings?: Array<{ posting_id?: string; receipt_id?: string }>; receipt_batch?: PlanningReceiptBatch; result?: unknown };
  if (command.action === "plan_create") return result.record?.object_key === "procurement_allocation_plan" && !!result.record.id && Number.isInteger(result.record.version);
  if (command.action === "plan_apply") return !!(result.plan?.id || result.application?.id);
  if (command.action === "lot_order_create") return result.record?.object_key === "procurement_lot_order_source" && !!result.record.id;
  if (command.action === "lot_order_issue") return !!result.order?.id && result.order.order_number === command.body.order_number && Array.isArray(result.order.lines) && result.order.lines.length > 0;
  if (command.action === "receipt_prepare") { const batch = result.batch || result.receipt_batch; const count = (command.body.lines as unknown[] | undefined)?.length; return !!batch?.id && !!count && receiptChildren(batch).length === count && result.receipts?.length === count && receiptChildren(batch).every((child) => result.receipts!.some((record) => record.id === child.receipt_id && record.object_key === "purchase_receipt" && Number.isInteger(record.version))); }
  if (command.action === "receipt_post") { const wanted = Object.keys(command.body.receipt_versions as Record<string, number> || {}); return wanted.length > 0 && Array.isArray(result.postings) && Array.isArray(result.bindings) && wanted.every((id) => result.postings!.some((posting) => !!posting.id && posting.receipt_id === id && result.bindings!.some((binding) => binding.receipt_id === id && binding.posting_id === posting.id))); }
  return false;
}
export function pendingPlanning(storage: Pick<Storage, "length" | "key" | "getItem">, user: User): DomainCommand[] {
  const prefix = `hive:procurement-planning:${user.tenant_id}:${user.user_id}:`; const result: DomainCommand[] = [];
  for (let index = 0; index < storage.length; index++) { const key = storage.key(index); if (!key?.startsWith(prefix)) continue; const item = restoreDomainCommand(storage.getItem(key), key.slice(prefix.length), planningPrefix); if (item) result.push(item); }
  return result;
}
