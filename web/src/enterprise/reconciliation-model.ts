import type { RevenueEntry } from "./revenue-model";
export type ReconciliationAction =
  "start" | "comment" | "assign" | "resolve" | "reopen";
export const reconciliationKinds: Record<string, string> = {
  duplicate_source: "重复来源待复核",
  receipt_difference: "凭据差异",
  overdue: "逾期未达",
};
export const reconciliationStates: Record<string, string> = {
  open: "待处理",
  in_progress: "处理中",
  resolved: "已核验关闭",
};
export const reconciliationActions: Record<ReconciliationAction, string> = {
  start: "开始处理",
  comment: "记录进展",
  assign: "转交负责人",
  resolve: "核验并关闭",
  reopen: "重新打开",
};
export const findingNames: Record<string, string> = {
  duplicate_source: "来源编号已登记",
  customer: "付款主体不同",
  currency: "币种不同",
  overpayment: "超过可核对余额",
  overdue: "截至核对日仍逾期未达",
};
export interface ReconciliationCase {
  id: string;
  version: number;
  kind: string;
  state: string;
  record_id: string;
  assignee_id: string;
  owner_id: string;
  can_manage: boolean;
  origin: {
    candidate: RevenueEntry;
    recognition_id: string;
    receipt_id?: string;
    as_of?: string;
    timezone?: string;
    findings: string[];
  };
  current: {
    findings: string[];
    balance_amount?: string;
    currency?: string;
    as_of?: string;
    due_date?: string;
    timezone?: string;
    matched?: boolean;
    receipt_active?: boolean;
  };
  history: Array<{
    action: string;
    actor_id?: string;
    at?: string;
    evidence?: string;
  }>;
  disposition?: string | null;
}
export function reconciliationCanResolve(
  item: ReconciliationCase,
  disposition: string,
  evidence: string,
) {
  return (
    !!evidence.trim() &&
    item.state !== "resolved" &&
    (disposition === "documented_not_duplicate"
      ? item.kind === "duplicate_source" && evidence.trim().length >= 20
      : item.current.findings.length === 0)
  );
}
