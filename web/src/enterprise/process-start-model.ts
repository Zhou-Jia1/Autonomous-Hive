import type { BusinessRecord, ProcessDefinition, ProcessInstance } from "./api";
import type { PreparationPanelState } from "./proposal-execution-model";

export interface ProcessStartContext { owner: string; recordId: string; recordVersion: number; definitionId: string; definitionVersion: number; grantId: string; providerId: string }
export interface ProcessStartCommand { readonly context: Readonly<ProcessStartContext>; readonly body: string }
const pending = new Map<string, ProcessStartCommand>();
const slot = (context: Pick<ProcessStartContext, "owner" | "recordId">) => JSON.stringify([context.owner, context.recordId]);
export function ownsProcessStart(command: ProcessStartCommand, context: Pick<ProcessStartContext, "owner" | "recordId">): boolean { return slot(command.context) === slot(context); }
export function pendingProcessStart(context: Pick<ProcessStartContext, "owner" | "recordId">): ProcessStartCommand | null { return pending.get(slot(context)) ?? null; }
export function sameProcessStartContext(command: ProcessStartCommand, context: ProcessStartContext): boolean {
  return Object.keys(command.context).every(key => command.context[key as keyof ProcessStartContext] === context[key as keyof ProcessStartContext]);
}
export function processStartContext(owner: string, record: Pick<BusinessRecord, "id" | "version">, definition: Pick<ProcessDefinition, "id" | "version">, grantId: string, providerId: string): ProcessStartContext {
  return { owner, recordId: record.id, recordVersion: record.version, definitionId: definition.id, definitionVersion: definition.version, grantId, providerId };
}
export function processStartCommand(context: ProcessStartContext, tasks: Record<string, string>, state: PreparationPanelState, idempotencyKey: string): ProcessStartCommand {
  if (!context.owner || !context.recordId || !context.definitionId || !idempotencyKey || state.busy || state.pending || state.incomplete) throw new Error("请先核对尚未完成的准备操作。");
  if (pendingProcessStart(context)) throw new Error("此业务记录仍有原发起请求待核对。");
  const entries = Object.entries(tasks).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0);
  if (entries.some(([node, task]) => !node || typeof task !== "string" || !task)) throw new Error("只能采用实际已准备任务。");
  if (entries.length && (!context.grantId || !context.providerId)) throw new Error("采用准备任务须明确模型与授权。");
  return Object.freeze({ context: Object.freeze({ ...context }), body: JSON.stringify({ definition_id: context.definitionId, record_id: context.recordId,
    ...(context.grantId ? { grant_id: context.grantId } : {}), ...(context.providerId ? { provider_id: context.providerId } : {}),
    ...(entries.length ? { prepared_ai_tasks: Object.fromEntries(entries) } : {}), idempotency_key: idempotencyKey }) });
}
export function saveProcessStart(command: ProcessStartCommand): void {
  const old = pendingProcessStart(command.context);
  if (old && old.body !== command.body) throw new Error("不能替换尚未核对的原发起请求。");
  pending.set(slot(command.context), command);
}
export function clearProcessStart(command: ProcessStartCommand): void { if (pendingProcessStart(command.context)?.body === command.body) pending.delete(slot(command.context)); }
export function confirmProcessStart(raw: unknown, command: ProcessStartCommand): ProcessInstance {
  if (!raw || typeof raw !== "object") throw new Error("尚未取得可核对的实际流程。");
  const item = raw as ProcessInstance;
  if (typeof item.id !== "string" || !item.id || !Number.isInteger(item.version) || item.version < 1 || item.record_id !== command.context.recordId || item.definition_id !== command.context.definitionId) throw new Error("实际流程与原发起请求不匹配，原请求保留待核对。");
  return item;
}
