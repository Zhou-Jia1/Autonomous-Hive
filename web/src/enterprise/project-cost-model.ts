import type { BusinessRecord } from "./api";
import type { RevenueSummary } from "./revenue-model";
import { compareDecimals, isDecimalString } from "./decimal-model";
export interface CostEntry {
  id: string;
  active?: boolean;
  status?: string;
  entry_type?: string;
  cost_type?: string;
  source_record_id?: string;
  source_id?: string;
  expense_id?: string;
  time_record_id?: string;
  amount: string;
  effective_amount?: string;
  adjusted_amount?: string;
  currency: string;
  hours?: string;
  hourly_rate?: string;
  material_id?: string;
  material_name?: string;
  material_sha256?: string;
  evidence?: string;
  source_system?: string;
  source_reference?: string;
  reason?: string;
}
export interface CostBaseline {
  id: string;
  active?: boolean;
  baseline_record_id?: string;
  budget_id?: string;
  amount?: string;
  currency?: string;
  project_id?: string;
  status?: string;
}
export interface ProjectCostSummary {
  record_id: string;
  project_id?: string | null;
  record_version: number;
  baseline?: CostBaseline | null;
  baselines: CostBaseline[];
  totals_visibility: "full" | "restricted";
  currency?: string | null;
  totals: Record<string, string | null>;
  entries: CostEntry[];
  reversals: CostEntry[];
  income?: RevenueSummary;
  boundary: string;
}
export const costMetricNames: Array<[string, string]> = [
  ["allocated_amount", "批准分配预算"],
  ["actual_cost", "有效实际成本"],
  ["expense_cost", "费用成本"],
  ["purchase_cost", "采购验收成本"],
  ["time_cost", "工时成本"],
  ["committed_unspent", "已占用未计成本"],
  ["available_amount", "项目可用预算"],
  ["recognized_revenue", "同口径应收确认"],
  ["matched_revenue", "同口径本地匹配"],
  ["receivable_balance", "同口径应收未匹配"],
];
export function costSourceValid(
  record: BusinessRecord | null,
  projectId?: string,
): record is BusinessRecord {
  return (
    !!record &&
    record.status === "approved" &&
    !record.active_process_id &&
    (!projectId ||
      record.object_key !== "project_time_entry" ||
      record.values.project_id === projectId)
  );
}
export function exactHours(value: string, zeroAllowed = false): string {
  if (
    !isDecimalString(value) ||
    compareDecimals(value, "0") < (zeroAllowed ? 0 : 1)
  )
    throw new Error(
      zeroAllowed
        ? "费率须为非负的严格十进制文本。"
        : "工时须为正的严格十进制文本。",
    );
  return value;
}
