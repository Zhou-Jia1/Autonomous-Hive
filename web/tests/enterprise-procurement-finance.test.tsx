import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { BusinessRecord, User } from "../src/enterprise/api";
import { makeDomainCommand, restoreDomainCommand, domainStorageKey } from "../src/enterprise/domain-command";
import { containsFinanceSecret } from "../src/enterprise/finance-request-policy";
import { availableFinancePayments, financeEnvelope, financeLabel, financePaymentsForAdvance, financePrefix, financeReceiptsForOrder, financeResultValid, normalizeInvoiceOptions, ordinaryFinancePayments, ordinaryReversibleFinanceLines, positiveFinanceAmount, transferableFinanceAdvances } from "../src/enterprise/procurement-finance-model";
import type { FinanceOptions } from "../src/enterprise/procurement-finance-model";
import { FinanceValues, ProcurementFinanceSourceValue } from "../src/enterprise/ProcurementFinanceSourceValue";
import { financeApplyAction } from "../src/enterprise/ProcurementFinancePanel";
import { pendingFinance } from "../src/enterprise/ProcurementFinancePendingTray";
import { ProcurementInvoiceForm } from "../src/enterprise/ProcurementInvoiceForm";
import { ProcurementInvoiceMatching } from "../src/enterprise/ProcurementInvoiceMatching";
import { ProcurementPaymentForms } from "../src/enterprise/ProcurementPaymentForms";
import { ProcurementAdvanceHistory } from "../src/enterprise/ProcurementAdvanceHistory";
import { ProcurementEconomicForm } from "../src/enterprise/ProcurementEconomicForm";

const user = { tenant_id: "team", user_id: "operator" } as User;
const source = { id: "actual-source", object_key: "purchase_invoice_source", version: 5, values: {} } as BusinessRecord;
const envelope = { format_version: 1, protocol: "procurement_settlement_v1", record_ids: ["original-purchase"], fact_refs: [{ kind: "enterprise_purchase_invoice_registrations", id: "invoice-ledger" }], data: { official_identity: "原票身份", currency: "CNY", lines: [{ description: "真实设备", quantity: "0.125", net_amount: "9007199254740993.01", tax_amount: "0.01", gross_amount: "9007199254740993.02" }] } };

describe("采购财务原命令与凭据隔离", () => {
  it.each([
    ["invoice_create", "/invoices"], ["invoice_match_create", "/invoice-matches"], ["legacy_link_create", "/legacy-links"], ["capacity_create", "/invoice-capacities"],
    ["buyer_create", "/buyer-profiles"], ["supplier_profile_create", "/supplier-profiles"], ["account_create", "/accounts"], ["settlement_create", "/settlements"],
  ])("%s只有真实来源、原完整请求和白名单路径可恢复", (action, path) => {
    const command = makeDomainCommand(financePrefix, "actual-anchor", action, financePrefix + path, { reason: "真实依据", anchor_id: "actual-anchor" }, "original-key");
    expect(restoreDomainCommand(JSON.stringify(command), "actual-anchor", financePrefix)).toEqual(command);
    expect(restoreDomainCommand(JSON.stringify(command), "different-anchor", financePrefix)).toBeNull();
    expect(restoreDomainCommand(JSON.stringify({ ...command, path: command.path + "?changed=1" }), "actual-anchor", financePrefix)).toBeNull();
  });
  it("账户明文和密文即使嵌套或字符串JSON也不进入DomainCommand", () => {
    for (const body of [{ account_number: "actual-sensitive-account" }, { extra_values: { finance_data: JSON.stringify({ data: { sealed: "encrypted-secret" } }) } }, { nested: [{ account_holder: "private-holder" }] }]) {
      expect(containsFinanceSecret(body)).toBe(true);
      expect(() => makeDomainCommand(financePrefix, "anchor", "account_create", financePrefix + "/accounts", body)).toThrow("账户资料");
    }
    expect(containsFinanceSecret({ secret_ref: "private-ref", mask: "****1234", fingerprint: "opaque-fingerprint" })).toBe(false);
  });
  it("空响应或只有source不能清除正式登记和付款的pending", () => {
    const command = makeDomainCommand(financePrefix, source.id, "invoice_register", financePrefix + "/invoices/source/register", { version: 5 }, "key");
    expect(financeResultValid(command, {})).toBe(false);
    expect(financeResultValid(command, { record: source })).toBe(false);
    expect(financeResultValid(command, { record: source, result: { id: "invoice" }, result_kind: "enterprise_purchase_invoice_registrations" })).toBe(true);
  });
  it("恢复应用请求同样拒绝嵌入账户原文，合法原标识保持不变", () => {
    const command = makeDomainCommand(financePrefix, source.id, "account_apply", financePrefix + "/accounts/source/apply", { version: 5, material_id: "real-file" }, "original-key");
    expect(restoreDomainCommand(JSON.stringify(command), source.id, financePrefix)?.body.idempotency_key).toBe("original-key");
    expect(restoreDomainCommand(JSON.stringify({ ...command, body: { ...command.body, ciphertext: "PRIVATE" } }), source.id, financePrefix)).toBeNull();
  });
  it("托盘只恢复当前租户用户的请求，不把ledger当普通record直接打开", () => {
    const command = makeDomainCommand(financePrefix, "payable-ledger", "settlement_create", financePrefix + "/settlements", { reason: "实际分配", version: 3 }, "key");
    const data = new Map([[domainStorageKey(user, "procurement-settlement", "payable-ledger"), JSON.stringify(command)], [domainStorageKey({ ...user, user_id: "other" }, "procurement-settlement", "another"), JSON.stringify(command)]]);
    expect(pendingFinance({ length: data.size, key: (index) => [...data.keys()][index], getItem: (key) => data.get(key) || null }, user)).toEqual([command]);
  });
});

