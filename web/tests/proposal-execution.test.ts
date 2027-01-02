import { afterEach, beforeAll, describe, expect, it } from "vitest";
import { existsSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { RequestError } from "../src/enterprise/api";
import { createMappingReadGate } from "../src/enterprise/proposal-mapping-model";
import { PreparationReadinessNote, PreparedNodeTasksPanel, PreparedTaskResult } from "../src/enterprise/PreparedNodeTasksPanel";

let model: typeof import("../src/enterprise/proposal-execution-model");
beforeAll(async () => { if (existsSync(new URL("../src/enterprise/proposal-execution-model.ts", import.meta.url))) model = await import("../src/enterprise/proposal-execution-model"); });
afterEach(() => model?.clearPreparationCommands());
const identity = { owner: "tenant:owner", recordId: "record", recordVersion: 3, recordScope: "private", definitionId: "definition", definitionVersion: 2, nodeId: "draft", grantId: "grant", providerId: "provider" };
const tools = ["enterprise.supplier.source.preview", "enterprise.supplier.source.create", "enterprise.materials.attach", "enterprise.review.submit"];
const bindings = { supplier_ids: ["supplier"], purchase_ids: [], source_ids: [], scope_keys: [], unit_ids: [], unit_root_operations: [] };
const raw = { configuration_only: true, authority_ticket: false, mapping: { id: "mapping", version: 1, revision: 2, source_node_id: "draft", definition_id: "definition", definition_version: 2, definition_digest: "a".repeat(64), node_digest: "b".repeat(64), output_schema_digest: "c".repeat(64), mapping_digest: "d".repeat(64) }, input_record: { id: "record", version: 3, object_key: "purchase_request" }, grant: { id: "grant", version: 1, label: "明确授权" }, provider: { id: "provider", version: 1, label: "本地协议连接" }, target_operation: "registration", requires_descendants: true, tools: tools.map(name => ({ name, title: name, summary: "明确工具", required: true })), required_tools: tools, missing_tools: [], required_bindings: bindings, resources: { supplier_ids: [{ id: "supplier", label: "实际供应商", version: 2 }], purchase_ids: [], source_ids: [], scope_keys: [], unit_ids: [] }, review_definitions: [{ id: "manual", name: "真实纯人工流程", version: 1, digest: "e".repeat(64), reviewer_user_ids: ["owner"] }], next_review_cursor: null, gaps: ["dynamic_business_values_require_runtime_validation"], dynamic_resource_fields: ["/data/supplier_id"], requirements_complete: false, material_gap: { kind: "task_input", code: "runtime_material_validation" } };

describe("准备选项只读协议与显式委托", () => {
  it("不会把必要工具或资源默认当成选择，明确操作才能填入", () => {
    const options = model?.parsePreparationOptions(raw, identity, "mapping");
    const draft = model?.emptyPreparationDraft();
    expect(draft?.tool_names).toEqual([]); expect(draft?.resource_bindings.supplier_ids).toEqual([]);
    expect(draft?.allow_descendants).toBe(false); expect(draft?.include_operation).toBe(false);
    const explicit = model?.chooseRequiredPreparation(options!, draft!);
    expect(explicit?.tool_names).toEqual(tools); expect(explicit?.resource_bindings.supplier_ids).toEqual(["supplier"]);
    expect(explicit?.allow_descendants).toBe(false); expect(explicit?.review_definition_id).toBe("");
    expect(options?.requirements_complete).toBe(false);
  });
  it("options不是authority票据，跨记录/节点/授权版本与未知协议都拒绝", () => {
    expect(() => model.parsePreparationOptions({ ...raw, authority_ticket: true }, identity, "mapping")).toThrow();
    expect(() => model.parsePreparationOptions(raw, { ...identity, recordVersion: 4 }, "mapping")).toThrow();
    expect(() => model.parsePreparationOptions(raw, { ...identity, nodeId: "other" }, "mapping")).toThrow();
    expect(() => model.parsePreparationOptions(raw, { ...identity, grantId: "other" }, "mapping")).toThrow();
    expect(() => model.parsePreparationOptions({ ...raw, required_tools: tools.slice(1) }, identity, "mapping")).toThrow();
    expect(() => model.parsePreparationOptions({ ...raw, resources: { ...raw.resources, supplier_ids: [{ id: "supplier", version: true, label: "错误版次" }] } }, identity, "mapping")).toThrow();
  });
  it("未明确审核人流程、独立验证或完整资源时不能准备，不猜补权限", () => {
    const options = model?.parsePreparationOptions(raw, identity, "mapping");
    const draft = model?.chooseRequiredPreparation(options!, model.emptyPreparationDraft());
    expect(() => model.prepareCommand(identity, options!, draft!, "first-key")).toThrow();
    const ready = { ...draft!, allow_descendants: true, review_definition_id: "manual", reason: "本人明确固定所需范围" };
    const command = model?.prepareCommand(identity, options!, ready, "first-key");
    expect(JSON.parse(command!.body).delegation).toMatchObject({ source_scope: "private", supplier_operations: ["registration"], resource_bindings: bindings, allow_descendants: true });
    expect(JSON.parse(command!.body)).toMatchObject({ record_version: 3, idempotency_key: "first-key" });
    expect(() => model.prepareCommand(identity, options!, { ...ready, resource_bindings: { ...bindings, supplier_ids: ["unreadable"] } }, "other")).toThrow();
    expect(() => model.prepareCommand({ ...identity, recordVersion: 4 }, options!, ready, "other")).toThrow();
  });
  it("消费真实可空status/material kind，不把task_input上传后补或动态文字等同禁止准备", () => {
    const options = model.parsePreparationOptions({ ...raw, requirements_complete: true, dynamic_resource_fields: [], resources: { ...raw.resources, supplier_ids: [{ id: "supplier", version: 2, label: "实际供应商", status: null }] }, material_gap: { kind: null, code: "missing_material_binding" }, hidden: "PRIVATE" }, identity, "mapping");
    expect(options.material_gap?.kind).toBeNull(); expect(options.requirements_complete).toBe(true); expect(options).not.toHaveProperty("hidden");
    const draft = { ...model.chooseRequiredPreparation(options, model.emptyPreparationDraft()), allow_descendants: true, review_definition_id: "manual", reason: "明确知道材料另需办理" };
    expect(model.preparationErrors(identity, options, draft)).toEqual([]);
    expect(model.preparationErrors(identity, { ...options, material_gap: { kind: "task_input", code: "task_input_upload_after_prepare" } }, draft)).toEqual([]);
    expect(model.preparationErrors(identity, { ...options, material_gap: { kind: "task_input", code: "fixed_material_outside_new_task" } }, draft)).toContain("固定原件属于其他任务，请先修订材料映射。");
  });
  it("显式候选用重复规范query发送，不靠名称猜ID，不允许通配或超过20项", () => {
    const query = model.preparationOptionsQuery(identity, "mapping", { ...bindings, supplier_ids: ["actual/a", "actual-b"] });
    const params = new URL(query, "https://fixture.invalid").searchParams;
    expect(params.getAll("supplier_id")).toEqual(["actual/a", "actual-b"]); expect(params.get("source_scope")).toBe("private"); expect(params.get("record_version")).toBe("3");
    expect(() => model.preparationOptionsQuery(identity, "mapping", { ...bindings, supplier_ids: ["*"] })).toThrow();
    expect(() => model.preparationOptionsQuery(identity, "mapping", { ...bindings, supplier_ids: Array.from({ length: 21 }, (_, n) => `supplier-${n}`) })).toThrow();
  });
});

describe("未知准备请求的原body与身份/上下文隔离", () => {
  const command = () => { const options = model.parsePreparationOptions(raw, identity, "mapping"); return model.prepareCommand(identity, options, { ...model.chooseRequiredPreparation(options, model.emptyPreparationDraft()), allow_descendants: true, review_definition_id: "manual", reason: "本人明确准备" }, "original-key"); };
  it("同node未核对前不能造新key，换记录版本也不会解除该锁", () => {
    const original = command(); model.savePreparationCommand(original);
    expect(model.pendingPreparation(identity)).toEqual(original);
    expect(model.pendingPreparation({ ...identity, recordVersion: 4 })?.body).toBe(original.body);
    expect(() => model.savePreparationCommand({ ...original, body: original.body.replace("original-key", "new-key") })).toThrow();
    expect(model.pendingPreparation({ ...identity, owner: "tenant:other" })).toBeNull();
  });
  it("原响应只可写回同一owner/记录/模板/节点/授权/模型输入，清选项不丢原body", () => {
    const original = command(); model.savePreparationCommand(original);
    expect(model.preparationMatches(original, identity)).toBe(true);
    for (const changed of [{ owner: "tenant:other" }, { recordId: "other" }, { recordVersion: 4 }, { definitionVersion: 3 }, { grantId: "other" }, { providerId: "other" }, { nodeId: "other" }]) expect(model.preparationMatches(original, { ...identity, ...changed })).toBe(false);
    expect(model.pendingPreparation(identity)?.body).toBe(original.body);
    model.clearPreparationCommand(original); expect(model.pendingPreparation(identity)).toBeNull();
  });
  it("首个403即时清读面、使慢旧200失效，原准备body/key仍逐字保留", async () => {
    const original = command(); model.savePreparationCommand(original);
    let view: string | null = "旧敏感映射", resolve!: (value: string) => void;
    const reads = createMappingReadGate(() => { view = null; });
    const ticket = reads.begin("prepare-options:draft");
    const slow = reads.watch(ticket, new Promise<string>(done => { resolve = done; })).then(value => { if (ticket.isCurrent()) view = value; });
    await expect(reads.watch(ticket, Promise.reject(new RequestError("实际权限已撤回", 403)))).rejects.toThrow();
    expect(view).toBeNull(); expect(ticket.isCurrent()).toBe(false);
    resolve("迟到旧200正文"); await slow;
    expect(view).toBeNull(); expect(model.pendingPreparation(identity)?.body).toBe(original.body);
    expect(JSON.parse(model.pendingPreparation(identity)!.body).idempotency_key).toBe("original-key");
  });
  it("同一node新的读取票据使旧映射/候选读失效，不能靠慢读恢复已清选择", () => {
    const reads = createMappingReadGate(() => {});
    const old = reads.begin("prepare-task:draft");
    reads.begin("prepare-task:draft");
    expect(old.isCurrent()).toBe(false); expect(old.signal.aborted).toBe(true);
  });
});

describe("真实准备结果的typed边界与只读呈现", () => {
  const command = { identity, mappingId: "mapping" };
  const result = { prepared: true, adopted: false, runnable: false, task: { id: "actual-paused-task", version: 2, status: "paused", scope: "private", enterprise_proposal_state: "prepared", enterprise_proposal_prepare_protocol: "enterprise_proposal_preparation_v1", grant_id: "grant", provider_id: "provider", goal: "PRIVATE-GOAL", output_schema: { secret: "PRIVATE-SCHEMA" } }, plan: { protocol: "enterprise_proposal_plan_v1", mapping_id: "mapping", mapping_revision: 2, record_id: "record", record_version: 3, definition_id: "definition", definition_version: 2, source_node_id: "draft" } };
  it("只把真实暂停且未采用结果作为请求采用候选，不带回目标/schema或原键", () => {
    const row = model.parsePreparedResult(result, command);
    expect(row.usable).toBe(true); expect(row.id).toBe("actual-paused-task"); expect(row).not.toHaveProperty("goal");
    const html = renderToStaticMarkup(createElement(PreparedTaskResult, { result: row }));
    expect(html).toContain("actual-paused-task"); expect(html).toContain("尚未采用"); expect(html).not.toContain("PRIVATE-GOAL"); expect(html).not.toContain("PRIVATE-SCHEMA");
    expect(model.parsePreparedResult({ ...result, adopted: true }, command).usable).toBe(false);
    expect(model.parsePreparedResult({ ...result, task: { ...result.task, status: "running", enterprise_proposal_state: "modeling" } }, command).usable).toBe(false);
  });
  it("实际结果不能跨record版本/node/provider/私有协议混用", () => {
    expect(() => model.parsePreparedResult({ ...result, plan: { ...result.plan, record_version: 4 } }, command)).toThrow();
    expect(() => model.parsePreparedResult({ ...result, plan: { ...result.plan, source_node_id: "other" } }, command)).toThrow();
    expect(() => model.parsePreparedResult({ ...result, task: { ...result.task, provider_id: "other" } }, command)).toThrow();
    expect(() => model.parsePreparedResult({ ...result, task: { ...result.task, scope: "team" } }, command)).toThrow();
    expect(() => model.parsePreparedResult({ ...result, task: { ...result.task, enterprise_proposal_prepare_protocol: undefined } }, command)).toThrow();
  });
  it("准备列表只收真实metadata、不信任自带plan/spec/总量，错误cursor或跨node拒绝", () => {
    const item = { id: "actual-paused-task", title: "真实任务", version: 2, status: "paused", grant_id: "grant", provider_id: "provider", source_node_id: "draft", mapping_id: "mapping", mapping_revision: 2, adopted: false, runnable: false, proposal_state: "prepared", plan: { secret: "PRIVATE" } };
    const page = { configuration_only: true, authority_ticket: false, items: [item], next_cursor: null, has_more: false, total: 999999 };
    const parsed = model.parsePreparedTaskPage(page, identity);
    expect(parsed.items[0].usable).toBe(true); expect(parsed.items[0]).not.toHaveProperty("plan"); expect(parsed).not.toHaveProperty("total");
    expect(() => model.parsePreparedTaskPage({ ...page, items: [{ ...item, source_node_id: "other" }] }, identity)).toThrow();
    expect(() => model.parsePreparedTaskPage({ ...page, has_more: true }, identity)).toThrow();
    expect(new URL(model.preparedTasksQuery(identity, "actual-after"), "https://fixture.invalid").searchParams.get("after_id")).toBe("actual-after");
  });
  it("选择器只采用真实AI节点和有安全业务名的可读catalog，不泄漏额外私有内容", () => {
    expect(model.preparationNodes([{ id: "draft", title: "整理资料", type: "ai", mode: "colony", goal: "PRIVATE" }, { id: "approve", type: "approval" }])).toEqual([{ id: "draft", title: "整理资料", mode: "colony" }]);
    const catalog = model.parsePreparationCatalog({ suppliers: [{ id: "supplier", version: 1, title: "实际供应商", account_number: "PRIVATE" }], purchases: [], organizations: [], policies: [{ id: "policy", scope_key: "hidden-scope-hash", version: 2, region: "甲地", current: true, contacts: "PRIVATE" }] });
    expect(catalog.supplier_ids).toEqual([{ id: "supplier", version: 1, label: "实际供应商" }]); expect(catalog.scope_keys[0].label).toBe("甲地"); expect(JSON.stringify(catalog)).not.toContain("PRIVATE");
  });
  it("SSR只渲染明确准备入口，没有嵌套form、自动请求或模型/授权编辑器", () => {
    const html = renderToStaticMarkup(createElement(PreparedNodeTasksPanel, { owner: identity.owner, record: { id: "record", version: 3, scope: "private", title: "当前业务" }, definition: { id: "definition", version: 2, nodes: [{ id: "draft", type: "ai", title: "整理当前资料", goal: "PRIVATE-GOAL", output_schema: { hidden: "PRIVATE-SCHEMA" } }, { id: "manual", type: "approval", title: "不应出现的人工节点" }] }, grantId: "grant", providerId: "provider", onChange: () => { throw new Error("SSR不得准备或采用"); } }));
    expect(html).toContain("整理当前资料"); expect(html).toContain("暂停"); expect(html).not.toContain("<form"); expect(html).not.toContain("PRIVATE-GOAL"); expect(html).not.toContain("PRIVATE-SCHEMA"); expect(html).not.toContain("不应出现的人工节点");
  });
});

describe("父流程只接真实ID与独立准备状态门", () => {
  it("选择映射但未成功准备/核对不能静默退回普通AI，明确清空意图才可恢复", () => {
    expect(model.preparationNodeState(false, false, "mapping", false, "")).toEqual({ busy: false, pending: false, incomplete: true });
    expect(model.preparationNodeState(false, false, "", true, "").incomplete).toBe(true);
    expect(model.preparationNodeState(false, false, "mapping", false, "actual-task").incomplete).toBe(false);
    expect(model.preparationNodeState(false, false, "", false, "").incomplete).toBe(false);
  });
  it("未知或发送中独立阻止发起，失权清正文也不自动取消已有准备意图", () => {
    const idle = { busy: false, pending: false, incomplete: false };
    expect(model.aggregatePreparationState([idle, { ...idle, busy: true, pending: true }])).toEqual({ busy: true, pending: true, incomplete: false });
    expect(model.aggregatePreparationState([idle], true)).toEqual({ busy: false, pending: false, incomplete: true });
  });
});

describe("准备完整性与材料时点分开说明", () => {
  it("静态字段没有正式根也不完整，不能一概说动态引用或已获授权", () => {
    const html = renderToStaticMarkup(createElement(PreparationReadinessNote, { options: { requirements_complete: false, dynamic_resource_fields: [], material_gap: { kind: null, code: "missing_material_binding" } } }));
    expect(html).toContain("正式资源根尚不完整"); expect(html).not.toContain("包含动态业务引用"); expect(html).toContain("不证明实际材料已存在");
  });
  it("独立区分准备后同Root上传、旧Root固定材料与工作区生成物", () => {
    const note = (code: string) => renderToStaticMarkup(createElement(PreparationReadinessNote, { options: { requirements_complete: true, dynamic_resource_fields: [], material_gap: { kind: "task_input", code } } }));
    expect(note("task_input_upload_after_prepare")).toContain("可先准备");
    expect(note("fixed_material_outside_new_task")).toContain("不能用于新任务");
    expect(note("generated_material_requires_verified_output")).toContain("不代表官方证明");
  });
});

describe("节点选择键和业务范围名称", () => {
  it("普通对象继承键不会被当成任务，也不会吞掉同名真实节点选择", () => {
    const empty = model.emptyPreparedTaskSelection(); expect(empty.constructor).toBeUndefined();
    const selected = model.updatePreparedTaskSelection(empty, "constructor", "actual-task");
    const both = model.updatePreparedTaskSelection(selected, "__proto__", "other-actual-task");
    expect(Object.keys(empty)).toEqual([]); expect(JSON.parse(JSON.stringify(both))).toEqual(JSON.parse('{"constructor":"actual-task","__proto__":"other-actual-task"}'));
    expect(Object.keys(model.updatePreparedTaskSelection(both, "constructor", ""))).toEqual(["__proto__"]);
  });
  it("只给options已核准的同id范围补当前可读名称，不加入catalog其它资源或显示hash", () => {
    const rows = model.labelledPreparationResources([{ id: "hidden-scope-A", version: 1, label: "正式业务范围" }], [{ id: "hidden-scope-A", version: 1, label: "甲组织 · 设备 · 甲地" }, { id: "hidden-scope-B", version: 1, label: "未选范围" }]);
    expect(rows).toEqual([{ id: "hidden-scope-A", version: 1, label: "甲组织 · 设备 · 甲地" }]);
    expect(rows[0].label).not.toContain("hidden-scope");
    for (const label of ["甲组织 · 设备 · 甲地 · 实际买方", "历史业务范围（标签依据受限）"]) expect(model.labelledPreparationResources([{ id: "scope", version: 1, label }], [{ id: "scope", version: 1, label: "当前catalog简名" }])[0].label).toBe(label);
  });
});

// Pinned actual authenticated synthetic HTTP consumer fixtures.
const actualDtoCases = [{"database":"sqlite","identity":{"owner":"17f3c989784f428d8dd80984be14a75a","recordId":"f9a65debeafc16b8e6ad2cd5a4def346eff39c38c09a6390ee7aee139c766d7c","recordVersion":4,"recordScope":"private","recordOwnerId":"17f3c989784f428d8dd80984be14a75a","definitionId":"a89fae4519e6401490297b4df4609499","definitionVersion":1,"nodeId":"draft","grantId":"5a9beb5d8c524dad8162d0205efd97e7","providerId":"8b9bb8b6934c4f6cbfa5b2f2b806f819"},"mappingId":"9d3260e3f3627f70a4956700988f26f8ebe8a1b0ca4e117ed6070da6105db016","options":{"configuration_only":true,"authority_ticket":false,"source_scope":"private","mapping":{"id":"9d3260e3f3627f70a4956700988f26f8ebe8a1b0ca4e117ed6070da6105db016","version":1,"revision":1,"source_node_id":"draft","definition_id":"a89fae4519e6401490297b4df4609499","definition_version":1,"definition_digest":"6e2c32e0db49063fb3f60843b7d21f17c16ed97d34dd328193cb05e742552111","node_digest":"38a1468a5bf009c588332bfbbf9a673f18bc06f69f645fb9018f1a57b5c5a6bd","output_schema_digest":"ead523e26f9498c728351806dbad5c6e303d5761fafd127466635cef0692f1e4","mapping_digest":"3fc2460b0ad3806d58f17b83912d298aa0eebc3dbac0e19e7c989c6ff5815cb2"},"input_record":{"id":"f9a65debeafc16b8e6ad2cd5a4def346eff39c38c09a6390ee7aee139c766d7c","version":4,"object_key":"supplier"},"grant":{"id":"5a9beb5d8c524dad8162d0205efd97e7","version":1,"label":"本人显式企业提案授权"},"provider":{"id":"8b9bb8b6934c4f6cbfa5b2f2b806f819","version":1,"label":"不可实际调用的准备模型"},"target_operation":"registration","requires_descendants":true,"tools":[{"name":"enterprise.supplier.options","title":"查看供应商业务选项","summary":"只显示当前任务委托范围内的可读主档、采购和治理选项。","required":false},{"name":"enterprise.supplier.source.preview","title":"预览供应商治理提案","summary":"按正式业务契约预览提案，不创建来源或登记事实。","required":true},{"name":"enterprise.supplier.source.create","title":"创建供应商治理提案","summary":"按可持续引用的intent_id创建提案；相同意图使用相同原请求，不表示已经生效。","required":true},{"name":"enterprise.materials.attach","title":"关联任务材料到业务提案","summary":"校验本任务真实材料或生成文件，再关联到未提交提案；生成说明不冒充官方证明。","required":true},{"name":"enterprise.review.submit","title":"提交指定人工审批","summary":"提交委托中固定的人工审批定义；等待审核时停止重复提交，工具不能代替审核人批准。","required":true}],"required_tools":["enterprise.materials.attach","enterprise.review.submit","enterprise.supplier.source.create","enterprise.supplier.source.preview"],"missing_tools":[],"required_bindings":{"supplier_ids":["f9a65debeafc16b8e6ad2cd5a4def346eff39c38c09a6390ee7aee139c766d7c"],"purchase_ids":[],"source_ids":[],"scope_keys":[],"unit_ids":[],"unit_root_operations":[]},"resources":{"supplier_ids":[{"id":"f9a65debeafc16b8e6ad2cd5a4def346eff39c38c09a6390ee7aee139c766d7c","label":"本人私有的实际准备输入","version":4,"status":"approved"}],"purchase_ids":[],"source_ids":[],"scope_keys":[],"unit_ids":[]},"requirements_complete":true,"dynamic_resource_fields":[],"review_definitions":[{"id":"dccbcaa7ad09423a8fd480bf30333255","name":"实际固定本人全部批准","version":1,"digest":"730020147e7d3133a8717e022369ec6989b135ec87ba18b9a74588738459e639","reviewer_user_ids":["17f3c989784f428d8dd80984be14a75a"]}],"next_review_cursor":null,"gaps":["missing_material_binding"],"material_gap":{"kind":null,"code":"missing_material_binding"}},"prepared_page":{"configuration_only":true,"authority_ticket":false,"items":[{"id":"6efe13856cc36ff78080db538e40d9bcca5ae3b497cd35a176493d61cf628281","title":"本人私有的实际准备输入 · draft","version":2,"status":"paused","grant_id":"347aa1b2d33b476087afbe2e11c4dccc","provider_id":"2f8961c339e04e978d52ddd5c3a44f20","source_node_id":"draft","mapping_id":"fb4b806a72c501b0e4a12c21f1a4ac6b0d4773cd080c434c48ca209a04af0b66","mapping_revision":1,"adopted":false,"runnable":false,"proposal_state":"prepared"},{"id":"9c49dfa5a51098589fbf7096d032761b8fead1277da232bc6b7201e625d8a071","title":"本人私有的实际准备输入 · draft","version":2,"status":"paused","grant_id":"347aa1b2d33b476087afbe2e11c4dccc","provider_id":"2f8961c339e04e978d52ddd5c3a44f20","source_node_id":"draft","mapping_id":"fb4b806a72c501b0e4a12c21f1a4ac6b0d4773cd080c434c48ca209a04af0b66","mapping_revision":1,"adopted":false,"runnable":false,"proposal_state":"prepared"},{"id":"9e78b8afb2eac739ba27abb966a2dab4bea515031dd185f61d52a4a09fb0d168","title":"本人私有的实际准备输入 · draft","version":2,"status":"paused","grant_id":"347aa1b2d33b476087afbe2e11c4dccc","provider_id":"2f8961c339e04e978d52ddd5c3a44f20","source_node_id":"draft","mapping_id":"fb4b806a72c501b0e4a12c21f1a4ac6b0d4773cd080c434c48ca209a04af0b66","mapping_revision":1,"adopted":false,"runnable":false,"proposal_state":"prepared"}],"next_cursor":null,"has_more":false},"prepared_detail":{"prepared":true,"adopted":false,"runnable":false,"task":{"id":"6efe13856cc36ff78080db538e40d9bcca5ae3b497cd35a176493d61cf628281","version":2,"status":"paused","scope":"private","owner_id":"d764d0ee042b4e2f966c217056626929","enterprise_proposal_prepare_protocol":"enterprise_proposal_preparation_v1","enterprise_proposal_state":"prepared","grant_id":"347aa1b2d33b476087afbe2e11c4dccc","provider_id":"2f8961c339e04e978d52ddd5c3a44f20"},"plan":{"protocol":"enterprise_proposal_plan_v1","mapping_id":"fb4b806a72c501b0e4a12c21f1a4ac6b0d4773cd080c434c48ca209a04af0b66","mapping_revision":1,"record_id":"8b5d1a2f060931adc3027847f98545617e5d2cce4564803f3e3367989d3455a2","record_version":4,"definition_id":"7fe8d21f4f8b44aea25b929ef1d69936","definition_version":1,"source_node_id":"draft"}},"preparedIdentity":{"owner":"d764d0ee042b4e2f966c217056626929","recordId":"8b5d1a2f060931adc3027847f98545617e5d2cce4564803f3e3367989d3455a2","recordVersion":4,"recordScope":"private","recordOwnerId":"d764d0ee042b4e2f966c217056626929","definitionId":"7fe8d21f4f8b44aea25b929ef1d69936","definitionVersion":1,"nodeId":"draft","grantId":"347aa1b2d33b476087afbe2e11c4dccc","providerId":"2f8961c339e04e978d52ddd5c3a44f20"},"preparedMappingId":"fb4b806a72c501b0e4a12c21f1a4ac6b0d4773cd080c434c48ca209a04af0b66"},{"database":"postgres","identity":{"owner":"61ad592f412548b88a4e25640ee0ca44","recordId":"5f3b8704947c6c5f896de53e21dd7ac54e2923cab7f3a3872032b1d6d8fe40fd","recordVersion":4,"recordScope":"private","recordOwnerId":"61ad592f412548b88a4e25640ee0ca44","definitionId":"d6ec908781764d8a99e55c34ce99e0fa","definitionVersion":1,"nodeId":"draft","grantId":"eb0900ce4ca2464d9df551ccfe0f5660","providerId":"a51b4977a082475fad36608ccdbdb213"},"mappingId":"cb59de88525a70d92242b27d53245237fcfdf037e2e16999bf81825b272fdd66","options":{"configuration_only":true,"authority_ticket":false,"source_scope":"private","mapping":{"id":"cb59de88525a70d92242b27d53245237fcfdf037e2e16999bf81825b272fdd66","version":1,"revision":1,"source_node_id":"draft","definition_id":"d6ec908781764d8a99e55c34ce99e0fa","definition_version":1,"definition_digest":"8aeaaa46da215338ddde3b94361d01d12f779e9fdaa1103cdb4129ae34b61699","node_digest":"38a1468a5bf009c588332bfbbf9a673f18bc06f69f645fb9018f1a57b5c5a6bd","output_schema_digest":"ead523e26f9498c728351806dbad5c6e303d5761fafd127466635cef0692f1e4","mapping_digest":"73fada908c87d9af6d7ebb585ce9252ce9d281ea27ebdbaaa2435e8531a3fbc9"},"input_record":{"id":"5f3b8704947c6c5f896de53e21dd7ac54e2923cab7f3a3872032b1d6d8fe40fd","version":4,"object_key":"supplier"},"grant":{"id":"eb0900ce4ca2464d9df551ccfe0f5660","version":1,"label":"本人显式企业提案授权"},"provider":{"id":"a51b4977a082475fad36608ccdbdb213","version":1,"label":"不可实际调用的准备模型"},"target_operation":"registration","requires_descendants":true,"tools":[{"name":"enterprise.supplier.options","title":"查看供应商业务选项","summary":"只显示当前任务委托范围内的可读主档、采购和治理选项。","required":false},{"name":"enterprise.supplier.source.preview","title":"预览供应商治理提案","summary":"按正式业务契约预览提案，不创建来源或登记事实。","required":true},{"name":"enterprise.supplier.source.create","title":"创建供应商治理提案","summary":"按可持续引用的intent_id创建提案；相同意图使用相同原请求，不表示已经生效。","required":true},{"name":"enterprise.materials.attach","title":"关联任务材料到业务提案","summary":"校验本任务真实材料或生成文件，再关联到未提交提案；生成说明不冒充官方证明。","required":true},{"name":"enterprise.review.submit","title":"提交指定人工审批","summary":"提交委托中固定的人工审批定义；等待审核时停止重复提交，工具不能代替审核人批准。","required":true}],"required_tools":["enterprise.materials.attach","enterprise.review.submit","enterprise.supplier.source.create","enterprise.supplier.source.preview"],"missing_tools":[],"required_bindings":{"supplier_ids":["5f3b8704947c6c5f896de53e21dd7ac54e2923cab7f3a3872032b1d6d8fe40fd"],"purchase_ids":[],"source_ids":[],"scope_keys":[],"unit_ids":[],"unit_root_operations":[]},"resources":{"supplier_ids":[{"id":"5f3b8704947c6c5f896de53e21dd7ac54e2923cab7f3a3872032b1d6d8fe40fd","label":"本人私有的实际准备输入","version":4,"status":"approved"}],"purchase_ids":[],"source_ids":[],"scope_keys":[],"unit_ids":[]},"requirements_complete":true,"dynamic_resource_fields":[],"review_definitions":[{"id":"27cc117748894c76bcaaf87826b43492","name":"实际固定本人全部批准","version":1,"digest":"b190d2af15dac6221befc69c165547a9b52a53a77b00846c42d4b088586e8378","reviewer_user_ids":["61ad592f412548b88a4e25640ee0ca44"]}],"next_review_cursor":null,"gaps":["missing_material_binding"],"material_gap":{"kind":null,"code":"missing_material_binding"}},"prepared_page":{"configuration_only":true,"authority_ticket":false,"items":[{"id":"84a11230cb8c7650e1633294093f777e71ef175d19bce42521482fb69bb53d49","title":"本人私有的实际准备输入 · draft","version":2,"status":"paused","grant_id":"449f9c0e66594014b58cd347989b5980","provider_id":"76746f41c9214640ba657f4c6e510491","source_node_id":"draft","mapping_id":"9aa947da3e2d64bf39c487b1d37618c5ae3a1fbeaa35a36891c0e12dbfcc76f7","mapping_revision":1,"adopted":false,"runnable":false,"proposal_state":"prepared"},{"id":"8ec44582269214d15a6de80f52cb7c8cdb62e4d7782546badad3177b3242a739","title":"本人私有的实际准备输入 · draft","version":2,"status":"paused","grant_id":"449f9c0e66594014b58cd347989b5980","provider_id":"76746f41c9214640ba657f4c6e510491","source_node_id":"draft","mapping_id":"9aa947da3e2d64bf39c487b1d37618c5ae3a1fbeaa35a36891c0e12dbfcc76f7","mapping_revision":1,"adopted":false,"runnable":false,"proposal_state":"prepared"},{"id":"c11d5f60025a8d43da19035f9d2fa27d2685eae41d9495e554552ff7b60dffb0","title":"本人私有的实际准备输入 · draft","version":2,"status":"paused","grant_id":"449f9c0e66594014b58cd347989b5980","provider_id":"76746f41c9214640ba657f4c6e510491","source_node_id":"draft","mapping_id":"9aa947da3e2d64bf39c487b1d37618c5ae3a1fbeaa35a36891c0e12dbfcc76f7","mapping_revision":1,"adopted":false,"runnable":false,"proposal_state":"prepared"}],"next_cursor":null,"has_more":false},"prepared_detail":{"prepared":true,"adopted":false,"runnable":false,"task":{"id":"84a11230cb8c7650e1633294093f777e71ef175d19bce42521482fb69bb53d49","version":2,"status":"paused","scope":"private","owner_id":"df7fe9b72bf24982825fa3cf433ccb59","enterprise_proposal_prepare_protocol":"enterprise_proposal_preparation_v1","enterprise_proposal_state":"prepared","grant_id":"449f9c0e66594014b58cd347989b5980","provider_id":"76746f41c9214640ba657f4c6e510491"},"plan":{"protocol":"enterprise_proposal_plan_v1","mapping_id":"9aa947da3e2d64bf39c487b1d37618c5ae3a1fbeaa35a36891c0e12dbfcc76f7","mapping_revision":1,"record_id":"3f6fef969212e47c4f136b823c566b11e64da45ad3fefa8a51959e786611bec2","record_version":4,"definition_id":"0e0fe139ae3e45d4844f05df60e21803","definition_version":1,"source_node_id":"draft"}},"preparedIdentity":{"owner":"df7fe9b72bf24982825fa3cf433ccb59","recordId":"3f6fef969212e47c4f136b823c566b11e64da45ad3fefa8a51959e786611bec2","recordVersion":4,"recordScope":"private","recordOwnerId":"df7fe9b72bf24982825fa3cf433ccb59","definitionId":"0e0fe139ae3e45d4844f05df60e21803","definitionVersion":1,"nodeId":"draft","grantId":"449f9c0e66594014b58cd347989b5980","providerId":"76746f41c9214640ba657f4c6e510491"},"preparedMappingId":"9aa947da3e2d64bf39c487b1d37618c5ae3a1fbeaa35a36891c0e12dbfcc76f7"}];

describe("固定双库实际HTTP DTO消费者（不重复声明UI发过HTTP）", () => {
  it.each(actualDtoCases)("$database真实选项/列表/详情可由typed parser消费", fixture => {
    const options = model.parsePreparationOptions(fixture.options, fixture.identity, fixture.mappingId);
    expect(options.authority_ticket).toBe(false);
    expect(options.input_record.version).toBe(fixture.identity.recordVersion);
    const page = model.parsePreparedTaskPage(fixture.prepared_page, fixture.preparedIdentity);
    expect(page.items).toHaveLength(fixture.prepared_page.items.length);
    const detail = model.parsePreparedResult(fixture.prepared_detail, { identity: fixture.preparedIdentity, mappingId: fixture.preparedMappingId });
    expect(page.items.some(row => row.id === detail.id)).toBe(true);
    expect(detail.usable).toBe(true);
  });
});
