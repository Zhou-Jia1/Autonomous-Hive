import { useMemo, useState } from 'react';
import { objectiveView, type ObjectiveView } from '../state/reducer';
import { useHub } from '../state/hub';
import { useHive, useUi } from '../state/stores';
import { CasteGlyph } from '../../ui/CasteGlyph';
import { PHASE_LABEL, fmtMs } from './format';
import { Icon } from '../../ui/Icon';

const STAGE_LABEL: Record<ObjectiveView['stage'], string> = {
  queued: "排队中",
  paused: "已暂停",
  blocked: "受阻",
  waiting: "等待中",
  planning: "规划中",
  running: "执行中",
  review: "评审中",
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

export function ObjectivesPanel() {
  const hive = useHive((s) => s.hive);
  const open = useUi((s) => s.open);
  const reportsAvailable = useHive((s) => s.connection.info?.api !== undefined);
  const views = useMemo(
    () =>
      hive.objectiveOrder
        .slice(-12)
        .reverse()
        .map((id) => objectiveView(hive, id))
        .filter((v): v is ObjectiveView => !!v),
    [hive],
  );
  const active = views.filter((v) => v.stage === 'planning' || v.stage === 'running' || v.stage === 'review').length;
  const queued = views.filter(v => v.stage === 'queued').length;

  return (
    <section className="panel objectives" aria-label="任务目标">
      <header className="panel-head">
        <h2>
          
          任务目标 <span className="count mono">{active} 活跃{queued > 0 && ` · ${queued} 排队`}</span>
        </h2>
        {reportsAvailable && views.some(v => v.root.sourceKind !== 'native_task') && <a className="mini-btn text" href="/legacy/report.html" target="_blank" rel="noopener">报告中心 ↗</a>}
        <button className="mini-btn text" onClick={() => open('command')}>
          <Icon name="plus" size={13} />  新建
        </button>
      </header>
      <div className="panel-body scroll">
        {views.map((v) => (
          <ObjectiveCard key={v.root.id} view={v} now={hive.clock} />
        ))}
        {!views.length && (
          <div className="empty block">
            
            暂无任务目标。{' '}
            <button className="link" onClick={() => open('command')}>
              
              向蜂巢提交一个目标
            </button>。
            {reportsAvailable && <a className="link" href="/legacy/report.html?demo=replay" target="_blank" rel="noopener">查看复盘示例 ↗</a>}
          </div>
        )}
      </div>
    </section>
  );
}

function ObjectiveCard({ view, now }: { view: ObjectiveView; now: number }) {
  const [expanded, setExpanded] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const hub = useHub();
  const agents = useHive((s) => s.hive.agents);
  const select = useUi((s) => s.select);
  const reportsAvailable = useHive((s) => s.connection.info?.api !== undefined);
  const { root, phases, stage } = view;
  const isNative = root.sourceKind === 'native_task';
  const live = stage === 'planning' || stage === 'running' || stage === 'review';
  const cancellable = !['done', 'failed', 'cancelled'].includes(stage);
  const elapsed = (root.endedAt ?? now) - root.createdAt;
  const current = phases.find((p) => p.done < p.total);

  return (
    <article className={`objective st-${stage}`}>
      <div className="objective-head">
        <button className="objective-title" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
          <Icon name={expanded ? 'chevronDown' : 'chevronRight'} size={14} />
          <span>{root.title}</span>
        </button>
        {cancellable && !isNative &&
          (confirm ? (
            <span className="confirm">
              <button className="mini-btn danger text" onClick={() => void hub.command({ type: 'task.cancel', taskId: root.id }, "目标已取消")}>
                
                确认取消
              </button>
              <button className="mini-btn text" onClick={() => setConfirm(false)}>
                
                继续保留
              </button>
            </span>
          ) : (
            <button className="mini-btn" title="取消目标" aria-label="取消目标" onClick={() => setConfirm(true)}>
              <Icon name="close" size={13} />
            </button>
          ))}
      </div>
      {!isNative && (phases.length > 0 || stage === 'planning') && <div className="phase-bar" aria-label={`${view.total} 个子任务中已有 ${view.done} 个结束`}>
        {phases.length ? (
          phases.map((p) => (
            <span key={p.index} className={`phase c-${p.caste}`} title={`${PHASE_LABEL[p.caste]} · ${p.done}/${p.total}`}>
              <i style={{ width: `${p.total ? (p.done / p.total) * 100 : 0}%` }} />
            </span>
          ))
        ) : (
          <span className="phase planning">
            <i />
          </span>
        )}
      </div>}
      <div className="objective-meta mono">
        <span className={`stage-chip st-${stage}`}>{isNative ? root.sourceStatus ?? root.status : STAGE_LABEL[stage]}</span>
        {isNative ? <span>{root.sourceEngine ?? '原生任务'}</span> : phases.length > 0 && <span>{live && current ? PHASE_LABEL[current.caste] : `${view.done}/${view.total}`}</span>}
        <span className="grow" />
        <span>{fmtMs(elapsed)}</span>
      </div>
      {reportsAvailable && !isNative && <div className="objective-actions">
        {stage === 'done' && <a className="mini-btn text report-link" href={`/legacy/report.html?task=${encodeURIComponent(root.id)}`} target="_blank" rel="noopener">查看报告 ↗</a>}
        <a className="mini-btn text" href={'/legacy/report.html?replay=' + encodeURIComponent(root.id)} target="_blank" rel="noopener">任务复盘 ↗</a>
        <a className="mini-btn text" href={`/legacy/?task=${encodeURIComponent(root.id)}`} target="_blank" rel="noopener">任务详情</a>
      </div>}
      {reportsAvailable && isNative && <div className="objective-actions">
        <a className="mini-btn text" href="/work-screen/" target="_blank" rel="noopener">工作详情 ↗</a>
        {root.assignee && agents[root.assignee] && <button className="mini-btn text" onClick={() => select(root.assignee!)}>查看工蜂</button>}
      </div>}
      {expanded && (
        <ul className="subtasks">
          {view.subtasks.map((t) => {
            const a = t.assignee ? agents[t.assignee] : undefined;
            return (
              <li key={t.id} className={`subtask t-${t.status}`}>
                <span className={`c-${t.caste}`}>
                  <CasteGlyph caste={t.caste} size={12} />
                </span>
                <span className="subtask-title">{t.title}</span>
                {a ? (
                  <button className="link mono" onClick={() => select(a.id)}>
                    {a.id}
                  </button>
                ) : (
                  <span className="dim mono">{t.status === 'queued' ? '排队中' : '—'}</span>
                )}
                <span className="mini-progress" aria-hidden="true">
                  <i style={{ width: `${Math.round((t.status === 'done' ? 1 : t.progress) * 100)}%` }} />
                </span>
              </li>
            );
          })}
          {!view.subtasks.length && <li className="empty">{stage === 'queued' ? '等待执行器领取任务' : stage === 'planning' ? '协调蜂正在规划…' : '暂无派生任务'}</li>}
        </ul>
      )}
    </article>
  );
}
