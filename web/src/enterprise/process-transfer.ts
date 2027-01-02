import type { Member, ProcessInstance } from "./api";

export function canHandleApproval(process: ProcessInstance, userId: string): boolean {
  return process.status === "waiting_approval" &&
    Boolean(process.assignee_ids?.includes(userId)) &&
    !(process.approvals?.[process.current_node || ""] || []).includes(userId);
}

export function transferCandidates(process: ProcessInstance, members: Member[], userId: string): Member[] {
  const excluded = new Set([userId, ...(process.assignee_ids || []),
    ...(process.approvals?.[process.current_node || ""] || [])]);
  if (process.record_scope === "private") return [];
  return members.filter((member) => {
    const id = member.user_id || member.id;
    return member.enabled !== false && Boolean(id) && !excluded.has(id!);
  });
}

export function transferRequest(process: ProcessInstance, targetId: string, reason: string) {
  if (!targetId) throw new Error("请选择接收审批的成员。");
  if (!reason.trim()) throw new Error("请填写转交原因。");
  return { action: "transfer", version: process.version, target_user_id: targetId, comment: reason.trim() };
}
