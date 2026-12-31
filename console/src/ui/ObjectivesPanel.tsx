import { countLabel } from '../i18n/en';
import { useMemo, useState } from 'react';
import { objectiveView, type ObjectiveView } from '../state/reducer';
import { useHub } from '../state/hub';
import { useHive, useUi } from '../state/stores';
import { CasteGlyph } from './CasteGlyph';
import { PHASE_LABEL, fmtMs } from './format';
import { Icon } from './Icon';

const STAGE_LABEL: Record<ObjectiveView['stage'], string> = {
  queued: "Queued",
  paused: "Paused",
  blocked: "Blocked",
  waiting: "Waiting",
  planning: "Planning",
  running: "Running",
  review: "In review",
  done: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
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
    <section className="panel objectives" aria-label="Objectives">
      <header className="panel-head">
        <h2>
          
          Objectives <span className="count mono">{active} active{queued > 0 && ` · ${queued} queued`}</span>
        </h2>
        {reportsAvailable && views.some(v => v.root.sourceKind !== 'native_task') && <a className="mini-btn text" href="/legacy/report.html" target="_blank" rel="noopener">Reports ↗</a>}
        <button className="mini-btn text" onClick={() => open('command')}>
          <Icon name="plus" size={13} />  New
        </button>
      </header>
      <div className="panel-body scroll">
        {views.map((v) => (
          <ObjectiveCard key={v.root.id} view={v} now={hive.clock} />
        ))}
        {!views.length && (
          <div className="empty block">
            
            No objectives yet.{' '}
            <button className="link" onClick={() => open('command')}>
              
              Give the colony one
            </button>.
            {reportsAvailable && <a className="link" href="/legacy/report.html?demo=replay" target="_blank" rel="noopener">Try replay ↗</a>}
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
              <button className="mini-btn danger text" onClick={() => void hub.command({ type: 'task.cancel', taskId: root.id }, "Objective cancelled")}>
                
                Cancel it
              </button>
              <button className="mini-btn text" onClick={() => setConfirm(false)}>
                
                Keep
              </button>
            </span>
          ) : (
            <button className="mini-btn" title="Cancel objective" aria-label="Cancel objective" onClick={() => setConfirm(true)}>
              <Icon name="close" size={13} />
            </button>
          ))}
      </div>
      {!isNative && (phases.length > 0 || stage === 'planning') && <div className="phase-bar" aria-label={`${countLabel(view.total, 'subtask')}, ${view.done} finished`}>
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
        {isNative ? <span>{root.sourceEngine ?? 'Native task'}</span> : phases.length > 0 && <span>{live && current ? PHASE_LABEL[current.caste] : `${view.done}/${view.total}`}</span>}
        <span className="grow" />
        <span>{fmtMs(elapsed)}</span>
      </div>
      {reportsAvailable && !isNative && <div className="objective-actions">
        {stage === 'done' && <a className="mini-btn text report-link" href={`/legacy/report.html?task=${encodeURIComponent(root.id)}`} target="_blank" rel="noopener">View report ↗</a>}
        <a className="mini-btn text" href={'/legacy/report.html?replay=' + encodeURIComponent(root.id)} target="_blank" rel="noopener">Replay ↗</a>
        <a className="mini-btn text" href={`/legacy/?task=${encodeURIComponent(root.id)}`} target="_blank" rel="noopener">Task details</a>
      </div>}
      {reportsAvailable && isNative && <div className="objective-actions">
        <a className="mini-btn text" href="/work-screen/" target="_blank" rel="noopener">Work details ↗</a>
        {root.assignee && agents[root.assignee] && <button className="mini-btn text" onClick={() => select(root.assignee!)}>View worker</button>}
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
                  <span className="dim mono">{t.status === 'queued' ? 'Queued' : '—'}</span>
                )}
                <span className="mini-progress" aria-hidden="true">
                  <i style={{ width: `${Math.round((t.status === 'done' ? 1 : t.progress) * 100)}%` }} />
                </span>
              </li>
            );
          })}
          {!view.subtasks.length && <li className="empty">{stage === 'queued' ? 'Waiting for a worker' : stage === 'planning' ? 'The orchestrator is planning…' : 'No subtasks'}</li>}
        </ul>
      )}
    </article>
  );
}
