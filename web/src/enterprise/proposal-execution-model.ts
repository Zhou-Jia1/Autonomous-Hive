import { emptyBindings } from "./tool-bridge-model";
import type { ResourceBindings } from "./tool-bridge-model";
import { supplierOperations } from "./supplier-governance-types";
import type { SupplierOperation } from "./supplier-governance-types";

export const requiredPreparationTools = ["enterprise.supplier.source.preview", "enterprise.supplier.source.create", "enterprise.materials.attach", "enterprise.review.submit"] as const;
export const resourceFields = ["supplier_ids", "purchase_ids", "source_ids", "scope_keys", "unit_ids"] as const;
export type ResourceField = typeof resourceFields[number];
export interface PreparationIdentity { owner: string; recordId: string; recordVersion: number; recordScope: string; recordOwnerId?: string; definitionId: string; definitionVersion: number; nodeId: string; grantId: string; providerId: string }
export interface PreparationResource { id: string; label: string; version: number; status?: string }
export interface PreparationReview { id: string; name: string; version: number; digest: string; reviewer_user_ids: string[] }
export interface PreparationOptions {
  configuration_only: true; authority_ticket: false;
  mapping: { id: string; version: number; revision: number; source_node_id: string; definition_id: string; definition_version: number; definition_digest: string; node_digest: string; output_schema_digest: string; mapping_digest: string };
  input_record: { id: string; version: number; object_key: string }; grant: { id: string; version: number; label: string }; provider: { id: string; version: number; label: string };
  target_operation: SupplierOperation; requires_descendants: boolean; tools: { name: string; title: string; summary: string; required: boolean }[]; required_tools: string[]; missing_tools: string[];
  required_bindings: ResourceBindings; resources: Record<ResourceField, PreparationResource[]>; review_definitions: PreparationReview[]; next_review_cursor: string | null;
  gaps: string[]; dynamic_resource_fields: string[]; requirements_complete: boolean; material_gap: { kind: string | null; code: string } | null;
}
export interface PreparationDraft { tool_names: string[]; include_operation: boolean; resource_bindings: ResourceBindings; review_definition_id: string; allow_descendants: boolean; reason: string }
export interface PreparationCommand { readonly identity: PreparationIdentity; readonly mappingId: string; readonly body: string }
export interface PreparedNodeResult { id: string; version: number; status: string; state: string; adopted: boolean; runnable: boolean; mappingId: string; mappingRevision: number; recordVersion: number; nodeId: string; usable: boolean }
export interface PreparedTaskPage { items: PreparedNodeResult[]; next_cursor: string | null; has_more: boolean }
export interface PreparationPanelState { busy: boolean; pending: boolean; incomplete: boolean }
export function preparationNodeState(busy: boolean, pending: boolean, mappingId: string, reuseIntent: boolean, selectedTaskId: string): PreparationPanelState { return { busy, pending, incomplete: (!!mappingId || reuseIntent) && !selectedTaskId }; }
export function aggregatePreparationState(states: PreparationPanelState[], lostIntent = false): PreparationPanelState { return { busy: states.some(row => row.busy), pending: states.some(row => row.pending), incomplete: lostIntent || states.some(row => row.incomplete) }; }
export function carryPreparationIntent(previousScope: string, currentScope: string, selections: Record<string, string>, states: ReadonlyMap<string, PreparationPanelState>, existing: ReadonlySet<string>): Set<string> {
  if (previousScope !== currentScope) return new Set();
  const result = new Set(existing);
  for (const [node, task] of Object.entries(selections)) if (task) result.add(node);
  for (const [node, state] of states) if (state.busy || state.pending || state.incomplete) result.add(node);
  return result;
}
export const emptyPreparedTaskSelection = (): Record<string, string> => Object.create(null) as Record<string, string>;
export function updatePreparedTaskSelection(previous: Record<string, string>, nodeId: string, taskId: string): Record<string, string> { const result = Object.assign(emptyPreparedTaskSelection(), previous); if (taskId) result[nodeId] = taskId; else delete result[nodeId]; return result; }
export function labelledPreparationResources(rows: PreparationResource[], catalog: PreparationResource[]): PreparationResource[] { return rows.map(row => ({ ...row, label: row.label === "正式业务范围" ? catalog.find(item => item.id === row.id)?.label || row.label : row.label })); }
export type PreparationCatalog = Record<ResourceField, PreparationResource[]>;
const object = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);
const id = (v: unknown): v is string => typeof v === "string" && !!v.trim() && v.length <= 160 && v !== "*";
const integer = (v: unknown): v is number => typeof v === "number" && Number.isSafeInteger(v) && v > 0;
const text = (v: unknown): v is string => typeof v === "string" && !!v.trim();
const sha = (v: unknown): v is string => typeof v === "string" && /^[0-9a-f]{64}$/.test(v);
const strings = (v: unknown): v is string[] => Array.isArray(v) && v.length <= 1000 && v.every(id) && new Set(v).size === v.length;
const invalid = (): never => { throw new Error("准备选项或结果与当前输入不一致，请重新核验权限及版本。"); };
const fields = [...resourceFields, "unit_root_operations"] as const;
const binding = (v: unknown): v is ResourceBindings => object(v) && fields.every(key => strings(v[key]));
export const emptyPreparationDraft = (): PreparationDraft => ({ tool_names: [], include_operation: false, resource_bindings: emptyBindings(), review_definition_id: "", allow_descendants: false, reason: "" });
export const emptyPreparationCatalog = (): PreparationCatalog => ({ supplier_ids: [], purchase_ids: [], source_ids: [], scope_keys: [], unit_ids: [] });
export function preparationNodes(nodes: readonly Record<string, unknown>[]): { id: string; title: string; mode: string }[] {
  return nodes.filter(node => node.type === "ai" && id(node.id)).map((node, index) => ({ id: node.id as string, title: text(node.title) ? node.title : `AI节点 ${index + 1}`, mode: node.mode === "colony" ? "colony" : "hybrid" }));
}
/** The ordinary user catalog supplies labels only; options rechecks selected resources. */
export function parsePreparationCatalog(value: unknown): PreparationCatalog {
  if (!object(value) || ![value.suppliers, value.purchases, value.organizations, value.policies].every(Array.isArray)) return invalid();
  const result = emptyPreparationCatalog();
  for (const [key, rows, name] of [["supplier_ids", value.suppliers, "title"], ["purchase_ids", value.purchases, "title"], ["unit_ids", value.organizations, "name"]] as const) {
    result[key] = (rows as unknown[]).filter(row => object(row) && id(row.id) && integer(row.version) && text(row[name])).map(raw => { const row = raw as Record<string, unknown>; return { id: row.id as string, label: row[name] as string, version: row.version as number }; });
  }
  const categories = Array.isArray(value.categories) ? value.categories.filter(row => object(row) && id(row.id) && text(row.label)) : [];
  result.scope_keys = (value.policies as unknown[]).filter(row => object(row) && row.current === true && id(row.scope_key) && integer(row.version) && (text(row.label) || text(row.region))).map(raw => { const row = raw as Record<string, unknown>; const organization = result.unit_ids.find(item => item.id === row.organization_unit_id)?.label; const category = categories.find(item => item.id === row.category_id)?.label; return { id: row.scope_key as string, label: text(row.label) ? row.label : [organization, category, row.region].filter(text).join(" · "), version: row.version as number }; });
  for (const key of resourceFields) result[key] = [...new Map(result[key].map(row => [row.id, row])).values()];
  return result;
}
export const preparationContextKey = (v: PreparationIdentity) => JSON.stringify([v.owner, v.recordId, v.recordVersion, v.recordScope, v.recordOwnerId ?? "", v.definitionId, v.definitionVersion, v.nodeId, v.grantId, v.providerId]);
const slot = (v: PreparationIdentity) => JSON.stringify([v.owner, v.recordId, v.definitionId, v.nodeId]);
const pending = new Map<string, PreparationCommand>();
export const pendingPreparation = (v: PreparationIdentity) => pending.get(slot(v)) ?? null;
export const preparationMatches = (command: PreparationCommand, v: PreparationIdentity) => preparationContextKey(command.identity) === preparationContextKey(v);
export function savePreparationCommand(command: PreparationCommand) {
  const old = pendingPreparation(command.identity);
  if (old && (old.body !== command.body || !preparationMatches(old, command.identity))) throw new Error("此节点仍有原准备请求待核对，请勿生成另一请求键。");
  if (!old) pending.set(slot(command.identity), Object.freeze({ ...command, identity: Object.freeze({ ...command.identity }) }));
}
export function clearPreparationCommand(command: PreparationCommand) { if (pendingPreparation(command.identity)?.body === command.body) pending.delete(slot(command.identity)); }
export function clearPreparationCommands(owner?: string) { for (const [key, command] of pending) if (!owner || command.identity.owner === owner) pending.delete(key); }

