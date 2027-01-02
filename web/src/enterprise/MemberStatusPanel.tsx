import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { RequestError, request } from "./api";
import type { Member, User } from "./api";
import { memberEnabled, memberStatusRequest } from "./member-status-model";
import "./access.css";

function StatusControl({ member, user, lastAdmin, onApplied, onFailure, onRefresh }: {
  member: Member; user: User; lastAdmin: boolean; onApplied: (message: string) => void;
  onFailure: (message: string) => void; onRefresh: () => void;
}) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef(false);
  const enabled = memberEnabled(member);
  const id = member.user_id || member.id || "";
  const self = id === user.user_id;
  const forbidden = self || enabled && lastAdmin;
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (pending.current || forbidden) return;
    pending.current = true; setBusy(true); setError("");
    try {
      const body = memberStatusRequest(member, !enabled, reason);
      await request(`/members/${encodeURIComponent(id)}/status`, { method: "PUT", body: JSON.stringify(body) });
      setReason("");
      onApplied(enabled ? `已停用“${member.name}”的账号访问，登录会话已注销，任务暂停，资料与业务责任仍保留。进行中的外部操作仍需核对回执。` :
        `已启用“${member.name}”，该成员需要重新登录；任务不会自动恢复，原先撤销的授权不会恢复。`);
    } catch (cause) {
      const message = (cause as Error).message;
      const uncertain = !(cause instanceof RequestError) || cause.status >= 500 || cause.status === 408;
      const detail = uncertain ? `${message}。结果尚未确认，正在重新读取账号状态，请核对后再操作。` : message;
      setError(detail); onFailure(detail);
      onRefresh();
    } finally { pending.current = false; setBusy(false); }
  }
  return <article className="ent-member-status-card">
    <header><div><strong>{member.name}</strong><small>{member.email || id}</small></div>
      <span className={`ent-status ${enabled ? "ent-status-approved" : "ent-status-cancelled"}`}>{enabled ? "已启用" : "已停用"}</span></header>
    <p className="ent-muted">{member.role === "admin" ? "管理员" : "团队成员"} · 状态版本 {member.status_version ?? 0}</p>
    {forbidden ? <p className="ent-muted">{self ? "当前登录账号，不能停用本人。" : "团队至少需要保留一位有效管理员。"}</p> :
      <details><summary>{enabled ? "停用账号访问" : "启用账号访问"}</summary>
        <p className="ent-muted">{enabled ? "停用将注销该成员所有会话和未使用邀请，并暂停未结束任务。资料与业务责任保留；进行中的外部操作仍需核对回执。" :
          "启用后需重新登录，旧任务不会自动恢复。原有业务责任仍保留，已撤销的授权须按原流程另行处理。"}</p>
        <form onSubmit={submit}><fieldset disabled={busy}>
          <label>变更原因<textarea required aria-label={`${member.name}账号状态变更原因`} rows={2} maxLength={2000}
            value={reason} onChange={(event) => setReason(event.target.value)} placeholder="说明本次停用或启用的原因" /></label>
          <div className="ent-form-actions"><button className={`ent-button ${enabled ? "danger" : "primary"}`} disabled={!reason.trim()}>
            {busy ? "正在变更…" : enabled ? "确认停用" : "确认启用"}</button></div>
        </fieldset></form>
      </details>}
    {error && <div className="ent-error" role="alert">{error} <button type="button" className="ent-link" disabled={busy} onClick={onRefresh}>重新读取状态</button></div>}
  </article>;
}

export function MemberStatusPanel({ members, user, onChanged }: { members: Member[]; user: User; onChanged: () => void }) {
  const [notice, setNotice] = useState("");
  const [failure, setFailure] = useState("");
  const activeAdmins = members.filter((member) => member.role === "admin" && memberEnabled(member)).length;
  return <section className="ent-panel">
    <div className="ent-panel-title"><h2>账号访问控制</h2><button type="button" className="ent-button" onClick={onChanged}>刷新成员状态</button></div>
    <p className="ent-note">停用账号可以立即阻止登录，无需先移除业务责任。职责交接与最终移除仍在下方“成员离职核查”中单独处理；账号状态变更不改变私有资料的归属。</p>
    {notice && <p className="ent-note" role="status">{notice}</p>}
    {failure && <div className="ent-error" role="alert">{failure} 已请求刷新成员状态，请核对最新状态后操作。</div>}
    <div className="ent-member-status-grid">{members.map((member) => <StatusControl
      key={`${member.user_id || member.id}-${member.status_version ?? 0}-${memberEnabled(member)}`} member={member} user={user}
      lastAdmin={member.role === "admin" && activeAdmins <= 1} onRefresh={onChanged}
      onFailure={(message) => { setFailure(message); setNotice(""); }}
      onApplied={(message) => { setFailure(""); setNotice(message); onChanged(); }} />)}</div>
  </section>;
}
