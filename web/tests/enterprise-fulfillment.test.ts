import { describe, expect, it } from "vitest";
import type { BusinessRecord } from "../src/enterprise/api";
import {
  fulfillmentMemberId,
  milestoneAllowed,
  restoreFulfillmentCommand,
} from "../src/enterprise/fulfillment-model";

const source = {
  id: "project",
  object_key: "project",
  owner_id: "owner",
  scope: "team",
} as BusinessRecord;
const delivery = {
  id: "delivery",
  object_key: "deliverable",
  owner_id: "owner",
  scope: "team",
  status: "approved",
  values: { project_id: "project" },
  schema_snapshot: [{ key: "project_id" }],
  access: { actions: { domain: true }, readable_fields: ["project_id"] },
} as BusinessRecord;
it("目录id与鉴权user_id都能形成稳定成员选择值，不用姓名代替身份", () => {
  expect(fulfillmentMemberId({ id: "member-id", name: "同名" })).toBe(
    "member-id",
  );
  expect(fulfillmentMemberId({ user_id: "member-user-id", name: "同名" })).toBe(
    "member-user-id",
  );
  expect(fulfillmentMemberId({ name: "没有标识" })).toBe("");
});
describe("履约里程碑选择遵循真实关联和可见范围", () => {
  it("只选择所跟踪项目的已批准完整可读交付", () => {
    expect(milestoneAllowed(source, delivery)).toBe(true);
    expect(
      milestoneAllowed(source, {
        ...delivery,
        values: { project_id: "other" },
      }),
    ).toBe(false);
    expect(milestoneAllowed(source, { ...delivery, status: "draft" })).toBe(
      false,
    );
    expect(
      milestoneAllowed(source, { ...delivery, active_process_id: "waiting" }),
    ).toBe(false);
  });
  it("拒绝部分字段和领域操作不足的交付", () => {
    expect(
      milestoneAllowed(source, {
        ...delivery,
        access: { ...delivery.access!, readable_fields: [] },
      }),
    ).toBe(false);
    expect(
      milestoneAllowed(source, {
        ...delivery,
        access: {
          ...delivery.access!,
          actions: { ...delivery.access!.actions, domain: false },
        },
      }),
    ).toBe(false);
  });
  it("不跨私有所有者或共享范围混选", () => {
    expect(milestoneAllowed(source, { ...delivery, scope: "private" })).toBe(
      false,
    );
    const privateSource = { ...source, scope: "private" as const };
    expect(
      milestoneAllowed(privateSource, {
        ...delivery,
        scope: "private",
        owner_id: "someone-else",
      }),
    ).toBe(false);
    expect(
      milestoneAllowed(privateSource, { ...delivery, scope: "private" }),
    ).toBe(true);
  });
  it("跟踪单个交付时不能换成另一交付", () => {
    expect(milestoneAllowed(delivery, delivery)).toBe(true);
    expect(milestoneAllowed(delivery, { ...delivery, id: "other" })).toBe(
      false,
    );
  });
});
describe("提交未知时保留原版本与命令身份", () => {
  const body = {
    version: 8,
    command_id: "original",
    comment: "人工依据",
    action: "submit",
  };
  it("刷新后恢复完整命令，保持原业务版本", () => {
    const command = {
      record_id: "source",
      path: "/fulfillment/plans/plan/actions",
      body,
    };
    expect(
      restoreFulfillmentCommand(JSON.stringify(command), "source"),
    ).toEqual(command);
  });
  it("不可把另一个业务记录的未知命令恢复进来", () => {
    expect(
      restoreFulfillmentCommand(
        JSON.stringify({
          record_id: "other",
          path: "/fulfillment/plans/p/actions",
          body,
        }),
        "source",
      ),
    ).toBeNull();
  });
  it("恢复不能向任意其他接口或其他记录创建计划", () => {
    for (const path of [
      "https://other.local/fulfillment",
      "/members/x/status",
      "/fulfillment/records/other",
    ]) {
      expect(
        restoreFulfillmentCommand(
          JSON.stringify({ record_id: "source", path, body }),
          "source",
        ),
      ).toBeNull();
    }
  });
  it("缺少原命令身份或损坏存储时拒绝恢复", () => {
    expect(restoreFulfillmentCommand("not-json", "source")).toBeNull();
    expect(
      restoreFulfillmentCommand(
        JSON.stringify({
          record_id: "source",
          path: "/fulfillment/plans/p/actions",
          body: { ...body, command_id: "" },
        }),
        "source",
      ),
    ).toBeNull();
  });
});
