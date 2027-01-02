import type { BusinessRecord, Member } from "./api";

export function fulfillmentMemberId(member: Member): string {
  return member.user_id || member.id || "";
}

export type FulfillmentAction =
  "start" | "submit" | "transfer" | "cancel" | "resume";
export type FulfillmentPlan = {
  id: string;
  record_id: string;
  record_version: number;
  title: string;
  state: string;
  due_state: string;
  due_date: string;
  deadline_at: string;
  timezone: string;
  assignee_id: string;
  milestone_ids: string[];
  generation: number;
  version: number;
  task_id?: string;
  blocked_reason?: string;
  actions: Partial<Record<FulfillmentAction, boolean>>;
  history: Array<{ at?: string; action?: string; comment?: string }>;
};
export type FulfillmentReminder = {
  id: string;
  plan_id: string;
  record_id: string;
  title?: string;
  phase: string;
  read_at?: string | null;
  version: number;
};
export type FulfillmentCommand = {
  record_id: string;
  path: string;
  body: Record<string, unknown> & { command_id: string };
  rejected?: boolean;
};
export const fulfillmentKinds = new Set([
  "contract_obligation",
  "project",
  "deliverable",
]);
export const fulfillmentStates: Record<string, string> = {
  open: "待执行",
  in_progress: "执行中",
  awaiting_acceptance: "等待交付验收",
  blocked: "执行受阻",
  completed: "履约完成",
  cancelled: "已取消",
  completion_invalidated: "验收已冲销，需重新核对",
  upcoming: "尚未到期",
  due: "今天到期",
  overdue: "已逾期",
  due_soon: "临近截止日",
  created: "已建立计划",
  accepted: "交付验收已核对",
  ai_dispatched: "辅助工蜂已派发",
  ai_submitted: "辅助工蜂已提交成果",
};
export const fulfillmentActions: Record<FulfillmentAction, string> = {
  start: "开始执行",
  submit: "提交进展",
  transfer: "重新分派",
  cancel: "取消计划",
  resume: "恢复并重新核对",
};
export function restoreFulfillmentCommand(
  raw: string | null,
  recordId: string,
): FulfillmentCommand | null {
  try {
    const value = JSON.parse(raw || "null") as FulfillmentCommand | null;
    if (
      !value ||
      value.record_id !== recordId ||
      typeof value.body?.command_id !== "string" ||
      !value.body.command_id.trim()
    )
      return null;
    const root = "/fulfillment";
    return value.path === `${root}/records/${encodeURIComponent(recordId)}` ||
      /^\/fulfillment\/plans\/[^/]+\/actions$/.test(value.path) ||
      /^\/fulfillment\/reminders\/[^/]+\/ack$/.test(value.path)
      ? value
      : null;
  } catch {
    return null;
  }
}
export function milestoneAllowed(
  record: BusinessRecord,
  candidate: BusinessRecord,
): boolean {
  const fields = candidate.schema_snapshot || [];
  return (
    candidate.object_key === "deliverable" &&
    candidate.status === "approved" &&
    !candidate.active_process_id &&
    candidate.scope === record.scope &&
    (candidate.scope !== "private" || candidate.owner_id === record.owner_id) &&
    (!candidate.access ||
      (fields.every((field) =>
        candidate.access!.readable_fields.includes(field.key),
      ) &&
        candidate.access.actions.domain)) &&
    (record.object_key !== "project" ||
      candidate.values.project_id === record.id) &&
    (record.object_key !== "deliverable" || candidate.id === record.id)
  );
}
