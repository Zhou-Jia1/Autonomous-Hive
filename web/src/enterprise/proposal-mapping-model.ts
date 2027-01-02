import { RequestError } from "./api";
import type { PendingBridgeCommand } from "./tool-bridge-model";
import { supplierOperations } from "./supplier-governance-types";
import type { SupplierOperation } from "./supplier-governance-types";

export type Conversion = "identity" | "iso_date" | "decimal_string";
export interface MappingRule { output_json_pointer: string; target_dto_field: string; conversion_id: Conversion }
export interface MaterialBinding { kind: "task_input" | "workspace_generated"; field_map: MappingRule[]; fixed_fields: Record<string, unknown> }
export interface MappingSpec { source_node_id: string; expected_output_schema_digest: string; target_adapter: "supplier_governance_v1"; target_operation: SupplierOperation; field_map: MappingRule[]; fixed_fields: Record<string, unknown>; material_output_binding: MaterialBinding | null }
export interface MappingControl { id: string; version: number; family_id: string; previous_id: string | null; revision: number; revoked: boolean; revoked_at: string | null; can_read: boolean; configuration_only: true }
export interface MappingSummary extends MappingControl { definition_id?: string; definition_version?: number; source_node_id?: string; target_operation?: SupplierOperation; current_template_matches?: boolean }
export interface MappingDetail extends MappingSummary { spec?: MappingSpec; reason?: string; definition_name?: string; mapping_digest?: string }
export interface MappingPage { items: MappingSummary[]; next_cursor: string | null }
export interface MappingDefinition { id: string; name: string; version: number; nodes: { id: string; goal: string }[] }
export interface MappingTemplate { definition_id: string; definition_version: number; definition_digest: string; source_node_id: string; node_digest: string; output_schema_digest: string; output_schema: Record<string, unknown>; configuration_only: true }
export interface MappingDraft { definitionId: string; nodeId: string; operation: SupplierOperation; fields: MappingRule[]; fixedFields: string; materialKind: "none" | MaterialBinding["kind"]; materialFields: MappingRule[]; materialFixedFields: string; reason: string }
export const emptyMappingDraft = (): MappingDraft => ({ definitionId: "", nodeId: "", operation: "registration", fields: [], fixedFields: "{}", materialKind: "none", materialFields: [], materialFixedFields: "{}", reason: "" });

// Actual supplier_governance_v1 writable DTO fields, excluding host-only reviewers.
const dated = "valid_from valid_until";
const writable: Record<SupplierOperation, string> = {
  category_define: "organization_unit_id code label rule_version previous_category_id",
  scope_policy: `organization_unit_id category_id region buyer_id policy_version enabled enforcement legacy_strategy required_qualification_types allowed_grades previous_policy_id ${dated}`,
  origin_mapping: "purchase_id policy_id previous_mapping_id",
  registration: "supplier_id jurisdiction identity_scheme identity_value legal_name aliases submitted_date submitter_kind responsible_user_id",
  identity_resolution: "candidate_id decision review_basis",
  qualification: `supplier_id policy_ids qualification_type rule_version certificate_reference declared_issuer information_date previous_qualification_id ${dated}`,
  qualification_withdrawal: "qualification_id withdrawal_date",
  admission: `supplier_id policy_id decision grade rule_version qualification_ids review_basis review_due limits previous_admission_id ${dated}`,
  capability: `supplier_id policy_ids capacity capacity_unit period_start period_end delivery_regions information_date declared_by previous_capability_id ${dated}`,
  contact_change: `supplier_id purpose name channel_type channel visibility previous_contact_id ${dated}`,
  performance: "supplier_id order_kind issue_id order_line_id evaluation_date rule_version dimension score opinion",
  performance_review: "performance_id review_type opinion dimension score previous_review_id",
  risk: `supplier_id policy_id decision category evidence_date description previous_risk_id restoration_basis ${dated}`,
  exit: "supplier_id policy_ids exit_date handling_owner_id handling_due obligations_strategy",
  exit_close: "exit_id closure_basis",
};
const lists = new Set(["required_qualification_types", "allowed_grades", "aliases", "policy_ids", "qualification_ids", "delivery_regions"]);
const fixedOnly = new Set(["responsible_user_id", "handling_owner_id", "visibility"]);
const limitFields = new Set(["operation", "currency", "maximum_amount"]);
const materialFields = { task_input: ["material_id", "expected_sha256", "expected_bytes", "display_name"], workspace_generated: ["relative_path", "expected_sha256", "expected_bytes", "display_name"] };
const isObject = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === "object" && !Array.isArray(value);
const isId = (value: unknown): value is string => typeof value === "string" && !!value.trim() && value.length <= 160 && value !== "*";
const positiveInt = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value) && value > 0;
const digest = (value: unknown): value is string => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
const operation = (value: unknown): value is SupplierOperation => typeof value === "string" && Object.hasOwn(supplierOperations, value);
const invalid = (): never => { throw new Error("映射响应不完整，请重新核验当前权限与版本。"); };