describe("采购财务内容和精确输入", () => {
  it("真实法律主体、票号、账户掩码与成本金额优先于重复的来源标题", () => {
    expect(financeLabel({ id: "buyer", title: "重复来源标题", legal_name: "实际法定名称" })).toBe("实际法定名称");
    expect(financeLabel({ id: "account", title: "重复来源标题", mask: "•••• 2233", currency: "CNY" })).toBe("•••• 2233 CNY");
    expect(financeLabel({ id: "cost", title: "重复来源标题", description: "原实际项目成本", effective_amount: "9007199254740993.01", currency: "CNY" })).toBe("原实际项目成本 · 9007199254740993.01 CNY");
  });
  it("普通应付分配不列预付本金，预付只能经明确核转入口", () => {
    expect(ordinaryFinancePayments([{ id: "ordinary", advance_id: null }, { id: "prepaid", advance_id: "real-advance" }]).map((item) => item.id)).toEqual(["ordinary"]);
    const facts = { record: source, actions: { settlement_create: true }, payments: [{ id: "ordinary", label: "普通真实付款", available_amount: "25" }, { id: "prepaid", label: "只可明确预付核转", advance_id: "real-advance", available_amount: "25" }] } as FinanceOptions;
    const html = renderToStaticMarkup(createElement(ProcurementPaymentForms, { record: source, facts, fields: () => [], disabled: false, send: () => undefined }));
    expect(html).toContain("普通真实付款"); expect(html).not.toContain("只可明确预付核转");
  });
  it("明确预付核转只列该实际义务的付款，普通现金和别的预付不能进入候选", () => {
    const payments = [{ id: "ordinary", advance_id: null }, { id: "cash-a", advance_id: "advance-a" }, { id: "cash-b", advance_id: "advance-b" }];
    expect(financePaymentsForAdvance(payments, "")).toEqual([]);
    expect(financePaymentsForAdvance(payments, "advance-a").map((item) => item.id)).toEqual(["cash-a"]);
    expect(financePaymentsForAdvance(payments, "advance-b").map((item) => item.id)).toEqual(["cash-b"]);
  });
  it("实际分配只列服务给出的正未分配本金，但已全分配事件仍可用于同笔身份别名关联", () => {
    const payments = [{ id: "free", amount: "9007199254740993.01", available_amount: "0.125", currency: "CNY" }, { id: "spent", amount: "25", available_amount: "0" }, { id: "unknown", amount: "25" }];
    expect(availableFinancePayments(payments).map((item) => item.id)).toEqual(["free"]);
    expect(availableFinancePayments(payments)[0].label).toContain("未分配本金 0.125 CNY");
    expect(ordinaryFinancePayments(payments).map((item) => item.id)).toContain("spent");
    expect(positiveFinanceAmount("0.00000000000000000001")).toBe(true);
    for (const amount of ["0", "0.000", "-1", "NaN", 25, undefined]) expect(positiveFinanceAmount(amount)).toBe(false);
  });
  it("预付候选只用逐笔真实remaining_amount，原义务和scope A都不能代替剩余余额", () => {
    const items = [{ id: "remaining", original_amount: "100", transferred_amount: "25", remaining_amount: "75", currency: "CNY" }, { id: "all-used", amount: "100", remaining_amount: "0" }, { id: "unknown", amount: "100", A: "100" }];
    expect(transferableFinanceAdvances(items).map((item) => item.id)).toEqual(["remaining"]);
    expect(transferableFinanceAdvances(items)[0].label).toContain("未核转本金 75 CNY");
  });
  it("普通撤销和合并撤S只接受服务端明确支持的行，不能猜原现金或当前canonical用途", () => {
    expect(ordinaryReversibleFinanceLines([{ id: "ordinary", ordinary_reversal_supported: true, reversed: false }, { id: "advance", ordinary_reversal_supported: false, ordinary_reversal_reason: "预付核转需专门逆向协议" }, { id: "unknown-execution", ordinary_reversal_supported: false }, { id: "already-reversed", ordinary_reversal_supported: true, reversed: true }, { id: "missing-purpose" }, { id: "wrong-contract-type", ordinary_reversal_supported: "true" }]).map((item) => item.id)).toEqual(["ordinary"]);
  });
  it("逐笔预付历史展示实际原额、核转额和余量，并区分人工付款来源和未实付申请转换", () => {
    const html = renderToStaticMarkup(createElement(ProcurementAdvanceHistory, { disabled: false, openSource: () => undefined, item: { id: "advance-ledger", original_amount: "100", transferred_amount: "25", remaining_amount: "75", currency: "CNY", transfer_status: "untransferred_local", A: "999999", transfers: [{ id: "transfer-fact-one", source_id: "actual-transfer-source-one", converted_request_id: "request-ledger", amount: "10", currency: "CNY", recorded_at: "2026-11-10T08:00:00Z" }, { id: "transfer-fact-two", source_id: "actual-transfer-source-two", payment_event_id: "cash-ledger", settlement_line_id: "settlement-ledger", amount: "15", currency: "CNY", recorded_at: "2026-11-10T08:01:00Z" }] } }));
    for (const label of ["原批准预付义务", "已明确核转", "当前未核转", "100", "25", "75", "未实付核转", "有人工付款来源的本地核转与匹配", "查看本次核转的来源、原件与审批"]) expect(html).toContain(label);
    for (const hidden of ["999999", "transfer-fact-one", "request-ledger", "cash-ledger", "settlement-ledger"]) expect(html).not.toContain(hidden);
  });
  it("只有原覆盖额时明确待服务核验，不把原额冒充当前可释放余额", () => {
    const facts = { record: source, actions: {}, coverages: [{ id: "coverage", amount: "45" }] } as FinanceOptions;
    const html = renderToStaticMarkup(createElement(ProcurementEconomicForm, { record: source, facts, fields: [], disabled: false, send: () => undefined, onError: () => undefined }));
    expect(html).toContain("原覆盖额 45，当前可释放额待服务核验"); expect(html).not.toContain("当前45");
  });
  it("协议版本必须是数字1，原数量金额不转为浮点", () => {
    expect(financeEnvelope(JSON.stringify(envelope))?.data).toEqual(envelope.data);
    expect(financeEnvelope({ ...envelope, format_version: true })).toBeNull();
    expect(financeEnvelope({ ...envelope, protocol: "unknown" })).toBeNull();
  });
  it("中文字段保留原票精确金额，隐藏账户明文、密文和内部引用", () => {
    const record = { ...source, values: { finance_data: JSON.stringify({ ...envelope, data: { ...envelope.data, account_number: "DO-NOT-RENDER", ciphertext: "CIPHER-SECRET", secret_ref: "PRIVATE-SECRET-REF", checker_user_id: "INTERNAL-USER" } }) } };
    const html = renderToStaticMarkup(createElement(ProcurementFinanceSourceValue, { record, field: "finance_data", members: [] }));
    expect(html).toContain("9007199254740993.01"); expect(html).toContain("0.125"); expect(html).toContain("净额");
    for (const secret of ["DO-NOT-RENDER", "CIPHER-SECRET", "PRIVATE-SECRET-REF", "INTERNAL-USER"]) expect(html).not.toContain(secret);
  });
  it("经济更正审批明确显示真实操作和原净成本，覆盖释放不会误称解除发票匹配", () => {
    const record = { ...source, object_key: "purchase_economic_coverage_source", values: { finance_data: JSON.stringify({ ...envelope, data: { operation: "cost_reverse", net_cost_at_create: "9007199254740993.01", coverage_changes: [{ action: "release", coverage_id: "internal-edge", amount: "45" }], kernel_request: { idempotency_key: "internal-kernel" } } }) } };
    const html = renderToStaticMarkup(createElement(ProcurementFinanceSourceValue, { record, field: "finance_data", members: [] }));
    for (const label of ["明确批准的业务操作", "冲销实际原成本整笔", "固定来源时的实际净成本", "9007199254740993.01", "释放已批准经济覆盖"]) expect(html).toContain(label);
    for (const hidden of ["解除错误匹配", "internal-edge", "internal-kernel", "kernel_request"]) expect(html).not.toContain(hidden);
  });
  it("发票历史分别展示正式红字抵减、有效票面与净匹配，不在前端重算票额", () => {
    const html = renderToStaticMarkup(createElement(FinanceValues, { value: { lines: [{ net_amount: "100", gross_amount: "100", credited: { net_amount: "20", gross_amount: "20" }, effective_face: { net_amount: "80", gross_amount: "80" }, used: { net_amount: "80" }, remaining: { net_amount: "0" } }] } }));
    for (const label of ["正式红字已抵减", "正式抵减后的有效票面", "当前有效匹配用量", "独立余额", "100", "80", "20"]) expect(html).toContain(label);
  });
  it("实际来源类型决定登记路线，更正的不同语义不会误走付款应用", () => {
    expect(financeApplyAction(source)?.action).toBe("invoice_register");
    const correction = { ...source, object_key: "purchase_settlement_correction_source", values: { finance_data: JSON.stringify({ ...envelope, data: { type: "invoice_match_correction" } }) } };
    expect(financeApplyAction(correction)?.action).toBe("invoice_correction_apply");
  });
  it("候选选择键来自真实版次与实收指针，保留服务金额", () => {
    const facts = normalizeInvoiceOptions({ record: source, anchor: { id: source.id, kind: "record", record_id: source.id }, actions: {}, orders: [{ order_ref: { kind: "allocated", issue_id: "issue", order_id: "stable", order_line_id: "line" }, quantity_remaining: "0.125" }], receipts: [{ posting_id: "posting", binding_id: "binding", net_remaining: "0.125" }] } as unknown as FinanceOptions);
    expect(facts.orders?.[0].id).toBe("issue:line"); expect(facts.receipts?.[0].id).toBe("posting:binding"); expect(facts.orders?.[0].quantity_remaining).toBe("0.125");
  });
  it("历史实收选择按稳定份额与旧L明确发行关联收窄，并消除跨修订重复选择", () => {
    const orders = [
      { id: "a-old", scope: { allocation_id: "a" }, order_ref: { kind: "allocated", order_id: "order", issue_id: "old", order_line_id: "old-a" } },
      { id: "a-new", scope: { allocation_id: "a" }, order_ref: { kind: "allocated", order_id: "order", issue_id: "new", order_line_id: "new-a" } },
      { id: "b-new", scope: { allocation_id: "b" }, order_ref: { kind: "allocated", order_id: "order", issue_id: "new", order_line_id: "new-b" } },
      { id: "l-old", order_ref: { kind: "legacy", order_id: "legacy", issue_id: "old-l" } },
      { id: "l-new", order_ref: { kind: "legacy", order_id: "legacy", issue_id: "new-l" } },
    ];
    const facts = normalizeInvoiceOptions({ record: source, actions: {}, orders, receipts: [
      { posting_id: "p-a", binding_id: "a", order_ref: orders[0].order_ref, net_remaining: "0.125" },
      { posting_id: "p-a", binding_id: "a", order_ref: orders[1].order_ref, net_remaining: "0.125" },
      { posting_id: "p-b", binding_id: "b", order_ref: orders[2].order_ref },
      { posting_id: "p-l", legacy_link_id: "l", order_ref: orders[3].order_ref },
    ] } as unknown as FinanceOptions);
    expect(facts.receipts).toHaveLength(3);
    expect(financeReceiptsForOrder(facts, "a-old").map((item) => item.id)).toEqual(["p-a:a"]);
    expect(financeReceiptsForOrder(facts, "a-new").map((item) => item.id)).toEqual(["p-a:a"]);
    expect(financeReceiptsForOrder(facts, "l-new")).toEqual([]);
    expect(financeReceiptsForOrder(facts, "l-old").map((item) => item.id)).toEqual(["p-l:l"]);
  });
  it("发票主流程提供逐行金额和实际人工核对，不提供原始JSON录入", () => {
    const facts = { record: source, anchor: { kind: "record", id: source.id, record_id: source.id }, actions: {}, buyers: [], supplier_profiles: [] } as FinanceOptions;
    const html = renderToStaticMarkup(createElement(ProcurementInvoiceForm, { record: source, facts, fields: [], disabled: true, onSubmit: () => undefined }));
    for (const label of ["发票行1净额", "发票行1税额", "发票行1含税额", "逐字段人工核对结果"]) expect(html).toContain(label);
    expect(html).toContain("disabled"); expect(html).not.toContain("finance_data");
  });
  it("匹配明确提供同步预付核转，不要求用户编造未来应付标识", () => {
    const facts = { record: source, anchor: { kind: "record", id: source.id, record_id: source.id }, actions: {} } as FinanceOptions;
    const html = renderToStaticMarkup(createElement(ProcurementInvoiceMatching, { facts, fields: [], disabled: false, onSubmit: () => undefined, onError: () => undefined }));
    expect(html).toContain("增加本次同步预付核转"); expect(html).not.toContain("payable_id"); expect(html).not.toContain("JSON");
  });
  it("执行观察区分真实申请与真实预付，人工付款保留预付对应关系", () => {
    const facts = { record: source, anchor: { kind: "record", id: source.id, record_id: source.id }, actions: { execution_observation_create: true, manual_payment_create: true } } as FinanceOptions;
    const html = renderToStaticMarkup(createElement(ProcurementPaymentForms, { record: source, facts, fields: () => [], disabled: false, send: () => undefined }));
    expect(html).toContain("已批准预付款义务"); expect(html).toContain("对应原已批准预付款义务"); expect(html).toContain("执行结果未知，保留占用");
  });
  it("金融下限与账龄按服务真实键展示，金额保持精确且不合并付款余额", () => {
    const html = renderToStaticMarkup(createElement(FinanceValues, { value: { scopes: [{ C: "9007199254740993.01", D: "100.00", A: "50.00", X: "80.00", F: "9007199254741063.01", cap: "9007199254741100.00" }], "1_30": "12.50", available_amount: "30.00" } }));
    for (const label of ["实际成本 C", "发票债务 D", "未核转预付 A", "明确成本重叠 X", "金融下限 F", "9007199254741063.01", "逾期 1 至 30 天", "未分配本金"]) expect(html).toContain(label);
  });
});
