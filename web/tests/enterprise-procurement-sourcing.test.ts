import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { BusinessRecord, User } from "../src/enterprise/api";
import { makeDomainCommand, restoreDomainCommand, domainStorageKey } from "../src/enterprise/domain-command";
import { pendingSourcing, sourcingPrefix, sourcingResultValid } from "../src/enterprise/procurement-sourcing-model";
import type { SourcingSummary, SupplierQuote } from "../src/enterprise/procurement-sourcing-model";
import { QuoteCards, ProcurementSourcingHistory } from "../src/enterprise/ProcurementSourcingHistory";
import { ProcurementSourcingSourceValue } from "../src/enterprise/ProcurementSourcingSourceValue";

const user = { tenant_id: "tenant", user_id: "buyer" } as User;
const purchase = { id: "purchase", title: "批准设备采购", object_key: "purchase_request", version: 9 } as BusinessRecord;
const source = { id: "source", object_key: "purchase_order_source", title: "固定比较", version: 4, values: { purchase_id: purchase.id, selected_quote_id: "quote" } } as BusinessRecord;
const quote = { id: "quote", title: "真实供应商报价", version: 3, supplier: { id: "supplier", title: "甲供应商", company_name: "甲供应商有限公司" }, quantity: "10", unit: "台", currency: "CNY", net_amount: "9007199254740993.01", tax_amount: "2.01", freight_amount: "3.00", total_amount: "9007199254740998.02", tax_terms: "明确含税金额", valid_from: "2026-11-01", valid_until: "2026-11-30", delivery_date: "2026-11-20", delivery_terms: "送至仓库并承担运输", payment_terms: "验收后支付", material: { id: "quote-file", sha256: "quotation-original-digest", bytes: 95, version: 1 }, eligible: true, issues: [] } as SupplierQuote;
const order = { id: "issued", order_id: "stable-order", order_number: "PO-正式-20261110", revision: 2, source_id: source.id, purchase_id: purchase.id, previous_issue_id: "old", quantity: "10", unit: "台", currency: "CNY", net_amount: "400", tax_amount: "20", freight_amount: "30", total_amount: "450", issue_date: "2026-11-10", supplier_id: "supplier", selected_quote_id: "quote", material_id: "order-file", material_sha256: "order-original-digest", material_bytes: 80 };
const summary = { record: source, purchase, effective_purchase: { quantity: "10", unit: "台", currency: "CNY", budget: "500", change_id: "change", state: "active" }, quotes: [quote], current_order: order, orders: [{ ...order, id: "old", revision: 1 }, order], mapping: null, needs_revision: true, actions: { create_order: true, issue: true, map_external: false }, boundary: "发行不代表供应商接收或已付款。" } as SourcingSummary;

