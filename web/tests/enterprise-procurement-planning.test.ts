import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { BusinessRecord, User } from "../src/enterprise/api";
import { domainStorageKey, makeDomainCommand, restoreDomainCommand } from "../src/enterprise/domain-command";
import { originVersions, pendingPlanning, planBody, planningPrefix, planningResultValid } from "../src/enterprise/procurement-planning-model";
import type { PlanningOrigin, PlanningSummary } from "../src/enterprise/procurement-planning-model";
import { ProcurementPlanningHistory } from "../src/enterprise/ProcurementPlanningHistory";
import { ProcurementAllocationForm } from "../src/enterprise/ProcurementAllocationForm";
import { ProcurementPlanningSourceValue } from "../src/enterprise/ProcurementPlanningSourceValue";
import { ProcurementLotWorkbench } from "../src/enterprise/ProcurementLotWorkbench";
import type { PlanningLot } from "../src/enterprise/procurement-planning-model";

const user = { tenant_id: "tenant", user_id: "buyer" } as User;
const record = { id: "demand", title: "甲部门原需求", object_key: "purchase_request", version: 9, values: {} } as BusinessRecord;
const origin: PlanningOrigin = { id: record.id, title: record.title, version: 9, epoch: 2,
  effective: { quantity: "10.125", unit: "箱", budget: "9007199254740993.01", currency: "CNY" },
  funding: { budget_id: "fund", budget_title: "甲部门2026年预算", project_id: "project", project_title: "原甲项目" },
  responsibility_at_apply: { user_id: "previous", name: "原负责人" }, responsibility_current: { user_id: "current", name: "正式交接接任人" },
  balance: { net_fulfilled: "2.125", legacy_net_received: "1", open_allocated: "4", unallocated: "4", allocatable: "0", allocated_amount_cap: "200.01", unallocated_amount_cap: "9007199254740493", retained_amount: "300", open_legacy_coverage: "8" },
  legacy_order: { issue_id: "old-issued", order_number: "原正式采购单", revision: 3, adoption_state: "pending" } };
const facts: PlanningSummary = { record, anchor: { kind: "record", id: record.id, record_id: record.id }, origins: [origin], lots: [], actions: { plan_create: true }, boundary: "仅本地执行分配，不代表外部供应商取消。" };

