import { memo } from 'react';
import { BRAND, OFFLINE, PROJECT, RELEASE } from '../config/brand';
import type { MetricPoint } from '../state/reducer';
import { useAccount } from '../state/account';
import { useHive, useUi } from '../state/stores';
import { BrandMark } from './CasteGlyph';
import { fmtMs, fmtNum, fmtPct } from './format';
import { Icon } from './Icon';
import { stage, toggleFullscreen } from './stageApi';
import { systemText } from '../i18n/en';

export function TopBar() {
  const cluster = useHive((s) => s.hive.cluster);
  const clusterLabel = cluster ? `${cluster.name}${cluster.region ? ` · ${systemText(cluster.region)}` : ''}` : "no cluster";
  const view = useHive((s) => s.hive.view);
  const toggle = useUi((s) => s.toggle);
  const open = useUi((s) => s.open);
  return (
    <header className="topbar">
      <div className="brand">
        {OFFLINE ? <a className="demo-home" href="#home" aria-label="Back to demo home">← Home</a> : <BrandMark />}
        <div className="brand-text">
          <span className="wordmark">{BRAND.wordmark}</span>
          <span className="cluster mono" title={clusterLabel}>{clusterLabel}</span>
          {view && !view.complete && <span className="cluster mono" title="Display only. No limit on background work.">
            In view: workers {view.agentShown}/{view.agentTotal} · Tasks {view.taskShown}/{view.taskTotal} · No limit on background work
          </span>}
        </div>
        <DataBadge />
      </div>
      <Kpis />
      <div className="actions">
        {OFFLINE ? <>
          <a className="btn hide-sm" href={PROJECT} target="_blank" rel="noopener">GitHub ↗</a>
          <a className="btn hide-sm" href={RELEASE} target="_blank" rel="noopener">Run locally ↗</a>
        </> : <>
          <a className="btn hide-sm" href="/legacy/" title="Open the Hive workspace">Workspace</a>
          <a className="btn hide-sm" href="/work-screen/" title="Monitor progress and results">Work screen</a>
        </>}
        <button className="btn primary" onClick={() => open('command')} title="Give the colony an objective (K)">
          <Icon name="spark" size={16} />
          <span className="label">{OFFLINE ? 'Simulate' : 'New objective'}</span>
          <kbd>K</kbd>
        </button>
        <SetupButton />
        <SimToggle />
        <SoundToggle />
        <button className="icon-btn hide-sm" onClick={() => toggle('studio')} title="Studio: tune the visuals (T)" aria-label="Open studio">
          <Icon name="sliders" />
        </button>
        <button className="icon-btn hide-sm" onClick={() => toggle('help')} title="Shortcuts & legend (?)" aria-label="Help">
          <Icon name="help" />
        </button>
        <button className="icon-btn hide-sm" onClick={toggleFullscreen} title="Full screen (F)" aria-label="Full screen">
          <Icon name="expand" />
        </button>
      </div>
    </header>
  );
}

/** Always visible, including kiosk mode: synthetic data must never pass as live. */
export function DataBadge() {
  const conn = useHive((s) => s.connection);
  const mode = useHive((s) => s.hive.cluster?.mode);
  const effective = mode ?? (conn.info?.kind === 'mock' ? 'simulated' : undefined);
  let cls = 'badge';
  let text: string;
  let title: string;
  if (conn.status === 'connecting' || conn.status === 'idle') {
    cls += ' wait';
    text = "Connecting";
    title = `Connecting to ${conn.info?.label ?? "data source"}…`;
  } else if (conn.status === 'reconnecting') {
    cls += ' wait';
    text = "Reconnecting";
    title = conn.detail ?? "Connection lost — retrying";
  } else if (conn.status === 'error' && effective !== 'simulated') {
    cls += ' err';
    text = "Connection error";
    title = conn.detail ?? "The data source reported an error";
  } else if (effective === 'simulated') {
    cls += ' sim';
    text = "Simulated data";
    title = OFFLINE ? 'Local simulation. No model calls or external actions.' : 'This view uses the built-in simulator.';
  } else if (effective === 'replay') {
    cls += ' replay';
    text = "Replay";
    title = "Recorded session playback";
  } else {
    cls += ' live';
    text = "Live";
    title = `Connected to ${conn.info?.label ?? 'cluster'}`;
  }
  const [first, ...rest] = text.split(' ');
  return (
      <span className={cls} title={systemText(title)} role="status" aria-live="polite">
      <i aria-hidden="true" />
      {first}
      {rest.length > 0 && <span className="badge-rest"> {rest.join(' ')}</span>}
    </span>
  );
}

