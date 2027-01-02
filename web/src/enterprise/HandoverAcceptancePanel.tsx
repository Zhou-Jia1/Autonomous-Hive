import { useEffect, useRef, useState } from "react";
import { enterprise, RequestError } from "./api";
import { createMappingReadGate } from "./proposal-mapping-model";
import { clearHandover, handoverCommand, parseHandoverView, pendingHandover, saveHandover } from "./handover-acceptance-model";
import type { HandoverCommand, HandoverView } from "./handover-acceptance-model";

interface Props { owner: string; taskId: string; disabled: boolean; onChanged: () => void }
export function HandoverAcceptanceResult({ view }: { view: HandoverView }) {
  if (view.accepted) return <div className="tb-notice" role="status">已由本人验收批准提案的交接，原流程可继续流转。此记录不证明领域事实已应用。<p>验收记录：<code>{view.acceptance_id}</code></p></div>;
  if (!view.available) return <p className="tb-help">当前任务尚不满足交接验收条件。请核对执行进度、人工审核及暂停状态。</p>;
  return <div className="tb-notice"><p>已核对原提案、正式人工审核及当前原件，可由本人验收交接。</p><p>{view.material!.name} · {view.material!.bytes} 字节</p><details><summary>核对来源与原件标识</summary><p>业务来源：<code>{view.source_id}</code></p><p>人工审核：<code>{view.review_process_id}</code></p><p>SHA-256：<code>{view.material!.sha256}</code></p><a className="ent-button" href={`/api/enterprise/materials/${encodeURIComponent(view.material!.id)}/download`}>下载当前原件核对</a></details></div>;
}
function HandoverForTask({ owner, taskId, disabled, onChanged }: Props) {
  const [view, setView] = useState<HandoverView | null>(null), [reason, setReason] = useState(""), [checked, setChecked] = useState(false);
  const [pending, setPending] = useState(() => pendingHandover(owner, taskId)), [busy, setBusy] = useState(false), [loading, setLoading] = useState(false), [error, setError] = useState("");
  const alive = useRef(true), sending = useRef(false), changed = useRef(onChanged); changed.current = onChanged;
  const [reads] = useState(() => createMappingReadGate(() => { setView(null); setChecked(false); setReason(""); setLoading(false); setError("当前身份或业务读取权限已变化，旧交接资料已隐藏；原请求仍保留待核对。"); }));
  const path = `/proposal-tasks/${encodeURIComponent(taskId)}/handover`;
  useEffect(() => { alive.current = true; return () => { alive.current = false; reads.invalidate(); }; }, []);
  async function load() {
    const read = reads.begin("handover"); setLoading(true); setView(null); setChecked(false); setReason(""); setError("");
    try { const result = parseHandoverView(await reads.watch(read, enterprise<unknown>(path, { signal: read.signal })), taskId); if (alive.current && read.isCurrent()) setView(result); }
    catch (cause) { if (alive.current && read.isCurrent()) { setView(null); setError((cause as Error).message); } }
    finally { if (alive.current && read.isCurrent()) setLoading(false); }
  }
  async function send(command: HandoverCommand) {
    if (sending.current || disabled || command.owner !== owner || command.taskId !== taskId) return;
    sending.current = true; setBusy(true); setError(""); const read = reads.begin("handover-write");
    try {
      const result = parseHandoverView(await enterprise<unknown>(`${path}/accept`, { method: "POST", body: command.body }), taskId);
      if (!result.accepted) throw new Error("原验收请求尚未被服务端确认。");
      clearHandover(command);
      if (alive.current) { setPending(null); if (read.isCurrent()) { setView(result); setChecked(false); setReason(""); } changed.current(); }
    } catch (cause) {
      if (!alive.current) return;
      if (cause instanceof RequestError && [401, 403].includes(cause.status)) reads.clear();
      if (cause instanceof RequestError && cause.status === 422) { clearHandover(command); setPending(null); setView(null); setError("交接请求校验未通过，尚未验收；请重新核对真实交接依据。"); return; }
      else setPending(pendingHandover(owner, taskId));
      if (read.isCurrent()) setError(`${(cause as Error).message}。原正文与原键保留，请核对原请求。`);
    } finally { sending.current = false; if (alive.current) setBusy(false); }
  }
  function accept() {
    if (!view || disabled || busy || loading) return;
    try { const command = handoverCommand(owner, view, reason, checked, crypto.randomUUID()); saveHandover(command); setPending(command); void send(command); }
    catch (cause) { setError((cause as Error).message); }
  }
  return <section className="tb-map-detail" style={{ overflowWrap: "anywhere" }} aria-label="批准提案交接验收"><h3>批准提案的交接验收</h3><p className="tb-help">用于当前任务没有自动应用权限、已完成人工审核的提案。明确验收后，原业务流程可继续；正式业务应用仍须通过相应业务入口办理。</p>
    <button type="button" className="ent-button" disabled={disabled || busy || loading} onClick={() => void load()}>{loading ? "正在核对真实交接依据…" : "核对可交接提案"}</button>
    {pending && <div className="tb-pending"><p>原交接验收请求待核对，不能换键重复验收。关闭办理窗口后仍保留在本页内存；刷新或关闭浏览器会丢失本地核对入口。</p><button type="button" className="ent-button" disabled={disabled || busy} onClick={() => void send(pending)}>按原正文与原键核对验收结果</button></div>}
    {view && <HandoverAcceptanceResult view={view}/>}
    {view?.available && <fieldset disabled={disabled || busy || loading || !!pending}><label className="tb-check"><input type="checkbox" checked={checked} onChange={event => setChecked(event.target.checked)}/>本人仅验收已批准提案的交接，不将其标记为业务已应用。</label><label>交接验收依据<textarea value={reason} maxLength={2000} rows={3} onChange={event => setReason(event.target.value)}/></label><button type="button" className="ent-button primary" disabled={!checked || !reason.trim()} onClick={accept}>{busy ? "正在确认…" : "明确验收提案交接"}</button></fieldset>}
    {error && <p className="ent-error" role="alert">{error}</p>}
  </section>;
}
export function HandoverAcceptancePanel(props: Props) { return <HandoverForTask key={JSON.stringify([props.owner, props.taskId])} {...props}/>; }
