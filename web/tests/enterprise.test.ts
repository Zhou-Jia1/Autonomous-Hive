import { afterEach, describe, expect, it, vi } from "vitest";
import {
  displayValue,
  formValues,
  isActiveGrant,
  recordPage,
  RequestError,
} from "../src/enterprise/api";
import type { Schema } from "../src/enterprise/api";
import {
  compileSequentialNodes,
  draftsFromAdvanced,
  newFlowNode,
} from "../src/enterprise/flow-model";

const schema: Schema = {
  id: "schema",
  key: "sample",
  name: "样例业务",
  revision: 1,
  version: 1,
  fields: [
    {
      key: "amount",
      label: "金额",
      type: "number",
      minimum: 0,
      required: true,
    },
    { key: "count", label: "数量", type: "integer" },
    { key: "enabled", label: "启用", type: "boolean", required: true },
    { key: "date", label: "日期", type: "date" },
    { key: "notes", label: "说明", type: "text" },
  ],
};

afterEach(() => vi.unstubAllGlobals());

describe("business forms", () => {
  it("keeps zero and false while omitting empty optional typed fields", () => {
    expect(
      formValues(schema, {
        amount: "0",
        enabled: false,
        count: "",
        date: "",
        notes: "",
      }),
    ).toEqual({ amount: 0, enabled: false });
    expect(displayValue(0)).toBe("0");
    expect(displayValue(false)).toBe("否");
  });
  it("does not turn a missing required amount into zero", () => {
    expect(() => formValues(schema, { amount: "", enabled: false })).toThrow(
      "金额",
    );
  });
  it("rejects decimals in integer fields and invalid numeric values", () => {
    expect(() =>
      formValues(schema, { amount: 1, count: "1.5", enabled: false }),
    ).toThrow("整数");
    expect(() =>
      formValues(schema, { amount: "Infinity", enabled: false }),
    ).toThrow("有效数字");
  });
  it("rejects amounts outside the schema constraints", () => {
    expect(() => formValues(schema, { amount: -1, enabled: true })).toThrow(
      "不能小于",
    );
  });
  it("retains untrusted text as text instead of interpreting markup", () => {
    expect(displayValue("<script>alert(1)</script>")).toBe(
      "<script>alert(1)</script>",
    );
    expect(
      formValues(schema, { amount: 1, enabled: true, notes: "第一行\n第二行" })
        .notes,
    ).toBe("第一行\n第二行");
  });
});

describe("authorization selection", () => {
  it("excludes revoked and expired grants without choosing broader older ones", () => {
    const now = 10_000;
    expect(isActiveGrant({ id: "old", name: "撤销", revoked: true }, now)).toBe(
      false,
    );
    expect(
      isActiveGrant({ id: "expired", name: "过期", expires_at: 9 }, now),
    ).toBe(false);
    expect(
      isActiveGrant({ id: "current", name: "有效", expires_at: 11 }, now),
    ).toBe(true);
  });
});

describe("record pagination", () => {
  it("uses the server total rather than the returned page length", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(
        new Response(JSON.stringify([{ id: "record" }]), {
          headers: {
            "Content-Type": "application/json",
            "X-Total-Count": "302",
          },
        }),
      );
    vi.stubGlobal("fetch", fetch);
    const result = await recordPage(100, "contract", "合同 金额");
    expect(result.total).toBe(302);
    expect(result.items).toHaveLength(1);
    const url = String(fetch.mock.calls[0][0]);
    const params = new URLSearchParams(url.split("?")[1]);
    expect(params.get("offset")).toBe("100");
    expect(params.get("search")).toBe("合同 金额");
    expect(params.get("object_key")).toBe("contract");
  });
  it("preserves permission failures as explicit errors", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          new Response(JSON.stringify({ detail: "当前账户无权访问。" }), {
            status: 403,
          }),
        ),
    );
    await expect(recordPage(0)).rejects.toMatchObject({
      status: 403,
      message: "当前账户无权访问。",
    });
    await expect(recordPage(0)).rejects.toBeInstanceOf(RequestError);
  });
});

describe("sequential flow designer", () => {
  it("reconnects steps after reordering and preserves explicit end outcome", () => {
    const approval = newFlowNode("approval", "reviewer");
    const ai = {
      ...newFlowNode("ai"),
      goal: "提交可验证分析",
      mode: "hive" as const,
    };
    const end = { ...newFlowNode("end"), outcome: "rejected" as const };
    const compiled = compileSequentialNodes([ai, approval, end]);
    expect(compiled[0]).toMatchObject({
      next: approval.id,
      mode: "hive",
      output_schema: { type: "object" },
    });
    expect(compiled[1]).toMatchObject({
      next: end.id,
      assignee_ids: ["reviewer"],
    });
    expect(compiled[2]).toMatchObject({ outcome: "rejected" });
    expect(compiled[2]).not.toHaveProperty("next");
  });
  it("does not let switching to visual mode silently discard a branch", () => {
    expect(() =>
      draftsFromAdvanced(
        JSON.stringify([
          {
            id: "review",
            type: "approval",
            assignee_ids: ["reviewer"],
            next: "yes",
            reject_next: "no",
          },
          { id: "yes", type: "end", outcome: "approved" },
          { id: "no", type: "end", outcome: "rejected" },
        ]),
      ),
    ).toThrow("包含分支");
  });
  it("requires reviewers, an AI goal and a valid output contract", () => {
    const end = newFlowNode("end");
    expect(() =>
      compileSequentialNodes([newFlowNode("approval"), end]),
    ).toThrow("审批人");
    expect(() => compileSequentialNodes([newFlowNode("ai"), end])).toThrow(
      "执行目标",
    );
    expect(() =>
      compileSequentialNodes([
        { ...newFlowNode("ai"), goal: "分析", outputSchema: "[]" },
        end,
      ]),
    ).toThrow("JSON对象");
  });
});