export function parsePreparationOptions(value: unknown, expected: PreparationIdentity, mappingId: string): PreparationOptions {
  if (!object(value) || value.configuration_only !== true || value.authority_ticket !== false || !object(value.mapping) || !object(value.input_record) || !object(value.grant) || !object(value.provider)) return invalid();
  const m = value.mapping, record = value.input_record;
  if (m.id !== mappingId || m.definition_id !== expected.definitionId || m.definition_version !== expected.definitionVersion || m.source_node_id !== expected.nodeId || !integer(m.version) || !integer(m.revision)
      || ![m.definition_digest, m.node_digest, m.output_schema_digest, m.mapping_digest].every(sha) || record.id !== expected.recordId || record.version !== expected.recordVersion || !id(record.object_key)
      || value.grant.id !== expected.grantId || value.provider.id !== expected.providerId || ![value.grant, value.provider].every(row => integer(row.version) && text(row.label))) return invalid();
  if (typeof value.target_operation !== "string" || !Object.hasOwn(supplierOperations, value.target_operation) || typeof value.requires_descendants !== "boolean" || typeof value.requirements_complete !== "boolean"
      || !strings(value.required_tools) || value.required_tools.length !== 4 || requiredPreparationTools.some(name => !(value.required_tools as string[]).includes(name)) || !strings(value.missing_tools)
      || value.missing_tools.some(name => !requiredPreparationTools.includes(name as typeof requiredPreparationTools[number])) || !binding(value.required_bindings) || !object(value.resources)) return invalid();
  if (!Array.isArray(value.tools) || value.tools.length > 15 || value.tools.some(row => !object(row) || !id(row.name) || !text(row.title) || typeof row.summary !== "string" || typeof row.required !== "boolean")) return invalid();
  const tools = value.tools as PreparationOptions["tools"];
  if (new Set(tools.map(row => row.name)).size !== tools.length || requiredPreparationTools.some(name => !tools.some(row => row.name === name) && !(value.missing_tools as string[]).includes(name))) return invalid();
  const resources = {} as PreparationOptions["resources"];
  for (const key of resourceFields) {
    const rows = value.resources[key];
    if (!Array.isArray(rows) || rows.length > 1000 || rows.some(row => !object(row) || !id(row.id) || !text(row.label) || !integer(row.version) || (row.status !== undefined && row.status !== null && typeof row.status !== "string")) || new Set(rows.map(row => row.id)).size !== rows.length) return invalid();
    resources[key] = rows.map(row => ({ id: row.id, label: row.label, version: row.version, ...(typeof row.status === "string" ? { status: row.status } : {}) }));
  }
  if (!Array.isArray(value.review_definitions) || value.review_definitions.length > 30 || value.review_definitions.some(row => !object(row) || !id(row.id) || !text(row.name) || !integer(row.version) || !sha(row.digest) || !strings(row.reviewer_user_ids))
      || (value.next_review_cursor !== null && !id(value.next_review_cursor)) || !strings(value.gaps) || !strings(value.dynamic_resource_fields)
      || (value.material_gap !== null && (!object(value.material_gap) || (value.material_gap.kind !== null && !text(value.material_gap.kind)) || !id(value.material_gap.code)))) return invalid();
  return { configuration_only: true, authority_ticket: false,
    mapping: { id: mappingId, version: m.version, revision: m.revision, source_node_id: expected.nodeId, definition_id: expected.definitionId, definition_version: expected.definitionVersion, definition_digest: m.definition_digest as string, node_digest: m.node_digest as string, output_schema_digest: m.output_schema_digest as string, mapping_digest: m.mapping_digest as string },
    input_record: { id: expected.recordId, version: expected.recordVersion, object_key: record.object_key }, grant: { id: expected.grantId, version: value.grant.version as number, label: value.grant.label as string }, provider: { id: expected.providerId, version: value.provider.version as number, label: value.provider.label as string },
    target_operation: value.target_operation as SupplierOperation, requires_descendants: value.requires_descendants, tools: tools.map(row => ({ name: row.name, title: row.title, summary: row.summary, required: row.required })), required_tools: [...value.required_tools], missing_tools: [...value.missing_tools],
    required_bindings: Object.fromEntries(fields.map(key => [key, [...(value.required_bindings as unknown as ResourceBindings)[key]]])) as unknown as ResourceBindings, resources,
    review_definitions: value.review_definitions.map(row => ({ id: row.id, name: row.name, version: row.version, digest: row.digest, reviewer_user_ids: [...row.reviewer_user_ids] })), next_review_cursor: value.next_review_cursor as string | null,
    gaps: [...value.gaps], dynamic_resource_fields: [...value.dynamic_resource_fields], requirements_complete: value.requirements_complete, material_gap: value.material_gap ? { kind: value.material_gap.kind as string | null, code: value.material_gap.code as string } : null };
}

