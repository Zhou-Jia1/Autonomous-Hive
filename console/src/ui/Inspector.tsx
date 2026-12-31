import { useEffect, useMemo, useState } from 'react';
import { HiveApi, NativeTaskDetailsReader, nativeWorkspaceLink, type NativeTaskDetail, type NativeTaskDetailsState } from '../api/hiveApi';
import { useAccount } from '../state/account';
import type { AgentView } from '../state/reducer';
import { useHub } from '../state/hub';
import { useHive, useUi } from '../state/stores';
import { CasteGlyph } from './CasteGlyph';
import { CASTE_META, STATE_LABEL, fmtClock, fmtMs, fmtNum } from './format';
import { Icon } from './Icon';
import { stage } from './stageApi';
import { agentName, systemText } from '../i18n/en';

function nativeSelection() {
  const { hive, connection } = useHive.getState(), account = useAccount.getState();
  const id = useUi.getState().selected, agent = id ? hive.agents[id] : undefined;
  if (!agent || agent.sourceKind !== 'native_task' || !agent.sourceTaskId || agent.projection_restricted ||
      connection.status !== 'open' || connection.info?.api === undefined || account.status !== 'signed-in' || !account.user) return null;
  return { taskId: agent.sourceTaskId, key: JSON.stringify([account.user.tenant_id, account.user.user_id,
    hive.cluster?.id, agent.id, agent.sourceTaskId, agent.sourceStatus]) };
}

/** Store subscriptions revoke reads immediately, before a React effect cleanup can run. */
export function watchNativeTaskDetails(reader: NativeTaskDetailsReader) {
  let current: string | null = null, disposed = false, generation = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const load = async (selection: { taskId: string; key: string }, run: number) => {
    await reader.load(selection.taskId, selection.key);
    if (!disposed && generation === run && current === selection.key && reader.state.status !== 'unavailable') {
      timer = setTimeout(() => { void load(selection, run); }, 5000);
    }
  };
  const sync = () => {
    const selection = nativeSelection(), key = selection?.key ?? null;
    if (key === current) return;
    current = key;
    generation++;
    if (timer) clearTimeout(timer);
    timer = undefined;
    reader.clear();
    if (selection) void load(selection, generation);
  };
  const offs = [useUi.subscribe(sync), useHive.subscribe(sync), useAccount.subscribe(sync)];
  sync();
  return () => { disposed = true; offs.forEach(off => off()); if (timer) clearTimeout(timer); reader.clear(); };
}

export function NativeTaskRecords({ detail, relatives = {} }: { detail: NativeTaskDetail; relatives?: Record<string, () => void> }) {
  const relation = (label: string, id: string | null | undefined) => id && <div className="dim small" style={{ overflowWrap: 'anywhere' }}>
    {label}: {relatives[id] ? <button className="link mono" onClick={relatives[id]}>{id}</button> : <span className="mono">{id}</span>}
  </div>;
  return <>
    <div className="insp-section">
      <h3>Task source</h3>
      <div className="mono small dim" style={{ overflowWrap: 'anywhere' }}>{detail.task.id}</div>
      {relation('Parent task', detail.task.parent_id)}{relation('Root objective', detail.task.root_id)}
    </div>
    <div className="insp-section"><h3>Latest progress</h3><p className="small" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{detail.task.summary || 'No progress recorded'}</p></div>
    <div className="insp-section"><h3>Decisions and actions</h3>
      {detail.decisions.length ? <ol className="insp-feed">{detail.decisions.map((row, index) => <li key={row.id ?? index}>
        <span className="mono small dim">{row.action || 'Decision'}</span><span style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{row.summary || 'No public summary'}</span>
      </li>)}</ol> : <p className="dim small">No decisions recorded</p>}
    </div>
    <div className="insp-section"><h3>Tool activity</h3>
      {detail.operations.length ? <ol className="insp-feed">{detail.operations.map((row, index) => <li key={row.id ?? index}>
        <span className="mono" style={{ overflowWrap: 'anywhere' }}>{row.name || 'Tool'}</span><span>{row.status || 'Unknown status'}</span>
      </li>)}</ol> : <p className="dim small">No tool calls</p>}
    </div>
    <div className="insp-section"><h3>Result summary</h3>
      {detail.artifacts.length ? <ol className="insp-feed">{detail.artifacts.map((row, index) => <li key={row.id ?? index}>
        <span className="dim small">{row.status || 'Result'}</span><span style={{ overflowWrap: 'anywhere' }}>{row.title || 'Artifacts'}</span>
      </li>)}</ol> : <p className="dim small">No results yet</p>}
    </div>
  </>;
}

