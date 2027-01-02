export const workforceProtocol = "enterprise_workforce_privacy_v1";
export const sections = [
  "employees",
  "bindings_pending",
  "evidence",
  "grants_sent",
  "grants_received",
  "summaries",
  "approvals",
] as const;
export type WorkforceSection = (typeof sections)[number];
export const sectionLabels: Record<WorkforceSection, string> = {
  employees: "人员与账号",
  bindings_pending: "待本人确认",
  evidence: "我的私有原件",
  grants_sent: "我发出的核验授权",
  grants_received: "待我核验",
  summaries: "可读审批摘要",
  approvals: "待我审批",
};
export interface WorkforceIdentity {
  tenant_id: string;
  user_id: string;
  identity_version?: number;
}
export type WorkforceRow = Record<string, unknown> & {
  id: string;
  version: number;
  actions?: Record<string, boolean>;
};
export interface WorkforceBootstrap {
  protocol: string;
  identity: Required<WorkforceIdentity>;
  actions: Record<string, boolean>;
  definition_options: { id: string; name: string; version: number }[];
  inbox_sections: WorkforceSection[];
}
export interface WorkforcePage {
  section: WorkforceSection;
  identity_version: number;
  items: WorkforceRow[];
  next_cursor: string | null;
  has_more: boolean;
  count_is_total: false;
}
export function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new Error("人员工作台响应不完整，请重新核验。");
  return value as Record<string, unknown>;
}
export function string(value: unknown): string {
  if (typeof value !== "string" || !value.length)
    throw new Error("人员响应缺少有效标识。");
  return value;
}
export function version(value: unknown): number {
  if (!Number.isSafeInteger(value) || Number(value) < 0)
    throw new Error("人员响应版本无效。");
  return Number(value);
}
function actions(value: unknown) {
  const row = object(value);
  if (Object.values(row).some((v) => typeof v !== "boolean"))
    throw new Error("人员办理权限响应无效。");
  return row as Record<string, boolean>;
}
export function parseBootstrap(
  value: unknown,
  expected: WorkforceIdentity,
): WorkforceBootstrap {
  const row = object(value),
    identity = object(row.identity);
  if (
    row.protocol !== workforceProtocol ||
    identity.tenant_id !== expected.tenant_id ||
    identity.user_id !== expected.user_id ||
    (expected.identity_version !== undefined &&
      identity.identity_version !== expected.identity_version)
  )
    throw new Error("当前人员身份不一致，旧内容已隐藏。");
  if (
    !Array.isArray(row.definition_options) ||
    !Array.isArray(row.inbox_sections) ||
    row.inbox_sections.some((s) => !sections.includes(s as WorkforceSection))
  )
    throw new Error("人员选项响应无效。");
  return {
    protocol: workforceProtocol,
    identity: {
      tenant_id: expected.tenant_id,
      user_id: expected.user_id,
      identity_version: version(identity.identity_version),
    },
    actions: actions(row.actions),
    definition_options: row.definition_options.map((v) => {
      const d = object(v);
      return {
        id: string(d.id),
        name: string(d.name),
        version: version(d.version),
      };
    }),
    inbox_sections: row.inbox_sections as WorkforceSection[],
  };
}
export function parseWorkforcePage(
  value: unknown,
  section: WorkforceSection,
  epoch: number,
): WorkforcePage {
  const row = object(value);
  if (
    row.section !== section ||
    row.identity_version !== epoch ||
    row.count_is_total !== false ||
    !Array.isArray(row.items) ||
    typeof row.has_more !== "boolean" ||
    (row.next_cursor !== null && typeof row.next_cursor !== "string") ||
    row.has_more !== !!row.next_cursor
  )
    throw new Error("人员列表已失效，请重新读取。");
  const items = row.items.map((v) => {
    const item = object(v);
    string(item.id);
    version(item.version);
    if (item.actions) actions(item.actions);
    return item as WorkforceRow;
  });
  if (new Set(items.map((r) => r.id)).size !== items.length)
    throw new Error("人员分页重复，请重新读取。");
  return { ...row, items } as unknown as WorkforcePage;
}
export const workforceScope = (id: Required<WorkforceIdentity>) =>
  JSON.stringify([id.tenant_id, id.user_id, id.identity_version]);
export const safeSummaryLabels: Record<string, string> = {
  employee_id: "独立人员标识",
  start_at: "开始时刻",
  end_at: "结束时刻",
  timezone: "业务时区",
  unit: "计量单位",
  quantity: "申请数量",
  rule_version: "核验规则版本",
  unit_id: "所属单位",
  verification_status: "原件核验记录",
};
export function parseWorkforceSummary(value: unknown): WorkforceRow {
  const row = object(value),
    values = object(row.values);
  string(row.summary_id);
  version(row.version);
  actions(row.actions);
  if (
    Object.keys(values).length !== 9 ||
    Object.keys(safeSummaryLabels).some(
      (key) => typeof values[key] !== "string",
    ) ||
    !Array.isArray(row.approver_user_ids) ||
    row.approver_user_ids.some((id) => typeof id !== "string")
  )
    throw new Error("完整安全摘要当前不可用，旧内容已隐藏。");
  if (
    row.process_version !== null &&
    (!Number.isSafeInteger(row.process_version) ||
      Number(row.process_version) < 1)
  )
    throw new Error("审批流程版本不完整。");
  return { ...row, id: String(row.summary_id) } as WorkforceRow;
}
export const workforceWords: Record<string, string> = {
  active: "生效",
  revoked: "已撤销",
  pending: "待本人确认",
  confirmed: "本人已确认",
  superseded: "已被新绑定替代",
  usable: "当前可使用",
  unknown: "未知，需重新核对",
  waiting_approval: "等待实际主管审批",
  completed: "已批准完成",
  rejected: "已退回",
  not_submitted: "尚未提交审批",
  checked: "人工已核对",
  insufficient: "材料不足",
  local_manual_receipt_recorded: "已记录本地人工核验",
  hours: "小时",
  days: "天",
};
export const workforceText = (v: unknown) =>
  typeof v === "string"
    ? (workforceWords[v] ?? v)
    : typeof v === "number"
      ? String(v)
      : "未提供";
