import type { BusinessRecord, User } from "./api";
import { permitted } from "./permission-model";

export const revenueKinds = new Set([
  "contract",
  "contract_obligation",
  "project",
  "deliverable",
  "receivable",
]);
export type EntryType = "acceptance" | "recognition" | "receipt" | "match";
export type RevenueAction =
  "accept" | "recognize" | "collection" | "reconcile" | "reverse";
export interface RevenueEntry {
  id: string;
  active: boolean;
  status: string;
  main_record_id?: string;
  main_record_version?: number;
  contract_id?: string;
  obligation_id?: string;
  project_id?: string;
  deliverable_id?: string;
  receivable_id?: string;
  customer_id?: string;
  payer_customer_id?: string;
  customer_snapshot?: Record<string, unknown>;
  payer_snapshot?: Record<string, unknown>;
  acceptance_id?: string;
  recognition_id?: string;
  receipt_id?: string;
  material_id?: string;
  material_name?: string;
  material_sha256?: string;
  material_bytes?: number;
  amount?: string;
  currency?: string;
  source_system?: string;
  source_reference?: string;
  accepted_date?: string;
  recognized_date?: string;
  received_date?: string;
  confirmed_by?: string;
  evidence?: string;
  reason?: string;
  entry_type?: EntryType;
  entry_id?: string;
  differences?: string[];
  current_differences?: string[];
  created_at?: string;
}
export interface RevenueSummary {
  record_id: string;
  record_version: number;
  object_key: string;
  totals_visibility: "full" | "restricted";
  currency?: string | null;
  totals: Record<string, string | null>;
  acceptances: RevenueEntry[];
  recognitions: RevenueEntry[];
  receipts: RevenueEntry[];
  matches: RevenueEntry[];
  reversals: RevenueEntry[];
  boundary: string;
  differences_by_currency?: Record<string, string>;
}
export interface RevenueResult {
  record: BusinessRecord;
  summary: RevenueSummary;
  replayed: boolean;
}
export interface RevenueCommand {
  action: RevenueAction;
  record_id: string;
  path: string;
  body: Record<string, unknown> & { version: number; idempotency_key: string };
  created_at: string;
}
export interface BusinessMaterial {
  id: string;
  record_id: string;
  name: string;
  sha256: string;
  bytes: number;
  created_at: string;
}
export interface MaterialCommand {
  record_id: string;
  version: number;
  idempotency_key: string;
  name: string;
  bytes: number;
  sha256: string;
}
export function materialMatchesCommand(
  material: BusinessMaterial | null,
  command: MaterialCommand,
): boolean {
  return (
    !!material &&
    material.record_id === command.record_id &&
    material.name === command.name &&
    material.bytes === command.bytes &&
    material.sha256 === command.sha256
  );
}
export const revenueActions: RevenueAction[] = [
  "accept",
  "recognize",
  "collection",
  "reconcile",
  "reverse",
];
export function fullReadable(record: BusinessRecord): boolean {
  return (
    !record.access ||
    (record.schema_snapshot || []).every((field) =>
      record.access!.readable_fields.includes(field.key),
    )
  );
}
export function fullDomain(record: BusinessRecord): boolean {
  return fullReadable(record) && permitted(record, "domain");
}
export function revenueSourceAllowed(record: BusinessRecord): boolean {
  return record.object_key === "customer"
    ? fullReadable(record) && permitted(record, "read")
    : fullDomain(record);
}
export function canonicalSourceOptions(
  items: BusinessRecord[],
  selected: BusinessRecord | null,
): BusinessRecord[] {
  return selected
    ? [selected, ...items.filter((item) => item.id !== selected.id)]
    : items;
}
export function materialUploadReason(
  record: BusinessRecord,
  user: User,
): string | null {
  if (
    !fullDomain(record) ||
    !permitted(record, "update") ||
    (record.owner_id !== user.user_id && user.role !== "admin")
  )
    return "上传需要完整读取、领域操作及记录修改权限。";
  if (!["draft", "rejected"].includes(record.status))
    return "只有草稿或已退回的记录可以上传；交付成果请先上传实际文件，再发起审批。";
  if (record.active_process_id) return "流程处理中不能上传材料。";
  if (Object.values(record.domain_locks || {}).some(Boolean))
    return "记录已有领域锁，不能再添加材料。";
  return null;
}
export function revenueStorageKey(
  user: Pick<User, "tenant_id" | "user_id">,
  recordId: string,
  action: string,
): string {
  return `hive:revenue:${user.tenant_id}:${user.user_id}:${recordId}:${action}`;
}
export function commandPath(
  recordId: string,
  action: RevenueAction,
  entry?: { type: EntryType; id: string },
): string {
  if (action === "accept")
    return `/revenue/deliverables/${encodeURIComponent(recordId)}/accept`;
  if (action === "recognize")
    return `/revenue/receivables/${encodeURIComponent(recordId)}/recognize`;
  if (action === "collection") return "/revenue/collections";
  if (!entry) throw new Error("请选择需要核对的账项。");
  return action === "reconcile"
    ? `/revenue/collections/${encodeURIComponent(entry.id)}/reconcile`
    : `/revenue/entries/${entry.type}/${encodeURIComponent(entry.id)}/reverse`;
}
export function makeRevenueCommand(
  record: BusinessRecord,
  action: RevenueAction,
  values: Record<string, unknown>,
  entry?: { type: EntryType; id: string },
  key = crypto.randomUUID(),
): RevenueCommand {
  return {
    action,
    record_id: record.id,
    path: commandPath(record.id, action, entry),
    body: { ...values, version: record.version, idempotency_key: key },
    created_at: new Date().toISOString(),
  };
}
export function restoreRevenueCommand(
  raw: string | null,
  recordId: string,
): RevenueCommand | null {
  if (!raw) return null;
  try {
    const command = JSON.parse(raw) as RevenueCommand;
    if (
      !revenueActions.includes(command.action) ||
      command.record_id !== recordId ||
      !command.body ||
      !Number.isInteger(command.body.version) ||
      command.body.version < 1 ||
      typeof command.body.idempotency_key !== "string" ||
      !command.body.idempotency_key
    )
      return null;
    if (
      command.action === "reverse"
        ? !/^\/revenue\/entries\/(acceptance|recognition|receipt|match)\/[^/]+\/reverse$/.test(
            command.path,
          )
        : command.action === "reconcile"
          ? !/^\/revenue\/collections\/[^/]+\/reconcile$/.test(command.path)
          : command.path !== commandPath(recordId, command.action)
    )
      return null;
    return command;
  } catch {
    return null;
  }
}
export function restoreMaterialCommand(
  raw: string | null,
  recordId: string,
): MaterialCommand | null {
  if (!raw) return null;
  try {
    const command = JSON.parse(raw) as MaterialCommand;
    return command.record_id === recordId &&
      Number.isInteger(command.version) &&
      command.version > 0 &&
      typeof command.idempotency_key === "string" &&
      !!command.idempotency_key &&
      typeof command.name === "string" &&
      Number.isInteger(command.bytes) &&
      command.bytes >= 0 &&
      /^[a-f0-9]{64}$/.test(command.sha256)
      ? command
      : null;
  } catch {
    return null;
  }
}
export function entryRecordId(
  entry: RevenueEntry,
  type: EntryType,
): string | undefined {
  return (
    entry.main_record_id ||
    (type === "acceptance" ? entry.deliverable_id : entry.receivable_id)
  );
}
export function collectionAmount(value: string, currency: string): string {
  const amount = value.trim();
  if (
    !/^(?:0|[1-9]\d*)(?:\.\d+)?$/.test(amount) ||
    !/[1-9]/.test(amount) ||
    amount.length > 80
  )
    throw new Error(
      "金额须为正的十进制文本；不得使用指数、负号、前导零或千分位。",
    );
  const decimals = amount.split(".")[1]?.length || 0;
  if (decimals > (currency === "JPY" ? 0 : 2))
    throw new Error(
      currency === "JPY"
        ? "JPY 金额不允许小数。"
        : "此币种金额最多允许两位小数。",
    );
  return amount;
}
export function localDate(): string {
  const date = new Date();
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}
