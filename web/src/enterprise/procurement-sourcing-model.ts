import type { BusinessRecord, User } from "./api";
import type { DomainCommand } from "./domain-command";
import { restoreDomainCommand } from "./domain-command";

export const sourcingPrefix = "/procurement-sourcing";
export const sourcingSourceKinds = new Set(["supplier_quote", "purchase_order_source"]);
export const sourcingGeneratedKinds = new Set(["purchase_order_source"]);
export interface SourcingEffective {
  quantity: string; unit: string; currency: string; budget: string | null;
  change_id: string | null; state: string; delivery_date?: string | null;
}
export interface SupplierQuote {
  id: string; title: string; version: number;
  supplier: { id: string; title: string; company_name?: string };
  quantity: string; unit: string; currency: string;
  net_amount: string; tax_amount: string; freight_amount: string; total_amount: string;
  tax_terms: string; valid_from: string; valid_until: string; delivery_date: string;
  delivery_terms: string; payment_terms: string;
  material: { id: string; sha256: string; bytes: number; version: number };
  eligible: boolean; issues: string[];
}
export interface PurchaseOrderIssue {
  id: string; order_id: string; order_number: string; revision: number;
  source_id: string; purchase_id: string; previous_issue_id: string | null;
  quantity: string; unit: string; currency: string; total_amount: string;
  net_amount: string; tax_amount: string; freight_amount: string;
  issue_date: string; supplier_id: string; selected_quote_id: string;
  material_id?: string; material_sha256?: string; material_bytes?: number;
  supplier_name?: string; selection_reason?: string; single_source_reason?: string; comparison_snapshot?: unknown;
  tax_terms?: string; delivery_date?: string; delivery_terms?: string; payment_terms?: string;
}
export interface ExternalOrderMapping {
  id: string; order_id: string; source_id?: string; source_system: string;
  external_order_number: string; material_id: string;
  material_sha256?: string; material_bytes?: number; evidence: string;
}
export interface SourcingSummary {
  record: BusinessRecord; purchase: BusinessRecord; effective_purchase: SourcingEffective;
  quotes: SupplierQuote[]; current_order: PurchaseOrderIssue | null;
  orders: PurchaseOrderIssue[]; mapping: ExternalOrderMapping | null;
  needs_revision: boolean;
  actions: { create_order: boolean; issue: boolean; map_external: boolean };
  action_reasons?: Record<string, string>;
  boundary: string;
}
export interface QuoteComparison {
  purchase: BusinessRecord; effective_purchase: SourcingEffective; quotes: SupplierQuote[];
  comparable: boolean; comparison_notes: string[]; boundary: string;
}
export function sourcingResultValid(command: { action: string; path?: string; body?: Record<string, unknown> }, value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const result = value as { record?: BusinessRecord; order?: PurchaseOrderIssue; mapping?: ExternalOrderMapping; summary?: SourcingSummary };
  const record = result.record;
  if (!record?.id || record.object_key !== "purchase_order_source" || !record.values || !Number.isInteger(record.version) || record.version < 1) return false;
  if (command.action === "order_create") return record.values.purchase_id === command.body?.purchase_id && record.values.selected_quote_id === command.body?.selected_quote_id && (!command.body?.selection_reason || record.values.selection_reason === command.body.selection_reason);
  const source = command.path?.split("/")[3];
  if (!source || decodeURIComponent(source) !== record.id || result.summary?.purchase?.id !== record.values.purchase_id) return false;
  if (command.action === "order_issue") return !!result.order?.id && !!result.order.order_id && Number.isInteger(result.order.revision) && result.order.revision > 0 && result.order.source_id === record.id && result.order.purchase_id === record.values.purchase_id && result.order.order_number === command.body?.order_number && result.order.issue_date === command.body?.issue_date && result.order.material_id === command.body?.material_id && !!result.order.material_sha256 && Number(result.order.material_bytes) > 0;
  if (command.action === "order_map") return !!result.mapping?.id && !!result.mapping.order_id && result.mapping.source_id === record.id && result.mapping.source_system === command.body?.source_system && result.mapping.external_order_number === command.body?.external_order_number && result.mapping.material_id === command.body?.material_id && !!result.mapping.material_sha256 && Number(result.mapping.material_bytes) > 0 && result.mapping.evidence === command.body?.evidence;
  return false;
}
export function pendingSourcing(storage: Pick<Storage, "length" | "key" | "getItem">, user: User): DomainCommand[] {
  const prefix = `hive:procurement-sourcing:${user.tenant_id}:${user.user_id}:`;
  const result: DomainCommand[] = [];
  for (let index = 0; index < storage.length; index++) {
    const key = storage.key(index); if (!key?.startsWith(prefix)) continue;
    const item = restoreDomainCommand(storage.getItem(key), key.slice(prefix.length), sourcingPrefix);
    if (item) result.push(item);
  }
  return result;
}
