import { useEffect, useState } from 'react';
import { BRAND } from '../config/brand';
import type { Caste, HiveEvent } from '../protocol/schema';
import { useHub, type HiveHub } from '../state/hub';
import { useAccount } from '../state/account';
import { watchPrivateViewReset } from '../state/viewBoundary';
import { useHive, useUi } from '../state/stores';
import { BrandMark } from './CasteGlyph';
import { fmtMs } from './format';
import { countLabel, agentName, MODE_LABEL, systemText } from '../i18n/en';

/** Title card shown when a colony first comes online. */
export function IntroCard() {
  const cluster = useHive((s) => s.hive.cluster);
  const count = useHive((s) => s.hive.agentOrder.length);
  const [shownFor, setShownFor] = useState<string | null>(null);
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    if (!cluster || shownFor === cluster.id) return;
    setShownFor(cluster.id);
    setVisible(true);
    const t = setTimeout(() => setVisible(false), 3600);
    return () => clearTimeout(t);
  }, [cluster, shownFor]);

  if (!visible || !cluster) return null;
  return (
    <div className="intro" aria-hidden="true">
      <div className="intro-mark">
        <BrandMark size={44} />
      </div>
      <div className="intro-word">{BRAND.wordmark}</div>
      <div className="intro-line" />
      <div className="intro-meta mono">
        {cluster.name} · {countLabel(count, 'agent')} · 6 roles · {MODE_LABEL[cluster.mode] ?? cluster.mode}
      </div>
    </div>
  );
}

interface Caption {
  id: number;
  revision: number;
  kicker: string;
  text: string;
  tone: 'info' | 'ok' | 'warn' | 'error' | 'vote';
  caste?: Caste;
}

/**
 * Lower-third captions that narrate what the colony is doing. They make a
 * looping demo self-explanatory for an audience that cannot read the feed.
 */
export function watchCaptions(hub: Pick<HiveHub, 'subscribe'>, publish: (caption: Caption | null) => void) {
    const queue: Caption[] = [];
    let timer: ReturnType<typeof setTimeout> | null = null, seq = 0, generation = 0, disposed = false;
    const clear = () => {
      generation++;
      queue.length = 0;
      if (timer) clearTimeout(timer);
      timer = null;
      publish(null);
    };
    const show = (epoch: number) => {
      if (disposed || epoch !== generation) return;
      const next = queue.shift() ?? null;
      publish(next);
      if (!disposed && epoch === generation) timer = next ? setTimeout(() => show(epoch), 4200) : null;
    };
    const push = (c: Omit<Caption, 'id' | 'revision'>) => {
      queue.push({ ...c, id: ++seq, revision: useAccount.getState().revision });
      if (queue.length > 3) queue.splice(0, queue.length - 3);
      if (!timer) show(generation);
    };
    const offReset = watchPrivateViewReset(hub, clear);
    const off = hub.subscribe((e: HiveEvent) => {
      if (useHive.getState().connection.info?.api !== undefined && useAccount.getState().status !== 'signed-in') return;
      const hive = useHive.getState().hive;
      const name = (id?: string | null) => agentName((id && hive.agents[id]?.name) || 'Agent');
      switch (e.type) {
        case 'task.created':
          if (!e.data.task.parentId) push({ kicker: "New objective", text: e.data.task.title, tone: 'info', caste: 'orchestrator' });
          break;
        case 'consensus.opened':
          push({ kicker: "Review", text: `${e.data.participants.length ? `${countLabel(e.data.participants.length, 'reviewer')} active` : 'Review open'} · ${e.data.topic.replace(/^Accept result: /, '')}`, tone: 'vote', caste: 'guard' });
          break;
        case 'consensus.closed':
          push(
            e.data.outcome === 'approved'
              ? { kicker: "Review", text: "Approved — the colony accepts the result", tone: 'ok', caste: 'guard' }
              : { kicker: "Review", text: "Rejected — builders are revising the draft", tone: 'warn', caste: 'guard' },
          );
          break;
        case 'task.completed': {
          const t = hive.tasks[e.data.id];
          if (t && !t.parentId) push({ kicker: "Objective complete", text: `${t.title} · ${fmtMs(e.data.durationMs)}`, tone: 'ok', caste: 'orchestrator' });
          break;
        }
        case 'task.failed': {
          const t = hive.tasks[e.data.id];
          if (t?.parentId) push({ kicker: "Incident", text: `${name(t.assignee)}: ${systemText(e.data.error)}${e.data.retryable ? " — retrying" : ''}`, tone: 'error', caste: t.caste });
          break;
        }
        case 'agent.joined':
          if (!e.data.agent.projection_restricted) push({ kicker: "Colony", text: `${agentName(e.data.agent.name)} joined the hive`, tone: 'info', caste: e.data.agent.caste });
          break;
        default:
          break;
      }
    });
    return () => {
      if (disposed) return;
      disposed = true;
      off();
      offReset();
      clear();
    };
}

export function Captions() {
  const hub = useHub();
  const director = useUi((s) => s.settings.director);
  const chrome = useUi((s) => s.chrome);
  const revision = useAccount((s) => s.revision);
  const [current, setCurrent] = useState<Caption | null>(null);
  useEffect(() => watchCaptions(hub, setCurrent), [hub]);

  if (!current || current.revision !== revision || (chrome && !director)) return null;
  return (
    <div className={`caption tone-${current.tone} ${chrome ? 'docked' : 'lower-third'}`} key={current.id} role="status" aria-live="polite">
      <span className={`caption-kicker ${current.caste ? `c-${current.caste}` : ''}`}>
        <i />
        {current.kicker}
      </span>
      <span className="caption-text">{current.text}</span>
    </div>
  );
}
