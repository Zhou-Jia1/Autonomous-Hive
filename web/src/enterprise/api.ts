import { decimalFieldValue } from "./decimal-model";

export interface User {
  user_id: string;
  tenant_id: string;
  name: string;
  email: string;
  role: string;
}

export interface FieldDefinition {
  key: string;
  label: string;
  type:
    | "string"
    | "text"
    | "number"
    | "integer"
    | "decimal"
    | "boolean"
    | "date"
    | "enum";
  required?: boolean;
  unique?: boolean;
  options?: Array<string | { value: string; label: string }>;
  minimum?: number | string | null;
  maximum?: number | string | null;
  decimal_places?: number | null;
  description?: string;
  max_length?: number;
  reference_key?: string | null;
}

export interface Schema {
  id: string;
  key: string;
  name: string;
  fields: FieldDefinition[];
  revision: number;
  version: number;
  description?: string;
}

export interface AppDefinition {
  key: string;
  name: string;
  category: string;
  description: string;
  object_keys: string[];
  installed: boolean;
  capability_scope?: string;
}

export interface BusinessRecord {
  id: string;
  object_key: string;
  title: string;
  values: Record<string, unknown>;
  schema_revision: number;
  schema_snapshot?: FieldDefinition[];
  domain_locks?: Record<string, unknown>;
  status: string;
  active_process_id?: string | null;
  owner_id: string;
  scope: "private" | "team";
  version: number;
  created_at?: string;
  updated_at?: string;
  access?: RecordAccess;
}

export interface RecordAccess {
  actions: Record<string, boolean>;
  readable_fields: string[];
  writable_fields: string[];
  policy_version: number;
}

export interface PermissionSubject {
  type: "owner" | "admin" | "member" | "user" | "unit" | "position";
  id?: string;
}
export type SubjectRule = PermissionSubject[] | undefined;
export interface ObjectPermission {
  object_key: string;
  version: number;
  enabled: boolean;
  actions: Record<string, PermissionSubject[]>;
  fields: Record<
    string,
    { read?: PermissionSubject[]; write?: PermissionSubject[] }
  >;
}

export interface ProcessDefinition {
  id: string;
  name: string;
  object_key?: string | null;
  nodes: Array<Record<string, unknown>>;
  start_node?: string;
  version: number;
}

export interface ProcessInstance {
  id: string;
  restricted?: boolean;
  version: number;
  title: string;
  status: string;
  current_node?: string;
  definition_id: string;
  definition_name?: string;
  record_id: string;
  record_title?: string;
  object_key?: string;
  assignee_ids?: string[];
  approvals?: Record<string, string[]>;
  participant_ids?: string[];
  owner_id?: string;
  record_scope?: "private" | "team";
  history?: Array<Record<string, unknown>>;
  ai_task_id?: string | null;
  error?: string | null;
  snapshot?: Record<string, unknown>;
  definition_snapshot?: Record<string, unknown>;
  results?: unknown;
  created_at?: string;
  updated_at?: string;
}

export interface Unit {
  id: string;
  name: string;
  type: "company" | "department";
  parent_id?: string | null;
  active?: boolean;
  version: number;
}

export interface Position {
  id: string;
  name: string;
  unit_id: string;
  active?: boolean;
}
export interface Assignment {
  id: string;
  user_id: string;
  position_id: string;
  start_date?: string;
  end_date?: string | null;
  active?: boolean;
}
export interface Member {
  id?: string;
  user_id?: string;
  name: string;
  email?: string;
  role?: string;
  enabled?: boolean;
  status_version?: number;
}
export interface Organization {
  units: Unit[];
  positions: Position[];
  assignments: Assignment[];
  members: Member[];
}
export interface Grant {
  id: string;
  name: string;
  revoked?: boolean;
  expires_at?: number | null;
}
export interface Provider {
  id: string;
  name: string;
  model?: string;
  enabled?: boolean;
}
export interface Catalog {
  apps: AppDefinition[];
  schemas: Schema[];
  delivery_note?: string;
}
export interface Overview {
  installed_apps: number;
  business_records: number;
  record_statuses: Record<string, number>;
  object_counts: Record<string, number>;
}
export interface RecordPage {
  items: BusinessRecord[];
  total: number;
}

export class RequestError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

