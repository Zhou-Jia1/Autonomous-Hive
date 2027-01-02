import { describe, expect, it } from "vitest";
import type { BusinessRecord } from "../src/enterprise/api";
import {
  makeDomainCommand,
  restoreDomainCommand,
  domainStatusPath,
} from "../src/enterprise/domain-command";
import {
  capacityConflict,
  executionDate,
  executionHours,
  executionResultValid,
  executionWorkNeedsHandoff,
  planRequest,
  validatePackages,
} from "../src/enterprise/project-execution-model";
import type {
  CapacityDay,
  WorkPackage,
} from "../src/enterprise/project-execution-model";
const project = { id: "project", version: 7 } as BusinessRecord;
const work: WorkPackage = {
  key: "a",
  title: " 设计交付 ",
  deliverable_id: "real-deliverable",
  assignee_id: "real-member",
  start_date: "2026-11-10",
  end_date: "2026-11-11",
  daily_hours: "0.000000000001",
  predecessors: [],
  description: " 完整说明 ",
};
describe("工作包与真实来源", () => {
  it("结构化计划保持日期和小时原始十进制字符串及当前项目版本", () => {
    const result = planRequest(
      project,
      " 新计划 ",
      "批准范围",
      "Asia/Shanghai",
      [work],
      "修订理由",
    );
    expect(result).toMatchObject({
      project_id: "project",
      version: 7,
      title: "新计划",
      packages: [
        {
          daily_hours: "0.000000000001",
          deliverable_id: "real-deliverable",
          assignee_id: "real-member",
          description: "完整说明",
        },
      ],
    });
  });
  it("依赖须属于当前计划并且前置工作排期已结束", () => {
    expect(() =>
      validatePackages([{ ...work, predecessors: ["missing"] }]),
    ).toThrow("依赖");
    expect(() =>
      validatePackages([
        work,
        {
          ...work,
          key: "b",
          deliverable_id: "other-deliverable",
          start_date: "2026-11-11",
          predecessors: ["a"],
        },
      ]),
    ).toThrow("开始前");
    expect(
      validatePackages([
        work,
        {
          ...work,
          key: "b",
          deliverable_id: "other-deliverable",
          start_date: "2026-11-12",
          end_date: "2026-11-13",
          predecessors: ["a"],
        },
      ]),
    ).toHaveLength(2);
  });
  it.each(["", "00.5", "1e2", "-1", "24.000000000000000001"])(
    "非法每日小时%s被拒绝",
    (value) => expect(() => executionHours(value)).toThrow(),
  );
  it("容量零可显式设置，工作包零不可作为进度", () => {
    expect(executionHours("0", true)).toBe("0");
    expect(() => executionHours("0")).toThrow();
  });
  it("日期必须存在且受派人与交付不可缺失", () => {
    expect(() => executionDate("2026-02-30")).toThrow();
    expect(() => validatePackages([{ ...work, deliverable_id: "" }])).toThrow(
      "真实交付",
    );
    expect(() => validatePackages([{ ...work, assignee_id: "" }])).toThrow(
      "受派人",
    );
    expect(() => validatePackages([work, { ...work }])).toThrow("唯一");
  });
});
describe("容量保留未知与隐藏事实", () => {
  const day: CapacityDay = {
    date: "2026-11-10",
    version: 0,
    available_hours: null,
    occupied_hours: null,
    remaining_hours: null,
    visibility: "full",
    allocations: [],
  };
  it("未配置不是默认八小时或零", () =>
    expect(capacityConflict(day)).toBe(false));
  it("精确的负余量是冲突，隐藏汇总不能推断", () => {
    expect(
      capacityConflict({ ...day, remaining_hours: "-0.000000000001" }),
    ).toBe(true);
    expect(
      capacityConflict({
        ...day,
        remaining_hours: "-3",
        visibility: "restricted",
      }),
    ).toBe(false);
  });
});
describe("执行原命令恢复", () => {
  it.each([
    ["create_plan", "/plans"],
    ["publish", "/plans/source/publish"],
    ["work", "/work-items/work/actions"],
    ["issue_create", "/issues"],
    ["issue_action", "/issues/issue/actions"],
    ["create_change", "/changes"],
    ["create_closeout", "/closeouts"],
    ["handoff_accept", "/closeouts/source/accept"],
    ["close", "/closeouts/source/close"],
    ["handoff_complete", "/handoffs/handoff/actions"],
  ])("%s完整保留原body和key", (action, path) => {
    const command = makeDomainCommand(
      "/project-execution",
      "project",
      action,
      `/project-execution${path}`,
      {
        version: 7,
        project_version: 7,
        packages: [work],
        evidence: "原始依据",
        cost_delta: "9007199254740993.01",
      },
      "original-key",
    );
    expect(
      restoreDomainCommand(
        JSON.stringify(command),
        "project",
        "/project-execution",
      ),
    ).toEqual(command);
  });
  it("容量新建使用日版本0，不要求不存在的全局version", () => {
    const command = makeDomainCommand(
      "/project-execution",
      "project",
      "capacity",
      "/project-execution/capacity",
      {
        member_id: "member",
        timezone: "Asia/Shanghai",
        days: [{ date: "2026-11-10", available_hours: "0", version: 0 }],
        reason: "休息日",
      },
      "capacity-key",
    );
    expect(
      restoreDomainCommand(
        JSON.stringify(command),
        "project",
        "/project-execution",
      ),
    ).toEqual(command);
  });
  it("来源页使用项目核对上下文且原body/key不变", () => {
    const command = makeDomainCommand(
      "/project-execution",
      "source",
      "publish",
      "/project-execution/plans/source/publish",
      { version: 3, project_version: 7 },
      "same",
    );
    const original = JSON.stringify(command);
    expect(
      new URLSearchParams(
        domainStatusPath(command, "project").split("?")[1],
      ).get("record_id"),
    ).toBe("project");
    expect(JSON.stringify(command)).toBe(original);
  });
  it("未知动作和跨租户来源不恢复为可执行命令", () => {
    const command = makeDomainCommand(
      "/project-execution",
      "project",
      "delete",
      "/project-execution/plans/source",
      { version: 3 },
    );
    expect(
      restoreDomainCommand(
        JSON.stringify(command),
        "project",
        "/project-execution",
      ),
    ).toBeNull();
    expect(
      restoreDomainCommand(
        JSON.stringify(command),
        "other",
        "/project-execution",
      ),
    ).toBeNull();
  });
});

