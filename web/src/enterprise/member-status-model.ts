import type { Member } from "./api";

export function memberEnabled(member: Member): boolean {
  return member.enabled !== false;
}

export function memberStatusRequest(member: Member, enabled: boolean, reason: string) {
  const trimmed = reason.trim();
  if (!trimmed) throw new Error("请填写账号状态变更原因。");
  if (trimmed.length > 2000) throw new Error("状态变更原因最多2000字。");
  if (memberEnabled(member) === enabled) throw new Error("账号状态已变化，请刷新后再操作。");
  return { enabled, version: member.status_version ?? 0, reason: trimmed };
}

export function activeMemberOptions(members: Member[]): Member[] {
  return members.filter(memberEnabled);
}
