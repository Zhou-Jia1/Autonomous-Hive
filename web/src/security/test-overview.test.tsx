import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { canStartProjectTest, featuredTestRun, linkedTestRecords, WorkspaceView } from "./views";
import { emptyCatalog, emptyWorkspace } from "./model";
import type { Row } from "./model";

describe("项目测试总览", () => {
  it("优先选择正在执行的运行，即使有更新的已结束记录或等待运行", () => {
    const rows = [
      { id: "newest", created_at: "2026-10-08T12:03:00Z", status: "completed" },
      { id: "queued", created_at: 1791453720, status: "queued" },
      { id: "running", created_at: "2026-10-08T12:00:00Z", status: "running" },
    ];
    expect(featuredTestRun(rows)?.id).toBe("running");
    expect(rows[0].id).toBe("newest");
    expect(featuredTestRun(rows.slice(0, 2))?.id).toBe("queued");
  });

  it("最近一次支持带时区的 ISO、Unix 秒与毫秒，坏时间不排在已知时间前", () => {
    const older = Date.parse("2026-08-01T00:00:00Z");
    for (const time of [older, older / 1000, String(older / 1000), "2026-08-01T08:00:00+08:00"]) {
      const rows = [{ id: "new", created_at: "2026-08-01T00:00:01Z" }, { id: "old", created_at: time }, { id: "invalid", created_at: "bad" }];
      expect(featuredTestRun(rows)?.id).toBe("new");
    }
    expect(featuredTestRun([])).toBeUndefined();
  });

  it("关联资料仅取当前项目及本次运行，报告不混入项目汇总", () => {
    const run = { id: "r", assets: ["a", "foreign"] };
    const rows = [{ id: "x", project_id: "p", run_id: "r" }, { id: "foreign", project_id: "other", run_id: "r" },
      { id: "previous", run_id: "old" }, { id: "project-wide" }];
    const related = linkedTestRecords({
      ...emptyWorkspace(), project: { id: "p" }, assets: [{ id: "a" }, { id: "b" }, { id: "foreign", project_id: "other" }],
      evidence: rows, findings: rows, reports: rows,
    }, run);
    expect(related.assets.map(item => item.id)).toEqual(["a"]);
    for (const list of [related.evidence, related.findings, related.reports]) expect(list.map(item => item.id)).toEqual(["x"]);
  });

  it("启动入口要求同一项目绑定的当前检查执行授权", () => {
    const project = { id: "p", grant_id: "g", status: "active" };
    const grant: Row = { id: "g", tools: ["security.check.execute"] };
    for (const tools of [["*"], ["security.*"], ["security.check.execute"]]) expect(canStartProjectTest(project, [{ ...grant, tools }])).toBe(true);
    expect(canStartProjectTest({ ...project, status: "archived" }, [grant])).toBe(false);
    for (const override of [{ tools: ["security.project.read"] }, { id: "different" }, { revoked: true }, { expires_at: 125 }]) {
      expect(canStartProjectTest(project, [{ ...grant, ...override }])).toBe(false);
    }
  });

  it("没有运行或执行授权时依旧可阅读范围；有运行时先显示实际焦点与目标", () => {
    const props = {
      workspace: { ...emptyWorkspace(), project: { id: "p", grant_id: "g", targets: [{ url: "https://unit.invalid" }] } },
      catalog: emptyCatalog, view: "overview" as const, busy: false, open: vi.fn(), inspect: vi.fn(), selected: null,
      go: vi.fn(), runId: "", selectRun: vi.fn(), runAction: vi.fn(), download: vi.fn(), failure: vi.fn(),
    };
    const empty = renderToStaticMarkup(<WorkspaceView {...props} />);
    expect(empty).toContain("查看范围与规则");
    expect(empty).not.toContain("选择检查并启动测试");
    expect(empty).not.toContain("查看本次运行");
    const active = renderToStaticMarkup(<WorkspaceView {...props} workspace={{ ...props.workspace,
      runs: [{ id: "actual-run", goal: "复核配置", status: "running", assets: ["a"] }],
      assets: [{ id: "a", name: "授权资产" }],
    }} />);
    expect(active.indexOf("当前测试")).toBeLessThan(active.indexOf("项目执行记录"));
    expect(active).toContain("探索覆盖图");
    for (const label of ["复核配置", "actual-run", "授权资产", "查看本次运行", "关联证据", "关联报告"]) expect(active).toContain(label);
  });
});
