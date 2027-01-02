import type { BusinessRecord, User } from "./api";

export type ProcurementAction = "reserve" | "release" | "post";
export interface ProcurementRecord extends BusinessRecord {
  domain_locks?: Record<string, unknown>;
}
export interface Reservation {
  id: string;
  status: string;
  amount: string;
  currency?: string;
  budget_record_id?: string;
  budget_id?: string;
  purchase_id?: string;
  purchase_record_id?: string;
  created_at?: string;
  released_at?: string | null;
  reason?: string;
}
export interface Posting {
  id: string;
  receipt_id?: string;
  accepted_quantity?: string;
  rejected_quantity?: string;
  created_at?: string;
}
export interface ProcurementSummary {
  kind: "purchase" | "budget" | "receipt";
  record_id: string;
  currency?: string | null;
  planned_amount?: string;
  reserved_amount?: string | null;
  available_amount?: string | null;
  visible_reserved_amount?: string;
  balance_visibility?: "full" | "visible_reservations";
  ordered_quantity?: string;
  original_ordered_quantity?: string;
  original_budget?: string | null;
  gross_accepted_quantity?: string;
  returned_quantity?: string;
  net_accepted_quantity?: string;
  receipt_allowed?: boolean;
  allocation_managed?: boolean;
  receipt_route_reason?: string;
  totals_visibility?: "full" | "restricted";
  effective?: { quantity: string; budget: string | null; state: string; change_id: string | null } | null;
  accepted_quantity?: string;
  rejected_quantity?: string;
  remaining_quantity?: string;
  reservation?: Reservation | null;
  reservations?: Reservation[];
  postings?: Posting[];
  purchase_id?: string | null;
  purchase_summary?: ProcurementSummary;
  budget_summary?: ProcurementSummary;
  posting?: Posting | null;
}
export interface ProcurementResult {
  reservation?: Reservation;
  posting?: Posting;
  purchase: ProcurementRecord;
  receipt?: ProcurementRecord;
  summary: ProcurementSummary;
  replayed: boolean;
}
export interface PendingCommand {
  action: ProcurementAction;
  path: string;
  body: {
    version: number;
    idempotency_key: string;
    budget_record_id?: string;
    reason?: string;
  };
  created_at: string;
}

export const procurementKinds = new Set([
  "budget_plan",
  "purchase_request",
  "purchase_receipt",
]);

export function decimalLabel(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  const text = String(value);
  const match = /^(-?)(\d+)(\.\d+)?$/.exec(text);
  return match
    ? `${match[1]}${match[2].replace(/\B(?=(\d{3})+(?!\d))/g, ",")}${match[3] || ""}`
    : text;
}

export function hasDomainLocks(record: ProcurementRecord): boolean {
  return (
    !!record.domain_locks && Object.values(record.domain_locks).some(Boolean)
  );
}

export function actionAvailability(
  record: ProcurementRecord,
  summary: ProcurementSummary | null,
  action: ProcurementAction,
  canManage: boolean,
): string | null {
  if (action === "post" && record.object_key !== "purchase_receipt")
    return "只有采购验收记录可以登记验收。";
  if (action !== "post" && record.object_key !== "purchase_request")
    return "预算占用与释放须从采购申请发起。";
  if (!canManage) return "只有记录所有者或团队管理员可以处理采购操作。";
  if (!summary) return "请先读取最新采购状态。";
  if (summary.allocation_managed || summary.purchase_summary?.allocation_managed)
    return summary.receipt_route_reason || summary.purchase_summary?.receipt_route_reason || "此需求已纳入采购分配，请从执行批次统一办理。";
  if (record.active_process_id)
    return "业务流程仍在处理中，请等待本次流程结束。";
  if (action === "reserve") {
    if (!["draft", "rejected", "approved"].includes(record.status))
      return "当前采购状态不能占用预算。";
    if (isReserved(summary.reservation))
      return "本采购已有有效预算占用，请勿重复占用。";
    if (
      record.values.budget === undefined ||
      record.values.budget === null ||
      record.values.budget === ""
    )
      return "请先填写采购申请的预算金额。";
    if (!record.values.currency) return "请先填写采购申请的币种。";
  }
  if (action === "release") {
    if (!["draft", "rejected"].includes(record.status))
      return "只有草稿或已退回的采购申请可以释放预算。";
    if (!isReserved(summary.reservation))
      return "当前没有可释放的有效预算占用。";
  }
  if (action === "post") {
    if (summary.totals_visibility === "restricted") return "完整关联读取权限不足，验收余量未知。";
    if (summary.receipt_allowed === false) return "当前采购已终止或验收依据不可用，请先核对批准变更。";
    if (record.status !== "approved")
      return "验收记录须先审批通过，再登记实际验收数量。";
    if (!summary.purchase_id) return "验收记录尚未关联有效采购申请。";
    if (
      summary.posting ||
      summary.postings?.some((posting) => posting.receipt_id === record.id)
    )
      return "此验收记录已登记，不需要重复登记。";
  }
  return null;
}

