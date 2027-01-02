import { id, request } from "./api";
import { stamp, type Row } from "./model";

export type ReviewSummary = {
  project_id: string;
  coverage: {
    total: number; tested: number; unreviewed: number; passed: number;
    observed: number; failed: number; skipped: number; blocked: number;
  };
  runs: { total: number; by_status: Record<string, number> };
  findings: { total: number; pending_review: number; without_evidence: number };
  evidence: { total: number };
  reports: { total: number; project_wide: number; completed_runs_without_run_report: number };
  recent_activity: { seq: number; type: string; created_at: string }[];
};

const counts = (value: unknown, keys: string[]): boolean =>
  value !== null && typeof value === "object" && !Array.isArray(value) &&
  keys.every(key => Number.isSafeInteger((value as Row)[key]) && (value as Row)[key] >= 0);

export function parseReviewSummary(value: unknown, project: string): ReviewSummary {
  const row = value as Partial<ReviewSummary> | null;
  if (!row || !project || row.project_id !== project ||
      !counts(row.coverage, ["total", "tested", "unreviewed", "passed", "observed", "failed", "skipped", "blocked"]) ||
      !counts(row.runs, ["total"]) || !row.runs?.by_status || !counts(row.runs.by_status, Object.keys(row.runs.by_status)) ||
      !counts(row.findings, ["total", "pending_review", "without_evidence"]) ||
      !counts(row.evidence, ["total"]) ||
      !counts(row.reports, ["total", "project_wide", "completed_runs_without_run_report"]) ||
      !Array.isArray(row.recent_activity) ||
      !row.recent_activity.every(event => counts(event, ["seq"]) && typeof event.type === "string" && typeof event.created_at === "string")) {
    throw new Error("服务返回的项目审阅摘要不完整或与所选项目不符。请重新读取。");
  }
  return row as ReviewSummary;
}

export async function loadReviewSummary(project: string, signal: AbortSignal): Promise<ReviewSummary> {
  const response = await request<unknown>("/projects/" + id(project) + "/review-summary", { signal });
  return parseReviewSummary(response, project);
}

export function reviewScope(project: Row): string {
  if (project.environment === "lab") return "平台隔离实验室";
  if (project.environment === "source") {
    const count = Array.isArray(project.source_ids) ? project.source_ids.length : 0;
    return count ? String(count) + " 个源码快照" : "尚未选择源码快照";
  }
  const targets = Array.isArray(project.targets) ? project.targets : [];
  if (!targets.length) return "尚未配置目标";
  const first = targets[0];
  return [first.url, first.path_prefix && first.path_prefix !== "/" ? first.path_prefix : null]
    .filter(Boolean).join(" · ") + (targets.length > 1 ? " 等 " + targets.length + " 个目标" : "");
}

export function lastReviewedAt(data: ReviewSummary): string | null {
  return data.recent_activity.length ? stamp(data.recent_activity[0].created_at) : null;
}
