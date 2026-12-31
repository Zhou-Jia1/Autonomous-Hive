import { memo, useMemo, useState } from 'react';
import type { Caste } from '../protocol/schema';
import type { AgentView } from '../state/reducer';
import { useHub } from '../state/hub';
import { useHive, useUi } from '../state/stores';
import { CasteGlyph, StateHex } from './CasteGlyph';
import { CASTE_META, CASTE_ORDER, STATE_LABEL } from './format';
import { Icon } from './Icon';
import { agentName } from '../i18n/en';

type Filter = 'all' | 'active' | 'attention';
const ACTIVE = new Set(['thinking', 'acting', 'waiting']);
const ATTENTION = new Set(['blocked', 'paused', 'offline']);

export function ColonyPanel() {
  const agents = useHive((s) => s.hive.agents);
  const order = useHive((s) => s.hive.agentOrder);
  const canSpawn = useHive((s) => s.connection.status === 'open');
  const [filter, setFilter] = useState<Filter>('all');
  const [collapsed, setCollapsed] = useState<Partial<Record<Caste, boolean>>>({});
  const hub = useHub();

  const groups = useMemo(() => {
    const by = new Map<Caste, AgentView[]>();
    for (const c of CASTE_ORDER) by.set(c, []);
    for (const id of order) {
      const a = agents[id];
      if (a) by.get(a.caste)?.push(a);
    }
    return by;
  }, [agents, order]);

  const total = order.length;
  const active = order.filter((id) => agents[id] && ACTIVE.has(agents[id].state)).length;
  const attention = order.filter((id) => agents[id] && ATTENTION.has(agents[id].state)).length;

  return (
    <section className="panel colony" aria-label="Colony">
      <header className="panel-head">
        <h2>
          
          Colony <span className="count mono">{total}</span>
        </h2>
        <div className="seg" role="tablist" aria-label="Filter agents">
          {(
            [
              ['all', "All", total],
              ['active', "Busy", active],
              ['attention', "Attention", attention],
            ] as const
          ).map(([k, l, n]) => (
            <button key={k} role="tab" aria-selected={filter === k} className={filter === k ? 'on' : ''} onClick={() => setFilter(k)}>
              {l}
              <span className="mono">{n}</span>
            </button>
          ))}
        </div>
      </header>
      <div className="panel-body scroll">
        {CASTE_ORDER.map((caste) => {
          const list = groups.get(caste) ?? [];
          const shown = list.filter((a) =>
            filter === 'all' ? true : filter === 'active' ? ACTIVE.has(a.state) : ATTENTION.has(a.state),
          );
          if (!list.length) return null;
          const busy = list.filter((a) => ACTIVE.has(a.state)).length;
          const isCollapsed = collapsed[caste];
          return (
            <div key={caste} className={`caste-group c-${caste}`}>
              <div className="caste-head">
                <button
                  className="caste-toggle"
                  onClick={() => setCollapsed({ ...collapsed, [caste]: !isCollapsed })}
                  aria-expanded={!isCollapsed}
                >
                  <Icon name={isCollapsed ? 'chevronRight' : 'chevronDown'} size={14} />
                  <span className="caste-glyph">
                    <CasteGlyph caste={caste} size={14} />
                  </span>
                  <span className="caste-name">{CASTE_META[caste].label}</span>
                  <span className="caste-role">{CASTE_META[caste].role}</span>
                  <span className="caste-count mono">
                    {busy}/{list.length}
                  </span>
                </button>
                {caste !== 'orchestrator' && (
                  <button
                    className="mini-btn"
                    disabled={!canSpawn}
                    title={`Spawn ${CASTE_META[caste].one.toLowerCase()}`}
                    aria-label={`Spawn ${CASTE_META[caste].one.toLowerCase()}`}
                    onClick={() => void hub.command({ type: 'agent.spawn', caste }, `Spawned ${CASTE_META[caste].one}`)}
                  >
                    <Icon name="plus" size={13} />
                  </button>
                )}
              </div>
              {!isCollapsed && (
                <ul className="agent-list">
                  {shown.map((a) => (
                    <AgentRow key={a.id} agent={a} />
                  ))}
                  {!shown.length && <li className="empty">{filter === 'active' ? 'No active workers' : 'No workers need attention'}</li>}
                </ul>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}

const AgentRow = memo(function AgentRow({ agent }: { agent: AgentView }) {
  const selected = useUi((s) => s.selected === agent.id);
  const select = useUi((s) => s.select);
  const highlight = useUi((s) => s.highlight);
  return (
    <li>
      <button
        className={`agent-row ${selected ? 'selected' : ''} s-${agent.state}`}
        onClick={() => select(selected ? null : agent.id)}
        onMouseEnter={() => highlight(agent.id)}
        onMouseLeave={() => highlight(null)}
        onFocus={() => highlight(agent.id)}
        onBlur={() => highlight(null)}
        aria-pressed={selected}
        aria-label={`${agentName(agent.name)}, ${agent.projection_restricted ? 'Limited view' : STATE_LABEL[agent.state]}`}
      >
        <StateHex state={agent.state} caste={agent.caste} />
        <span className="agent-name">{agentName(agent.name)}</span>
        <span className="agent-state">{agent.projection_restricted ? 'Limited view' : STATE_LABEL[agent.state]}</span>
        <span className="load" aria-hidden="true">
          <i style={{ width: `${Math.round(agent.load * 100)}%` }} />
        </span>
      </button>
    </li>
  );
});
