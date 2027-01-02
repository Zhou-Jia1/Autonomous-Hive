export interface HandoverView {
  task_id: string; task_version: number; task_status: string; proposal_state: string; control_epoch: number;
  available: boolean; accepted: boolean; status: "not_available" | "approved_handover" | "accepted_handover"; domain_application_proven: false;
  basis_digest?: string; proposal_version?: number; parent_version?: number; proposal_id?: string; parent_process_id?: string;
  source_id?: string; source_version?: number; review_process_id?: string; review_version?: number; publication_id?: string; acceptance_id?: string;
  material?: { id: string; name: string; sha256: string; bytes: number; version: number };
}
export interface HandoverCommand { readonly owner: string; readonly taskId: string; readonly body: string }
const pending = new Map<string, HandoverCommand>();
const key = (owner: string, taskId: string) => JSON.stringify([owner, taskId]);
const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
const text = (value: unknown): value is string => typeof value === "string" && !!value.trim();
const integer = (value: unknown, minimum = 1): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= minimum;
const sha = (value: unknown): value is string => typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
export function parseHandoverView(raw: unknown, taskId: string): HandoverView {
  if (!object(raw) || raw.task_id !== taskId || !integer(raw.task_version) || !integer(raw.control_epoch, 0) || !text(raw.task_status) || !text(raw.proposal_state)
      || typeof raw.available !== "boolean" || typeof raw.accepted !== "boolean" || raw.domain_application_proven !== false || (raw.available && raw.accepted)
      || !["not_available", "approved_handover", "accepted_handover"].includes(String(raw.status))) throw new Error("交接状态协议无法完整核对。");
  const view: HandoverView = { task_id: taskId, task_version: raw.task_version, task_status: raw.task_status, proposal_state: raw.proposal_state,
    control_epoch: raw.control_epoch, available: raw.available, accepted: raw.accepted, status: raw.status as HandoverView["status"], domain_application_proven: false };
  if (!raw.available && !raw.accepted) return view;
  if (!sha(raw.basis_digest) || !integer(raw.proposal_version) || !integer(raw.parent_version) || !integer(raw.source_version) || !integer(raw.review_version)
      || !text(raw.proposal_id) || !text(raw.parent_process_id) || !text(raw.source_id) || !text(raw.review_process_id) || !text(raw.publication_id)
      || !object(raw.material) || !text(raw.material.id) || !text(raw.material.name) || !sha(raw.material.sha256) || !integer(raw.material.bytes) || !integer(raw.material.version)
      || (raw.accepted && (!text(raw.acceptance_id) || raw.status !== "accepted_handover" || raw.task_status !== "completed"))
      || (raw.available && (raw.status !== "approved_handover" || raw.task_status !== "waiting_proposal")) || raw.proposal_state !== "approved_handover") throw new Error("交接的实际提案、审核或原件依据不完整。");
  return { ...view, basis_digest: raw.basis_digest, proposal_version: raw.proposal_version, parent_version: raw.parent_version,
    proposal_id: raw.proposal_id, parent_process_id: raw.parent_process_id, source_id: raw.source_id, source_version: raw.source_version,
    review_process_id: raw.review_process_id, review_version: raw.review_version, publication_id: raw.publication_id,
    ...(raw.accepted ? { acceptance_id: raw.acceptance_id as string } : {}),
    material: { id: raw.material.id, name: raw.material.name, sha256: raw.material.sha256, bytes: raw.material.bytes, version: raw.material.version } };
}
export function pendingHandover(owner: string, taskId: string): HandoverCommand | null { return pending.get(key(owner, taskId)) ?? null; }
export function handoverCommand(owner: string, view: HandoverView, reason: string, checked: boolean, idempotencyKey: string): HandoverCommand {
  if (!owner || !checked || !reason.trim() || reason.length > 2000 || !idempotencyKey || !view.available || view.accepted || pendingHandover(owner, view.task_id)) throw new Error("请先核对可交接状态并明确验收范围。");
  const current = parseHandoverView(view, view.task_id);
  return Object.freeze({ owner, taskId: current.task_id, body: JSON.stringify({ task_version: current.task_version, proposal_version: current.proposal_version,
    parent_version: current.parent_version, control_epoch: current.control_epoch, basis_digest: current.basis_digest,
    acceptance: "approved_proposal_handover", reason: reason.trim(), idempotency_key: idempotencyKey }) });
}
export function saveHandover(command: HandoverCommand): void {
  const old = pendingHandover(command.owner, command.taskId);
  if (old && old.body !== command.body) throw new Error("原交接验收请求尚未核对，不能换键或改正文。");
  pending.set(key(command.owner, command.taskId), command);
}
export function clearHandover(command: HandoverCommand): void { if (pendingHandover(command.owner, command.taskId)?.body === command.body) pending.delete(key(command.owner, command.taskId)); }
