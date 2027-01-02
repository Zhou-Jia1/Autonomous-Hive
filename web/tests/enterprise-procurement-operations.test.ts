import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { BusinessRecord, User } from "../src/enterprise/api";
import { makeDomainCommand, restoreDomainCommand, domainStorageKey } from "../src/enterprise/domain-command";
import { operationDecimal, operationResultValid, operationsPrefix, pendingOperations } from "../src/enterprise/procurement-operations-model";
import type { OperationsSummary } from "../src/enterprise/procurement-operations-model";
import { ProcurementOperationsHistory } from "../src/enterprise/ProcurementOperationsHistory";
import { ProcurementOperationsSourceValue } from "../src/enterprise/ProcurementOperationsSourceValue";
import { ProcurementOperationsForm } from "../src/enterprise/ProcurementOperationsForm";
import { replenishmentNumber, replenishmentResultValid } from "../src/enterprise/ProcurementReplenishmentForm";
import { commandFor, normalizeSummary, procurementResultValid } from "../src/enterprise/procurement-model";

const user = { tenant_id: "tenant", user_id: "buyer" } as User;
const purchase = { id: "purchase", object_key: "purchase_request", title: "原采购", version: 8, values: { quantity: 10, budget: "500.00", currency: "CNY", unit: "台", delivery_date: "2026-11-10" } } as BusinessRecord;
const summary: OperationsSummary = {
  record_id: purchase.id, purchase_id: purchase.id, record_version: 8, purchase_version: 8,
  project_id: "project", project_version: 4, totals_visibility: "full", basis_valid: true,
  effective: { quantity: "8", budget: "400.00", currency: "CNY", unit: "台", delivery_date: "2026-11-20", state: "active", change_id: "change-fact" },
  gross_accepted_quantity: "6", returned_quantity: "2", net_accepted_quantity: "4",
  returns: [{ id: "return-fact", source_id: "return-source", purchase_id: purchase.id, quantity: "2", unit: "台", posting_id: "posting", material_id: "file", material_sha256: "actual-sha", material_bytes: 91, returned_date: "2026-11-10" }], changes: [], cost_adjustments: [], adjustment_reversals: [],
  cost_entries: [{ id: "cost", project_id: "project", source_id: "expense", purchase_id: purchase.id, purchase_receipt_id: "receipt", receipt_posting_id: "posting", amount: "300.00", effective_amount: "230.00", currency: "CNY" }], boundary: "本地事实不代表外部付款或库存已更新。",
};
describe("采购来源完整原请求及结果恢复", () => {
  it.each([
    ["return_create", "/returns", { purchase_id: "purchase", version: 8, posting_id: "posting", quantity: "0.000001", unit: "台", responsible_user_id: "buyer", reason: "退回" }],
    ["return_confirm", "/returns/source/confirm", { version: 4, purchase_version: 8, material_id: "file", returned_date: "2026-11-10", evidence: "本人实际退回" }],
    ["change_create", "/changes", { purchase_id: "purchase", version: 8, expected_change_id: "prior", quantity: "9", budget: "9007199254740993.01", currency: "CNY", unit: "台", delivery_date: "2026-11-20", change_type: "amend", reason: "新批准" }],
    ["change_apply", "/changes/source/apply", { version: 4, purchase_version: 8 }],
    ["adjustment_create", "/cost-adjustments", { version: 8, purchase_id: "purchase", return_id: "returned", cost_entry_id: "cost", amount: "70.00", currency: "CNY", source_system: "真实贷项", source_reference: "CREDIT-001", reason: "明确调整" }],
    ["adjustment_apply", "/cost-adjustments/source/apply", { version: 4, purchase_version: 8, project_version: 4, material_id: "file", evidence: "真实贷项材料" }],
    ["adjustment_reverse", "/cost-adjustments/ledger/reverse", { version: 4, purchase_version: 8, reason: "批准更正" }],
  ])("%s保留原版本、精确body和key，不换新key", (action, path, body) => {
    const command = makeDomainCommand(operationsPrefix, purchase.id, action, operationsPrefix + path, body, "same-original-key");
    expect(restoreDomainCommand(JSON.stringify(command), purchase.id, operationsPrefix)).toEqual(command);
    expect(restoreDomainCommand(JSON.stringify(command), "other", operationsPrefix)).toBeNull();
  });
  it("全局恢复只发现当前租户本人请求，身份切换不复用", () => {
    const command = makeDomainCommand(operationsPrefix, "purchase", "return_create", `${operationsPrefix}/returns`, { version: 8, purchase_id: "purchase" }, "lost-response");
    const entries = new Map([[domainStorageKey(user, "procurement-operations", "purchase"), JSON.stringify(command)], ["hive:procurement-operations:other:buyer:purchase", JSON.stringify(command)]]);
    const storage = { length: entries.size, key: (index: number) => [...entries.keys()][index], getItem: (key: string) => entries.get(key) || null };
    expect(pendingOperations(storage, user)).toEqual([command]);
    expect(pendingOperations(storage, { ...user, user_id: "other" })).toEqual([]);
  });
  it("200空JSON、错来源或错文件不能清除原请求", () => {
    const command = { action: "return_confirm", path: `${operationsPrefix}/returns/return-source/confirm`, body: { material_id: "file", returned_date: "2026-11-10" } };
    const result = { return: summary.returns[0], record: { id: "return-source", version: 5, object_key: "purchase_return" }, purchase, summary };
    expect(operationResultValid(command, {})).toBe(false);
    expect(operationResultValid(command, result)).toBe(true);
    expect(operationResultValid(command, { ...result, return: { ...result.return, material_id: "another" } })).toBe(false);
    expect(operationResultValid({ ...command, path: `${operationsPrefix}/returns/another/confirm` }, result)).toBe(false);
    expect(operationResultValid({ action: "change_apply" }, result)).toBe(false);
  });
  it("旧验收原请求无损升级，并核对receipt身份", () => {
    const receipt = { ...purchase, id: "receipt", object_key: "purchase_receipt" };
    const original = commandFor(receipt, "post", {}, "original-post-key");
    const recovered = restoreDomainCommand(JSON.stringify(original), receipt.id, "/procurement")!;
    expect(recovered.body).toEqual(original.body);
    expect(recovered.status_path).toContain("command-status");
    expect(procurementResultValid(recovered, { purchase, receipt, posting: { id: "posting", receipt_id: receipt.id }, summary })).toBe(true);
    expect(procurementResultValid(recovered, {})).toBe(false);
    expect(procurementResultValid(recovered, { purchase, receipt: purchase, posting: { id: "posting", receipt_id: purchase.id }, summary })).toBe(false);
  });
  it("新补验来源空响应仍未知，generic create-status envelope可确认", () => {
    const command = { body: { values: { request_id: purchase.id } } };
    const receipt = { ...purchase, object_key: "purchase_receipt", values: { request_id: purchase.id } };
    expect(replenishmentResultValid(command, {})).toBe(false);
    expect(replenishmentResultValid(command, { found: true, record: receipt })).toBe(true);
  });
});
describe("精确输入、批准来源与历史口径", () => {
  it("新金额文本不经浮点；补验沿用number契约时拒绝精度损失", () => {
    expect(operationDecimal("9007199254740993.01", "金额", false, "CNY")).toBe("9007199254740993.01");
    for (const value of ["1e5", " 2", "+2", "01", "-0", "0"]) expect(() => operationDecimal(value, "退货数量")).toThrow();
    expect(() => operationDecimal("0.001", "金额", false, "CNY")).toThrow("小数位");
    expect(replenishmentNumber("1.00")).toBe(1);
    expect(() => replenishmentNumber("9007199254740993")).toThrow("无损");
  });
  it("原批准采购、当前有效值、毛数量、净数量和原净成本分别呈现", () => {
    const html = renderToStaticMarkup(createElement(ProcurementOperationsHistory, { summary, purchase, members: [], disabled: false, onOpen: () => {} }));
    for (const value of ["原批准采购", "500.00", "当前有效采购", "400.00", "原累计合格", "已实际退回", "净合格", "300.00", "230.00", "actual-sha"]) expect(html).toContain(value);
  });
  it("来源确认人显示真实成员，变更枚举显示中文", () => {
    const source = { object_key: "purchase_return", values: { responsible_user_id: "recipient" } } as unknown as BusinessRecord;
    expect(renderToStaticMarkup(createElement(ProcurementOperationsSourceValue, { record: source, field: "responsible_user_id", members: [{ id: "recipient", name: "指定真实确认人" }] }))).toContain("指定真实确认人");
    expect(renderToStaticMarkup(createElement(ProcurementOperationsSourceValue, { record: { ...source, object_key: "purchase_change", values: { change_type: "terminate" } }, field: "change_type", members: [] }))).toContain("终止剩余履约");
  });
  it("无原预算不会补零，审批与实物确认分开，贷项不按数量推算", () => {
    const html = renderToStaticMarkup(createElement(ProcurementOperationsForm, { purchase, summary: { ...summary, effective: { ...summary.effective, budget: null } }, postings: [], members: [], disabled: false, onError: () => {}, onSubmit: () => {} }));
    expect(html).toContain("先上传真实文件"); expect(html).toContain("标准审批"); expect(html).toContain("指定人实际确认");
    expect(html).not.toContain('value="0.00"');
  });
  it("旧验收摘要继承净口径与unknown，不用原毛数量替换", () => {
    const facts = normalizeSummary({ kind: "receipt", record_id: "receipt", purchase_summary: { kind: "purchase", record_id: "purchase", ordered_quantity: "8", accepted_quantity: "6", returned_quantity: "2", net_accepted_quantity: "4", remaining_quantity: "4", receipt_allowed: false, totals_visibility: "restricted" } });
    expect(facts.net_accepted_quantity).toBe("4"); expect(facts.receipt_allowed).toBe(false); expect(facts.totals_visibility).toBe("restricted");
  });
});