describe("执行响应完整性", () => {
  it("截断为有效JSON的空对象也保持结果未知", () => {
    for (const action of [
      "create_plan",
      "publish",
      "capacity",
      "work",
      "issue_create",
      "create_closeout",
      "close",
    ])
      expect(executionResultValid({ action }, {})).toBe(false);
  });
  it("按实际动作要求真实结果而非只看HTTP200", () => {
    expect(
      executionResultValid(
        { action: "create_plan" },
        { record: { id: "source", version: 1, object_key: "project_plan" } },
      ),
    ).toBe(true);
    expect(
      executionResultValid(
        { action: "work" },
        { work_item: { id: "work", version: 1 } },
      ),
    ).toBe(false);
    expect(
      executionResultValid(
        { action: "work" },
        {
          work_item: { id: "work", version: 1 },
          summary: { project_id: "project", work_items: [] },
        },
      ),
    ).toBe(true);
  });
});
describe("明确接收的响应丢失恢复契约", () => {
  it("首次接收和command-status的handoff-only结果都能释放已找到的原命令", () => {
    const original = makeDomainCommand(
      "/project-execution",
      "project",
      "handoff_accept",
      "/project-execution/closeouts/source/accept",
      { version: 3, item_id: "work", evidence: "本人明确接收" },
      "original-accept-key",
    );
    const restored = restoreDomainCommand(
      JSON.stringify(original),
      "project",
      "/project-execution",
    )!;
    expect(
      executionResultValid(restored, {
        found: true,
        handoff: { id: "handoff", version: 2, state: "accepted" },
        replayed: true,
      }),
    ).toBe(true);
    expect(
      executionResultValid(restored, {
        found: true,
        handoff: { id: "handoff" },
      }),
    ).toBe(false);
    expect(restored.body).toEqual(original.body);
  });
});

describe("结项的真实验收与剩余事项覆盖", () => {
  it("未开始和completed未验收工作允许明确交接，实际成果优先匹配验收", () => {
    expect(
      executionWorkNeedsHandoff(
        { state: "pending", deliverable_id: "planned" },
        [],
      ),
    ).toBe(true);
    expect(
      executionWorkNeedsHandoff(
        {
          state: "completed",
          deliverable_id: "planned",
          actual_deliverable_id: "actual",
        },
        ["planned"],
      ),
    ).toBe(true);
    expect(
      executionWorkNeedsHandoff(
        {
          state: "completed",
          deliverable_id: "planned",
          actual_deliverable_id: "actual",
        },
        ["actual"],
      ),
    ).toBe(false);
  });
  it("全部取消可合法没有验收和交接事项", () =>
    expect(
      executionWorkNeedsHandoff(
        { state: "cancelled", deliverable_id: "planned" },
        [],
      ),
    ).toBe(false));
});