describe("询比价正式订单原请求恢复", () => {
  it.each([
    ["order_create", "/orders", { version: 9, purchase_id: purchase.id, quote_ids: ["quote", "other"], selected_quote_id: "quote", selection_reason: "综合价格和交期", single_source_reason: "", previous_issue_id: "old" }],
    ["order_issue", "/orders/source/issue", { version: 4, purchase_version: 9, order_number: order.order_number, issue_date: order.issue_date, material_id: "order-file" }],
    ["order_map", "/orders/source/external-mapping", { version: 5, purchase_version: 10, source_system: "实际ERP", external_order_number: "EXT-001", material_id: "order-file", evidence: "原件逐一核对" }],
  ])("%s保存原版本、body和key，拒绝路径替换", (action, path, body) => {
    const command = makeDomainCommand(sourcingPrefix, purchase.id, action, sourcingPrefix + path, body, "original-key");
    expect(restoreDomainCommand(JSON.stringify(command), purchase.id, sourcingPrefix)).toEqual(command);
    expect(restoreDomainCommand(JSON.stringify({ ...command, path: `${sourcingPrefix}/orders/source/issue?changed=1` }), purchase.id, sourcingPrefix)).toBeNull();
    expect(restoreDomainCommand(JSON.stringify(command), "other", sourcingPrefix)).toBeNull();
  });
  it("全局托盘仅恢复同一租户本人的有效订单原请求", () => {
    const command = makeDomainCommand(sourcingPrefix, purchase.id, "order_create", sourcingPrefix + "/orders", { version: 9, purchase_id: purchase.id }, "original-key");
    const entries = new Map([[domainStorageKey(user, "procurement-sourcing", purchase.id), JSON.stringify(command)], ["hive:procurement-sourcing:other:buyer:purchase", JSON.stringify(command)]]);
    const storage = { length: entries.size, key: (index: number) => [...entries.keys()][index], getItem: (key: string) => entries.get(key) || null };
    expect(pendingSourcing(storage, user)).toEqual([command]);
    expect(pendingSourcing(storage, { ...user, user_id: "other" })).toEqual([]);
  });
  it("200空JSON和错误来源不能清掉原请求，正确比选来源可恢复", () => {
    const command = { action: "order_create", body: { purchase_id: purchase.id, selected_quote_id: "quote" } };
    expect(sourcingResultValid(command, {})).toBe(false);
    expect(sourcingResultValid(command, { record: source })).toBe(true);
    expect(sourcingResultValid(command, { record: { ...source, values: { ...source.values, selected_quote_id: "other" } } })).toBe(false);
  });
  it("发行结果须匹配原来源、编号、日期、实物文件与当前摘要", () => {
    const command = { action: "order_issue", path: `${sourcingPrefix}/orders/source/issue`, body: { order_number: order.order_number, issue_date: order.issue_date, material_id: "order-file" } };
    const result = { record: source, order, summary };
    expect(sourcingResultValid(command, result)).toBe(true);
    expect(sourcingResultValid(command, { ...result, order: { ...order, material_id: "other" } })).toBe(false);
    expect(sourcingResultValid(command, { ...result, order: { ...order, source_id: "wrong" } })).toBe(false);
    expect(sourcingResultValid(command, { record: source, order })).toBe(false);
  });
  it("外部订单映射必须匹配原系统、编号和文件", () => {
    const body = { source_system: "人工核对ERP", external_order_number: "ERP-001", material_id: "original", evidence: "核对实际原件" };
    const command = { action: "order_map", path: `${sourcingPrefix}/orders/source/external-mapping`, body };
    const result = { record: source, summary, mapping: { id: "mapping", source_id: source.id, order_id: "stable-order", material_sha256: "original-sha", material_bytes: 91, ...body } };
    expect(sourcingResultValid(command, result)).toBe(true);
    expect(sourcingResultValid(command, { ...result, mapping: { ...result.mapping, external_order_number: "ERP-002" } })).toBe(false);
  });
});
describe("报价和订单保持业务口径", () => {
  it("完整精确金额、币种、税费、原件、有效期和条款分别展示", () => {
    const html = renderToStaticMarkup(createElement(QuoteCards, { quotes: [quote, { ...quote, id: "usd", currency: "USD", eligible: false, issues: ["币种与批准采购不同"] }], onOpen: () => {}, onSelect: () => {} }));
    for (const text of [quote.total_amount, quote.net_amount, "CNY", "USD", quote.valid_until, quote.delivery_date, quote.delivery_terms, quote.payment_terms, quote.tax_terms, "quotation-origin", "币种与批准采购不同"]) expect(html).toContain(text);
    expect(html).toContain("disabled");
  });
  it("改版保留旧版，变化明确待修订，不把本地发行当供应商接收", () => {
    const html = renderToStaticMarkup(createElement(ProcurementSourcingHistory, { facts: summary, onOpen: () => {}, disabled: false }));
    for (const text of ["原订单待修订", "第 1 版", "第 2 版", "历史保留", "当前版", order.order_number, "查看该版审批与原件"]) expect(html).toContain(text);
  });
  it("真实固定快照使用内容摘要，旧版条款与新版供应商依据分别保留", () => {
    const historical = { ...order, id: "old", revision: 1, supplier_name: undefined, comparison_snapshot: { quotes: [{ id: "quote", supplier_content: "actual-content-sha", values: { ...quote, payment_terms: "原版冻结付款条件", delivery_terms: "原版冻结交付条件" } }] } };
    const current = { ...order, supplier_name: "新版固定供应商名称", selection_reason: "新版明确比选依据", payment_terms: "新版付款条件" };
    const html = renderToStaticMarkup(createElement(ProcurementSourcingHistory, { facts: { ...summary, current_order: current, orders: [historical, current] }, onOpen: () => {}, disabled: false }));
    for (const text of ["原版冻结付款条件", "原版冻结交付条件", "新版固定供应商名称", "新版明确比选依据", "新版付款条件", "请查看本版批准来源"]) expect(html).toContain(text);
    expect(html).not.toContain("actual-content-sha");
  });
  it("外部号显示为人工核对映射，不冒充自动传输", () => {
    const html = renderToStaticMarkup(createElement(ProcurementSourcingHistory, { facts: { ...summary, mapping: { id: "map", order_id: order.order_id, source_system: "ERP", external_order_number: "EXTERNAL-003", evidence: "核对批准文件", material_id: "actual" } }, onOpen: () => {}, disabled: false }));
    expect(html).toContain("EXTERNAL-003"); expect(html).toContain("人工凭据核对"); expect(html).toContain("不表示系统已发送订单");
  });
  it("固定比选资料呈现条款，不输出长篇JSON或内部权限结构", () => {
    const record = { ...source, values: { comparison_snapshot: JSON.stringify({ quotes: [{ id: "quote", quote_access: { tenant_id: "hidden-tenant", owner_id: "hidden-owner" }, supplier_content: "supplier-frozen-hash", values: quote }], effective_purchase: { quantity: "8", state: "active", change_id: "hidden-change-id" }, funding_snapshot: { amount: "400", currency: "CNY", baseline_id: "hidden-baseline-id" }, comparable: false, comparison_notes: ["条件不同"], purchase_access: { tenant_id: "hidden-tenant", owner_id: "hidden-owner", schema_snapshot: [{ key: "sensitive" }] } }) } };
    const html = renderToStaticMarkup(createElement(ProcurementSourcingSourceValue, { record, field: "comparison_snapshot", members: [] }));
    expect(html).toContain("付款条件"); expect(html).toContain(quote.payment_terms); expect(html).not.toContain("hidden-owner"); expect(html).not.toContain("{&quot;quotes&quot;");
    for (const text of ["固定资金依据", "是否可直接比较", "比较条件差异", "固定报价条款", "有效"]) expect(html).toContain(text);
    for (const text of ["hidden-change-id", "hidden-baseline-id", "supplier-frozen-hash", "funding_snapshot", "supplier_content"]) expect(html).not.toContain(text);
  });
});
