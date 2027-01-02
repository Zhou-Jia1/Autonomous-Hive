import { useCallback, useEffect, useRef, useState } from "react";
import { BookOpenCheck, CircleMinus, ExternalLink, Pause, RefreshCw } from "lucide-react";
import { ApiRequestError } from "../zh/api";
import { id, mutate, request } from "./api";
import type { Row } from "./api";
import { Modal, Status } from "./components";

export function LearningPanel({ assistantId, failure }: { assistantId: string; failure: (fault: unknown) => void }) {
  const [items, setItems] = useState<Row[]>([]), [loading, setLoading] = useState(true), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const [correction, setCorrection] = useState<{ fact: Row; action: "downrank" | "disable" } | null>(null);
  const alive = useRef(true), attempt = useRef<{ fingerprint: string; key: string } | null>(null);
  const load = useCallback(async (signal?: AbortSignal) => {
    const data = await request(`/learning?assistant_id=${id(assistantId)}`, { signal });
    if (!signal?.aborted && alive.current) { setItems(data.items || []); setError(""); }
  }, [assistantId]);
  useEffect(() => {
    alive.current = true; const controller = new AbortController(); let timer: ReturnType<typeof setTimeout> | undefined;
    const update = async () => {
      try { await load(controller.signal); }
      catch (fault) {
        if (controller.signal.aborted) return;
        if (fault instanceof ApiRequestError && [401, 403].includes(fault.status)) { setItems([]); setCorrection(null); controller.abort(); failure(fault); }
        setError((fault as Error).message);
      } finally { if (!controller.signal.aborted) { setLoading(false); timer = setTimeout(() => { void update(); }, 10000); } }
    };
    setItems([]); setLoading(true); if (assistantId) void update(); else setLoading(false);
    return () => { alive.current = false; controller.abort(); clearTimeout(timer); };
  }, [load, assistantId, failure]);
  return <section className="as-learning" aria-label="自动工作方法"><div className="as-learning-heading"><div><BookOpenCheck size={17} /><h2>自动工作方法</h2><span>仅自己</span></div><button className="as-icon" aria-label="刷新自动工作方法" disabled={busy || !assistantId} onClick={() => { void load().catch(fault => { setError((fault as Error).message); failure(fault); }); }}><RefreshCw size={14} /></button></div>
    <p className="as-learning-description">从真实工具回执与验收记录整理方法，只保留工具和参数名称；下次执行仍需当前授权与新参数。</p>
    {error ? <p className="as-notice as-notice-error" role="alert">{error}</p> : loading ? <p className="as-muted">读取工作方法…</p> : !items.length ? <p className="as-learning-empty">完成实际工作后，可追溯的方法会保存在这里。</p> : <div className="as-learning-list">{items.map(fact => <article key={fact.id}><div className="as-row"><strong><code>{fact.card?.tool || "工作方法"}</code></strong><Status value={fact.status} /></div><div className="as-method-arguments"><span>参数名称</span>{fact.card?.argument_names?.length ? fact.card.argument_names.map((name: string) => <code key={name}>{name}</code>) : <span>没有参数</span>}</div><div className="as-learning-counts"><span>成功观测 <b>{fact.successes ?? 0}</b></span><span>失败观测 <b>{fact.failures ?? 0}</b></span><span>验收样本 <b>{fact.verified_samples ?? 0}</b></span></div><div className="as-method-policy">{fact.card?.policy?.current_authorization && <span>每次重新鉴权</span>}{fact.card?.policy?.new_parameters_required && <span>重新确定参数</span>}{fact.card?.policy?.lookup_receipt_before_effect && <span>先核对正式回执</span>}{fact.card?.policy?.uncertain_receipt_holds && <span>未知结果停止自动重放</span>}</div><details><summary>查看证据与适用范围</summary><p>此方法仅属于原用户，并受来源会话、任务和当前授权约束。固定安全用例检查权限、参数和回执恢复规则，不能代表业务成功率。</p><div className="as-learning-evidence">{fact.source_task_id && <a href={`/legacy/index.html?task=${id(fact.source_task_id)}`} target="_blank" rel="noreferrer">来源任务<ExternalLink size={10} /></a>}{(fact.verified_task_ids || []).map((taskId: string, index: number) => <a href={`/legacy/index.html?task=${id(taskId)}`} target="_blank" rel="noreferrer" key={taskId}>验收样本 {index + 1}<ExternalLink size={10} /></a>)}</div>{fact.skill_id && <p>已生成私有技能。可在“技能版本”中查看版本与评测依据。</p>}{fact.evaluation_id && <p>安全契约检查编号：{fact.evaluation_id}</p>}</details><div className="as-resource-actions"><button disabled={busy || fact.status === "disabled"} onClick={() => setCorrection({ fact, action: "downrank" })}><CircleMinus size={12} />降低优先级</button><button disabled={busy || fact.status === "disabled"} onClick={() => setCorrection({ fact, action: "disable" })}><Pause size={12} />停用方法</button></div></article>)}</div>}
    {correction && <Modal title={correction.action === "disable" ? "停用工作方法" : "降低方法优先级"} close={() => { if (!busy) setCorrection(null); }}><form className="as-form" onSubmit={event => { event.preventDefault(); const data = new FormData(event.currentTarget), body = { version: correction.fact.version, action: correction.action, reason: String(data.get("reason") || "").trim() }; const fingerprint = JSON.stringify([correction.fact.id, body]); if (attempt.current?.fingerprint !== fingerprint) attempt.current = { fingerprint, key: crypto.randomUUID() }; const key = attempt.current.key; setBusy(true); setError(""); void mutate(`/learning/${id(correction.fact.id)}/corrections`, body, "POST", key).then(async () => { attempt.current = null; if (alive.current) { setCorrection(null); await load(); } }).catch(fault => { if (alive.current) { setError((fault as Error).message); failure(fault); } }).finally(() => { if (alive.current) setBusy(false); }); }}><p className="as-notice">{correction.action === "disable" ? "停用后，不再自动使用此方法及其关联发布版本。" : "降低该方法的优先级，并暂停关联的自动发布版本。"}</p><label>纠正理由<textarea name="reason" required maxLength={1000} rows={4} placeholder="说明不再适用的条件、失败结果或需要修正的依据。" /></label>{error && <p className="as-notice as-notice-error" role="alert">{error}</p>}<button className="as-primary" disabled={busy}>{busy ? "正在保存…" : correction.action === "disable" ? "停用方法" : "保存纠正"}</button></form></Modal>}
  </section>;
}

