import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { relatedRecords } from "./Inspector";
import { compareReportFindings, ReportCenter } from "./ReportCenter";
import { emptyWorkspace } from "./model";

describe("安全报告阅读与证据回查", () => {
  it("按稳定编号比较处置及证据集合，不把排序或范围差异算作已修复", () => {
    const previous = { findings: [{ id: "a", status: "open", evidence_ids: ["x", "y"] },
      { id: "b", title: "同名", status: "open", evidence_ids: [] }, { id: "c", title: "同名" }] };
    const current = { findings: [{ id: "a", status: "open", evidence_ids: ["y", "x"] },
      { id: "b", title: "同名", status: "fixed", evidence_ids: ["x"] }, { id: "d", title: "同名" }] };
    expect(compareReportFindings(current, previous)).toEqual([
      { id: "b", title: "同名", change: "处置、关联证据" }, { id: "d", title: "同名", change: "仅本份收录" },
      { id: "c", title: "同名", change: "仅对照报告收录" },
    ]);
  });

  it("阅读和导出入口只展示当前项目的报告", () => {
    const html = renderToStaticMarkup(<ReportCenter projectId="p" reports={[
      { id: "r1", project_id: "p", title: "本项目快照" }, { id: "r2", project_id: "q", title: "别人的快照" }
    ]} busy={false} create={vi.fn()} download={vi.fn()} failure={vi.fn()} />);
    expect(html).toContain("本项目快照");
    expect(html).not.toContain("别人的快照");
    for (const label of ["阅读报告", "Word 文档", "Markdown", "ZIP", "JSON"]) expect(html).toContain(label);
  });

  it("证据关联使用本项目编号，覆盖与流量都可追溯到证据", () => {
    const w = emptyWorkspace();
    w.project = { id: "p" };
    const asset = { id: "a", project_id: "p" }, finding = { id: "f", project_id: "p", evidence_ids: ["e"] };
    const proof = { id: "e", project_id: "p", asset_id: "a" }, traffic = { id: "t", project_id: "p", evidence_id: "e" };
    w.assets = [asset]; w.evidence = [proof]; w.findings = [finding, { ...finding, project_id: "q" }];
    w.traffic = [traffic, { ...traffic, project_id: "q" }];
    expect(relatedRecords(w, "evidence", proof)).toEqual({ assets: [asset], evidence: [], findings: [finding], traffic: [traffic] });
    expect(relatedRecords(w, "traffic", traffic).evidence).toEqual([proof]);
    expect(relatedRecords(w, "coverage", { asset_id: "a", evidence_ids: ["e"] }).evidence).toEqual([proof]);
    expect(relatedRecords(w, "finding", { ...finding, project_id: "other" }).traffic).toEqual([]);
  });
});
