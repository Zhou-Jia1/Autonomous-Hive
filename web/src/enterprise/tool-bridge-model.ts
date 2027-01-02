export interface ResourceBindings {
  supplier_ids: string[]; purchase_ids: string[]; scope_keys: string[];
  source_ids: string[]; unit_ids: string[]; unit_root_operations: string[];
}
export const emptyBindings = (): ResourceBindings => ({ supplier_ids: [], purchase_ids: [], scope_keys: [], source_ids: [], unit_ids: [], unit_root_operations: [] });
export interface BusinessDelegation {
  id: string; version: number; authority_epoch: number; revoked: boolean; expires_at: number | null;
  tool_names: string[]; supplier_operations: string[]; source_scope: "private" | "team";
  allow_descendants: boolean; resource_bindings?: ResourceBindings;
  review_binding?: { id?: string; reviewer_user_ids?: string[] } | null;
}
export interface BusinessTask {
  id: string; version: number; title?: string; status: string; mode: string; can_read: boolean; can_bind?: boolean;
  enterprise_delegation_id?: string; delegation?: BusinessDelegation;
  enterprise_proposal_prepare_protocol?: string; enterprise_proposal_control_epoch?: number; can_resume?: boolean;
}
export interface ResourceOption { id: string; title?: string; name?: string; code?: string; scope_key?: string; region?: string; version?: number }
export interface BridgeOptions {
  task: BusinessTask; grant_active: boolean; message?: string;
  tools: { name: string; title: string; summary: string }[]; operations: string[];
  resources: { suppliers?: ResourceOption[]; purchases?: ResourceOption[]; units?: ResourceOption[]; scopes?: ResourceOption[]; sources?: ResourceOption[] };
  review_definitions: { id: string; name: string; version: number; reviewer_user_ids: string[] }[];
}
export interface DelegationDraft {
  tool_names: string[]; supplier_operations: string[]; resource_bindings: ResourceBindings;
  allow_descendants: boolean; source_scope: "private" | "team"; review_definition_id: string;
  expires_at: string; reason: string;
}
export const emptyDraft = (): DelegationDraft => ({ tool_names: [], supplier_operations: [], resource_bindings: emptyBindings(), allow_descendants: false, source_scope: "private", review_definition_id: "", expires_at: "", reason: "" });
export const taskState = (value: string) => ({ paused: "已暂停", queued: "等待执行", running: "执行中", waiting_review: "等待业务审批", waiting_proposal: "等待业务提案办理", waiting_input: "等待补充材料", waiting_children: "等待子任务", waiting_dependencies: "等待依赖", blocked: "需要处理", completed: "已完成", cancelled: "已取消", failed: "执行失败" }[value] ?? "等待状态更新");
export function selected(values: string[], id: string, checked: boolean) { return checked ? [...new Set([...values, id])] : values.filter(value => value !== id); }
export function draftFrom(options: BridgeOptions): DelegationDraft {
  const old = options.task.delegation;
  return { ...emptyDraft(), ...(old ? { tool_names: [...old.tool_names], supplier_operations: [...old.supplier_operations], resource_bindings: old.resource_bindings ?? emptyBindings(), allow_descendants: old.allow_descendants, source_scope: old.source_scope,
    review_definition_id: old.review_binding?.id ?? "", expires_at: old.expires_at ? new Date(old.expires_at * 1000 - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16) : "" } : {}) };
}
export function constrainDraft(draft: DelegationDraft, options: BridgeOptions): DelegationDraft {
  const resources = options.resources;
  const ids: Record<keyof ResourceBindings, string[]> = {
    supplier_ids: (resources.suppliers ?? []).map(row => row.id), purchase_ids: (resources.purchases ?? []).map(row => row.id),
    unit_ids: (resources.units ?? []).map(row => row.id), source_ids: (resources.sources ?? []).map(row => row.id),
    scope_keys: (resources.scopes ?? []).map(row => row.scope_key!).filter(Boolean),
    unit_root_operations: options.operations.filter(op => ["category_define", "scope_policy"].includes(op)),
  };
  const bindings = emptyBindings();
  for (const field of Object.keys(bindings) as (keyof ResourceBindings)[]) bindings[field] = draft.resource_bindings[field].filter(id => ids[field].includes(id));
  bindings.unit_root_operations = bindings.unit_ids.length ? bindings.unit_root_operations.filter(op => draft.supplier_operations.includes(op)) : [];
  return { ...draft, tool_names: draft.tool_names.filter(name => options.tools.some(tool => tool.name === name)), supplier_operations: draft.supplier_operations.filter(op => options.operations.includes(op)), resource_bindings: bindings };
}

