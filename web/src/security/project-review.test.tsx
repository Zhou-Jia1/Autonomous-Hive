import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ProjectReviewBoard } from "./ProjectReview";
import { loadReviewSummary, parseReviewSummary, reviewScope, type ReviewSummary } from "./project-review-model";

const project = { id: "p/空", environment: "authorized_http", targets: [{ url: "https://example.invalid", path_prefix: "/docs" }], allowed_checks: ["http.configuration"] };
const summary: ReviewSummary = {
  project_id: project.id, coverage: { total: 5, tested: 2, unreviewed: 1, passed: 1, observed: 1, failed: 0, skipped: 1, blocked: 1 },
  runs: { total: 3, by_status: { completed: 2, queued: 1 } }, findings: { total: 7, pending_review: 2, without_evidence: 3 },
  evidence: { total: 8 }, reports: { total: 1, project_wide: 1, completed_runs_without_run_report: 2 },
  recent_activity: [{ seq: 6, type: "project.created", created_at: "2026-05-06T12:03:00Z" }],
};
afterEach(() => vi.unstubAllGlobals());

describe("所选安全项目的审阅摘要", () => {
  it("读取鉴权的只读接口并传递取消信号", async () => {
    const fetcher = vi.fn(async () => new Response(JSON.stringify(summary), { status: 200 }));
    vi.stubGlobal("fetch", fetcher);
    const controller = new AbortController();
    expect(await loadReviewSummary(project.id, controller.signal)).toEqual(summary);
    expect(fetcher).toHaveBeenCalledWith("/api/platform/v1/security/projects/p%2F%E7%A9%BA/review-summary",
      expect.objectContaining({ credentials: "same-origin", cache: "no-store", signal: controller.signal }));
  });

  it("拒绝其他项目、负数、不完整记录或未授权读取，缺失字段不会显示为零", async () => {
    expect(() => parseReviewSummary({ ...summary, project_id: "other" }, project.id)).toThrow();
    expect(() => parseReviewSummary({ ...summary, findings: { total: 1 } }, project.id)).toThrow();
    expect(() => parseReviewSummary({ ...summary, evidence: { total: -1 } }, project.id)).toThrow();
    expect(() => parseReviewSummary({ ...summary, runs: { total: 0, by_status: [] } }, project.id)).toThrow();
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "项目不可读" }), { status: 403 })));
    await expect(loadReviewSummary(project.id, new AbortController().signal)).rejects.toMatchObject({ status: 403 });
  });

  it("把运行、待审阅、证据缺口和单次报告缺口分开，各入口携带所选项目", () => {
    const html = renderToStaticMarkup(<ProjectReviewBoard project={project} state={{ status: "ready", data: summary }} go={vi.fn()} retry={vi.fn()} />);
    for (const view of ["scope", "runs", "coverage", "findings", "evidence", "reports"]) {
      expect(html).toContain("?project=p%2F%E7%A9%BA&amp;view=" + view);
    }
    for (const phrase of ["https://example.invalid", "/docs", "待审阅 2 项", "缺关联证据 3 项", "2 次已完成运行尚无单次报告", "阅读项目报告"]) {
      expect(html).toContain(phrase);
    }
  });

  it("只有同项目的成功响应可展示计数，加载与错误保持独立", () => {
    const base = { project, go: vi.fn(), retry: vi.fn() };
    const loading = renderToStaticMarkup(<ProjectReviewBoard {...base} state={{ status: "loading" }} />);
    const denied = renderToStaticMarkup(<ProjectReviewBoard {...base} state={{ status: "unavailable", message: "需要重新核对访问权限" }} />);
    const stale = renderToStaticMarkup(<ProjectReviewBoard {...base} state={{ status: "ready", data: { ...summary, project_id: "other" } }} />);
    for (const html of [denied, stale, loading]) {
      expect(html).not.toContain("阅读项目报告");
      expect(html).not.toContain("待审阅 2 项");
    }
    expect(loading).toContain('role="status"');
    expect(denied).toContain('role="alert"');
    expect(denied).toContain("重新读取摘要");
  });

  it("无数据仍能导航到报告页，不显示阅读动作或伪造活动", () => {
    const data = { ...summary, reports: { total: 0, project_wide: 0, completed_runs_without_run_report: 0 }, recent_activity: [] };
    const html = renderToStaticMarkup(<ProjectReviewBoard project={project} state={{ status: "ready", data }} go={vi.fn()} retry={vi.fn()} />);
    expect(html).toContain("暂无已生成的报告");
    expect(html).toContain("进入报告页");
    expect(html).not.toContain("最近项目活动");
    expect(reviewScope({ environment: "lab", targets: project.targets })).toBe("平台隔离实验室");
    expect(reviewScope({ environment: "source", source_ids: ["a"] })).toContain("1 个源码快照");
    expect(reviewScope({ targets: [] })).toBe("尚未配置目标");
  });
});
