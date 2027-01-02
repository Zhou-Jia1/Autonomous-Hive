import { object, string, version, workforceScope } from "./workforce-model";
import type { WorkforceIdentity } from "./workforce-model";
export interface WorkforcePending {
  scope: string;
  epoch: number;
  key: string;
  action: string;
  label: string;
}
export const workforcePendingKey = (identity: Required<WorkforceIdentity>) =>
  "hive:workforce:pending:" + workforceScope(identity);
export function retainWorkforcePending(
  identity: Required<WorkforceIdentity>,
  action: string,
  label: string,
  key = crypto.randomUUID(),
): WorkforcePending {
  if (!key || key.length > 160 || /\s/.test(key))
    throw new Error("原请求标识无效。");
  return {
    scope: workforceScope(identity),
    epoch: identity.identity_version,
    key,
    action,
    label,
  };
}
export function restoreWorkforcePending(
  raw: string | null,
  identity: Required<WorkforceIdentity>,
): WorkforcePending | null {
  if (!raw) return null;
  try {
    const v = object(JSON.parse(raw));
    if (
      v.scope !== workforceScope(identity) ||
      v.epoch !== identity.identity_version
    )
      return null;
    string(v.key);
    string(v.action);
    string(v.label);
    if (String(v.key).length > 160 || /\s/.test(String(v.key))) return null;
    return v as unknown as WorkforcePending;
  } catch {
    return null;
  }
}
export function verifyWorkforceReceipt(
  pending: WorkforcePending,
  value: unknown,
): Record<string, unknown> {
  const v = object(value);
  if (pending.action.startsWith("employee.")) {
    string(v.employee_id);
    version(v.version);
  } else if (pending.action.startsWith("binding.")) {
    string(v.binding_id);
    string(v.employee_id);
    version(v.version);
  } else if (pending.action === "evidence.create") {
    string(v.record_id);
    version(v.version);
  } else if (pending.action === "evidence.verify") {
    string(v.grant_id);
    string(v.receipt_id ?? v.id);
    if (!["checked", "insufficient"].includes(String(v.result)))
      throw new Error("核验结果响应不完整。");
  } else if (pending.action.startsWith("grant.")) {
    string(v.grant_id ?? v.id);
    version(v.version);
  } else if (pending.action.startsWith("summary.")) {
    string(v.summary_id ?? v.id);
    version(v.version);
  } else if (pending.action === "availability.revoke") {
    string(v.grant_id ?? v.id);
    version(v.version);
  } else throw new Error("未知人员办理结果类型。");
  return v;
}
export function verifyRecoveredWorkforceReceipt(
  pending: WorkforcePending,
  value: unknown,
): Record<string, unknown> | null {
  const v = object(value);
  if (v.found === false) return null;
  if (v.found !== true || v.action !== pending.action)
    throw new Error("原请求结果与办理动作不一致。");
  return verifyWorkforceReceipt(pending, v.receipt);
}

export function verifyWorkforceResolution(
  pending: WorkforcePending,
  value: unknown,
): "known_abandoned" | "known_committed" {
  const row = object(value);
  if (
    row.identity_version !== pending.epoch ||
    row.idempotency_key !== pending.key ||
    (row.found !== undefined && row.found !== true) ||
    !["known_abandoned", "known_committed"].includes(String(row.state))
  )
    throw new Error("原请求确认状态与当前身份或原标识不一致，请保留原请求。");
  return row.state as "known_abandoned" | "known_committed";
}
