import { afterEach, beforeAll, describe, expect, it } from "vitest";
import { existsSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { RequestError } from "../src/enterprise/api";
import { supplierOperations } from "../src/enterprise/supplier-governance-types";
import { clearBridgeCommand, independentStop, pendingBridgeCommands, saveBridgeCommand } from "../src/enterprise/tool-bridge-model";

let model: typeof import("../src/enterprise/proposal-mapping-model");
beforeAll(async () => { if (existsSync(new URL("../src/enterprise/proposal-mapping-model.ts", import.meta.url))) model = await import("../src/enterprise/proposal-mapping-model"); });
afterEach(() => clearBridgeCommand());
const sha = "a".repeat(64);
const template = { definition_id: "definition-a", definition_version: 3, definition_digest: sha, source_node_id: "draft", node_digest: sha, output_schema_digest: sha, output_schema: { type: "object", properties: { legal: { type: "string" }, "a/b~c": { type: "string" } } }, configuration_only: true };
const metadata = { id: "mapping-a", version: 1, family_id: "family-a", previous_id: null, revision: 1, revoked: false, revoked_at: null, can_read: false, configuration_only: true };
const spec = { source_node_id: "draft", expected_output_schema_digest: sha, target_adapter: "supplier_governance_v1", target_operation: "registration", field_map: [{ output_json_pointer: "/legal", target_dto_field: "/data/legal_name", conversion_id: "identity" }], fixed_fields: { "/reason": "内部声明", "/data/responsible_user_id": "real-owner" }, material_output_binding: null };
const detail = { ...metadata, can_read: true, definition_id: "definition-a", definition_version: 3, source_node_id: "draft", mapping_digest: sha, definition_digest: sha, node_digest: sha, output_schema_digest: sha, current_template_matches: true, spec, definition_snapshot: { name: "实际模板" }, reason: "本人明确配置" };

describe("真实配置协议与只读快照", () => {
  it("200失权只留下控制元数据，旧spec与任意额外快照不能进入视图", () => {
    const row = model?.parseMappingDetail({ ...detail, can_read: false, hidden: "PRIVATE" });
    expect(row).toEqual(metadata);
  });
  it("列表只采用摘要，不把服务多返的spec/原因转成详情", () => {
    const page = model?.parseMappingPage({ items: [detail], next_cursor: "next-page" });
    expect(page?.next_cursor).toBe("next-page");
    expect(page?.items[0]).not.toHaveProperty("spec");
    expect(page?.items[0]).not.toHaveProperty("reason");
    expect(page?.items[0].target_operation).toBe("registration");
  });
  it("模板候选仅采用实际AI节点，摘要必须来自当前template接口", () => {
    const defs = model?.parseDefinitions([{ id: "definition-a", name: "实际模板", version: 3, nodes: [{ id: "draft", type: "ai", goal: "整理资料", output_schema: {} }, { id: "approve", type: "approval" }] }]);
    expect(defs?.[0].nodes.map(node => node.id)).toEqual(["draft"]);
    expect(model?.parseTemplate(template)?.output_schema_digest).toBe(sha);
    expect(() => model.parseTemplate({ ...template, output_schema_digest: "self-reported" })).toThrow();
  });
});

describe("十五种明确映射与完整目标边界", () => {
  it.each(Object.keys(supplierOperations))("%s提供实际DTO字段，永不提供整包/审核人/执行元数据目标", operation => {
    const fields = model?.mappingTargets(operation as keyof typeof supplierOperations, true);
    expect(fields?.length).toBeGreaterThan(3);
    for (const field of fields ?? []) expect(field).not.toMatch(/reviewer_user_ids|idempotency|tenant|actor|\/data$|\/data\/operation$|responsible_user_id|handling_owner_id|visibility/);
  });
  it("支持附条件限额子字段和规范转义，不把limits操作误当顶层命令", () => {
    expect(model?.validTarget("/data/limits/0/operation", "admission", true)).toBe(true);
    expect(model?.validTarget("/data/limits/99/maximum_amount", "admission", true)).toBe(true);
    expect(model?.validTarget("/data/limits/100/maximum_amount", "admission", true)).toBe(false);
    expect(model?.validTarget("/data/legal_name/field", "registration", true)).toBe(false);
    expect(model?.outputPointers(template.output_schema)).toContain("/a~1b~0c");
  });
  it.each(["/data", "/data/operation", "/data/reviewer_user_ids/0", "/scope", "/idempotency_key", "/execution_origin", "/data/responsible_user_id"])("拒绝动态目标%s", path => {
    expect(model?.validTarget(path, "registration", true)).toBe(false);
  });
  it("固定负责人须明确输入；父子覆盖和坏Pointer不能发给父级", () => {
    const draft = model?.emptyMappingDraft();
    expect(draft).toBeDefined();
    if (!draft) return;
    draft.definitionId = "definition-a"; draft.nodeId = "draft"; draft.reason = "本人配置";
    draft.fixedFields = JSON.stringify({ "/data/responsible_user_id": "real-owner" });
    expect(model.validateMappingDraft(draft).length).toBe(0);
    draft.fields = [{ output_json_pointer: "/wrong~2", target_dto_field: "/data/legal_name", conversion_id: "identity" }];
    expect(model.validateMappingDraft(draft).length).toBeGreaterThan(0);
    draft.operation = "admission"; draft.fields = [{ output_json_pointer: "/limits", target_dto_field: "/data/limits/0/maximum_amount", conversion_id: "decimal_string" }];
    draft.fixedFields = '{"/data/limits": []}';
    expect(model.validateMappingDraft(draft).join(" ")).toContain("重叠");
  });
  it("高级固定JSON拒绝非对象、不安全数字、整包和审核人；不回显输入内容", () => {
    for (const value of ['[]', '{"/reason":1e400}', '{"/version":9007199254740993}', '{"/data":{"PRIVATE":"secret"}}', '{"/data/reviewer_user_ids":["PRIVATE"]}']) {
      const draft = model?.emptyMappingDraft(); expect(draft).toBeDefined(); if (!draft) continue;
      draft.definitionId = "definition-a"; draft.nodeId = "draft"; draft.reason = "本人配置"; draft.fixedFields = value;
      const errors = model.validateMappingDraft(draft);
      expect(errors.length).toBeGreaterThan(0); expect(errors.join(" ")).not.toContain("PRIVATE");
    }
  });
});

describe("版本、独立材料与精确原请求", () => {
  it("后台事件重新核验以真实版本为准，同版草稿无需被清空；模板/head/revoke变化必须失效", () => {
    const previous = model.parseMappingDetail(detail), current = model.parseMappingDetail(JSON.parse(JSON.stringify(detail))), currentTemplate = model.parseTemplate(template);
    expect(model.mappingInputsChanged(previous, current, currentTemplate, { ...currentTemplate }, metadata.id)).toBe(false);
    expect(model.mappingInputsChanged(previous, { ...current, version: 2, revoked: true }, currentTemplate, currentTemplate, metadata.id)).toBe(true);
    expect(model.mappingInputsChanged(previous, current, currentTemplate, currentTemplate, "new-head")).toBe(true);
    expect(model.mappingInputsChanged(previous, current, currentTemplate, { ...currentTemplate, definition_version: 4 }, metadata.id)).toBe(true);
    expect(model.mappingInputsChanged(null, null, currentTemplate, { ...currentTemplate, output_schema_digest: "b".repeat(64) })).toBe(true);
  });
  it("真实template摘要和CAS进入同一原body，原发布key不受后续编辑影响", () => {
    const draft = model?.emptyMappingDraft(); expect(draft).toBeDefined(); if (!draft) return;
    draft.definitionId = "definition-a"; draft.nodeId = "draft"; draft.reason = "本人配置"; draft.fields = spec.field_map as typeof draft.fields;
    const command = model.publishMappingCommand("tenant:owner", draft, model.parseTemplate(template), "original-key", metadata, metadata.id);
    const body = JSON.parse(command.body);
    expect(body.spec.expected_output_schema_digest).toBe(sha); expect(body.definition_version).toBe(3);
    expect(body.previous_id).toBe(metadata.id); expect(body.previous_version).toBe(1); expect(body.revision).toBe(2);
    expect(body.idempotency_key).toBe("original-key"); expect(command.taskId).toBe("mapping-family:family-a");
    draft.reason = "后续编辑"; expect(JSON.parse(command.body).reason).toBe("本人配置");
    expect(() => model.publishMappingCommand("tenant:owner", draft, model.parseTemplate(template), "new-key", metadata, "other-head")).toThrow();
    expect(() => model.publishMappingCommand("tenant:owner", draft, model.parseTemplate({ ...template, source_node_id: "other" }), "key")).toThrow();
  });
  it("材料单独映射，不把缺材料配置称为真实原件，也不能映射kind/root", () => {
    const draft = model?.emptyMappingDraft(); expect(draft).toBeDefined(); if (!draft) return;
    draft.definitionId = "definition-a"; draft.nodeId = "draft"; draft.reason = "本人配置";
    draft.materialKind = "workspace_generated"; draft.materialFields = [{ output_json_pointer: "/file", target_dto_field: "/relative_path", conversion_id: "identity" }];
    const command = model.publishMappingCommand("tenant:owner", draft, model.parseTemplate(template), "key");
    expect(JSON.parse(command.body).spec.material_output_binding.kind).toBe("workspace_generated");
    expect(JSON.parse(command.body).spec.fixed_fields).not.toHaveProperty("/relative_path");
    draft.materialFixedFields = '{"/root_task_id":"PRIVATE"}'; expect(model.validateMappingDraft(draft).length).toBeGreaterThan(0);
  });
  it("失权元数据仍可单独撤销，正文和原发布key不随撤销发出", () => {
    const command = model?.revokeMappingCommand("tenant:owner", metadata, "本人停止配置");
    expect(command?.kind).toBe("mapping_revoke"); expect(command?.taskId).toBe("mapping-family:family-a");
    expect(command && JSON.parse(command.body)).toEqual({ version: 1, reason: "本人停止配置" });
    expect(command && independentStop(command)).toBe(true);
  });
  it("首403立即清屏，慢旧200不能恢复；父级原POST内容逐字保留", async () => {
    let cleared = 0; const original = { owner: "tenant:owner", path: "/enterprise/proposal-mappings", method: "POST" as const, kind: "mapping_publish" as const, taskId: "mapping-family:original", label: "原发布", body: '{"idempotency_key":"original","private":"unchanged"}' };
    saveBridgeCommand(original);
    const gate = model?.createMappingReadGate(() => { cleared++; }); expect(gate).toBeDefined(); if (!gate) return;
    const slow = gate.begin("detail"), denied = gate.begin("list");
    let resolve!: (value: unknown) => void; const late = gate.watch(slow, new Promise(done => { resolve = done; }));
    await expect(gate.watch(denied, Promise.reject(new RequestError("权限变化", 403)))).rejects.toBeInstanceOf(RequestError);
    expect(cleared).toBe(1); expect(slow.isCurrent()).toBe(false);
    resolve(detail); await late; expect(slow.isCurrent()).toBe(false); expect(pendingBridgeCommands(original.owner)[0].body).toBe('{"idempotency_key":"original","private":"unchanged"}');
  });
  it("同通道已失效的旧403不会清掉新模板，200失权清理会使所有旧通道失效", async () => {
    let cleared = 0; const gate = model.createMappingReadGate(() => { cleared++; });
    const old = gate.begin("template"), current = gate.begin("template");
    await expect(gate.watch(old, Promise.reject(new RequestError("旧请求已失效", 403)))).rejects.toBeInstanceOf(RequestError);
    expect(cleared).toBe(0); expect(current.isCurrent()).toBe(true);
    const list = gate.begin("list"); gate.clear();
    expect(cleared).toBe(1); expect(current.isCurrent()).toBe(false); expect(list.isCurrent()).toBe(false);
  });
  it("无材料映射保持明确null；初版和邻接family各自隔离且不向body加执行声明", () => {
    const draft = model.emptyMappingDraft(); draft.definitionId = "definition-a"; draft.nodeId = "draft"; draft.reason = "仅配置";
    const command = model.publishMappingCommand("tenant:owner", draft, model.parseTemplate(template), "first-key");
    const body = JSON.parse(command.body);
    expect(command.taskId).toBe("mapping-family:first-key"); expect(body.previous_id).toBeNull(); expect(body.previous_version).toBeNull(); expect(body.revision).toBe(1);
    expect(body.spec.material_output_binding).toBeNull();
    for (const key of ["tenant_id", "actor_id", "reviewer_user_ids", "verified", "run", "delegation_id"]) expect(body).not.toHaveProperty(key);
  });
});

it("初始真实面板只描述配置，SSR不伪造供应商、发布成功或已接续运行", async () => {
  const path = new URL("../src/enterprise/ProposalMappingsPanel.tsx", import.meta.url);
  expect(existsSync(path)).toBe(true); if (!existsSync(path)) return;
  const { ProposalMappingsPanel } = await import("../src/enterprise/ProposalMappingsPanel");
  const html = renderToStaticMarkup(createElement(ProposalMappingsPanel, { owner: "tenant:owner", revision: 0, busy: false, onCommand: () => { throw new Error("render must not mutate"); } }));
  expect(html).toContain("只管理映射配置"); expect(html).toContain("实际AI节点"); expect(html).not.toContain("发布成功"); expect(html).not.toContain("tenant:owner");
});

describe("材料映射的历史审阅", () => {
  it.each([false, true])("当前授权读取时，撤销=%s的旧版也可核对独立材料动态与固定字段", async revoked => {
    const panel = await import("../src/enterprise/ProposalMappingsPanel");
    const snapshot = model.parseMappingDetail({ ...detail, revoked, revoked_at: revoked ? "2026-11-12T00:00:00Z" : null, current_template_matches: false, spec: { ...spec, material_output_binding: { kind: "workspace_generated", field_map: [{ output_json_pointer: "/evidence/file", target_dto_field: "/relative_path", conversion_id: "identity" }], fixed_fields: { "/display_name": "本地生成的待核对说明", "/expected_bytes": 321 } } }, request_fingerprint: "PRIVATE-KEY", hidden: "PRIVATE-FULL-SNAPSHOT" });
    expect(panel.PublishedMappingSnapshot).toBeTypeOf("function"); if (!panel.PublishedMappingSnapshot) return;
    const html = renderToStaticMarkup(createElement(panel.PublishedMappingSnapshot, { detail: snapshot }));
    for (const text of ["/evidence/file", "/relative_path", "/display_name", "本地生成的待核对说明", "321", "非官方证明", "材料固定字段（只读）"]) expect(html).toContain(text);
    for (const text of ["PRIVATE-", "request_fingerprint", "已验证", "生成正式来源"]) expect(html).not.toContain(text);
  });
  it("200失权元数据不能借历史展开重新出现旧材料或业务固定值", async () => {
    const panel = await import("../src/enterprise/ProposalMappingsPanel");
    expect(panel.PublishedMappingSnapshot).toBeTypeOf("function"); if (!panel.PublishedMappingSnapshot) return;
    const html = renderToStaticMarkup(createElement(panel.PublishedMappingSnapshot, { detail: model.parseMappingDetail({ ...detail, can_read: false }) }));
    expect(html).toBe("");
  });
});
