import { RequestError } from "./api";
import { createMappingReadGate } from "./proposal-mapping-model";

export interface TaskMaterial { id: string; task_id: string; name: string; bytes: number; sha256: string }
export interface TaskMaterialFile { name: string; size: number }
export interface TaskMaterialAttempt {
  readonly owner: string; readonly taskId: string; readonly serial: string;
  readonly name: string; readonly bytes: number; readonly sha256: string; readonly beforeIds: readonly string[];
}
const maximum = 100_000_000;
const attempts = new Map<string, TaskMaterialAttempt>();
const slot = (owner: string, taskId: string) => JSON.stringify([owner, taskId]);
const text = (value: unknown): value is string => typeof value === "string" && !!value.trim() && value.length <= 200 && !/[\x00-\x1f]/.test(value);
const digest = (value: unknown): value is string => typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
const invalid = (): never => { throw new Error("任务附件响应不完整或与当前任务不符，请重新核验。"); };

function parseMaterial(value: unknown, taskId: string): TaskMaterial {
  if (!value || typeof value !== "object" || Array.isArray(value)) return invalid();
  const row = value as Record<string, unknown>;
  if (!text(row.id) || row.task_id !== taskId || !text(row.name) || !Number.isSafeInteger(row.bytes) || typeof row.bytes !== "number" || row.bytes < 0 || row.bytes > maximum || !digest(row.sha256)) return invalid();
  return { id: row.id, task_id: taskId, name: row.name, bytes: row.bytes, sha256: row.sha256 };
}
export function parseTaskMaterials(value: unknown, taskId: string): TaskMaterial[] {
  if (!text(taskId) || !Array.isArray(value) || value.length > 1000) return invalid();
  const rows = value.map(item => parseMaterial(item, taskId));
  if (new Set(rows.map(row => row.id)).size !== rows.length) return invalid();
  return rows;
}
export function validateTaskMaterialFile(file: TaskMaterialFile): void {
  if (!text(file.name) || file.name.length > 180 || file.name !== file.name.replace(/[. ]+$/, "") || /[\\/:*?"<>|]/.test(file.name) || /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$/i.test(file.name) || !Number.isSafeInteger(file.size) || file.size <= 0 || file.size > maximum) throw new Error("请选择非空的常规文件，文件名不能含路径、设备名或末尾空格/点，最大100 MB。");
}
export async function taskMaterialDigest(file: Blob): Promise<string> {
  const hash = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(hash), part => part.toString(16).padStart(2, "0")).join("");
}
export function pendingTaskMaterialAttempt(owner: string, taskId: string): TaskMaterialAttempt | null { return attempts.get(slot(owner, taskId)) ?? null; }
export function beginTaskMaterialAttempt(owner: string, taskId: string, file: TaskMaterialFile, sha256: string, before: readonly TaskMaterial[]): TaskMaterialAttempt {
  if (!text(owner) || !text(taskId) || !digest(sha256)) throw new Error("任务附件上下文或SHA不完整。");
  validateTaskMaterialFile(file);
  if (pendingTaskMaterialAttempt(owner, taskId)) throw new Error("当前任务仍有待核验上传，不能重复提交。");
  const rows = parseTaskMaterials(before, taskId);
  const attempt = Object.freeze({ owner, taskId, serial: crypto.randomUUID(), name: file.name, bytes: file.size, sha256, beforeIds: Object.freeze(rows.map(row => row.id)) });
  attempts.set(slot(owner, taskId), attempt); return attempt;
}
export function finishTaskMaterialAttempt(attempt: TaskMaterialAttempt): boolean {
  if (pendingTaskMaterialAttempt(attempt.owner, attempt.taskId)?.serial !== attempt.serial) return false;
  attempts.delete(slot(attempt.owner, attempt.taskId)); return true;
}
/** Explicit identity cleanup only; view unmount and access loss must retain unknown outcomes. */
export function clearTaskMaterialAttempts(owner?: string): void { for (const [key, attempt] of attempts) if (!owner || attempt.owner === owner) attempts.delete(key); }
export function confirmTaskMaterialUpload(attempt: TaskMaterialAttempt, value: unknown): TaskMaterial {
  const row = parseMaterial(value, attempt.taskId);
  if (attempt.beforeIds.includes(row.id) || row.name !== attempt.name || row.bytes !== attempt.bytes || row.sha256 !== attempt.sha256) return invalid();
  return row;
}
export function reconcileTaskMaterialAttempt(attempt: TaskMaterialAttempt, value: unknown): { status: "confirmed"; material: TaskMaterial } | { status: "not_found" | "ambiguous" } {
  const rows = parseTaskMaterials(value, attempt.taskId).filter(row => !attempt.beforeIds.includes(row.id) && row.name === attempt.name && row.bytes === attempt.bytes && row.sha256 === attempt.sha256);
  return rows.length === 1 ? { status: "confirmed", material: rows[0] } : { status: rows.length ? "ambiguous" : "not_found" };
}
export function definitiveTaskMaterialFailure(cause: unknown): boolean {
  return cause instanceof RequestError && [400, 404, 409, 413, 415, 422].includes(cause.status);
}
export const createTaskMaterialReadGate = createMappingReadGate;

async function responseError(response: Response): Promise<never> {
  const body = await response.json().catch(() => null);
  throw new RequestError(typeof body?.detail === "string" ? body.detail : `附件请求失败（HTTP ${response.status}），请重新核验。`, response.status);
}
async function materialJson(response: Response): Promise<unknown> {
  if (!response.ok) return responseError(response);
  return response.json().catch(() => { throw new RequestError("附件响应不完整，上传结果仍需核对。", response.status); });
}
export async function fetchTaskMaterials(taskId: string, signal?: AbortSignal): Promise<unknown> {
  return materialJson(await fetch(`/api/tasks/${encodeURIComponent(taskId)}/materials`, { credentials: "same-origin", cache: "no-store", signal }));
}
export async function uploadTaskMaterial(taskId: string, file: File): Promise<unknown> {
  const body = new FormData(); body.append("file", file);
  // Mutation deliberately has no GET cancellation signal, JSON header, or invented idempotency key.
  return materialJson(await fetch(`/api/tasks/${encodeURIComponent(taskId)}/materials`, { method: "POST", credentials: "same-origin", cache: "no-store", body }));
}
export async function downloadTaskMaterial(material: TaskMaterial, signal?: AbortSignal): Promise<Blob> {
  const response = await fetch(`/api/materials/${encodeURIComponent(material.id)}/download`, { credentials: "same-origin", cache: "no-store", signal });
  if (!response.ok) return responseError(response);
  const blob = await response.blob();
  if (blob.size !== material.bytes || await taskMaterialDigest(blob) !== material.sha256) throw new Error("下载原件的字节或SHA与当前服务器元数据不一致，请重新核验。");
  return blob;
}