export interface PendingBridgeCommand { owner: string; path: string; method: "POST" | "PATCH"; body: string; kind: "task" | "bind" | "narrow" | "revoke" | "control" | "mapping_publish" | "mapping_revoke"; taskId?: string; label: string; observedProposalControlEpoch?: number }
export type TaskControlAction = "pause" | "resume" | "cancel";
export const isPreparedTask = (task: BusinessTask) => task.enterprise_proposal_prepare_protocol === "enterprise_proposal_preparation_v1";
const validEpoch = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
function proposalControlEpoch(task: BusinessTask): number | null {
  if (!isPreparedTask(task)) return null;
  const value = task.enterprise_proposal_control_epoch === undefined ? 0 : task.enterprise_proposal_control_epoch;
  return validEpoch(value) ? value : null;
}
function preparedControl(command: PendingBridgeCommand, task: BusinessTask): boolean {
  return command.observedProposalControlEpoch !== undefined || task.enterprise_proposal_prepare_protocol !== undefined;
}
function advancedProposalStop(command: PendingBridgeCommand, task: BusinessTask): boolean {
  const epoch = proposalControlEpoch(task);
  return validEpoch(command.observedProposalControlEpoch) && epoch !== null && epoch > command.observedProposalControlEpoch;
}
export function canResumeTask(task: BusinessTask): boolean {
  if (!task.can_read || !task.delegation || task.delegation.revoked) return false;
  if (task.enterprise_proposal_prepare_protocol !== undefined) return isPreparedTask(task) && ["paused", "blocked"].includes(task.status) && task.can_resume === true;
  return task.status === "paused";
}
export const taskPauseLabel = (task: BusinessTask) => isPreparedTask(task) && task.status === "paused" ? "保持暂停" : "暂停任务";
export function taskControlCommand(owner: string, task: BusinessTask, action: TaskControlAction): PendingBridgeCommand {
  const command: PendingBridgeCommand = { owner, path: `/enterprise/tool-bridge/tasks/${encodeURIComponent(task.id)}/actions`, method: "POST", kind: "control", taskId: task.id,
    body: JSON.stringify({ action, version: task.version }), label: action === "pause" ? taskPauseLabel(task) : action === "resume" ? "继续执行" : "取消任务" };
  if (action !== "cancel") { const epoch = proposalControlEpoch(task); if (epoch !== null) command.observedProposalControlEpoch = epoch; }
  return command;
}
// In-memory only: original unknown requests survive page navigation, never enter browser storage.
const pending = new Map<string, PendingBridgeCommand[]>();
const closed = new Map<string, { command: PendingBridgeCommand; resolution: string }[]>();
export const pendingBridgeCommands = (owner: string) => pending.get(owner) ?? [];
export const closedBridgeCommands = (owner: string) => closed.get(owner) ?? [];
export const pendingBridgeCommand = (owner: string) => pendingBridgeCommands(owner).at(-1) ?? null;
const sameCommand = (a: PendingBridgeCommand, b: PendingBridgeCommand) => a.path === b.path && a.method === b.method && a.body === b.body;
export function saveBridgeCommand(command: PendingBridgeCommand) { const old = pendingBridgeCommands(command.owner); if (!old.some(row => sameCommand(row, command))) pending.set(command.owner, [...old, command]); }
export function clearBridgeCommand(owner?: string, command?: PendingBridgeCommand) { if (owner && command) pending.set(owner, pendingBridgeCommands(owner).filter(row => !sameCommand(row, command))); else if (owner) { pending.delete(owner); closed.delete(owner); } else { pending.clear(); closed.clear(); } }
export function independentStop(command: PendingBridgeCommand): boolean {
  if (command.kind === "revoke" || command.kind === "mapping_revoke") return true;
  try { return command.kind === "control" && ["pause", "cancel"].includes(JSON.parse(command.body).action); }
  catch { return false; }
}
export function blockingBridgeCommand(command: PendingBridgeCommand): PendingBridgeCommand | undefined {
  if (independentStop(command)) return undefined;
  return pendingBridgeCommands(command.owner).find(old => !old.taskId || (command.kind !== "task" && old.taskId === command.taskId));
}
export function supersededReason(command: PendingBridgeCommand, current: BusinessTask): string | null {
  if (current.id !== command.taskId) return null;
  if (current.status === "cancelled") return "任务已由后续操作取消；原请求结果未确认，不再作为待执行操作。";
  if (current.delegation?.revoked && ["bind", "narrow"].includes(command.kind)) return "业务委托已撤销；原请求结果未确认，已不再授予执行权。";
  if (command.kind === "control") {
    const body = JSON.parse(command.body);
    if (body.action === "resume" && current.delegation?.revoked) return "业务委托已撤销；原继续请求结果未确认，不再授予业务执行权。";
    if (body.action === "resume" && preparedControl(command, current) && advancedProposalStop(command, current)) return "后续停止代际已经推进；原继续请求结果未确认，后续停止优先。";
    if (body.action === "resume" && !preparedControl(command, current) && current.status === "paused" && current.version > body.version) return "任务当前已暂停；原继续请求结果未确认，后续停止优先。";
  }
  return null;
}
export function archiveSupersededCommands(owner: string, current: BusinessTask): number {
  let count = 0;
  for (const command of pendingBridgeCommands(owner)) {
    const resolution = supersededReason(command, current);
    if (!resolution) continue;
    closed.set(owner, [...closedBridgeCommands(owner), { command, resolution }]);
    clearBridgeCommand(owner, command); count++;
  }
  return count;
}
export function completedControl(command: PendingBridgeCommand, task: BusinessTask): boolean {
  if (task.id !== command.taskId) return false;
  const body = JSON.parse(command.body);
  if (command.kind === "revoke") return task.delegation?.revoked === true;
  if (command.kind === "control") {
    if (body.action === "pause") return task.status === "paused" && (!preparedControl(command, task) || advancedProposalStop(command, task));
    if (body.action === "cancel") return task.status === "cancelled";
    if (body.action !== "resume") return false;
    if (preparedControl(command, task)) {
      if (!validEpoch(command.observedProposalControlEpoch) || proposalControlEpoch(task) !== command.observedProposalControlEpoch || task.delegation?.revoked
          || !validEpoch(body.version) || body.version < 1 || !validEpoch(task.version) || task.version <= body.version) return false;
      return ["queued", "running", "waiting_review", "waiting_children", "completed", "waiting_proposal", "waiting_input"].includes(task.status);
    }
    return ["queued", "running", "waiting_review", "waiting_children", "completed"].includes(task.status);
  }
  if (command.kind !== "narrow" || !task.can_read || !task.delegation) return false;
  const current = task.delegation;
  if (current.version <= body.version) return false;
  const sameSet = (a: string[], b: string[]) => a.length === b.length && a.every(value => b.includes(value));
  return sameSet(current.tool_names, body.tool_names) && sameSet(current.supplier_operations, body.supplier_operations)
    && current.allow_descendants === body.allow_descendants && current.expires_at === body.expires_at
    && !!current.resource_bindings && (Object.keys(emptyBindings()) as (keyof ResourceBindings)[]).every(key => sameSet(current.resource_bindings![key], body.resource_bindings[key]));
}
