import type { Entity } from "../zh/api";

export type Row = Entity;
export type View = "overview" | "assets" | "coverage" | "runs" | "findings" | "evidence" | "events" | "scope" | "reports" | "capabilities" | "commercial";
export type Catalog = { projects: Row[]; providers: Row[]; grants: Row[]; capabilities: Row | Row[] };
export type Workspace = { project: Row; assets: Row[]; runs: Row[]; findings: Row[]; evidence: Row[]; traffic: Row[]; events: Row[]; reports: Row[]; coverage: Row | Row[]; tasks?: Row[] };
export type Inspect = { kind: "asset" | "finding" | "evidence" | "traffic" | "coverage" | "event"; row: Row };
export const emptyCatalog: Catalog = { projects: [], providers: [], grants: [], capabilities: {} };
export const emptyWorkspace = (): Workspace => ({ project: {}, assets: [], runs: [], findings: [], evidence: [], traffic: [], events: [], reports: [], coverage: [] });
export const rows = (value: unknown): Row[] => Array.isArray(value) ? value.filter(item => item && typeof item === "object") : [];
export const items = (value: unknown): Row[] => Array.isArray(value) ? rows(value) : value && typeof value === "object" ? rows((value as Row).items) : [];
export const text = (value: unknown, fallback = "—"): string => value === null || value === undefined || value === "" ? fallback : typeof value === "object" ? JSON.stringify(value) : String(value);
export const title = (row: Row) => text(row.name || row.label || row.title || row.url || row.canonical_url || row.check_id || row.id);
export const stamp = (value: unknown) => {
  if (!value) return "—";
  const date = new Date(typeof value === "number" ? value * 1000 : String(value));
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
};
export const statusLabels: Record<string, string> = {
  active: "有效", ready: "可用", available: "可用", running: "运行中", queued: "等待执行", starting: "准备中", pending: "待处理", completed: "已完成", succeeded: "已完成", passed: "检查通过", observed: "配置观察", observation: "配置观察", candidate: "漏洞候选", suspected: "疑似问题", reproducible: "可复现问题", vulnerability: "已验证漏洞", false_positive: "已排除", archived: "已归档", confirmed: "已确认漏洞", unreviewed: "未测试", persisted: "已归档", in_scope: "范围内", unverified: "未验证", verified: "已验证", unknown: "未知", untested: "未测试", not_tested: "未测试", failed: "执行失败", error: "错误", blocked: "执行受阻", skipped: "已跳过", out_of_scope: "范围外", unavailable: "不可用", not_configured: "未配置", not_installed: "未安装", cancelled: "已停止", stopped: "已停止", paused: "已暂停", cancel_requested: "正在停止", interrupted: "中断待恢复", outcome_unknown: "结果待核对", revoked: "已撤销", expired: "已过期", disabled: "已停用", open: "待处理", triaged: "已分诊", accepted: "风险接受", risk_accepted: "风险接受", fixed: "待复测", resolved: "已修复", dismissed: "已排除", closed: "已关闭", info: "信息", informational: "信息", low: "低危", medium: "中危", high: "高危", critical: "严重", deterministic: "确定性检查", hive: "蜂巢探索", hybrid: "混合探索",
};
export const statusLabel = (value: unknown) => statusLabels[String(value)] || text(value, "未知");
statusLabels.completed_with_errors = "已结束·存在未完成检查";
export const checkLabels: Record<string, string> = { "http.configuration": "HTTP 配置观察", "http.response": "HTTP 响应差异", "source.static_candidates": "源码静态候选", "traffic.review": "流量证据复核", "lab.http_fixture": "隔离 HTTP 实验室" };
export const checkLabel = (value: unknown) => checkLabels[String(value)] || text(value);
export function normalizeWorkspace(data: Row): Workspace {
  const base = emptyWorkspace();
  return { ...base, ...data, project: data.project || {}, ...Object.fromEntries(["assets", "runs", "findings", "evidence", "traffic", "events", "reports", "tasks"].map(key => [key, items(data[key])])) } as Workspace;
}
export function grantUsable(grant: Row) {
  if (grant.revoked || grant.revoked_at || grant.active === false || ["revoked", "expired", "disabled"].includes(grant.status)) return false;
  if (grant.expires_at !== null && grant.expires_at !== undefined) { const expiry = new Date(typeof grant.expires_at === "number" ? grant.expires_at * 1000 : grant.expires_at).getTime(); if (!Number.isFinite(expiry) || expiry <= Date.now()) return false; }
  const tools = [grant.allowed_tools, grant.tools, grant.permissions, grant.scopes].flatMap(value => Array.isArray(value) ? value : typeof value === "string" ? value.split(/[\s,]+/) : []);
  return tools.some((tool: unknown) => typeof tool === "string" && (tool === "*" || tool === "security.*" || tool.startsWith("security.")));
}
export function checksFrom(capabilities: Row | Row[]): Row[] {
  if (Array.isArray(capabilities)) return capabilities.filter(row => row.check_id || row.id);
  const value = capabilities.checks || capabilities.check_registry || [];
  return Array.isArray(value) ? rows(value) : Object.entries(value).map(([check_id, row]) => ({ check_id, ...(row as Row) }));
}
export function capabilitiesFrom(capabilities: Row | Row[]): Row[] {
  if (Array.isArray(capabilities)) return capabilities;
  const value = capabilities.adapters || capabilities.providers || capabilities.items || [];
  return Array.isArray(value) ? rows(value) : Object.entries(value).map(([id, row]) => ({ id, ...(typeof row === "object" ? row : { available: row }) }));
}
export function coverageRows(coverage: Row | Row[]): Row[] {
  return Array.isArray(coverage) ? coverage : items(coverage.edges || coverage.items || coverage.checks || coverage.nodes || coverage.entries || []);
}
export const activeRun = (run: Row) => ["queued", "starting", "running", "waiting", "waiting_children", "cancel_requested"].includes(run.status);

Object.assign(statusLabels, { proved: "证明达标", verified_control: "样本控制核验通过", draft: "待审草稿", approved: "已批准待发布", published: "已发布", rejected: "已驳回", not_recorded: "未记录" });