function Kpis() {
  const m = useHive((s) => s.hive.metrics);
  const history = useHive((s) => s.hive.history);
  if (!m) return <div className="kpis" />;
  return (
    <div className="kpis" aria-label="Cluster metrics">
      <Kpi label="Active agents" value={`${m.activeAgents}`} unit={`/ ${m.totalAgents}`} series={history} pick={(p) => p.activeAgents} />
      <Kpi label="Running" value={`${m.tasksInFlight}`} unit={`${m.queueDepth} queued`} series={history} pick={(p) => p.tasksInFlight} />
      <Kpi label="Throughput" value={m.throughputPerMin.toFixed(1)} unit="/min" series={history} pick={(p) => p.throughputPerMin} />
      <Kpi label="Latency p95" value={fmtMs(m.latencyP95Ms)} series={history} pick={(p) => p.latencyP95Ms} />
      <Kpi label="Tokens" value={fmtNum(m.tokensPerSec)} unit="/s" series={history} pick={(p) => p.tokensPerSec} />
      <Kpi label="Errors" value={fmtPct(m.errorRate)} series={history} pick={(p) => p.errorRate} alert={m.errorRate > 0.15} />
    </div>
  );
}

const Kpi = memo(function Kpi(props: {
  label: string;
  value: string;
  unit?: string;
  series: MetricPoint[];
  pick: (p: MetricPoint) => number;
  alert?: boolean;
}) {
  return (
    <div className={`kpi ${props.alert ? 'alert' : ''}`}>
      <span className="kpi-label">{props.label}</span>
      <span className="kpi-value mono" title={[props.value, props.unit].filter(Boolean).join(' ')}>
        {props.value}
        {props.unit && <small>{props.unit}</small>}
      </span>
      <Spark values={props.series.slice(-60).map(props.pick)} />
    </div>
  );
});

export function Spark({ values, w = 72, h = 16 }: { values: number[]; w?: number; h?: number }) {
  if (values.length < 2) return <svg className="spark" width={w} height={h} aria-hidden="true" />;
  const max = Math.max(...values, 1e-6);
  const min = Math.min(...values, 0);
  const span = max - min || 1;
  const pts = values.map((v, i) => `${((i / (values.length - 1)) * w).toFixed(1)},${(h - 1 - ((v - min) / span) * (h - 3)).toFixed(1)}`);
  return (
    <svg className="spark" width={w} height={h} viewBox={`0 0 ${w} ${h}`} aria-hidden="true">
      <polyline points={`0,${h} ${pts.join(' ')} ${w},${h}`} className="spark-area" />
      <polyline points={pts.join(' ')} className="spark-line" />
    </svg>
  );
}

/** Hive backend only: model, tool authorization, colony and account. */
function SetupButton() {
  const api = useHive((s) => s.connection.info?.api);
  const signedIn = useAccount((s) => s.status === 'signed-in');
  const toggle = useUi((s) => s.toggle);
  if (api === undefined || !signedIn) return null;
  return (
    <button className="icon-btn wide hide-sm" onClick={() => toggle('setup')} title="Hive setup: model, authorization, colony, account (S)" aria-label="Settings">
      <Icon name="power" size={16} />
      <span>Settings</span>
    </button>
  );
}

function SimToggle() {
  const info = useHive((s) => s.connection.info);
  const paused = useUi((s) => s.simPaused);
  const set = useUi((s) => s.setSimPaused);
  if (!info?.canPause) return null;
  return (
    <button
      className={`icon-btn hide-sm ${paused ? 'on' : ''}`}
      onClick={() => set(!paused)}
      aria-pressed={paused}
      title={paused ? "Resume simulation (Space)" : "Pause simulation (Space)"}
      aria-label={paused ? "Resume simulation" : "Pause simulation"}
    >
      <Icon name={paused ? 'play' : 'pause'} />
    </button>
  );
}

export function SoundToggle() {
  const on = useUi((s) => s.settings.sound);
  return (
    <button
      className={`icon-btn hide-sm ${on ? 'on' : ''}`}
      onClick={() => void toggleSound()}
      aria-pressed={on}
      title={on ? "Mute sonification (M)" : "Enable sonification (M)"}
      aria-label={on ? "Mute sonification" : "Enable sonification"}
    >
      <Icon name={on ? 'soundOn' : 'soundOff'} />
    </button>
  );
}

/** Must run inside a user gesture so the AudioContext may start. */
export async function toggleSound() {
  const ui = useUi.getState();
  const next = !ui.settings.sound;
  ui.setSetting('sound', next);
  if (next) {
    try {
      await stage.sonifier?.enable();
    } catch {
      ui.setSetting('sound', false);
      ui.toast("Audio is not available in this browser", 'warn');
    }
  } else stage.sonifier?.disable();
}