describe("采购分配原请求和完整回执", () => {
  it.each([
    ["plan_create", "/plans", "demand"], ["plan_apply", "/plans/source/apply", "source"],
    ["lot_order_create", "/lot-orders", "lot-ledger"], ["lot_order_issue", "/lot-orders/source/issue", "source"],
    ["receipt_prepare", "/receipt-batches", "order-ledger"], ["receipt_post", "/receipt-batches/batch-ledger/post", "batch-ledger"],
  ])("%s在真实业务或ledger锚点保存原版本和key", (action, path, anchor) => {
    const command = makeDomainCommand(planningPrefix, anchor, action, planningPrefix + path, { version: 4 }, "original-key");
    expect(restoreDomainCommand(JSON.stringify(command), anchor, planningPrefix)).toEqual(command);
    expect(restoreDomainCommand(JSON.stringify({ ...command, path: command.path + "?changed=1" }), anchor, planningPrefix)).toBeNull();
    expect(restoreDomainCommand(JSON.stringify(command), "other-anchor", planningPrefix)).toBeNull();
  });
  it("不同lot保持独立storage，其他用户和伪路径不会进入全局托盘", () => {
    const first = makeDomainCommand(planningPrefix, "lot-a", "lot_order_create", planningPrefix + "/lot-orders", { version: 1 }, "a");
    const second = makeDomainCommand(planningPrefix, "lot-b", "lot_order_create", planningPrefix + "/lot-orders", { version: 1 }, "b");
    const data = new Map([[domainStorageKey(user, "procurement-planning", "lot-a"), JSON.stringify(first)], [domainStorageKey(user, "procurement-planning", "lot-b"), JSON.stringify(second)], [domainStorageKey({ ...user, user_id: "other" }, "procurement-planning", "secret"), JSON.stringify(first)]]);
    const storage = { length: data.size, key: (i: number) => [...data.keys()][i], getItem: (key: string) => data.get(key) || null };
    expect(pendingPlanning(storage, user)).toEqual([first, second]);
  });
  it("200空正文和部分验收成功都不能清除整批pending", () => {
    const command = makeDomainCommand(planningPrefix, "batch", "receipt_post", planningPrefix + "/receipt-batches/batch/post", { version: 1, receipt_versions: { "receipt-a": 4, "receipt-b": 5 } }, "post-key");
    expect(planningResultValid(command, {})).toBe(false);
    expect(planningResultValid(command, { postings: [{ id: "p1", receipt_id: "receipt-a" }], bindings: [{ receipt_id: "receipt-a", posting_id: "p1" }] })).toBe(false);
    expect(planningResultValid(command, { postings: [{ id: "p1", receipt_id: "receipt-a" }, { id: "p2", receipt_id: "receipt-b" }], bindings: [{ receipt_id: "receipt-a", posting_id: "wrong" }, { receipt_id: "receipt-b", posting_id: "p2" }] })).toBe(false);
    expect(planningResultValid(command, { postings: [{ id: "p1", receipt_id: "receipt-a" }, { id: "p2", receipt_id: "receipt-b" }], bindings: [{ receipt_id: "receipt-a", posting_id: "p1" }, { receipt_id: "receipt-b", posting_id: "p2" }] })).toBe(true);
  });
  it("准备批次必须返回逐行真实原receipt，不能只返回一个batch ID", () => {
    const command = makeDomainCommand(planningPrefix, "order", "receipt_prepare", planningPrefix + "/receipt-batches", { version: 1, lines: [{ order_line_id: "a" }, { order_line_id: "b" }] }, "prepare");
    const batch = { id: "batch", lines: [{ receipt_id: "r1" }, { receipt_id: "r2" }] };
    expect(planningResultValid(command, { batch })).toBe(false);
    expect(planningResultValid(command, { batch, receipts: [{ id: "r1", object_key: "purchase_receipt", version: 1 }, { id: "r2", object_key: "purchase_receipt", version: 1 }] })).toBe(true);
    expect(planningResultValid(command, { batch, receipts: [{ id: "r1", object_key: "purchase_request", version: 1 }, { id: "r2", object_key: "purchase_receipt", version: 1 }] })).toBe(false);
  });
});
describe("需求责任与精确份额", () => {
  it("多原需求、retained和不同币种原样保留，不使用浮点求和或改owner", () => {
    const other = { ...origin, id: "usd-demand", version: 12, epoch: 7, effective: { ...origin.effective, currency: "USD", budget: "99.99" } };
    const body = planBody([{ state: origin, retained_amount: "9007199254740993.01", retained_reason: "明确旧费用保留", adopt: true }, { state: other, retained_amount: "0.00", retained_reason: "新需求", adopt: false }], [{ key: "lot-a", title: "第一批" }, { key: "lot-b", title: "第二批" }], [{ key: "line", purchase_id: origin.id, lot_key: "lot-a", quantity: "0.000000000000000001", amount_cap: "9007199254740993.01", item_label: "精密原规格" }], [], "批准分配");
    expect(body.origins[0]).toEqual({ purchase_id: origin.id, version: 9, expected_epoch: 2, retained_amount: "9007199254740993.01", retained_reason: "明确旧费用保留", adopt_issue_id: "old-issued" });
    expect(body.origins[1].purchase_id).toBe("usd-demand");
    expect(body.lines[0].quantity).toBe("0.000000000000000001"); expect(body.lines[0].amount_cap).toBe("9007199254740993.01");
    expect(body.origins[0]).not.toHaveProperty("owner_id"); expect(body).not.toHaveProperty("total_amount");
    expect(originVersions({ ...facts, origins: [origin, other] })).toEqual({ demand: 9, "usd-demand": 12 });
    expect(originVersions({ ...facts, origins: [origin, other] }, ["usd-demand"])).toEqual({ "usd-demand": 12 });
  });
  it("显示原责任和正式交接责任，旧待交覆盖不当可新下单余额", () => {
    const html = renderToStaticMarkup(createElement(ProcurementPlanningHistory, { facts, disabled: false, onOpen: () => {} }));
    for (const text of ["原负责人", "正式交接接任人", "甲部门2026年预算", "原甲项目", "9007199254740993.01", "真正可分配数量", "原正式采购单", "未收货不等于可重复下单"]) expect(html).toContain(text);
  });
  it("复杂矩阵由服务预览守恒，旧覆盖必须显式接管且不表示外部取消", () => {
    const html = renderToStaticMarkup(createElement(ProcurementAllocationForm, { facts, disabled: false, onSubmit: () => {}, onError: () => {} }));
    for (const text of ["服务端预览份额与资金守恒", "明确将当前旧整单的本地待交覆盖", "不表示外部订单已取消", "保留给旧履约的金额", "增加原需求到批次的份额"]) expect(html).toContain(text);
    expect(html).not.toContain('type="number"');
  });
  it("固定结构化依据隐藏技术权限/摘要/ID，不把sha当供应商对象", () => {
    const source = { ...record, object_key: "procurement_allocation_plan", values: { proposal: JSON.stringify({ origins: [{ title: "原需求公开标题", purchase_id: "secret-long-id", amount_cap: "10.01", supplier_content: "sha-secret", source_access: { owner_id: "hidden-owner" } }] }) } };
    const html = renderToStaticMarkup(createElement(ProcurementPlanningSourceValue, { record: source, field: "proposal", members: [] }));
    expect(html).toContain("原需求公开标题"); expect(html).toContain("10.01");
    for (const secret of ["secret-long-id", "sha-secret", "hidden-owner", "source_access"]) expect(html).not.toContain(secret);
    expect(html).toContain("金额上限"); expect(html).not.toContain("固定业务依据");
    const lot = renderToStaticMarkup(createElement(ProcurementPlanningSourceValue, { record: { ...source, values: { lot_id: "technical-lot-id" } }, field: "lot_id", members: [] }));
    expect(lot).toContain("对应的执行批次"); expect(lot).not.toContain("technical-lot-id");
  });
  it("覆盖已满仍可明确修订原链；当前事实与历史和已登记批次分别保留", () => {
    const lot: PlanningLot = { id: "lot", title: "第一执行批", version: 1, state: "active", allocations: [], actions: { create_order: false, revise_order: true },
      current_order: null, current_orders: [{ id: "issue", source_id: "source", version: 1, order_number: "本地正式编号", revision: 2, lines: [] }],
      orders: [], receipts: [{ id: "batch", version: 1, order_id: "issue", posted: true, actions: { post: false }, lines: [{ receipt_id: "receipt", order_line_id: "line", purchase_id: origin.id, accepted_quantity: "0.000000000000000001", rejected_quantity: "0" }] }] };
    const html = renderToStaticMarkup(createElement(ProcurementLotWorkbench, { lot, facts: { ...facts, lots: [lot] }, user, disabled: false, reload: async () => {}, onOpen: () => {}, onError: () => {}, receiptFields: [] }));
    expect(html).toContain("修订 本地正式编号"); expect(html).toContain('<option value="" disabled="">对尚未覆盖的份额建立新订单');
    expect(html).toContain("实际批次验收 · 已登记"); expect(html).toContain(origin.title); expect(html).toContain("打开此原验收、资料与审批");
    expect(html).not.toContain("一次原子登记全部验收行"); expect(html).not.toContain("按本订单准备实际分批验收");
    const readonly = renderToStaticMarkup(createElement(ProcurementLotWorkbench, { lot: { ...lot, actions: { create_order: false, revise_order: false } }, facts, user, disabled: false, reload: async () => {}, onOpen: () => {}, onError: () => {}, receiptFields: [] }));
    expect(readonly).not.toContain("核验本批次逐行可用报价");
  });
});
