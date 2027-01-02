import { workspaceRequest } from "../zh/workspace-read";
import type { Entity } from "../zh/api";

export type Row = Entity;
export const prefix = "/platform/v1/ai";
export const id = (value: unknown) => encodeURIComponent(String(value ?? ""));
export const request = <T = Row>(path: string, options: RequestInit = {}) => workspaceRequest<T>(`${prefix}${path}`, options);
export function mutate<T = Row>(path: string, body: unknown = {}, method = "POST", key: string = crypto.randomUUID()) {
  return request<T>(path, { method, headers: { "Idempotency-Key": key }, body: JSON.stringify(body) });
}
export const activeTurn = (row: Row) => ["queued", "starting", "running", "streaming", "waiting", "waiting_task", "waiting_tools", "cancel_requested", "pending"].includes(row.status);
export const labels: Record<string, string> = {
  queued: "等待执行", starting: "正在准备", pending: "待处理", running: "运行中", streaming: "正在回复", waiting: "等待处理",
  completed: "已完成", succeeded: "已完成", passed: "验收通过", planned: "计划就绪", partial: "部分交付", failed: "执行失败",
  cancelled: "已停止", interrupted: "等待恢复", cancel_requested: "正在停止", stopped: "回复已停止", disabled: "已停用",
  active: "已启用", online: "在线", offline: "离线", revoked: "已撤销", private: "仅自己", team: "团队可用", ready: "已就绪", submitted: "已提交", blocked: "执行受阻", waiting_task: "任务正在推进", waiting_tools: "工具正在执行", closed: "已关闭", outcome_unknown: "待核对结果", restricted: "内容访问已受限", prepared: "已准备", waiting_provider: "等待供应商结果", unknown: "请求结果待核对", waiting_external: "等待外部结果", waiting_children: "子任务执行中", schema_validated: "契约验证通过", verified: "已验收", produced: "已产出", paused: "已暂停",
};
export const label = (value: unknown) => labels[String(value)] || String(value || "待确认");
Object.assign(labels, { observed: "已观察", degraded: "已降权", published_private: "私有技能已发布" });
export const errorText = (value: unknown) => typeof value === "string" ? value : value && typeof value === "object" ? String((value as Row).message || (value as Row).code || JSON.stringify(value)) : "";
export function timestamp(value: string | number | undefined) {
  if (!value) return "";
  const date = new Date(typeof value === "number" ? value * 1000 : value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}
export function readStorage<T>(key: string, fallback: T): T {
  try { const value = sessionStorage.getItem(key); return value ? JSON.parse(value) as T : fallback; } catch { return fallback; }
}
export function writeStorage(key: string, value: unknown) {
  try { if (value === null) sessionStorage.removeItem(key); else sessionStorage.setItem(key, JSON.stringify(value)); } catch { /* A private browser may disable storage. */ }
}
export function safeLink(value: unknown): string | undefined {
  if (typeof value !== "string" || !value) return;
  try {
    const url = new URL(value, location.origin);
    if (["https:", "http:"].includes(url.protocol) && (url.origin === location.origin || url.protocol === "https:")) return url.href;
  } catch { /* Invalid links are displayed as text. */ }
}