/** Detail drawer for the selected agent. */
export function Inspector() {
  const id = useUi((s) => s.selected);
  const select = useUi((s) => s.select);
  const agent = useHive((s) => (id ? s.hive.agents[id] : undefined));
  const task = useHive((s) => (agent?.taskId ? s.hive.tasks[agent.taskId] : undefined));
  const parent = useHive((s) => (task?.parentId ? s.hive.tasks[task.parentId] : undefined));
  const feed = useHive((s) => s.hive.feed);
  const clock = useHive((s) => s.hive.clock);
  const connected = useHive((s) => s.connection.status === 'open');
  const base = useHive((s) => s.connection.info?.api);
  const agents = useHive((s) => s.hive.agents);
  const account = useAccount((s) => s.user);
  const accountStatus = useAccount((s) => s.status);
  const hub = useHub();
  const [confirmRetire, setConfirmRetire] = useState(false);
  const [nativeDetails, setNativeDetails] = useState<NativeTaskDetailsState>({ status: 'idle' });
  const reader = useMemo(() => new NativeTaskDetailsReader(new HiveApi(base ?? ''), setNativeDetails), [base]);
  useEffect(() => watchNativeTaskDetails(reader), [reader]);

  useEffect(() => setConfirmRetire(false), [id]);
  useEffect(() => {
    if (id && !agent) select(null);
  }, [id, agent, select]);

  const recent = useMemo(() => {
    if (!id) return [];
    const out = [];
    for (let i = feed.length - 1; i >= 0 && out.length < 10; i--) {
      if (feed[i].agentId === id || feed[i].peerId === id) out.push(feed[i]);
    }
    return out;
  }, [feed, id]);

  if (!id || !agent) return null;
  const isOrc = agent.caste === 'orchestrator';
  const paused = agent.state === 'paused';
  const isNative = agent.sourceKind === 'native_task';
  // Account selectors above also make identity resets hide old details in this render.
  const selection = account && accountStatus === 'signed-in' ? nativeSelection() : null;
  const detailState = selection?.key === nativeDetails.key ? nativeDetails : { status: 'idle' as const };
  const detail = detailState.detail;
  const relatives: Record<string, () => void> = {};
  for (const related of Object.values(agents) as AgentView[]) if (related.sourceKind === 'native_task' && related.sourceTaskId && !related.projection_restricted) {
    relatives[related.sourceTaskId] = () => select(related.id);
  }

  return (
    <aside className="inspector" aria-label={`Agent ${agentName(agent.name)}`}>
      <header className="insp-head">
        <span className={`insp-glyph c-${agent.caste}`}>
          <CasteGlyph caste={agent.caste} size={26} />
        </span>
        <div className="insp-title">
          <h2>{agentName(agent.name)}</h2>
          <span className="mono dim">
            {isNative ? agent.sourceEngine ?? 'Native task' : agent.id} · {agent.model ?? "model n/a"}
          </span>
        </div>
        <button className="icon-btn" onClick={() => select(null)} aria-label="Close inspector" title="Close (Esc)">
          <Icon name="close" />
        </button>
      </header>

      <div className="insp-state">
        <span className={`pill big s-${agent.state}`}>{agent.projection_restricted ? 'Limited view' : STATE_LABEL[agent.state]}</span>
        <span className="dim">
          {isNative ? 'Runtime node' : CASTE_META[agent.caste].role} · for {fmtMs(Math.max(0, clock - agent.since))}
        </span>
      </div>
      {agent.projection_restricted && <p className="insp-detail">Your account cannot read this worker’s context. The node may still be online.</p>}
      {agent.detail && <p className="insp-detail">{systemText(agent.detail)}</p>}
      {isNative && !agent.projection_restricted && <div className="mono small dim">Status: {agent.sourceStatus ?? detail?.task.status ?? 'Unknown'} · Engine: {agent.sourceEngine ?? detail?.task.engine ?? 'Unknown'}</div>}

      <div className="insp-section">
        <h3>Current task</h3>
        {agent.projection_restricted ? <div className="dim">You do not have access to this context. Check your permissions.</div> : task ? (
          <div className="insp-task">
            <div className="insp-task-title">{task.title}</div>
            {!isNative && parent && <div className="dim small">for “{parent.title}”</div>}
            {!isNative && <div className="honey-bar" aria-label={`Task progress ${Math.round(task.progress * 100)}%`}>
              <i style={{ width: `${Math.round(task.progress * 100)}%` }} />
            </div>}
            <div className="mono small dim">
              {isNative ? agent.sourceStatus ?? task.sourceStatus ?? task.status : `${Math.round(task.progress * 100)}%`} · {task.startedAt ? `${fmtMs(clock - task.startedAt)} ago` : isNative ? 'Waiting for activity' : 'Just started'}
            </div>
          </div>
        ) : (
          <div className="dim">No task — {isOrc ? "coordinating the colony" : "available for delegation"}</div>
        )}
      </div>

      <div className="insp-stats">
        <div>
          <span className="mono">{agent.projection_restricted ? '—' : agent.stats.done}</span>
          <small>Completed</small>
        </div>
        <div>
          <span className="mono">{agent.projection_restricted ? '—' : agent.stats.failed}</span>
          <small>Failed</small>
        </div>
        <div>
          <span className="mono">{agent.projection_restricted ? '—' : fmtNum(agent.stats.tokens)}</span>
          <small>Tokens</small>
        </div>
        <div>
          <span className="mono">{agent.projection_restricted ? '—' : `${Math.round(agent.load * 100)}%`}</span>
          <small>Load</small>
        </div>
      </div>

      <div className="insp-actions">
        <button className="btn" onClick={() => stage.renderer?.focusAgent(agent.id, 3)}>
          <Icon name="focus" size={16} />  Focus
        </button>
        {isNative && !agent.projection_restricted && <a className="btn" href={nativeWorkspaceLink(detail?.task, agent.sourceEngine)} target="_blank" rel="noopener">Open workspace ↗</a>}
        {!isNative && !isOrc && (
          <button
            className="btn"
            disabled={!connected}
            onClick={() =>
              void hub.command(
                paused ? { type: 'agent.resume', agentId: agent.id } : { type: 'agent.pause', agentId: agent.id },
                paused ? `Resumed ${agentName(agent.name)}` : `Pause requested for ${agentName(agent.name)}`,
              )
            }
          >
            <Icon name={paused ? 'play' : 'pause'} size={16} /> {paused ? "Resume" : "Pause"}
          </button>
        )}
        {!isNative && !isOrc &&
          (confirmRetire ? (
            <button
              className="btn danger"
              onClick={() => void hub.command({ type: 'agent.retire', agentId: agent.id }, `Retiring ${agentName(agent.name)}`)}
            >
              
              Confirm retire
            </button>
          ) : (
            <button className="btn ghost" disabled={!connected} onClick={() => setConfirmRetire(true)}>
              <Icon name="power" size={16} />  Retire
            </button>
          ))}
      </div>

      {isNative && !agent.projection_restricted && (detail ? <NativeTaskRecords detail={detail} relatives={relatives} /> : <div className="insp-section" role="status">
        <h3>Work details</h3>
        <p className="dim small">{detailState.error ?? (!connected ? 'Disconnected. Details cleared.' : accountStatus !== 'signed-in' ? 'Sign in to view activity available to your account.' : detailState.status === 'loading' ? 'Loading activity summary…' : 'No task details available.')}</p>
      </div>)}

      <div className="insp-section grow">
        <h3>Recent activity</h3>
        <ol className="insp-feed">
          {recent.map((f) => (
            <li key={f.id} className={`l-${f.level}`}>
              <time className="mono">{fmtClock(f.ts)}</time>
              <span>{f.text}</span>
            </li>
          ))}
          {!recent.length && <li className="dim">Nothing yet</li>}
        </ol>
      </div>
    </aside>
  );
}
