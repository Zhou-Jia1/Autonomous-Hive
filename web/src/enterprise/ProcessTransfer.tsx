import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { create } from "./api";
import type { Member, ProcessInstance } from "./api";
import { canHandleApproval, transferCandidates, transferRequest } from "./process-transfer";
import { notifyWorkSourceAccess } from "./work-center-model";

export function ProcessTransfer({ process, userId, members, disabled, onChanged, onAccessLost }: {
  process: ProcessInstance;
  userId: string;
  members: Member[];
  disabled?: boolean;
  onChanged: () => void;
  onAccessLost?: (cause:unknown)=>void;
}) {
  const [targetId, setTargetId] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const inFlight = useRef(false);
  if (!canHandleApproval(process, userId)) return null;
  const candidates = transferCandidates(process, members, userId);
  if (!candidates.length) return <p className="ent-muted">当前没有可转交的成员。</p>;
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError("");
    try {
      if (!candidates.some((member) => (member.user_id || member.id) === targetId)) {
        throw new Error("接收人已不在可转交范围，请重新选择。");
      }
      const result = await create(`/processes/${encodeURIComponent(process.id)}/actions`, transferRequest(process, targetId, reason));
      if (notifyWorkSourceAccess(result,onAccessLost)) return;
      setReason("");
      setTargetId("");
      onChanged();
    } catch (cause) {
      notifyWorkSourceAccess(cause,onAccessLost);
      setError((cause as Error).message);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  return <details className="ent-transfer">
    <summary>转交当前审批</summary>
    <p className="ent-muted">将你的待办转交给团队成员；会保留转交记录和其他会签人的意见。</p>
    <form onSubmit={submit}>
      <fieldset disabled={disabled || busy}>
        <label>接收人<select aria-label="接收人" required value={targetId} onChange={(event) => setTargetId(event.target.value)}>
          <option value="">选择接收成员</option>
          {candidates.map((member) => <option key={member.user_id || member.id} value={member.user_id || member.id}>
            {member.name}{member.email ? ` · ${member.email}` : ""}
          </option>)}
        </select></label>
        <label>转交原因<textarea required maxLength={4000} rows={2} value={reason}
          onChange={(event) => setReason(event.target.value)} placeholder="说明由该成员接续处理的原因" /></label>
        <div className="ent-form-actions"><button className="ent-button" disabled={!targetId || !reason.trim()}>
          {busy ? "正在转交…" : "确认转交"}
        </button></div>
      </fieldset>
      {error && <div className="ent-error" role="alert">{error}</div>}
    </form>
  </details>;
}
