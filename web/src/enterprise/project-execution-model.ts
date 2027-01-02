import type { BusinessRecord } from "./api";
import { compareDecimals, isDecimalString } from "./decimal-model";
export const executionPrefix = "/project-execution";
export interface WorkPackage {
  key: string;
  title: string;
  deliverable_id: string;
  assignee_id: string;
  start_date: string;
  end_date: string;
  daily_hours: string;
  predecessors: string[];
  description: string;
}
export interface ExecutionWork extends WorkPackage {
  id: string;
  plan_id: string;
  project_id: string;
  state: string;
  actual_material_id?: string;
  actual_deliverable_id?: string;
  result_source_version?: number;
  evidence?: string;
  completed_by?: string;
  version: number;
  actions: Record<string, boolean>;
}
export interface ExecutionPlan {
  id: string;
  project_id: string;
  source_record_id: string;
  title: string;
  scope_statement: string;
  timezone: string;
  packages: WorkPackage[];
  previous_plan_id?: string | null;
  change_id?: string | null;
  version: number;
}
export interface ExecutionIssue {
  id: string;
  kind: string;
  title: string;
  state: string;
  assignee_id: string;
  due_date: string;
  version: number;
  scope_impact: string;
  cost_impact: string;
  currency: string;
  schedule_impact: string;
  evidence: string;
  actions?: Record<string, boolean>;
  history?: Array<Record<string, unknown>>;
}
export interface ExecutionCloseout {
  id: string;
  source_record_id?: string;
  status?: string;
  state?: string;
  version: number;
  source_record_version?: number;
  basis_valid?: boolean;
  review_reason?: string | null;
  effective_state?: string;
  acceptance_ids?: string[];
  facts?: {
    works?: Array<{
      id: string;
      title: string;
      state: string;
      deliverable_id: string;
      actual_deliverable_id?: string;
      actual_material_id?: string;
      material_sha256?: string;
      material_bytes?: number;
      evidence?: string;
    }>;
    issues?: Array<{ id: string; title: string; state: string }>;
  };
  remaining?: Array<{
    id: string;
    kind: string;
    assignee_id: string;
    description: string;
    due_date: string;
    accepted?: boolean;
    accepted_by?: string;
    accepted_at?: string;
    state?: string;
    actions?: Record<string, boolean>;
  }>;
  lessons?: string;
  summary?: string;
  actions?: Record<string, boolean>;
  resolution?: string | { source_record_id: string; state: string; mode?: string; plan_id?: string; closeout_id?: string; reason?: string } | null;
}
export interface ExecutionHandoff {
  id: string;
  title?: string;
  description?: string;
  state: string;
  assignee_id: string;
  due_date: string;
  version: number;
  actions?: Record<string, boolean>;
  item_kind?: string;
  item_id?: string;
  closeout_id?: string;
  planned_deliverable_id?: string;
  actual_deliverable_id?: string;
  default_source_id?: string;
  material_id?: string;
  material_sha256?: string;
  material_bytes?: number;
  completion_evidence?: string;
  effective_state?: string;
  resolution?: { source_record_id: string; state: string; disposition?: { action: string; target_key?: string; issue_id?: string; assignee_id?: string; reason?: string } } | null;
}
export interface ExecutionSummary {
  record_id: string;
  project_id: string;
  record_version: number;
  head: {
    id: string;
    current_plan_id: string | null;
    closeout_id?: string | null;
    state: string;
    version: number;
  } | null;
  plan: ExecutionPlan | null;
  plans: ExecutionPlan[];
  work_items: ExecutionWork[];
  totals_visibility: "full" | "restricted";
  totals: Record<string, number | null>;
  actions?: Record<string, boolean>;
  governance?: {
    issues: ExecutionIssue[];
    changes: Array<Record<string, unknown>>;
    closeouts: ExecutionCloseout[];
    handoffs: ExecutionHandoff[];
    boundary: string;
  };
}
export interface CapacityDay {
  date: string;
  version: number;
  available_hours: string | null;
  occupied_hours: string | null;
  remaining_hours: string | null;
  visibility: "full" | "restricted";
  allocations: Array<{
    project_id: string;
    plan_id: string;
    work_id: string;
    hours: string;
    date: string;
  }>;
}
export interface ExecutionCapacity {
  member_id: string;
  timezone: string;
  can_manage?: boolean;
  totals_visibility: "full" | "restricted";
  days: CapacityDay[];
}
export const workStateLabels: Record<string, string> = {
  pending: "待开始",
  in_progress: "进行中",
  completed: "工作已完成",
  cancelled: "已取消",
  invalidated: "成果失效待复核",
  closed: "已结项",
  open: "待处理",
  resolved: "已解决",
  accepted: "已接收",
  active: "执行中",
  awaiting_handoffs: "等待剩余事项接收",
  ready: "等待应用批准结项",
  applied: "已生效",
  superseded: "已被批准复核替代",
  historical_completed: "历史真实完成已保留",
  needs_review: "成果失效待重新复核",
};
export function executionDate(value: string) {
  if (
    !/^\d{4}-\d{2}-\d{2}$/.test(value) ||
    !Number.isFinite(Date.parse(value + "T00:00:00Z")) ||
    new Date(value + "T00:00:00Z").toISOString().slice(0, 10) !== value
  )
    throw new Error("请输入有效的日期。");
  return value;
}
export function executionHours(value: string, allowZero = false) {
  if (
    !isDecimalString(value) ||
    !/^(?:0|[1-9]\d*)(?:\.\d{1,12})?$/.test(value) ||
    compareDecimals(value, "0") < (allowZero ? 0 : 1) ||
    compareDecimals(value, "24") > 0
  )
    throw new Error(
      "每日工时须为不超过24且最多12位小数的十进制文本。容量可为0，工作包工时须大于0。",
    );
  return value;
}
export function validatePackages(packages: WorkPackage[]) {
  if (!packages.length) throw new Error("请至少添加一个工作包。");
  const byKey = new Map<string, WorkPackage>();
  const deliverables = new Set<string>();
  for (const item of packages) {
    if (!item.key.trim() || byKey.has(item.key))
      throw new Error("工作包编号须唯一且不能为空。");
    if (!item.title.trim() || !item.deliverable_id || !item.assignee_id)
      throw new Error("每个工作包须有标题、真实交付和受派人。");
    if (deliverables.has(item.deliverable_id))
      throw new Error("同一真实交付不能重复映射到多个工作包。");
    deliverables.add(item.deliverable_id);
    executionDate(item.start_date);
    executionDate(item.end_date);
    if (item.end_date < item.start_date)
      throw new Error("工作包结束日期不能早于开始日期。");
    executionHours(item.daily_hours);
    byKey.set(item.key, item);
  }
  const complete = new Set<string>();
  const visiting = new Set<string>();
  function visit(key: string) {
    if (visiting.has(key)) throw new Error("工作包依赖不能成环。");
    if (complete.has(key)) return;
    const item = byKey.get(key);
    if (!item) throw new Error("依赖须对应本计划中的工作包。");
    visiting.add(key);
    for (const dependency of item.predecessors) {
      const previous = byKey.get(dependency);
      if (!previous) throw new Error("依赖须对应本计划中的工作包。");
      if (previous.end_date >= item.start_date)
        throw new Error("依赖工作包须在当前工作包开始前完成排期。");
      visit(dependency);
    }
    visiting.delete(key);
    complete.add(key);
  }
  for (const key of byKey.keys()) visit(key);
  return packages.map((item) => ({
    ...item,
    title: item.title.trim(),
    description: item.description.trim(),
    predecessors: [...item.predecessors],
  }));
}
export function planRequest(
  project: BusinessRecord,
  title: string,
  scope: string,
  timezone: string,
  packages: WorkPackage[],
  reason: string,
) {
  if (!title.trim() || !scope.trim())
    throw new Error("请填写计划标题与范围说明。");
  if (!reason.trim()) throw new Error("请填写计划编制或变更原因。");
  new Intl.DateTimeFormat("zh-CN", { timeZone: timezone }).format();
  return {
    project_id: project.id,
    version: project.version,
    title: title.trim(),
    scope_statement: scope.trim(),
    timezone,
    packages: validatePackages(packages),
    change_reason: reason.trim(),
  };
}
export function capacityConflict(day: CapacityDay) {
  return (
    day.visibility === "full" &&
    day.remaining_hours !== null &&
    isDecimalString(day.remaining_hours) &&
    compareDecimals(day.remaining_hours, "0") < 0
  );
}
export function executionWorkNeedsHandoff(
  work: Pick<
    ExecutionWork,
    "state" | "deliverable_id" | "actual_deliverable_id"
  >,
  acceptedDeliverables: string[],
): boolean {
  return (
    work.state !== "cancelled" &&
    (work.state !== "completed" ||
      !acceptedDeliverables.includes(
        work.actual_deliverable_id || work.deliverable_id,
      ))
  );
}
export function executionResultValid(
  command: { action: string },
  value: unknown,
): boolean {
  if (!value || typeof value !== "object") return false;
  const result = value as Record<string, unknown>;
  const hasId = (key: string) => {
    const item = result[key];
    return (
      !!item &&
      typeof item === "object" &&
      typeof (item as Record<string, unknown>).id === "string"
    );
  };
  const hasVersion = (key: string) =>
    hasId(key) &&
    Number.isInteger((result[key] as Record<string, unknown>).version);
  const hasSummary =
    !!result.summary &&
    typeof result.summary === "object" &&
    typeof (result.summary as Record<string, unknown>).project_id ===
      "string" &&
    Array.isArray((result.summary as Record<string, unknown>).work_items);
  switch (command.action) {
    case "create_plan":
    case "create_change":
    case "create_closeout":
      return (
        hasVersion("record") &&
        typeof (result.record as Record<string, unknown>).object_key ===
          "string"
      );
    case "publish":
      return hasVersion("plan") && hasSummary;
    case "work":
      return hasVersion("work_item") && hasSummary;
    case "capacity":
      return (
        !!result.capacity &&
        typeof result.capacity === "object" &&
        Array.isArray((result.capacity as Record<string, unknown>).days)
      );
    case "issue_create":
    case "issue_action":
      return hasVersion("issue");
    case "handoff_accept":
      return hasVersion("handoff");
    case "close":
      return hasVersion("closeout");
    case "handoff_complete":
      return hasVersion("handoff");
    default:
      return false;
  }
}
