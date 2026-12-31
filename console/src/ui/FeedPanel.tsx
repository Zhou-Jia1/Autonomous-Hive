import { memo, useMemo, useState } from 'react';
import type { FeedItem } from '../state/reducer';
import { useHive, useUi } from '../state/stores';
import { fmtClock } from './format';

type Filter = 'all' | 'work' | 'message' | 'consensus' | 'alerts';
const FILTERS: [Filter, string][] = [
  ['all', "All"],
  ['work', "Work"],
  ['message', "Messages"],
  ['consensus', "Consensus"],
  ['alerts', "Alerts"],
];

const match = (f: Filter, i: FeedItem) =>
  f === 'all' ? true : f === 'alerts' ? i.level === 'warn' || i.level === 'error' : f === 'work' ? i.kind === 'work' || i.kind === 'colony' || i.kind === 'log' : i.kind === f;

/** "Waggle feed": the colony's event stream, newest first. Hover to freeze it. */
export function FeedPanel() {
  const feed = useHive((s) => s.hive.feed);
  const [filter, setFilter] = useState<Filter>('all');
  const [frozenAt, setFrozenAt] = useState<number | null>(null);

  const items = useMemo(() => {
    const out: FeedItem[] = [];
    for (let i = feed.length - 1; i >= 0 && out.length < 90; i--) {
      const it = feed[i];
      if (frozenAt !== null && it.id > frozenAt) continue;
      if (match(filter, it)) out.push(it);
    }
    return out;
  }, [feed, filter, frozenAt]);

  const newer = frozenAt === null ? 0 : feed.filter((i) => i.id > frozenAt && match(filter, i)).length;

  return (
    <section className="panel feed" aria-label="Activity">
      <header className="panel-head">
        <h2>
          
          Activity
          {frozenAt !== null && <span className="paused-pill">Scrolling paused{newer ? ` · ${newer} new events` : ''}</span>}
        </h2>
        <div className="chips" role="tablist" aria-label="Filter events">
          {FILTERS.map(([k, l]) => (
            <button key={k} role="tab" aria-selected={filter === k} className={`chip ${filter === k ? 'on' : ''}`} onClick={() => setFilter(k)}>
              {l}
            </button>
          ))}
        </div>
      </header>
      <ol
        className="panel-body scroll feed-list"
        onMouseEnter={() => setFrozenAt(feed.length ? feed[feed.length - 1].id : 0)}
        onMouseLeave={() => setFrozenAt(null)}
        aria-live="off"
      >
        {items.map((it) => (
          <FeedRow key={it.id} item={it} />
        ))}
        {!items.length && <li className="empty">Waiting for events…</li>}
      </ol>
    </section>
  );
}

const FeedRow = memo(function FeedRow({ item }: { item: FeedItem }) {
  const select = useUi((s) => s.select);
  const clickable = !!item.agentId;
  return (
    <li className={`feed-row k-${item.kind} l-${item.level}`}>
      <time className="mono">{fmtClock(item.ts)}</time>
      <i className="dot" aria-hidden="true" />
      {clickable ? (
        <button className="feed-text link" onClick={() => select(item.agentId!)} title="Inspect agent">
          {item.text}
        </button>
      ) : (
        <span className="feed-text">{item.text}</span>
      )}
    </li>
  );
});
