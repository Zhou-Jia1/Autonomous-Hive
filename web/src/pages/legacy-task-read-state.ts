import { ApiRequestError } from "../api";
import type { Entity } from "../api";

export function legacyReadDenied(cause: unknown, rootMissing = false): boolean {
  const status = cause && typeof cause === "object" && "status" in cause ? cause.status : null;
  return status === 401 || status === 403 || (rootMissing && status === 404) || (status === 200 && cause instanceof ApiRequestError);
}

export interface LegacyTaskReadToken {
  readonly signal: AbortSignal;
  readonly generation: number;
  isCurrent(): boolean;
  finish(): void;
  cancel(): void;
}
export interface LegacyTaskReadGate {
  readonly generation: number;
  begin(lane: string): LegacyTaskReadToken;
  watch<T>(token: LegacyTaskReadToken, promise: Promise<T>, options?: { rootMissing?: boolean }): Promise<T>;
  invalidate(): void;
}

/** Only GETs belong here. A rejection invalidates every readonly child lane. */
export function createLegacyTaskReadGate(onDenied: (cause: unknown) => void): LegacyTaskReadGate {
  let generation = 0, serial = 0;
  const latest = new Map<string, number>(), active = new Map<string, AbortController>();
  function invalidate() {
    generation++;
    for (const controller of active.values()) controller.abort();
    active.clear(); latest.clear();
  }
  return {
    get generation() { return generation; },
    begin(lane) {
      active.get(lane)?.abort();
      const controller = new AbortController(), captured = generation, number = ++serial;
      active.set(lane, controller); latest.set(lane, number);
      return { signal: controller.signal, generation: captured,
        isCurrent: () => captured === generation && latest.get(lane) === number && !controller.signal.aborted,
        finish() { if (active.get(lane) === controller) active.delete(lane); },
        cancel() { controller.abort(); if (active.get(lane) === controller) active.delete(lane); },
      };
    },
    async watch(token, promise, options = {}) {
      try { return await promise; }
      catch (cause) {
        if (token.isCurrent() && legacyReadDenied(cause, options.rootMissing)) { invalidate(); onDenied(cause); }
        throw cause;
      }
    },
    invalidate,
  };
}

export function readableLegacyTask(value: unknown, identifier: string): Entity {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new ApiRequestError("Incomplete task response.", 200);
  const task = value as Entity;
  if (task.id !== identifier || typeof task.title !== "string" || typeof task.goal !== "string"
      || typeof task.status !== "string" || !Number.isSafeInteger(task.version) || task.version < 1 || task.can_read === false)
    throw new ApiRequestError("No readable task content in this response. Check your access.", 200);
  return task;
}

/** A control reply proves only these metadata fields, never goal/output/receipt. */
export function legacyControlMetadata(value: unknown, identifier: string): Entity {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new ApiRequestError("Incomplete control response. The result is unconfirmed.", 200);
  const row = value as Entity;
  if (row.id !== identifier || typeof row.status !== "string" || !Number.isSafeInteger(row.version) || row.version < 1)
    throw new ApiRequestError("The response belongs to another task. The result is unconfirmed.", 200);
  const result: Entity = { id: identifier, version: row.version, status: row.status };
  if (typeof row.mode === "string") result.mode = row.mode;
  if (typeof row.can_read === "boolean") result.can_read = row.can_read;
  if (typeof row.enterprise_proposal_prepare_protocol === "string") result.enterprise_proposal_prepare_protocol = row.enterprise_proposal_prepare_protocol;
  if (Number.isSafeInteger(row.enterprise_proposal_control_epoch) && row.enterprise_proposal_control_epoch >= 0) result.enterprise_proposal_control_epoch = row.enterprise_proposal_control_epoch;
  return result;
}

export interface LegacyControlAttempt { owner: string; taskId: string; serial: string; body: string; action: string }
const attempts = new Map<string, LegacyControlAttempt[]>();
const scope = (owner: string, taskId: string) => JSON.stringify([owner, taskId]);
export const pendingLegacyControls = (owner: string, taskId: string): LegacyControlAttempt[] => attempts.get(scope(owner, taskId)) ?? [];
export function beginLegacyControl(owner: string, taskId: string, body: { action: string; mode?: string }): LegacyControlAttempt {
  const attempt = { owner, taskId, serial: crypto.randomUUID(), body: JSON.stringify(body), action: body.action };
  attempts.set(scope(owner, taskId), [...pendingLegacyControls(owner, taskId), attempt]);
  return attempt;
}
export function finishLegacyControl(attempt: LegacyControlAttempt): boolean {
  const key = scope(attempt.owner, attempt.taskId), old = attempts.get(key) ?? [];
  const current = old.find(row => row.serial === attempt.serial && row.body === attempt.body);
  if (!current) return false;
  const remaining = old.filter(row => row !== current);
  if (remaining.length) attempts.set(key, remaining); else attempts.delete(key);
  return true;
}
export function clearLegacyControlAttempts(): void { attempts.clear(); }
