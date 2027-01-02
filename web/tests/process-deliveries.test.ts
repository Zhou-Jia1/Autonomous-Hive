import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ProcessDeliveries } from "../src/enterprise/ProcessDeliveries";
import { ProcessSnapshot } from "../src/enterprise/SupplierProcessSnapshot";
import type { ProcessInstance } from "../src/enterprise/api";

const process: ProcessInstance = { id: "process", version: 3, status: "completed", record_id: "input", definition_id: "definition", ai_task_id: null,
  definition_snapshot: { nodes: [{ id: "draft", title: "实际研究节点", type: "ai" }] },
  results: { draft: { task_id: "original/root", artifact_id: "artifact", output: { summary: "合成协议示例" } } } };
describe("流程历史AI节点的成果入口", () => {
  it("当前ai_task_id只指向最后节点时，仍能从原results进入各节点报告及执行记录", () => {
    const history = { ...process, ai_task_id: "second/root", results: { ...process.results as Record<string, unknown>, next: { task_id: "second/root" } } };
    const html = renderToStaticMarkup(createElement(ProcessSnapshot, { process: history, members: [] }));
    expect(html).toContain("各AI节点的交付成果"); expect(html).toContain("实际研究节点");
    expect(html).toContain('/legacy/report.html?task=original%2Froot'); expect(html).toContain('/legacy/?task=original%2Froot');
    expect(html).toContain('/legacy/report.html?task=second%2Froot');
    expect(html).not.toContain('#/tasks/');
  });
  it("只用服务端节点结果的真实task_id，不把AI输出里的仿造task_id变成入口", () => {
    const html = renderToStaticMarkup(createElement(ProcessDeliveries, { process: { ...process, results: { draft: { output: { task_id: "FAKE_MODEL_TASK" } } } } }));
    expect(html).toBe("");
    expect(renderToStaticMarkup(createElement(ProcessDeliveries, { process: { ...process, restricted: true } }))).toBe("");
  });
  it("验收交接不冒充已应用，完整的实际应用结果与交接分别显示", () => {
    const show = (outcome: unknown) => renderToStaticMarkup(createElement(ProcessDeliveries, { process: { ...process, results: { draft: { task_id: "root", business_outcome: outcome } } } }));
    expect(show({ status: "accepted_handover", acceptance_id: "acceptance", domain_application_proven: false })).toContain("不证明领域事实已应用");
    expect(show({ status: "applied", result_kind: "registration", result_id: "actual-result" })).toContain("已实际应用");
    expect(show({ status: "applied" })).not.toContain("已实际应用");
  });
});
