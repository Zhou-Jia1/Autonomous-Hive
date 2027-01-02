import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { enterprise, isActiveGrant, RequestError } from "./api";
import type { BusinessRecord, Grant, ProcessDefinition, Provider } from "./api";
import { PreparedNodeTasksPanel } from "./PreparedNodeTasksPanel";
import type { PreparationPanelState } from "./PreparedNodeTasksPanel";
import { clearProcessStart, confirmProcessStart, ownsProcessStart, pendingProcessStart, processStartCommand, processStartContext, sameProcessStartContext, saveProcessStart } from "./process-start-model";
import type { ProcessStartCommand } from "./process-start-model";

const emptyState: PreparationPanelState = { busy: false, pending: false, incomplete: false };
function StartProcessForRecord({ owner, record, definitions: allDefinitions, grants, providers, onStarted, onClose }: {
  owner: string; record: BusinessRecord; definitions: ProcessDefinition[]; grants: Grant[]; providers: Provider[]; onStarted: () => void; onClose: () => void;
}) {
  const definitions = allDefinitions.filter(item => !item.object_key || item.object_key === record.object_key);
  const [definitionId, setDefinitionId] = useState(definitions[0]?.id || ""), [grantId, setGrantId] = useState(""), [providerId, setProviderId] = useState("");
  const selected = definitions.find(item => item.id === definitionId), needsAI = selected?.nodes.some(node => node.type === "ai");
  const context = processStartContext(owner, record, selected ?? { id: definitionId, version: 0 }, grantId, providerId), stamp = JSON.stringify(context);
  const current = useRef(""); current.current = JSON.stringify([owner, record.id]);
  const mounted = useRef(true), sending = useRef(false);
  const [selection, setSelection] = useState<{ stamp: string; tasks: Record<string, string> }>({ stamp, tasks: {} });
  const [preparation, setPreparation] = useState<{ stamp: string; state: PreparationPanelState }>({ stamp, state: emptyState });
  const tasks = selection.stamp === stamp ? selection.tasks : {};
  const previousIntent = Object.keys(selection.tasks).length > 0 || preparation.state.busy || preparation.state.pending || preparation.state.incomplete;
  const state = preparation.stamp === stamp ? preparation.state : { ...emptyState, incomplete: previousIntent };
  const choiceLocked = state.busy || state.pending || state.incomplete || Object.keys(tasks).length > 0;
  const [pending, setPending] = useState(() => pendingProcessStart(context)), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [readDenied, setReadDenied] = useState(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => { setPending(pendingProcessStart(context)); setError(""); }, [owner, record.id]);
  async function send(command: ProcessStartCommand) {
    if (sending.current || !ownsProcessStart(command, context)) return;
    sending.current = true; setBusy(true); setError(""); const captured = current.current;
    try {
      confirmProcessStart(await enterprise<unknown>("/processes", { method: "POST", body: command.body }), command);
      clearProcessStart(command);
      if (mounted.current && current.current === captured) { setPending(null); onStarted(); }
    } catch (cause) {
      if (!mounted.current || current.current !== captured) return;
      if (cause instanceof RequestError && [401, 403].includes(cause.status)) setReadDenied(true);
      if (cause instanceof RequestError && cause.status === 422) { clearProcessStart(command); setPending(null); setError("发起请求校验未通过，请核对后重新提交。"); }
      else { setPending(pendingProcessStart(context)); setError(`${(cause as Error).message}。原正文与请求键已保留，请核对原请求；不要重复创建。`); }
    } finally { sending.current = false; if (mounted.current && current.current === captured) setBusy(false); }
  }
  function submit(event: FormEvent) {
    event.preventDefault(); if (sending.current || busy || !selected || state.busy || state.pending || state.incomplete || pendingProcessStart(context) || (needsAI && !grantId)) return;
    try { const command = processStartCommand(context, tasks, state, crypto.randomUUID()); saveProcessStart(command); setPending(command); void send(command); }
    catch (cause) { setError((cause as Error).message); }
  }
  const locked = busy || !!pending;
  return <form onSubmit={submit}>
    <div className="ent-note">{record.title} · 业务版本 {record.version}<br/>发起后会固定本次业务输入，流程处理中不能修改原记录。</div>
    {pending && <div className="tb-pending"><p>此业务记录有发起请求待核对。原正文与原键仅保存在当前页面内存，刷新浏览器会丢失本地核对入口；也可在流程中心查找实际流程。</p>{!sameProcessStartContext(pending, context) && <p>当前输入已经变化。核对使用原输入，不会修改为新的选择。</p>}<button type="button" className="ent-button" disabled={busy} onClick={() => void send(pending)}>按原正文与原键核对发起结果</button></div>}
    <fieldset disabled={locked}>
      {!definitions.length ? <div className="ent-note">尚无适用流程。请管理员先到流程中心创建流程定义。</div> : <>
        <label>流程定义<select aria-label="流程定义" required value={definitionId} disabled={choiceLocked} onChange={event => setDefinitionId(event.target.value)}>{definitions.map(item => <option key={item.id} value={item.id}>{item.name} · v{item.version}</option>)}</select></label>
        {needsAI && <><div className="ent-note">此流程包含 AI 节点。请明确选择当前有效的长期授权。</div>
          <label>执行授权<select aria-label="执行授权" required value={grantId} disabled={choiceLocked} onChange={event => setGrantId(event.target.value)}><option value="">请选择有效授权</option>{grants.filter(item => isActiveGrant(item)).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
          <label>模型连接<select aria-label="模型连接" value={providerId} disabled={choiceLocked} onChange={event => setProviderId(event.target.value)}><option value="">按现有模型路由选择</option>{providers.filter(item => item.enabled !== false).map(item => <option key={item.id} value={item.id}>{item.name}{item.model ? ` · ${item.model}` : ""}</option>)}</select></label>
          <a href="/legacy/" target="_blank" rel="noreferrer">管理模型与长期授权 ↗</a>
          {readDenied ? <p className="ent-warning" role="alert">当前身份或权限已变化，旧准备选项和任务详情已隐藏；原发起请求仍保留待核对。</p> : selected && <PreparedNodeTasksPanel owner={owner} record={record} definition={selected} grantId={grantId} providerId={providerId} onChange={value => setSelection({ stamp, tasks: value })} onStateChange={value => setPreparation({ stamp, state: value })}/>}
        </>}
      </>}
    </fieldset>
    {error && <p className="ent-error" role="alert">{error}</p>}
    <div className="ent-form-actions"><button type="button" className="ent-button" disabled={busy} onClick={onClose}>{pending || state.pending || state.busy ? "关闭（保留待核对操作）" : "取消"}</button><button className="ent-button primary" disabled={!selected || locked || state.busy || state.pending || state.incomplete || (!!needsAI && !grantId)}>{busy ? "正在发起…" : "发起流程"}</button></div>
  </form>;
}

export function StartProcess(props: Parameters<typeof StartProcessForRecord>[0]) {
  return <StartProcessForRecord key={JSON.stringify([props.owner, props.record.id])} {...props}/>;
}
