import { useEffect, useRef, useState } from "react";
import { create, dateLabel, enterprise, RequestError, request } from "./api";
import type { Member, User } from "./api";
import { handoverRequest, restoreHandover } from "./lifecycle-model";
import type { HandoverCommand, OffboardingReport } from "./lifecycle-model";
import "./access.css";

export function LifecyclePanel({ user, members, onChanged }: { user: User; members: Member[]; onChanged: () => void }) {
  const storageKey = `hive:handover:${user.tenant_id}:${user.user_id}`;
  const [pending, setPending] = useState<HandoverCommand | null>(() => {
    try { return restoreHandover(sessionStorage.getItem(storageKey)); } catch { return null; }
  });
  const [source, setSource] = useState(pending?.source_user_id || "");
  const [target, setTarget] = useState(pending?.target_user_id || "");
  const [selected, setSelected] = useState<string[]>(pending?.records.map((item) => item.record_id) || []);
  const [reason, setReason] = useState(pending?.reason || "");
  const [report, setReport] = useState<OffboardingReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const inFlight = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    setReport(null);
    if (!source) { setLoading(false); return () => controller.abort(); }
    setLoading(true);
    enterprise<OffboardingReport>(`/members/${encodeURIComponent(source)}/offboarding`, { signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setReport(value); })
      .catch((cause) => { if (!controller.signal.aborted) setError(cause.message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [source, revision]);
  function clearPending() {
    sessionStorage.removeItem(storageKey);
    setPending(null);
  }
  async function handover() {
    if (inFlight.current || (!pending && !report)) return;
    inFlight.current = true; setBusy(true); setError(""); setNotice("");
    try {
      const body = pending || handoverRequest(report!, target, selected, reason, crypto.randomUUID());
      if (!pending && !members.some((member) => member.enabled !== false && (member.user_id || member.id) === target)) throw new Error("接收成员已失效或停用，请重新选择。");
      sessionStorage.setItem(storageKey, JSON.stringify(body));
      setPending(body);
      await create("/member-handovers", body);
      clearPending();
      setSelected([]); setReason("");
      setNotice("所选团队记录已完成职责交接，私有资料和授权保持原有边界。请继续核查剩余责任。");
      setRevision((value) => value + 1); onChanged();
    } catch (cause) {
      if (cause instanceof RequestError && cause.status >= 400 && cause.status < 500 && cause.status !== 408) {
        clearPending(); setRevision((value) => value + 1);
      }
      setError((cause as Error).message);
    } finally { inFlight.current = false; setBusy(false); }
  }
  async function remove() {
    if (!report?.can_remove || pending || inFlight.current) return;
    if (!confirm(`移除成员“${report.member.name}”？系统会再次核查未结责任，并注销该成员登录。`)) return;
    inFlight.current = true; setBusy(true); setError(""); setNotice("");
    try {
      await request(`/members/${encodeURIComponent(source)}`, { method: "DELETE" });
      setSource(""); setTarget(""); setReport(null); setSelected([]);
      setNotice("成员已移除。历史业务与私有资料未转移给其他成员。"); onChanged();
    } catch (cause) { setError((cause as Error).message); setRevision((value) => value + 1); }
    finally { inFlight.current = false; setBusy(false); }
  }
  return <section className="ent-panel">
    <div className="ent-panel-title"><h2>成员离职核查与职责交接</h2><button className="ent-button" disabled={!source || busy || loading}
      onClick={() => { setError(""); setRevision((value) => value + 1); }}>重新核查</button></div>
    <p className="ent-note">移除账号前核对任职、未结流程、任务与业务占用。管理员只能显式交接可见的团队业务记录；私有责任由原成员处理。</p>
    <label>待核查成员<select aria-label="待核查成员" disabled={busy || !!pending} value={source} onChange={(event) => {
      setSource(event.target.value); setSelected([]); setTarget(""); setReason(""); setNotice(""); setError("");
    }}><option value="">请选择成员</option>{members.filter((member) => (member.user_id || member.id) !== user.user_id)
      .map((member) => <option key={member.user_id || member.id} value={member.user_id || member.id}>{member.name}{member.email ? ` · ${member.email}` : ""}</option>)}
    </select></label>
    {loading && <p className="ent-muted">正在核查当前责任…</p>}
    {pending && <div className="ent-warning"><p>有一次交接尚未确认结果。核对操作会复用原请求和标识，避免重复转移。</p>
      <p>共 {pending.records.length} 条记录 · 原因：{pending.reason}</p>
      <button type="button" className="ent-button" disabled={busy} onClick={handover}>{busy ? "正在核对…" : "核对上次交接结果"}</button></div>}
    {report && <>
      <div className="ent-lifecycle-summary"><strong>{report.member.name}</strong><span>{report.can_remove ? "责任核查通过" : `尚有 ${report.blocker_count} 项阻塞责任`}</span>
        <small>核查于 {dateLabel(report.checked_at)}</small></div>
      {report.private_blocker_count > 0 && <p className="ent-warning">其中 {report.private_blocker_count} 项为私有责任。此处仅显示数量，请原成员自行处理。</p>}
      <div className="ent-lifecycle-blockers">{report.blockers.map((blocker) => <article key={blocker.code}>
        <h3>{blocker.label} · {blocker.count}</h3><p>{blocker.resolution}</p>
        {blocker.items.length > 0 && <ul>{blocker.items.map((item) => <li key={`${item.kind}-${item.id}`}>{item.title || item.kind} <small>版本 {item.version}</small></li>)}</ul>}
      </article>)}</div>
      {report.handoverable_records.length > 0 && !pending && <fieldset disabled={busy || loading}>
        <h3>选择本次交接的团队业务记录</h3>
        <p className="ent-muted">活动流程须先撤回或结束；预算占用等领域锁会随业务责任保留。交接不会代替审批或转移模型、工具授权。</p>
        <div className="ent-handover-records">{report.handoverable_records.map((record) => <label className="ent-checkbox" key={record.record_id}>
          <input type="checkbox" checked={selected.includes(record.record_id)} onChange={(event) => setSelected((items) => event.target.checked ?
            [...items, record.record_id] : items.filter((id) => id !== record.record_id))} />
          <span>{record.title} <small>{record.object_key} · 版本 {record.version}</small></span>
        </label>)}</div>
        <div className="ent-form-grid"><label>职责接收人<select aria-label="职责接收人" value={target} onChange={(event) => setTarget(event.target.value)}>
          <option value="">请选择接收成员</option>{members.filter((member) => member.enabled !== false && (member.user_id || member.id) !== source).map((member) =>
            <option key={member.user_id || member.id} value={member.user_id || member.id}>{member.name}</option>)}
        </select></label><label>交接原因<textarea maxLength={2000} rows={2} value={reason} onChange={(event) => setReason(event.target.value)} /></label></div>
        <div className="ent-form-actions"><button type="button" className="ent-button primary" onClick={handover}
          disabled={!selected.length || !target || !reason.trim()}>交接所选 {selected.length} 条记录</button></div>
      </fieldset>}
      <div className="ent-form-actions"><span className="ent-muted">移除前会在事务中再次核对责任。</span><button type="button" className="ent-button danger"
        disabled={!report.can_remove || busy || loading || !!pending} onClick={remove}>移除成员</button></div>
    </>}
    {error && <div className="ent-error" role="alert">{error}</div>}
    {notice && <p className="ent-note" role="status">{notice}</p>}
  </section>;
}