export function pointerTokens(value: string): string[] | null {
  if (typeof value !== "string" || value.length > 2000 || (value && !value.startsWith("/")) || /~(?![01])/.test(value)) return null;
  const tokens = value === "" ? [] : value.slice(1).split("/").map(part => part.replaceAll("~1", "/").replaceAll("~0", "~"));
  return tokens.length <= 32 ? tokens : null;
}
export function validTarget(path: string, op: SupplierOperation, dynamic = false): boolean {
  const tokens = pointerTokens(path); if (!tokens || !operation(op)) return false;
  if (tokens.length === 1 && ["reason", "anchor_id", "version"].includes(tokens[0])) return true;
  if (tokens.length < 2 || tokens[0] !== "data" || !writable[op].split(" ").includes(tokens[1]) || (dynamic && fixedOnly.has(tokens[1]))) return false;
  if (tokens.length === 2) return true;
  if (!/^(0|[1-9][0-9]?)$/.test(tokens[2])) return false;
  if (tokens[1] === "limits" && op === "admission") return tokens.length === 3 || (tokens.length === 4 && limitFields.has(tokens[3]));
  return lists.has(tokens[1]) && tokens.length === 3;
}
export function mappingTargets(op: SupplierOperation, dynamic = false): string[] {
  const fields = ["/reason", "/anchor_id", "/version", ...writable[op].split(" ").map(field => `/data/${field}`)];
  if (op === "admission") fields.push(...[...limitFields].map(field => `/data/limits/0/${field}`));
  return fields.filter(path => validTarget(path, op, dynamic));
}
export function outputPointers(schema: Record<string, unknown>): string[] {
  const found: string[] = [];
  function walk(node: unknown, path: string, depth: number) {
    if (!isObject(node) || depth > 8 || found.length >= 200) return;
    if (path) found.push(path);
    if (isObject(node.properties)) for (const [key, value] of Object.entries(node.properties)) walk(value, `${path}/${key.replaceAll("~", "~0").replaceAll("/", "~1")}`, depth + 1);
    if (isObject(node.items)) walk(node.items, `${path}/0`, depth + 1);
  }
  walk(schema, "", 0); return found;
}
function safeJson(value: unknown, depth = 0): boolean {
  if (depth > 64) return false;
  if (value === null || typeof value === "string" || typeof value === "boolean") return true;
  // Business decimals are strings. Numbers are only exact integer DTO fields.
  if (typeof value === "number") return Number.isSafeInteger(value);
  if (Array.isArray(value)) return value.every(item => safeJson(item, depth + 1));
  return isObject(value) && Object.values(value).every(item => safeJson(item, depth + 1));
}
function fixedObject(text: string, limit: number): Record<string, unknown> {
  const value: unknown = JSON.parse(text);
  if (!isObject(value) || Object.keys(value).length > limit || !safeJson(value)) throw new Error("固定字段须为有界JSON对象，金额与数量使用十进制字符串，整数须精确。");
  return value;
}
function overlaps(paths: string[]): boolean {
  const tokens = paths.map(path => pointerTokens(path));
  return tokens.some((parts, index) => parts && tokens.slice(0, index).some(old => old && (old.every((value, n) => parts[n] === value) || parts.every((value, n) => old[n] === value))));
}
function ruleErrors(rules: MappingRule[], fixed: Record<string, unknown>, valid: (path: string, dynamic: boolean) => boolean, limit: number): string[] {
  const errors: string[] = [];
  if (rules.length > limit || Object.keys(fixed).length > limit) errors.push("映射字段超过允许数量。");
  if (rules.some(row => pointerTokens(row.output_json_pointer) === null || !valid(row.target_dto_field, true) || !["identity", "iso_date", "decimal_string"].includes(row.conversion_id)) || Object.keys(fixed).some(path => !valid(path, false))) errors.push("请使用实际DTO可写字段及规范JSON Pointer，审核人与执行元数据不能映射。");
  if (overlaps([...rules.map(row => row.target_dto_field), ...Object.keys(fixed)])) errors.push("目标字段重叠，请移除重复或父子覆盖。");
  return errors;
}
export function validateMappingDraft(draft: MappingDraft): string[] {
  const errors: string[] = [];
  if (!isId(draft.definitionId) || !isId(draft.nodeId)) errors.push("请选择当前真实模板和实际AI节点。");
  if (!draft.reason.trim() || draft.reason.length > 2000) errors.push("请填写本次发布原因（不超过2000字）。");
  try { errors.push(...ruleErrors(draft.fields, fixedObject(draft.fixedFields, 200), (path, dynamic) => validTarget(path, draft.operation, dynamic), 200)); }
  catch { errors.push("固定字段须为有效JSON对象；金额和数量使用字符串，数字须为精确整数。"); }
  if (draft.materialKind !== "none") {
    const kind = draft.materialKind;
    try { errors.push(...ruleErrors(draft.materialFields, fixedObject(draft.materialFixedFields, 20), path => { const parts = pointerTokens(path); return !!parts && parts.length === 1 && materialFields[kind].includes(parts[0]); }, 20)); }
    catch { errors.push("材料固定字段须为有效JSON对象，且仅包含所选材料类型的明确字段。"); }
  }
  return errors;
}
function parseRules(value: unknown): MappingRule[] {
  if (!Array.isArray(value) || value.some(row => !isObject(row) || Object.keys(row).some(key => !["output_json_pointer", "target_dto_field", "conversion_id"].includes(key)) || typeof row.output_json_pointer !== "string" || typeof row.target_dto_field !== "string" || !["identity", "iso_date", "decimal_string"].includes(String(row.conversion_id)))) return invalid();
  return value.map(row => ({ output_json_pointer: row.output_json_pointer, target_dto_field: row.target_dto_field, conversion_id: row.conversion_id }));
}
function parseSpec(value: unknown): MappingSpec {
  if (!isObject(value) || !isId(value.source_node_id) || !digest(value.expected_output_schema_digest) || value.target_adapter !== "supplier_governance_v1" || !operation(value.target_operation) || !isObject(value.fixed_fields)) return invalid();
  let material: MaterialBinding | null = null;
  if (value.material_output_binding !== null) {
    const item = value.material_output_binding;
    if (!isObject(item) || !["task_input", "workspace_generated"].includes(String(item.kind)) || !isObject(item.fixed_fields)) return invalid();
    material = { kind: item.kind as MaterialBinding["kind"], field_map: parseRules(item.field_map), fixed_fields: item.fixed_fields };
  }
  const spec: MappingSpec = { source_node_id: value.source_node_id, expected_output_schema_digest: value.expected_output_schema_digest, target_adapter: "supplier_governance_v1", target_operation: value.target_operation, field_map: parseRules(value.field_map), fixed_fields: value.fixed_fields, material_output_binding: material };
  const check: MappingDraft = { ...emptyMappingDraft(), definitionId: "checked", nodeId: spec.source_node_id, operation: spec.target_operation, fields: spec.field_map, fixedFields: JSON.stringify(spec.fixed_fields), materialKind: material?.kind ?? "none", materialFields: material?.field_map ?? [], materialFixedFields: JSON.stringify(material?.fixed_fields ?? {}), reason: "已发布配置" };
  if (validateMappingDraft(check).length) return invalid();
  return spec;
}
export function parseMappingControl(value: unknown): MappingControl {
  if (!isObject(value) || !isId(value.id) || !positiveInt(value.version) || !isId(value.family_id) || (value.previous_id !== null && !isId(value.previous_id)) || !positiveInt(value.revision) || typeof value.revoked !== "boolean" || (value.revoked_at !== null && typeof value.revoked_at !== "string") || typeof value.can_read !== "boolean" || value.configuration_only !== true) return invalid();
  return { id: value.id, version: value.version, family_id: value.family_id, previous_id: value.previous_id, revision: value.revision, revoked: value.revoked, revoked_at: value.revoked_at, can_read: value.can_read, configuration_only: true };
}
export function parseMappingSummary(value: unknown): MappingSummary {
  const metadata = parseMappingControl(value); if (!metadata.can_read) return metadata;
  const row = value as Record<string, unknown>;
  const op = row.target_operation ?? (isObject(row.spec) ? row.spec.target_operation : undefined);
  if (!isId(row.definition_id) || !positiveInt(row.definition_version) || !isId(row.source_node_id) || !operation(op) || typeof row.current_template_matches !== "boolean") return invalid();
  return { ...metadata, definition_id: row.definition_id, definition_version: row.definition_version, source_node_id: row.source_node_id, target_operation: op, current_template_matches: row.current_template_matches };
}
export function parseMappingDetail(value: unknown): MappingDetail {
  const metadata = parseMappingSummary(value); if (!metadata.can_read) return metadata;
  const row = value as Record<string, unknown>, spec = parseSpec(row.spec);
  if (row.source_node_id !== spec.source_node_id || row.output_schema_digest !== spec.expected_output_schema_digest || !digest(row.mapping_digest) || !digest(row.definition_digest) || !digest(row.node_digest) || typeof row.reason !== "string") return invalid();
  return { ...metadata, spec, mapping_digest: row.mapping_digest, reason: row.reason, definition_name: isObject(row.definition_snapshot) && typeof row.definition_snapshot.name === "string" ? row.definition_snapshot.name : "已发布模板" };
}
export function parseMappingPage(value: unknown): MappingPage {
  if (!isObject(value) || !Array.isArray(value.items) || (value.next_cursor !== null && !isId(value.next_cursor))) return invalid();
  return { items: value.items.map(parseMappingSummary), next_cursor: value.next_cursor };
}
export function parseDefinitions(value: unknown): MappingDefinition[] {
  const rows = Array.isArray(value) ? value : isObject(value) && Array.isArray(value.items) ? value.items : isObject(value) && Array.isArray(value.definitions) ? value.definitions : invalid();
  return rows.filter(isObject).filter(row => isId(row.id) && typeof row.name === "string" && positiveInt(row.version) && Array.isArray(row.nodes)).map(row => ({ id: row.id as string, name: row.name as string, version: row.version as number, nodes: (row.nodes as unknown[]).filter(isObject).filter(node => node.type === "ai" && isId(node.id) && isObject(node.output_schema)).map(node => ({ id: node.id as string, goal: typeof node.goal === "string" ? node.goal : "AI资料整理" })) })).filter(row => row.nodes.length);
}
export function parseTemplate(value: unknown): MappingTemplate {
  if (!isObject(value) || !isId(value.definition_id) || !positiveInt(value.definition_version) || !isId(value.source_node_id) || !digest(value.definition_digest) || !digest(value.node_digest) || !digest(value.output_schema_digest) || !isObject(value.output_schema) || value.configuration_only !== true) return invalid();
  return { definition_id: value.definition_id, definition_version: value.definition_version, definition_digest: value.definition_digest, source_node_id: value.source_node_id, node_digest: value.node_digest, output_schema_digest: value.output_schema_digest, output_schema: value.output_schema, configuration_only: true };
}
export function draftFromMapping(detail: MappingDetail): MappingDraft {
  if (!detail.can_read || !detail.spec || !detail.definition_id) return emptyMappingDraft();
  const spec = detail.spec, material = spec.material_output_binding;
  return { definitionId: detail.definition_id, nodeId: spec.source_node_id, operation: spec.target_operation, fields: spec.field_map.map(row => ({ ...row })), fixedFields: JSON.stringify(spec.fixed_fields, null, 2), materialKind: material?.kind ?? "none", materialFields: material?.field_map.map(row => ({ ...row })) ?? [], materialFixedFields: JSON.stringify(material?.fixed_fields ?? {}, null, 2), reason: "" };
}
export function publishMappingCommand(owner: string, draft: MappingDraft, template: MappingTemplate, key: string, previous?: MappingControl, headId?: string): PendingBridgeCommand {
  if (validateMappingDraft(draft).length || !isId(key) || template.definition_id !== draft.definitionId || template.source_node_id !== draft.nodeId || (previous && (previous.revoked || previous.id !== headId))) throw new Error("请重新核对当前模板、发布头与映射字段。");
  const material = draft.materialKind === "none" ? null : { kind: draft.materialKind, field_map: draft.materialFields, fixed_fields: fixedObject(draft.materialFixedFields, 20) };
  const body = { definition_id: template.definition_id, definition_version: template.definition_version, previous_id: previous?.id ?? null, previous_version: previous?.version ?? null, revision: previous ? previous.revision + 1 : 1, idempotency_key: key, reason: draft.reason.trim(), spec: { source_node_id: template.source_node_id, expected_output_schema_digest: template.output_schema_digest, target_adapter: "supplier_governance_v1", target_operation: draft.operation, field_map: draft.fields, fixed_fields: fixedObject(draft.fixedFields, 200), material_output_binding: material } };
  return { owner, kind: "mapping_publish", path: "/enterprise/proposal-mappings", method: "POST", body: JSON.stringify(body), taskId: `mapping-family:${previous?.family_id ?? key}`, label: previous ? "发布映射修订版" : "发布初版映射" };
}
export function revokeMappingCommand(owner: string, control: MappingControl, reason: string): PendingBridgeCommand {
  if (!reason.trim() || reason.length > 2000 || control.revoked) throw new Error("请核对当前控制版本并填写撤销原因。");
  return { owner, kind: "mapping_revoke", path: `/enterprise/proposal-mappings/${encodeURIComponent(control.id)}/revoke`, method: "POST", body: JSON.stringify({ version: control.version, reason: reason.trim() }), taskId: `mapping-family:${control.family_id}`, label: "撤销此版映射" };
}
/** Background event counters are not editing identities. Compare actual server inputs instead. */
export function mappingInputsChanged(previous: MappingDetail | null, current: MappingDetail | null, before: MappingTemplate | null, after: MappingTemplate | null, headId?: string): boolean {
  if (previous && (!current?.can_read || previous.id !== current.id || previous.version !== current.version || previous.mapping_digest !== current.mapping_digest || current.revoked || headId !== current.id)) return true;
  return !!before && (!after || before.definition_id !== after.definition_id || before.source_node_id !== after.source_node_id || before.definition_version !== after.definition_version || before.definition_digest !== after.definition_digest || before.node_digest !== after.node_digest || before.output_schema_digest !== after.output_schema_digest);
}

/** Only GET snapshots enter this gate. Mutation bodies and pending commands live in the parent. */
export function createMappingReadGate(onClear: () => void) {
  let generation = 0; const channels = new Map<string, AbortController>();
  const invalidate = () => { generation++; for (const controller of channels.values()) controller.abort(); channels.clear(); };
  return {
    begin(channel: string) { channels.get(channel)?.abort(); const controller = new AbortController(), epoch = generation; channels.set(channel, controller); return { signal: controller.signal, isCurrent: () => epoch === generation && channels.get(channel) === controller && !controller.signal.aborted }; },
    async watch<T>(ticket: { isCurrent: () => boolean }, promise: Promise<T>): Promise<T> { try { return await promise; } catch (cause) { if (ticket.isCurrent() && cause instanceof RequestError && [401, 403].includes(cause.status)) { invalidate(); onClear(); } throw cause; } },
    clear() { invalidate(); onClear(); }, invalidate,
  };
}
