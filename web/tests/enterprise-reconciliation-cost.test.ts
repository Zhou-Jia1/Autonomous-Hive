import { afterEach, describe, expect, it, vi } from "vitest";
import { enterprise } from "../src/enterprise/api";
import { revenueResponse } from "../src/enterprise/revenue-api";
import {
  commandCanRelease,
  domainStorageKey,
  domainStatusPath,
  makeDomainCommand,
  restoreDomainCommand,
} from "../src/enterprise/domain-command";
import { reconciliationCanResolve } from "../src/enterprise/reconciliation-model";
import type { ReconciliationCase } from "../src/enterprise/reconciliation-model";
import {
  exactHours,
  costSourceValid,
} from "../src/enterprise/project-cost-model";
import type { BusinessRecord, User } from "../src/enterprise/api";
import { canonicalSourceOptions } from "../src/enterprise/revenue-model";
import { pendingReconciliationCases } from "../src/enterprise/ReconciliationPendingTray";

const user: User = {
  tenant_id: "tenant",
  user_id: "member",
  name: "负责人",
  email: "ui@example.test",
  role: "member",
};
afterEach(() => vi.unstubAllGlobals());
describe("成功HTTP但正文丢失仍保持结果未知", () => {
  it("企业命令拒绝截断200响应，不伪装为空对象成功", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response('{"id":', { status: 200 })),
    );
    await expect(
      enterprise("/records", { method: "POST", body: "{}" }),
    ).rejects.toThrow("响应正文不完整");
  });
  it("附件与来源读取也拒绝截断成功正文", async () => {
    await expect(
      revenueResponse(new Response('{"record":', { status: 200 })),
    ).rejects.toThrow("响应正文不完整");
  });
});
const issue: ReconciliationCase = {
  id: "case",
  version: 3,
  kind: "receipt_difference",
  state: "open",
  record_id: "r",
  assignee_id: "member",
  owner_id: "member",
  can_manage: true,
  origin: {
    candidate: { id: "receipt", active: true, status: "recorded_local" },
    recognition_id: "recognition",
    findings: ["customer"],
  },
  current: { findings: ["customer"] },
  history: [],
};
describe("原命令恢复与明确拒绝边界", () => {
  it("转交移出列表后仍按租户与成员恢复原case命令，不丢弃不属于自己的存储", () => {
    const command = makeDomainCommand(
      "/reconciliation",
      "r",
      "action",
      "/reconciliation/cases/c/actions",
      {
        version: 3,
        action: "assign",
        assignee_id: "other",
        evidence: "原始交接依据",
      },
      "original",
    );
    const entries = [
      [
        domainStorageKey(user, "reconciliation-case-c", "r"),
        JSON.stringify(command),
      ],
      [
        domainStorageKey(
          { ...user, user_id: "other" },
          "reconciliation-case-c",
          "r",
        ),
        JSON.stringify(command),
      ],
      [
        domainStorageKey(
          { ...user, tenant_id: "other" },
          "reconciliation-case-c",
          "r",
        ),
        JSON.stringify(command),
      ],
      [domainStorageKey(user, "reconciliation-case-damaged", "r"), "{"],
    ];
    const storage = {
      length: entries.length,
      key: (index: number) => entries[index]?.[0] || null,
      getItem: (key: string) =>
        entries.find(([name]) => name === key)?.[1] || null,
    };
    expect(pendingReconciliationCases(storage, user)).toEqual([
      { domain: "reconciliation-case-c", caseId: "c", command },
    ]);
    expect(storage.length).toBe(4);
  });
  it("既有来源页原命令用项目查询状态，不改写原操作与原幂等键", () => {
    const command = makeDomainCommand(
      "/project-costs",
      "old-time-source",
      "expense",
      "/project-costs/projects/project/expenses/expense/post",
      { version: 5, source_version: 8 },
      "original-key",
    );
    const original = JSON.stringify(command);
    expect(
      new URLSearchParams(
        domainStatusPath(command, "project").split("?")[1],
      ).get("record_id"),
    ).toBe("project");
    expect(JSON.stringify(command)).toBe(original);
  });
  it.each([0, 400, 401, 403, 404, 408, 429, 500, 502, 503])(
    "HTTP %s不能释放未核对原命令",
    (status) => {
      expect(commandCanRelease(status, false)).toBe(false);
    },
  );
  it("仅409/422且确实查无原命令才允许释放", () => {
    for (const status of [409, 422]) {
      expect(commandCanRelease(status, false)).toBe(true);
      expect(commandCanRelease(status, true)).toBe(false);
      expect(commandCanRelease(status, undefined)).toBe(false);
    }
  });
  it("保存所有来源、旧版本、超大十进制金额以及原幂等键", () => {
    const command = makeDomainCommand(
      "/reconciliation",
      "r",
      "submit",
      "/reconciliation/receipts",
      {
        version: 3,
        recognition_id: "recognition",
        amount: "9007199254740993.01",
        source_reference: "原始来源",
      },
      "original-key",
    );
    expect(
      restoreDomainCommand(JSON.stringify(command), "r", "/reconciliation"),
    ).toEqual(command);
    expect(command.body.amount).toBe("9007199254740993.01");
    expect(command.body.version).toBe(3);
  });
  it("扫描命令固定明确as_of与时区，不伪造业务版本", () => {
    const command = makeDomainCommand(
      "/reconciliation",
      "r",
      "scan",
      "/reconciliation/scan",
      { record_id: "r", as_of: "2026-11-10", timezone: "Asia/Shanghai" },
      "scan-key",
    );
    expect(
      restoreDomainCommand(JSON.stringify(command), "r", "/reconciliation"),
    ).toEqual(command);
    expect(command.body).not.toHaveProperty("version");
  });
  it("来源草稿恢复固定项目、预算和成员选择以及完整原始值", () => {
    const command = makeDomainCommand(
      "/record-create",
      "project",
      "create",
      "/records",
      {
        object_key: "project_time_entry",
        title: "人工工时",
        values: {
          project_id: "project",
          member_id: "member",
          hours: "0.125",
          hourly_rate: "9007199254740993.00",
        },
      },
      "create-key",
    );
    expect(
      restoreDomainCommand(
        JSON.stringify(command),
        "project",
        "/record-create",
      ),
    ).toEqual(command);
    expect(command.status_path).toContain("/record-create-status?");
    expect(
      restoreDomainCommand(
        JSON.stringify({
          ...command,
          body: { ...command.body, object_key: "customer" },
        }),
        "project",
        "/record-create",
      ),
    ).toBeNull();
  });
  it("拒绝跨记录、伪造接口、篡改status参数和损坏版本", () => {
    const command = makeDomainCommand(
      "/project-costs",
      "p",
      "expense",
      "/project-costs/projects/p/expenses/e/post",
      { version: 5, source_version: 8 },
      "key",
    );
    expect(
      restoreDomainCommand(JSON.stringify(command), "other", "/project-costs"),
    ).toBeNull();
    for (const change of [
      { path: "/members/u/status" },
      { path: "/project-costs/unrelated" },
      { action: "reverse" },
      { body: { idempotency_key: "other", version: 5 } },
      { body: { ...command.body, version: 0 } },
      {
        status_path: command.status_path.replace(
          "action=expense",
          "action=reverse",
        ),
      },
    ])
      expect(
        restoreDomainCommand(
          JSON.stringify({ ...command, ...change }),
          "p",
          "/project-costs",
        ),
      ).toBeNull();
  });
  it("存储按租户、用户、领域及业务记录隔离", () => {
    const key = domainStorageKey(user, "project-costs", "p");
    for (const other of [
      domainStorageKey({ ...user, tenant_id: "other" }, "project-costs", "p"),
      domainStorageKey({ ...user, user_id: "other" }, "project-costs", "p"),
      domainStorageKey(user, "reconciliation", "p"),
      domainStorageKey(user, "project-costs", "other"),
    ])
      expect(other).not.toBe(key);
  });
});
describe("工作关闭与当前事实一致", () => {
  it("填写说明不能使仍存在的差异被关闭", () =>
    expect(reconciliationCanResolve(issue, "corrected", "已经处理请关闭")).toBe(
      false,
    ));
  it("仅真实消除差异后可以按修正事实关闭", () =>
    expect(
      reconciliationCanResolve(
        { ...issue, current: { findings: [] } },
        "corrected",
        "核验已作废差异来源",
      ),
    ).toBe(true));
  it("非重复解释仅适用重复来源且必须足够明确", () => {
    const text =
      "核对原始编号以及双方登记资料确认此次并非同一业务来源并保留原凭据";
    expect(
      reconciliationCanResolve(issue, "documented_not_duplicate", text),
    ).toBe(false);
    expect(
      reconciliationCanResolve(
        { ...issue, kind: "duplicate_source" },
        "documented_not_duplicate",
        "说明",
      ),
    ).toBe(false);
    expect(
      reconciliationCanResolve(
        { ...issue, kind: "duplicate_source" },
        "documented_not_duplicate",
        text,
      ),
    ).toBe(true);
  });
});
describe("成本来源与精确工时文本", () => {
  it("当前已选来源以重新核验的批准版本替换旧分页选项，防止重新选择旧版本", () => {
    const previous = { id: "source", version: 3 } as BusinessRecord;
    const canonical = { ...previous, version: 8 };
    const options = canonicalSourceOptions(
      [previous, { id: "other", version: 1 } as BusinessRecord],
      canonical,
    );
    expect(options.filter((item) => item.id === "source")).toEqual([canonical]);
    expect(options[0].version).toBe(8);
  });
  it("保留超过双精度上限的工时和费率", () => {
    expect(exactHours("9007199254740993.012345")).toBe(
      "9007199254740993.012345",
    );
    expect(exactHours("0.00000001", true)).toBe("0.00000001");
    expect(exactHours("0", true)).toBe("0");
  });
  it.each(["-1", "1e3", "01", "1,000", "NaN", "Infinity", " 1", "0"])(
    "拒绝无效工时%s",
    (value) => expect(() => exactHours(value)).toThrow(),
  );
  it("不能使用其他项目、未批准或流程中工时", () => {
    const source = {
      object_key: "project_time_entry",
      status: "approved",
      values: { project_id: "p" },
    } as BusinessRecord;
    expect(costSourceValid(source, "p")).toBe(true);
    expect(costSourceValid(source, "other")).toBe(false);
    expect(costSourceValid({ ...source, status: "draft" }, "p")).toBe(false);
    expect(
      costSourceValid({ ...source, active_process_id: "review" }, "p"),
    ).toBe(false);
  });
});
