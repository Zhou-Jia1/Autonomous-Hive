import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { ProjectExecutionSourceValue } from "../src/enterprise/ProjectExecutionSourceValue";
import { describe, expect, it } from "vitest";
const record = {
  id: "plan",
  object_key: "project_plan",
  values: {
    work_packages: JSON.stringify([
      {
        key: "first",
        title: "设计",
        deliverable_id: "actual-delivery",
        assignee_id: "member",
        start_date: "2026-11-10",
        end_date: "2026-11-10",
        daily_hours: "4.25",
        predecessors: [],
        description: "真实设计",
      },
      {
        key: "second",
        title: "实施",
        deliverable_id: "delivery-two",
        assignee_id: "member",
        start_date: "2026-11-11",
        end_date: "2026-11-11",
        daily_hours: "2",
        predecessors: ["first"],
        description: "实施说明",
      },
    ]),
  },
};
describe("批准来源的结构化可读展示", () => {
  it("工作包展示真实成员、交付、依赖标题，业务页面无需读取JSON", () => {
    const html = renderToStaticMarkup(
      createElement(ProjectExecutionSourceValue, {
        record: record as never,
        field: "work_packages",
        members: [{ id: "member", name: "真实成员" }],
      }),
    );
    expect(html).toContain("真实成员");
    expect(html).toContain("actual-delivery");
    expect(html).toContain("前置：设计");
    expect(html).not.toContain('"predecessors"');
  });
  it("非法来源保持可识别的核对提示", () => {
    const html = renderToStaticMarkup(
      createElement(ProjectExecutionSourceValue, {
        record: { ...record, values: { work_packages: "{" } } as never,
        field: "work_packages",
        members: [],
      }),
    );
    expect(html).toContain("结构化来源无法读取");
  });
});
import { AcceptancePicker } from "../src/enterprise/RevenuePicker";
describe("结项已加入验收后的表单提交", () => {
  it("可将临时验收选择标为非必填，保留其他入口默认必填", () => {
    const render = (required?: boolean) =>
      renderToStaticMarkup(
        createElement(AcceptancePicker, {
          value: null,
          onChange: () => {},
          ...(required === undefined ? {} : { required }),
        }),
      );
    expect(render()).toMatch(/<select[^>]*required/);
    expect(render(false)).not.toMatch(/<select[^>]*required/);
  });
});
import { RevenueRecordPicker } from "../src/enterprise/RevenuePicker";
import type { BusinessRecord } from "../src/enterprise/api";
describe("执行来源选择遵守读取与领域权限边界", () => {
  const source: BusinessRecord = {
    id: "reference",
    object_key: "project_baseline",
    title: "他人批准成本基线",
    values: { amount: "1000" },
    schema_revision: 1,
    schema_snapshot: [{ key: "amount", label: "金额", type: "decimal" }],
    status: "approved",
    owner_id: "finance-owner",
    scope: "team",
    version: 3,
    access: {
      actions: { read: true, domain: false },
      readable_fields: ["amount"],
      writable_fields: [],
      policy_version: 1,
    },
  };
  const option = (item: BusinessRecord, referenceOnly = false) =>
    renderToStaticMarkup(
      createElement(RevenueRecordPicker, {
        objectKey: item.object_key,
        label: "依据",
        value: item,
        onChange: () => {},
        referenceOnly,
      }),
    ).match(/<option[^>]*value="reference"[^>]*>/)?.[0];
  it("执行financial/成果只读引用可选，原收入入口仍要求领域权限", () => {
    expect(option(source)).toContain('disabled=""');
    expect(option(source, true)).not.toContain('disabled=""');
    expect(
      option({ ...source, object_key: "deliverable" }, true),
    ).not.toContain('disabled=""');
  });
  it("字段读取不完整不能作为可选执行引用", () => {
    expect(
      option(
        { ...source, access: { ...source.access!, readable_fields: [] } },
        true,
      ),
    ).toContain('disabled=""');
    expect(
      option(
        {
          ...source,
          access: { ...source.access!, actions: { read: false, domain: true } },
        },
        true,
      ),
    ).toContain('disabled=""');
  });
});
