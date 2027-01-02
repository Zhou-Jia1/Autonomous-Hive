import { useEffect, useMemo, useState } from 'react';
import { HiveApi, NativeTaskDetailsReader, nativeWorkspaceLink, type NativeTaskDetail, type NativeTaskDetailsState } from '../api/hiveApi';
import { useAccount } from '../state/account';
import type { AgentView } from '../state/reducer';
import { useHub } from '../state/hub';
import { useHive, useUi } from '../state/stores';
import { CasteGlyph } from '../../ui/CasteGlyph';
import { CASTE_META, STATE_LABEL, fmtClock, fmtMs, fmtNum } from './format';
import { Icon } from '../../ui/Icon';
import { stage } from './stageApi';
import { agentName, systemText } from '../../i18n/zh';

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
    {label}：{relatives[id] ? <button className="link mono" onClick={relatives[id]}>{id}</button> : <span className="mono">{id}</span>}
  </div>;
  return <>
    <div className="insp-section">
      <h3>实际任务来源</h3>
      <div className="mono small dim" style={{ overflowWrap: 'anywhere' }}>{detail.task.id}</div>
      {relation('上级任务', detail.task.parent_id)}{relation('根目标', detail.task.root_id)}
    </div>
    <div className="insp-section"><h3>最新工作进展</h3><p className="small" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{detail.task.summary || '暂未记录工作进展'}</p></div>
    <div className="insp-section"><h3>工作判断与行动摘要</h3>
      {detail.decisions.length ? <ol className="insp-feed">{detail.decisions.map((row, index) => <li key={row.id ?? index}>
        <span className="mono small dim">{row.action || '判断'}</span><span style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{row.summary || '暂无公开摘要'}</span>
      </li>)}</ol> : <p className="dim small">暂未记录工作判断</p>}
    </div>
    <div className="insp-section"><h3>工具执行记录</h3>
      {detail.operations.length ? <ol className="insp-feed">{detail.operations.map((row, index) => <li key={row.id ?? index}>
        <span className="mono" style={{ overflowWrap: 'anywhere' }}>{row.name || '工具'}</span><span>{row.status || '状态未知'}</span>
      </li>)}</ol> : <p className="dim small">暂无工具操作</p>}
    </div>
    <div className="insp-section"><h3>成果摘要</h3>
      {detail.artifacts.length ? <ol className="insp-feed">{detail.artifacts.map((row, index) => <li key={row.id ?? index}>
        <span className="dim small">{row.status || '成果'}</span><span style={{ overflowWrap: 'anywhere' }}>{row.title || '工作产物'}</span>
      </li>)}</ol> : <p className="dim small">当前还没有成果记录</p>}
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
    <aside className="inspector" aria-label={`工蜂 ${agentName(agent.name)}`}>
      <header className="insp-head">
        <span className={`insp-glyph c-${agent.caste}`}>
          <CasteGlyph caste={agent.caste} size={26} />
        </span>
        <div className="insp-title">
          <h2>{agentName(agent.name)}</h2>
          <span className="mono dim">
            {isNative ? agent.sourceEngine ?? '原生任务' : agent.id} · {agent.model ?? "未指定模型"}
          </span>
        </div>
        <button className="icon-btn" onClick={() => select(null)} aria-label="关闭工蜂详情" title="关闭（Esc）">
          <Icon name="close" />
        </button>
      </header>

      <div className="insp-state">
        <span className={`pill big s-${agent.state}`}>{agent.projection_restricted ? '视图受限' : STATE_LABEL[agent.state]}</span>
        <span className="dim">
          {isNative ? '原生执行节点' : CASTE_META[agent.caste].role}  · 已持续 {fmtMs(Math.max(0, clock - agent.since))}
        </span>
      </div>
      {agent.projection_restricted && <p className="insp-detail">当前账号不能读取此工蜂的业务上下文；这里的状态不代表运行节点已离线。</p>}
      {agent.detail && <p className="insp-detail">{systemText(agent.detail)}</p>}
      {isNative && !agent.projection_restricted && <div className="mono small dim">实际状态：{agent.sourceStatus ?? detail?.task.status ?? '未知'} · 引擎：{agent.sourceEngine ?? detail?.task.engine ?? '未知'}</div>}

      <div className="insp-section">
        <h3>当前任务</h3>
        {agent.projection_restricted ? <div className="dim">当前业务上下文不可读取，请核对本人的业务权限。</div> : task ? (
          <div className="insp-task">
            <div className="insp-task-title">{task.title}</div>
            {!isNative && parent && <div className="dim small">所属目标：“{parent.title}”</div>}
            {!isNative && <div className="honey-bar" aria-label={`任务进度 ${Math.round(task.progress * 100)}%`}>
              <i style={{ width: `${Math.round(task.progress * 100)}%` }} />
            </div>}
            <div className="mono small dim">
              {isNative ? agent.sourceStatus ?? task.sourceStatus ?? task.status : `${Math.round(task.progress * 100)}%`} · {task.startedAt ? `${fmtMs(clock - task.startedAt)}前开始` : isNative ? '等待实际执行记录' : '刚刚开始'}
            </div>
          </div>
        ) : (
          <div className="dim">暂无任务 · {isOrc ? "正在协调蜂群" : "等待可执行工作"}</div>
        )}
      </div>

      <div className="insp-stats">
        <div>
          <span className="mono">{agent.projection_restricted ? '—' : agent.stats.done}</span>
          <small>已完成</small>
        </div>
        <div>
          <span className="mono">{agent.projection_restricted ? '—' : agent.stats.failed}</span>
          <small>失败</small>
        </div>
        <div>
          <span className="mono">{agent.projection_restricted ? '—' : fmtNum(agent.stats.tokens)}</span>
          <small>Token 用量</small>
        </div>
        <div>
          <span className="mono">{agent.projection_restricted ? '—' : `${Math.round(agent.load * 100)}%`}</span>
          <small>负载</small>
        </div>
      </div>

      <div className="insp-actions">
        <button className="btn" onClick={() => stage.renderer?.focusAgent(agent.id, 3)}>
          <Icon name="focus" size={16} />  定位
        </button>
        {isNative && !agent.projection_restricted && <a className="btn" href={nativeWorkspaceLink(detail?.task, agent.sourceEngine)} target="_blank" rel="noopener">打开工作空间 ↗</a>}
        {!isNative && !isOrc && (
          <button
            className="btn"
            disabled={!connected}
            onClick={() =>
              void hub.command(
                paused ? { type: 'agent.resume', agentId: agent.id } : { type: 'agent.pause', agentId: agent.id },
                paused ? `已恢复${agentName(agent.name)}` : `已请求暂停${agentName(agent.name)}`,
              )
            }
          >
            <Icon name={paused ? 'play' : 'pause'} size={16} /> {paused ? "恢复" : "暂停"}
          </button>
        )}
        {!isNative && !isOrc &&
          (confirmRetire ? (
            <button
              className="btn danger"
              onClick={() => void hub.command({ type: 'agent.retire', agentId: agent.id }, `正在退役${agentName(agent.name)}`)}
            >
              
              确认退役
            </button>
          ) : (
            <button className="btn ghost" disabled={!connected} onClick={() => setConfirmRetire(true)}>
              <Icon name="power" size={16} />  退役
            </button>
          ))}
      </div>

      {isNative && !agent.projection_restricted && (detail ? <NativeTaskRecords detail={detail} relatives={relatives} /> : <div className="insp-section" role="status">
        <h3>实际工作详情</h3>
        <p className="dim small">{detailState.error ?? (!connected ? '连接已断开，详情已清除。' : accountStatus !== 'signed-in' ? '登录后读取当前账号可见的工作记录。' : detailState.status === 'loading' ? '正在读取公开工作摘要…' : '暂无可读取的任务详情。')}</p>
      </div>)}

      <div className="insp-section grow">
        <h3>近期活动</h3>
        <ol className="insp-feed">
          {recent.map((f) => (
            <li key={f.id} className={`l-${f.level}`}>
              <time className="mono">{fmtClock(f.ts)}</time>
              <span>{f.text}</span>
            </li>
          ))}
          {!recent.length && <li className="dim">暂无记录</li>}
        </ol>
      </div>
    </aside>
  );
}