/** Explicit user action only. Independent descendants and manual review remain separate choices. */
export function chooseRequiredPreparation(options: PreparationOptions, draft: PreparationDraft): PreparationDraft {
  return { ...draft, tool_names: [...options.required_tools], include_operation: true, resource_bindings: Object.fromEntries(fields.map(key => [key, [...options.required_bindings[key]]])) as unknown as ResourceBindings };
}
export function preparationErrors(identity: PreparationIdentity, options: PreparationOptions, draft: PreparationDraft): string[] {
  const errors: string[] = [];
  if (identity.recordScope !== "private" || !identity.owner || !identity.grantId || !identity.providerId) errors.push("请选择本人私有业务记录、有效授权与明确模型连接。");
  if (!integer(identity.recordVersion) || !integer(identity.definitionVersion) || options.mapping.definition_id !== identity.definitionId || options.mapping.definition_version !== identity.definitionVersion || options.mapping.source_node_id !== identity.nodeId || options.input_record.id !== identity.recordId || options.input_record.version !== identity.recordVersion || options.grant.id !== identity.grantId || options.provider.id !== identity.providerId) errors.push("准备选项已不属于当前业务、模板或执行授权，请重新核验。");
  if (!draft.reason.trim() || draft.reason.length > 2000) errors.push("请填写本次明确授权原因（不超过2000字）。");
  if (options.missing_tools.length || requiredPreparationTools.some(name => !draft.tool_names.includes(name)) || draft.tool_names.some(name => !options.tools.some(row => row.name === name)) || new Set(draft.tool_names).size !== draft.tool_names.length) errors.push("请明确选择所需四项工具；当前授权缺工具时不能准备。");
  if (!draft.include_operation) errors.push("请明确允许此映射对应的业务操作。");
  if (options.material_gap?.code === "fixed_material_outside_new_task") errors.push("固定原件属于其他任务，请先修订材料映射。");
  if (options.requires_descendants && !draft.allow_descendants) errors.push("此AI节点需要明确允许独立核验与编排子任务。");
  if (!options.review_definitions.some(row => row.id === draft.review_definition_id)) errors.push("请选择当前真实的纯人工审核定义。");
  if (!resourceFields.some(key => draft.resource_bindings[key].length)) errors.push("请明确选择至少一个正式业务资源根。");
  for (const key of fields) {
    const chosen = draft.resource_bindings[key];
    const available = key === "unit_root_operations" ? (["category_define", "scope_policy"].includes(options.target_operation) && draft.resource_bindings.unit_ids.length ? [options.target_operation] : []) : options.resources[key].map(row => row.id);
    if (!strings(chosen) || chosen.some(value => !available.includes(value)) || options.required_bindings[key].some(value => !chosen.includes(value))) { errors.push("显式范围须包含必要闭包，且只能选择当前可读候选。"); break; }
  }
  return errors;
}
export function prepareCommand(identity: PreparationIdentity, options: PreparationOptions, draft: PreparationDraft, key: string): PreparationCommand {
  if (pendingPreparation(identity)) throw new Error("此节点仍有原准备请求待核对，请重试原请求。");
  const errors = preparationErrors(identity, options, draft);
  if (errors.length || !id(key)) throw new Error(errors.join(" ") || "原请求键无效。");
  const body = JSON.stringify({ mapping_id: options.mapping.id, record_id: identity.recordId, record_version: identity.recordVersion, grant_id: identity.grantId, provider_id: identity.providerId, idempotency_key: key,
    delegation: { tool_names: [...draft.tool_names], supplier_operations: [options.target_operation], resource_bindings: draft.resource_bindings, source_scope: "private", review_definition_id: draft.review_definition_id, allow_descendants: draft.allow_descendants, expires_at: null, reason: draft.reason.trim() } });
  return { identity: { ...identity }, mappingId: options.mapping.id, body };
}
export function preparationOptionsQuery(identity: PreparationIdentity, mappingId: string, selectors: ResourceBindings, cursor?: string): string {
  const params = new URLSearchParams({ mapping_id: mappingId, record_id: identity.recordId, record_version: String(identity.recordVersion), grant_id: identity.grantId, provider_id: identity.providerId, source_scope: "private", review_limit: "20" });
  const names = { supplier_ids: "supplier_id", purchase_ids: "purchase_id", source_ids: "source_id", scope_keys: "scope_key", unit_ids: "unit_id" };
  for (const key of resourceFields) { if (!strings(selectors[key]) || selectors[key].length > 20) throw new Error("每类显式候选最多20项，且不能重复。"); for (const value of selectors[key]) params.append(names[key], value); }
  if (cursor) params.set("after_review_id", cursor);
  return `/proposal-tasks/options?${params}`;
}
export function parsePreparedResult(value: unknown, command: Pick<PreparationCommand, "identity" | "mappingId">): PreparedNodeResult {
  if (!object(value) || value.prepared !== true || typeof value.adopted !== "boolean" || typeof value.runnable !== "boolean" || !object(value.task) || !object(value.plan)) return invalid();
  const task = value.task, plan = value.plan, expected = command.identity;
  if (!id(task.id) || !integer(task.version) || task.scope !== "private" || task.enterprise_proposal_prepare_protocol !== "enterprise_proposal_preparation_v1" || !text(task.status) || !text(task.enterprise_proposal_state)
      || task.grant_id !== expected.grantId || task.provider_id !== expected.providerId || (expected.recordOwnerId && task.owner_id !== expected.recordOwnerId)
      || plan.protocol !== "enterprise_proposal_plan_v1" || plan.mapping_id !== command.mappingId || !integer(plan.mapping_revision) || plan.record_id !== expected.recordId || plan.record_version !== expected.recordVersion || plan.definition_id !== expected.definitionId || plan.definition_version !== expected.definitionVersion || plan.source_node_id !== expected.nodeId) return invalid();
  return { id: task.id, version: task.version, status: task.status, state: task.enterprise_proposal_state, adopted: value.adopted, runnable: value.runnable, mappingId: command.mappingId, mappingRevision: plan.mapping_revision, recordVersion: expected.recordVersion, nodeId: expected.nodeId,
    usable: !value.adopted && !value.runnable && task.status === "paused" && task.enterprise_proposal_state === "prepared" };
}
export function preparedTasksQuery(identity: PreparationIdentity, cursor?: string): string {
  const params = new URLSearchParams({ record_id: identity.recordId, record_version: String(identity.recordVersion), definition_id: identity.definitionId, node_id: identity.nodeId, grant_id: identity.grantId, provider_id: identity.providerId, limit: "20" });
  if (cursor) params.set("after_id", cursor);
  return `/proposal-tasks?${params}`;
}
export function parsePreparedTaskPage(value: unknown, expected: PreparationIdentity): PreparedTaskPage {
  if (!object(value) || value.configuration_only !== true || value.authority_ticket !== false || !Array.isArray(value.items) || value.items.length > 30 || typeof value.has_more !== "boolean" || (value.next_cursor !== null && !id(value.next_cursor)) || value.has_more !== (value.next_cursor !== null)) return invalid();
  const items = value.items.map(row => {
    if (!object(row) || !id(row.id) || !integer(row.version) || !text(row.status) || row.grant_id !== expected.grantId || row.provider_id !== expected.providerId || row.source_node_id !== expected.nodeId || !id(row.mapping_id) || !integer(row.mapping_revision) || typeof row.adopted !== "boolean" || typeof row.runnable !== "boolean" || !text(row.proposal_state)) return invalid();
    return { id: row.id, version: row.version, status: row.status, state: row.proposal_state, adopted: row.adopted, runnable: row.runnable, mappingId: row.mapping_id, mappingRevision: row.mapping_revision, recordVersion: expected.recordVersion, nodeId: expected.nodeId,
      usable: !row.adopted && !row.runnable && row.status === "paused" && row.proposal_state === "prepared" };
  });
  if (new Set(items.map(row => row.id)).size !== items.length) return invalid();
  return { items, next_cursor: value.next_cursor as string | null, has_more: value.has_more };
}
