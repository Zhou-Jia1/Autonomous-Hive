export interface HandoverRecord { record_id: string; title: string; object_key: string; version: number }
export interface OffboardingReport {
  member: { user_id: string; name: string; email?: string; role: string };
  can_remove: boolean;
  blocker_count: number;
  private_blocker_count: number;
  blockers: Array<{ code: string; label: string; count: number; private_count: number; resolution: string;
    items: Array<{ id: string; kind: string; title: string; version: number }> }>;
  handoverable_records: HandoverRecord[];
  checked_at: string;
}
export interface HandoverCommand {
  source_user_id: string; target_user_id: string;
  records: Array<{ record_id: string; version: number }>;
  reason: string; idempotency_key: string;
}

export function handoverRequest(report: OffboardingReport, target: string, selected: string[], reason: string, key: string): HandoverCommand {
  if (!target || target === report.member.user_id) throw new Error("请选择另一位有效团队成员接收职责。");
  if (!selected.length) throw new Error("请选择本次交接的团队业务记录。");
  if (!reason.trim()) throw new Error("请填写职责交接原因。");
  const records = [...new Set(selected)].map((id) => {
    const record = report.handoverable_records.find((item) => item.record_id === id);
    if (!record) throw new Error("所选记录已不在可交接范围，请重新核查。");
    return { record_id: id, version: record.version };
  });
  return { source_user_id: report.member.user_id, target_user_id: target, records, reason: reason.trim(), idempotency_key: key };
}

export function restoreHandover(raw: string | null): HandoverCommand | null {
  if (!raw) return null;
  try {
    const value = JSON.parse(raw) as HandoverCommand;
    if (!value || typeof value.source_user_id !== "string" || !value.source_user_id ||
      typeof value.target_user_id !== "string" || !value.target_user_id || value.target_user_id === value.source_user_id ||
      typeof value.reason !== "string" || !value.reason.trim() || typeof value.idempotency_key !== "string" || !value.idempotency_key ||
      !Array.isArray(value.records) || !value.records.length || !value.records.every((item) =>
        typeof item.record_id === "string" && item.record_id && Number.isInteger(item.version) && item.version >= 1)) return null;
    return { source_user_id: value.source_user_id, target_user_id: value.target_user_id, reason: value.reason,
      idempotency_key: value.idempotency_key, records: value.records.map(({ record_id, version }) => ({ record_id, version })) };
  } catch { return null; }
}