export function pendingKey(
  user: Pick<User, "tenant_id" | "user_id">,
  recordId: string,
): string {
  return `hive:procurement:${user.tenant_id}:${user.user_id}:${recordId}`;
}

export function commandFor(
  record: ProcurementRecord,
  action: ProcurementAction,
  input: { budgetId?: string; reason?: string },
  key = crypto.randomUUID(),
): PendingCommand {
  if (action === "reserve" && !input.budgetId)
    throw new Error("请选择已批准的同币种预算。");
  if (action === "release" && !input.reason?.trim())
    throw new Error("请填写释放原因。");
  const path =
    action === "post"
      ? `/procurement/receipts/${encodeURIComponent(record.id)}/post`
      : `/procurement/${encodeURIComponent(record.id)}/${action}`;
  return {
    action,
    path,
    body: {
      version: record.version,
      idempotency_key: key,
      ...(action === "reserve" ? { budget_record_id: input.budgetId } : {}),
      ...(action === "release" ? { reason: input.reason!.trim() } : {}),
    },
    created_at: new Date().toISOString(),
  };
}

export function restoreCommand(
  value: string | null,
  record: ProcurementRecord,
): PendingCommand | null {
  if (!value) return null;
  try {
    const parsed = JSON.parse(value) as PendingCommand;
    if (
      !["reserve", "release", "post"].includes(parsed.action) ||
      !parsed.body ||
      !Number.isInteger(parsed.body.version) ||
      parsed.body.version < 1 ||
      typeof parsed.body.idempotency_key !== "string" ||
      !parsed.body.idempotency_key
    )
      return null;
    const expected =
      parsed.action === "post"
        ? `/procurement/receipts/${encodeURIComponent(record.id)}/post`
        : `/procurement/${encodeURIComponent(record.id)}/${parsed.action}`;
    if (
      parsed.path !== expected ||
      Object.keys(parsed.body).some(
        (key) =>
          ![
            "version",
            "idempotency_key",
            "budget_record_id",
            "reason",
          ].includes(key),
      )
    )
      return null;
    if (
      parsed.action === "reserve" &&
      typeof parsed.body.budget_record_id !== "string"
    )
      return null;
    if (parsed.action === "release" && typeof parsed.body.reason !== "string")
      return null;
    return parsed;
  } catch {
    return null;
  }
}

export function isReserved(
  reservation?: Reservation | null,
): reservation is Reservation {
  return reservation?.status === "active" || reservation?.status === "reserved";
}

export function normalizeSummary(
  summary: ProcurementSummary,
): ProcurementSummary {
  if (summary.kind !== "receipt" || !summary.purchase_summary) return summary;
  const purchase = summary.purchase_summary;
  return {
    ...summary,
    currency: purchase.currency,
    ordered_quantity: purchase.ordered_quantity,
    original_ordered_quantity: purchase.original_ordered_quantity,
    original_budget: purchase.original_budget,
    gross_accepted_quantity: purchase.gross_accepted_quantity,
    returned_quantity: purchase.returned_quantity,
    net_accepted_quantity: purchase.net_accepted_quantity,
    receipt_allowed: purchase.receipt_allowed,
    allocation_managed: purchase.allocation_managed,
    receipt_route_reason: purchase.receipt_route_reason,
    totals_visibility: purchase.totals_visibility,
    effective: purchase.effective,
    accepted_quantity: purchase.accepted_quantity,
    rejected_quantity: purchase.rejected_quantity,
    remaining_quantity: purchase.remaining_quantity,
    postings: purchase.postings,
  };
}

export function procurementResultValid(command: { action: string; record_id?: string; path?: string }, value: unknown): boolean {
  const result = value as ProcurementResult | undefined;
  if (!result?.purchase?.id || !Number.isInteger(result.purchase.version) || !result.summary?.record_id) return false;
  if (command.action === "post") return !!result.posting?.id && !!result.receipt?.id && Number.isInteger(result.receipt.version) && result.posting.receipt_id === result.receipt.id && (!command.record_id || result.receipt.id === command.record_id);
  return ["reserve", "release"].includes(command.action) && !!result.reservation?.id && (!command.record_id || result.purchase.id === command.record_id);
}
