import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  parseBootstrap,
  parseWorkforcePage,
  workforceProtocol,
  workforceScope,
} from "../src/enterprise/workforce-model";
import {
  retainWorkforcePending,
  restoreWorkforcePending,
  verifyRecoveredWorkforceReceipt,
  workforcePendingKey,
  verifyWorkforceReceipt,
} from "../src/enterprise/workforce-commands";
import {
  workforceRequest,
  downloadWorkforceEvidence,
} from "../src/enterprise/workforce-api";
import {
  workforceFormBody,
  WorkforceForm,
} from "../src/enterprise/WorkforceForms";
import {
  parseBusy,
  WorkforceAvailability,
} from "../src/enterprise/WorkforceAvailability";
import { WorkforceWorkbench } from "../src/enterprise/WorkforceWorkbench";
const identity = {
  tenant_id: "tenant-a",
  user_id: "alice",
  identity_version: 2,
};
const bootstrap = {
  protocol: workforceProtocol,
  identity,
  actions: { register_employee: false, create_grant: true },
  definition_options: [{ id: "flow-a", name: "真实主管审批", version: 1 }],
  inbox_sections: ["employees", "evidence", "summaries"],
};
const page = {
  section: "employees",
  identity_version: 2,
  count_is_total: false,
  items: [{ id: "person-a", employee_id: "person-a", version: 3 }],
  has_more: false,
  next_cursor: null,
};
afterEach(() => vi.unstubAllGlobals());
describe("人员工作台契约：本文件为合成反例，真实双库在后端验收", () => {
  it("身份、模块协议和可执行动作严格核验", () => {
    expect(parseBootstrap(bootstrap, identity).identity).toEqual(identity);
    for (const patch of [
      { protocol: "other" },
      { identity: { ...identity, user_id: "bob" } },
      { actions: { approve: "true" } },
      { inbox_sections: ["secret"] },
      { definition_options: [{ id: "d", name: "n", version: -1 }] },
    ])
      expect(() =>
        parseBootstrap({ ...bootstrap, ...patch }, identity),
      ).toThrow();
  });
  it.each([
    { identity_version: 1 },
    { count_is_total: true },
    { has_more: true },
    { items: [page.items[0], page.items[0]] },
    { items: [{ id: "a", version: "3" }] },
    { items: [{ id: "a", version: 1, actions: { approve: "yes" } }] },
  ])("拒绝旧epoch/隐藏总数/重复/破损页 %j", (patch) => {
    expect(() =>
      parseWorkforcePage({ ...page, ...patch }, "employees", 2),
    ).toThrow();
  });
  it("允许当前只读空列表，不把已加载数量当完整总数", () => {
    expect(
      parseWorkforcePage({ ...page, items: [] }, "employees", 2).items,
    ).toEqual([]);
  });
  it("原请求仅存标识/动作/身份，不存材料及私有说明", () => {
    const c = retainWorkforcePending(
      identity,
      "summary.approve",
      "本人批准",
      "original",
    );
    expect(Object.keys(c).sort()).toEqual(
      ["scope", "epoch", "key", "action", "label"].sort(),
    );
    expect(restoreWorkforcePending(JSON.stringify(c), identity)).toEqual(c);
    for (const changed of [
      { ...identity, user_id: "bob" },
      { ...identity, tenant_id: "tenant-b" },
      { ...identity, identity_version: 4 },
    ]) {
      expect(restoreWorkforcePending(JSON.stringify(c), changed)).toBeNull();
      expect(workforcePendingKey(changed)).not.toBe(
        workforcePendingKey(identity),
      );
    }
  });
  it("破损存储与空白请求键不触发执行", () => {
    expect(restoreWorkforcePending("{", identity)).toBeNull();
    expect(() =>
      retainWorkforcePending(identity, "grant.create", "授权", "invalid key"),
    ).toThrow();
  });
  it("原键恢复只接受同动作回执；found:false保持明确未知", () => {
    const c = retainWorkforcePending(identity, "summary.approve", "批准", "k");
    expect(verifyRecoveredWorkforceReceipt(c, { found: false })).toBeNull();
    expect(() =>
      verifyRecoveredWorkforceReceipt(c, {
        found: true,
        action: "summary.reject",
        receipt: { id: "s", version: 2 },
      }),
    ).toThrow();
    expect(
      verifyRecoveredWorkforceReceipt(c, {
        found: true,
        action: "summary.approve",
        receipt: { summary_id: "s", version: 2 },
      }),
    ).toEqual({ summary_id: "s", version: 2 });
  });
  it.each([
    "employee.create",
    "binding.confirm",
    "evidence.create",
    "evidence.verify",
    "grant.create",
    "summary.publish",
    "availability.revoke",
  ])("残缺%s结果不能结束未知请求", (action) => {
    expect(() =>
      verifyWorkforceReceipt(
        retainWorkforcePending(identity, action, "办理", "k"),
        { ok: true },
      ),
    ).toThrow();
  });
  it("数字与业务字符串分开；禁止把天换算默认工时", () => {
    const data = new FormData();
    data.set("quantity", "0.5");
    data.set("process_version", "3");
    data.set("unit", "days");
    data.append("approver_user_ids", "manager-a");
    data.append("approver_user_ids", "manager-b");
    data.set("end_date", "");
    const result = workforceFormBody(
      {
        label: "摘要",
        action: "summary.publish",
        path: "/summaries",
        version: 2,
        fixed: { grant_id: "g" },
        fields: [
          { key: "quantity", label: "数量" },
          { key: "process_version", label: "流程版本", type: "number" },
          { key: "unit", label: "单位" },
          { key: "approver_user_ids", label: "主管", type: "multi" },
          { key: "end_date", label: "结束日期" },
        ],
      },
      data,
    );
    expect(result).toEqual({
      version: 2,
      grant_id: "g",
      quantity: "0.5",
      process_version: 3,
      unit: "days",
      approver_user_ids: ["manager-a", "manager-b"],
      end_date: null,
    });
  });
  it("空闲缺乏事实不可推断，忙闲响应不携带医疗原文", () => {
    expect(
      parseBusy({
        purpose: "planning.busy",
        uncovered_state: "unknown",
        intervals: [],
      }),
    ).toEqual([]);
    for (const v of [
      { purpose: "planning.busy", uncovered_state: "free", intervals: [] },
      {
        purpose: "planning.busy",
        uncovered_state: "unknown",
        intervals: [
          { start_at: "a", end_at: "b", state: "free", version: "v" },
        ],
      },
    ])
      expect(() => parseBusy(v)).toThrow();
  });
});
describe("实际 fetch 围栏与原件字节校验", () => {
  it("三头围栏与no-store，调用者不能覆盖当前身份", async () => {
    const fake = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify({ ok: true })));
    vi.stubGlobal("fetch", fake);
    await workforceRequest("/bootstrap", identity, {
      headers: { "X-Work-User-Id": "attacker" },
      cache: "force-cache",
    });
    const [url, options] = fake.mock.calls[0];
    expect(url).toBe("/api/enterprise/workforce/bootstrap");
    expect(options.cache).toBe("no-store");
    expect(options.headers.get("X-Work-User-Id")).toBe("alice");
    expect(options.headers.get("X-Work-Identity-Version")).toBe("2");
  });
  it("字段读权限403及身份代际409有明确错误类型", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          new Response(
            JSON.stringify({
              detail: { code: "identity_changed", message: "身份已变更" },
            }),
            { status: 409 },
          ),
        ),
    );
    await expect(
      workforceRequest("/summaries/s", identity),
    ).rejects.toMatchObject({ status: 409, code: "identity_changed" });
  });
  it("只在SHA相等时给下载文件；缺少header及不同字节拒绝", async () => {
    const bytes = new TextEncoder().encode("actual local evidence"),
      sha = Array.from(
        new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
        (v) => v.toString(16).padStart(2, "0"),
      ).join("");
    const fake = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(bytes, { headers: { "X-Content-SHA256": sha } }),
      )
      .mockResolvedValueOnce(
        new Response(bytes, {
          headers: { "X-Content-SHA256": "0".repeat(64) },
        }),
      )
      .mockResolvedValueOnce(new Response(bytes));
    vi.stubGlobal("fetch", fake);
    expect((await downloadWorkforceEvidence("grant/a", identity)).sha256).toBe(
      sha,
    );
    await expect(downloadWorkforceEvidence("g", identity)).rejects.toThrow(
      "不匹配",
    );
    await expect(downloadWorkforceEvidence("g", identity)).rejects.toThrow(
      "缺少",
    );
    expect(fake.mock.calls[0][0]).toContain("grant%2Fa");
  });
});
describe("中文真实组件静态输出（不是浏览器）", () => {
  it("身份核验前不渲染旧材料或动作", () => {
    const html = renderToStaticMarkup(
      createElement(WorkforceWorkbench, {
        user: {
          ...identity,
          name: "Alice",
          email: "a@example.invalid",
          role: "member",
        },
        organization: {
          members: [],
          units: [],
          positions: [],
          assignments: [],
        },
        onOpenRecord: () => {},
        onAccessLost: () => {},
      }),
    );
    expect(html).toContain("正在核验当前身份");
    expect(html).not.toContain("登记独立人员");
  });
  it("表单明确原版本与真实人工说明", () => {
    const html = renderToStaticMarkup(
      createElement(WorkforceForm, {
        spec: {
          label: "本人批准",
          action: "summary.approve",
          path: "/s",
          version: 3,
          fields: [{ key: "comment", label: "本人办理说明", type: "textarea" }],
        },
        busy: false,
        onSend: async () => {},
        onCancel: () => {},
      }),
    );
    expect(html).toContain("本人办理说明");
    expect(html).toContain("原请求标识");
  });
  it("忙闲页明确未知，不给查看原件入口", () => {
    const html = renderToStaticMarkup(
      createElement(WorkforceAvailability, { identity, onFailure: () => {} }),
    );
    expect(html).toContain("未知不代表空闲");
    expect(html).not.toContain("下载原件");
    expect(workforceScope(identity)).not.toContain("private");
  });
});