async function readResponse<T>(response: Response): Promise<T> {
  const data = await response.json().catch(() => {
    if (response.ok)
      throw new RequestError(
        "响应正文不完整，执行结果仍需核对。请保留原请求和原标识。",
        response.status,
      );
    return {};
  });
  if (!response.ok) {
    const detail = data.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail
              .map(
                (issue: { loc?: unknown[]; msg?: string }) =>
                  `${(issue.loc || []).filter((part) => part !== "body").join(".")}：${issue.msg || "字段不正确"}`,
              )
              .join("；")
          : response.status === 401
            ? "登录已失效，请重新登录。"
            : `请求失败（HTTP ${response.status}）`;
    throw new RequestError(message, response.status);
  }
  return data as T;
}

export async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const response = await fetch(`/api${path}`, {
    credentials: "same-origin",
    ...options,
    cache: "no-store",
    headers: { "Content-Type": "application/json", ...options.headers },
  });
  return readResponse<T>(response);
}

export async function recordPage(
  offset: number,
  objectKey = "",
  search = "",
  limit = 100,
  signal?: AbortSignal,
): Promise<RecordPage> {
  const params = new URLSearchParams({
    offset: String(offset),
    limit: String(limit),
    search,
  });
  if (objectKey) params.set("object_key", objectKey);
  const response = await fetch(`/api/enterprise/records?${params}`, {
    credentials: "same-origin",
    cache: "no-store",
    signal,
  });
  const items = await readResponse<BusinessRecord[]>(response);
  const total = Number(response.headers.get("X-Total-Count") ?? items.length);
  return { items, total: Number.isFinite(total) ? total : items.length };
}

export function enterprise<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  return request<T>(`/enterprise${path}`, options);
}

export function create<T>(path: string, body: unknown): Promise<T> {
  return enterprise<T>(path, { method: "POST", body: JSON.stringify(body) });
}

export function patch<T>(path: string, body: unknown): Promise<T> {
  return enterprise<T>(path, { method: "PATCH", body: JSON.stringify(body) });
}

export function listItems<T>(data: unknown): T[] {
  if (Array.isArray(data)) return data as T[];
  if (data && typeof data === "object") {
    for (const key of ["items", "records", "processes", "definitions"]) {
      const value = (data as Record<string, unknown>)[key];
      if (Array.isArray(value)) return value as T[];
    }
  }
  return [];
}

export function isActiveGrant(grant: Grant, now = Date.now()): boolean {
  return (
    !grant.revoked &&
    (grant.expires_at == null || grant.expires_at * 1000 > now)
  );
}

export function displayValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "object") return JSON.stringify(value, null, 2);
  return String(value);
}

export const statusLabels: Record<string, string> = {
  draft: "草稿",
  in_review: "流程处理中",
  approved: "已批准",
  rejected: "已退回",
  archived: "已归档",
  waiting_approval: "等待人工审批",
  waiting_review: "等待业务审批",
  paused: "已暂停",
  queued: "等待执行",
  running: "执行中",
  waiting_children: "等待子任务",
  dispatching_ai: "等待派发工蜂",
  waiting_ai: "工蜂执行中",
  blocked: "需要处理",
  completed: "已完成",
  cancelled: "已取消",
};

export function statusLabel(status: string): string {
  return statusLabels[status] || status;
}
export function dateLabel(date?: string): string {
  return date ? new Date(date).toLocaleString("zh-CN") : "—";
}

export function formValues(
  schema: Schema,
  values: Record<string, unknown>,
): Record<string, unknown> {
  const output: Record<string, unknown> = {};
  for (const field of schema.fields) {
    let value = values[field.key];
    if (field.type === "boolean") value = value === true || value === "true";
    const absent = value === undefined || value === null || value === "";
    if (field.required && absent) throw new Error(`请填写“${field.label}”。`);
    if (absent) continue;
    if (field.type === "decimal") value = decimalFieldValue(field, value);
    if (field.type === "number" || field.type === "integer") {
      value = Number(value);
      if (
        !Number.isFinite(value) ||
        (field.type === "integer" && !Number.isInteger(value))
      )
        throw new Error(
          `“${field.label}”需要${field.type === "integer" ? "整数" : "有效数字"}。`,
        );
      if (
        typeof field.minimum === "number" &&
        (value as number) < field.minimum
      )
        throw new Error(`“${field.label}”不能小于 ${field.minimum}。`);
      if (
        typeof field.maximum === "number" &&
        (value as number) > field.maximum
      )
        throw new Error(`“${field.label}”不能大于 ${field.maximum}。`);
    }
    output[field.key] = value;
  }
  return output;
}
