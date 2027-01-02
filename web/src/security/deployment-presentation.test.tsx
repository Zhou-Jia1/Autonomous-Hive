import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { deploymentFieldGroups } from "./DeploymentFormFields";
import { DeploymentHistory } from "./DeploymentHistory";
import { deploymentSteps } from "./deployment-readiness-model";

describe("部署验收工作台的展示契约", () => {
  it("四步的分组与实际可提交字段一一对应，保留原字段顺序", () => {
    expect(deploymentFieldGroups.map(groups => groups.flatMap(group => [...group.keys])))
      .toEqual(deploymentSteps.map(step => [...step.keys]));
  });

  it("记录保持时间顺序，阶段按未通过、待核验、通过排列并展示文字数量", () => {
    const history = [
      { id: "recent-id", assessment: { status: "failed", stages: [
        { key: "first", label: "成功阶段", status: "passed" },
        { key: "second", label: "待查阶段", status: "unknown" },
        { key: "third", label: "失败阶段", status: "failed" },
      ] } },
      { id: "previous-id", assessment: { status: "future-value", stages: [] } },
    ];
    const html = renderToStaticMarkup(<DeploymentHistory history={history} fields={null} locked={false}
      start={() => {}} older={() => {}} nextOffset={25} />);
    expect(html.indexOf("recent-id")).toBeLessThan(html.indexOf("previous-id"));
    expect(html.indexOf("失败阶段")).toBeLessThan(html.indexOf("待查阶段"));
    expect(html.indexOf("待查阶段")).toBeLessThan(html.indexOf("成功阶段"));
    const text = html.replace(/<[^>]*>/g, "");
    expect(text).toContain("已载入 2 条记录未通过 1 条待核验 1 条通过 0 条");
    expect(text).toContain("未通过 1 项待核验 1 项通过 1 项");
    expect(text).toContain("失败阶段 · 未通过");
    expect(text).toContain("加载更早的验收记录");
  });
});
