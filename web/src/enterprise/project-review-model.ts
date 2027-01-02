import type { BusinessRecord, User } from "./api";
import type { DomainCommand } from "./domain-command";
import { restoreDomainCommand } from "./domain-command";
import { executionDate } from "./project-execution-model";
import type { ExecutionSummary, WorkPackage } from "./project-execution-model";
import { isDecimalString } from "./decimal-model";

export const reviewPrefix = "/project-reviews";
export type ReviewMode = "reopen" | "replace_closeout";
export interface WorkDisposition {
  work_id: string;
  action: "carry" | "redo" | "drop" | "adopt_handoff";
  target_key?: string;
  handoff_id?: string;
  reason: string;
}
export interface HandoffDisposition {
  handoff_id: string;
  action: "preserve" | "transfer" | "issue" | "cancel";
  target_key?: string;
  issue_id?: string;
  assignee_id?: string;
  reason: string;
}
export interface ReviewRemaining {
  kind: "work" | "issue";
  id: string;
  assignee_id: string;
  description: string;
  due_date: string;
}
export interface ReviewCloseout {
  close_type: "complete" | "handover";
  acceptance_ids: string[];
  remaining: ReviewRemaining[];
  lessons: string;
  summary: string;
}
export interface ReviewProposal {
  scope_impact: string;
  cost_delta: string;
  currency: string;
  due_date_before: string;
  due_date_after: string;
  baseline_from_id?: string;
  baseline_to_id?: string;
  work_dispositions: WorkDisposition[];
  handoff_dispositions: HandoffDisposition[];
  issue_dispositions: Array<{ issue_id: string; action: "cancel"; reason: string }>;
  closeout?: ReviewCloseout;
}
export interface ProjectReview {
  id: string;
  source_record_id: string;
  source_record_version: number;
  source_status: string;
  mode: ReviewMode;
  state: string;
  basis_valid: boolean;
  review_reason?: string;
  from_closeout_id: string;
  target_plan_record_id?: string;
  proposal: ReviewProposal;
  reason: string;
  targets: Array<{
    target_id: string;
    assignee_id: string;
    description: string;
    due_date?: string;
    confirmed: boolean;
    acknowledgement_id?: string;
    actions?: { acknowledge?: boolean };
  }>;
  resolution?: string | null;
  old_plan_id?: string;
  old_scope?: string;
  new_scope?: string;
  plan_id?: string | null;
  closeout_id?: string | null;
  actions?: { apply?: boolean; open_record?: boolean };
}
export interface ProjectReviewSummary {
  project_id: string;
  record_id: string;
  reviews: ProjectReview[];
  visibility: "full" | "restricted";
  boundary: string;
  context?: ProjectReviewContext | null;
  context_error?: string;
}
export type ProjectReviewContext = Pick<ExecutionSummary, "record_id" | "project_id" | "record_version" | "head" | "plan" | "work_items"> & {
  governance: Pick<NonNullable<ExecutionSummary["governance"]>, "issues" | "handoffs" | "closeouts">;
  purpose: string;
};
/** Authorized historical facts may prepare a remedy, never execute old work. */
export function reviewHistoryExecution(summary: ProjectReviewSummary | null, fallback?: ExecutionSummary | null): ExecutionSummary | null {
  if (!summary || summary.visibility !== "full" || summary.context_error) return null;
  const context = summary.context === undefined ? fallback : summary.context;
  if (!context || context.project_id !== summary.project_id || context.head?.state !== "closed" || !context.plan || context.plan.id !== context.head.current_plan_id || !Array.isArray(context.work_items) || !context.governance) return null;
  return { ...context,
    plans: [context.plan], totals_visibility: "restricted", totals: {}, actions: { create_plan: false, publish: false },
    work_items: context.work_items.map((work) => ({ ...work, actions: { start: false, complete: false, cancel: false } })),
    governance: { ...context.governance, changes: [], boundary: summary.boundary,
      issues: context.governance.issues.map((issue) => ({ ...issue, actions: {} })),
      handoffs: context.governance.handoffs.map((handoff) => ({ ...handoff, actions: { complete: false } })),
      closeouts: context.governance.closeouts.map((closeout) => ({ ...closeout, actions: { close: false }, remaining: closeout.remaining?.map((item) => ({ ...item, actions: {} })) })),
    },
  };
}
export const reviewModeLabels = { reopen: "批准重开项目", replace_closeout: "批准替代结项" };
export const reviewStateLabels: Record<string, string> = {
  draft: "复核草稿", approved: "已批准，尚未生效", pending: "等待批准或接收确认",
  awaiting_acknowledgements: "等待接收人本人重新确认", ready: "已批准，等待应用",
  awaiting_approval: "等待正常审批",
  applied: "已生效", needs_review: "依据失效，须重新复核", superseded: "已被新结项替代",
};
export const dispositionLabels: Record<string, string> = {
  carry: "沿用旧工作", redo: "重新执行", drop: "停止旧工作", adopt_handoff: "继承已完成交接成果",
  preserve: "保留原交接", transfer: "转交新工作", issue: "转为问题交接", cancel: "取消事项",
};
export function reviewPlanPackages(record: BusinessRecord | null): WorkPackage[] {
  if (!record) return [];
  try {
    const value = record.values.work_packages;
    const items: unknown = typeof value === "string" ? JSON.parse(value) : value;
    return Array.isArray(items) && items.every((item) => item && typeof item.key === "string" && typeof item.title === "string") ? items : [];
  } catch { return []; }
}
export function validateReviewProposal(proposal: ReviewProposal, mode: ReviewMode) {
  if (!proposal.scope_impact.trim()) throw new Error("请填写范围影响。");
  if (!isDecimalString(proposal.cost_delta)) throw new Error("费用变化须为有符号十进制文本。");
  if (!proposal.currency.trim()) throw new Error("请填写币种。");
  executionDate(proposal.due_date_before); executionDate(proposal.due_date_after);
  for (const work of proposal.work_dispositions) {
    if (!work.reason.trim()) throw new Error("每项旧工作须填写处置依据。");
    if (work.action !== "drop" && !work.target_key) throw new Error("沿用、重做或继承成果须明确新计划中的工作包。");
    if (work.action === "adopt_handoff" && !work.handoff_id) throw new Error("继承成果须选择真实已完成的交接。");
  }
  for (const item of proposal.handoff_dispositions) {
    if (!item.reason.trim()) throw new Error("每项旧交接须填写明确处置依据。");
    if (mode === "reopen" && item.action === "transfer" && (!item.target_key || !item.assignee_id)) throw new Error("转交须明确新工作包及新接收人。");
    if (item.action === "issue" && (!item.issue_id || !item.assignee_id)) throw new Error("问题交接须明确问题及接收人。");
  }
  if (proposal.issue_dispositions.some((item) => !item.reason.trim())) throw new Error("取消原问题须填写批准依据。");
  if (mode === "replace_closeout") {
    const closeout = proposal.closeout;
    if (!closeout?.lessons.trim() || !closeout.summary.trim()) throw new Error("请填写新结项说明及经验。");
    for (const item of closeout.remaining) {
      if (!item.id || !item.assignee_id || !item.description.trim()) throw new Error("新剩余事项须明确真实事项、接收人及要求。");
      executionDate(item.due_date);
    }
  }
  return proposal;
}
export function reviewResultValid(command: { action: string; body?: Record<string, unknown>; path?: string }, value: unknown) {
  if (!value || typeof value !== "object") return false;
  const result = value as Record<string, unknown>;
  const entity = (key: string, version = true) => {
    const item = result[key] as Record<string, unknown> | undefined;
    return !!item && typeof item.id === "string" && !!item.id && (!version || Number.isInteger(item.version));
  };
  if (command.action === "review_create") {
    const record = result.record as BusinessRecord | undefined;
    return entity("record") && record?.object_key === "project_review" && (!command.body?.project_id || record.values?.project_id === command.body.project_id);
  }
  const review = result.review as Record<string, unknown> | undefined;
  const sourceMatch = command.path?.match(/^\/project-reviews\/([^/]+)\//);
  const completeReview = !!review && typeof review.source_record_id === "string" && !!review.source_record_id && Number.isInteger(review.source_record_version) && (review.source_record_version as number) > 0 && typeof review.state === "string" && ["reopen", "replace_closeout"].includes(String(review.mode)) && (!sourceMatch || decodeURIComponent(sourceMatch[1]) === review.source_record_id);
  if (command.action === "review_ack") {
    const ack = result.acknowledgement as Record<string, unknown> | undefined;
    return entity("acknowledgement") && completeReview && typeof ack?.target_id === "string" && typeof ack?.assignee_id === "string" && ack?.source_record_id === review?.source_record_id && (!command.body?.target_id || ack.target_id === command.body.target_id);
  }
  if (command.action === "review_apply") return completeReview && review?.state === "applied" && (review?.mode === "reopen" ? entity("plan") : entity("closeout"));
  return false;
}
export function pendingProjectReviews(storage: Pick<Storage, "length" | "key" | "getItem">, user: User): DomainCommand[] {
  const prefix = `hive:project-review:${user.tenant_id}:${user.user_id}:`;
  const result: DomainCommand[] = [];
  for (let index = 0; index < storage.length; index++) {
    const key = storage.key(index);
    if (!key?.startsWith(prefix)) continue;
    const recordId = key.slice(prefix.length);
    const command = restoreDomainCommand(storage.getItem(key), recordId, reviewPrefix);
    if (command) result.push(command);
  }
  return result;
}
