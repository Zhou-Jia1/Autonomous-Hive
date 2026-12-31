import { BRAND } from '../config/brand';
import { useHive, useUi } from '../state/stores';
import { CasteGlyph } from './CasteGlyph';
import { CASTE_META, CASTE_ORDER } from './format';
import { Icon } from './Icon';

const KEYS: [string, string][] = [
  ["K or /", "New objective / command palette"],
  ['T', "View settings"],
  ...(import.meta.env.MODE === 'offline' ? [] : [['S', 'Hive setup (live backend only)'] as [string, string]]),
  ['D', "Auto director on / off"],
  ['0', "Fit colony in view"],
  ['+  −', "Zoom"],
  ["Drag · right-drag · wheel", "Orbit · pan · zoom (3D)"],
  ["Click · double-click", "Inspect / focus an agent"],
  ['[  ]', "Toggle left / right panels"],
  ['B', "Expand / collapse the telemetry deck"],
  ['H', "Hide interface (clean view)"],
  ['Space', "Pause simulation"],
  ['M', "Sonification on / off"],
  ['F', "Full screen"],
  ['Esc', "Close / deselect"],
];

export function HelpOverlay() {
  const close = () => useUi.getState().open(null);
  const info = useHive((s) => s.connection.info);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && close()}>
      <div className="help" role="dialog" aria-modal="true" aria-label="Help">
        <header className="drawer-head">
          <div>
            <h2>{BRAND.name}</h2>
            <p className="dim small">{BRAND.tagline}</p>
          </div>
          <button className="icon-btn" onClick={close} aria-label="Close help" autoFocus>
            <Icon name="close" />
          </button>
        </header>
        <div className="help-grid">
          <section>
            <h3>Shortcuts</h3>
            <dl className="keys">
              {KEYS.map(([k, d]) => (
                <div key={k}>
                  <dt>
                    {k.split('  ').map((p) => (
                      <kbd key={p}>{p}</kbd>
                    ))}
                  </dt>
                  <dd>{d}</dd>
                </div>
              ))}
            </dl>
          </section>
          <section>
            <h3>Reading the comb</h3>
            <p className="small">
              Each hexagon represents one agent. The orchestrator sits at the center, surrounded by agents grouped by role. An active cell glows and <b>fills from the bottom</b> as the task progresses. Trails between cells represent messages. Warm areas show recent activity.
            </p>
            <ul className="castes">
              {CASTE_ORDER.map((c) => (
                <li key={c} className={`c-${c}`}>
                  <CasteGlyph caste={c} size={16} />
                  <b>{CASTE_META[c].one}</b>
                  <span className="dim">{CASTE_META[c].role}</span>
                </li>
              ))}
            </ul>
            <h3>Data source</h3>
            <p className="small">
              Connected to <b>{info?.label ?? '—'}</b>. The badge in the top bar always says whether data is simulated or live. {import.meta.env.MODE === 'offline' ? 'Download the full release to run live tasks.' : <>Use <code>?source=ws&amp;url=wss://host/hive</code> to connect a cluster using Hive Protocol v1.</>}
            </p>
            <h3>About</h3>
            <p className="small dim">
              Original design and code. Fonts: Space Grotesk and IBM Plex Mono (SIL Open Font License), bundled locally — no third-party requests. Sound is synthesized in the browser and is off by default.
            </p>
          </section>
        </div>
      </div>
    </div>
  );
}

export function Toasts() {
  const toasts = useUi((s) => s.toasts);
  const dismiss = useUi((s) => s.dismiss);
  return (
    <div className="toasts" role="status" aria-live="polite">
      {toasts.map((t) => (
        <button key={t.id} className={`toast t-${t.tone}`} onClick={() => dismiss(t.id)}>
          <Icon name={t.tone === 'error' || t.tone === 'warn' ? 'alert' : 'check'} size={15} />
          {t.text}
        </button>
      ))}
    </div>
  );
}
