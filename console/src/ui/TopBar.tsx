import { memo } from 'react';
import { BRAND } from '../config/brand';
import type { MetricPoint } from '../state/reducer';
import { useAccount } from '../state/account';
import { useHive, useUi } from '../state/stores';
import { BrandMark } from './CasteGlyph';
import { fmtMs, fmtNum, fmtPct } from './format';
import { Icon } from './Icon';
import { stage, toggleFullscreen } from './stageApi';
import { systemText } from '../i18n/zh';

export function TopBar() {
  const cluster = useHive((s) => s.hive.cluster);
  const view = useHive((s) => s.hive.view);
  const toggle = useUi((s) => s.toggle);
  const open = useUi((s) => s.open);
  return (
    <header className="topbar">
      <div className="brand">
        <BrandMark />
        <div className="brand-text">
          <span className="wordmark">{BRAND.wordmark}</span>
          <span className="cluster mono">
            {cluster ? `${cluster.name}${cluster.region ? ` · ${systemText(cluster.region)}` : ''}` : "未连接蜂巢"}
          </span>
          {view && !view.complete && <span className="cluster mono" title="视图窗口，不限制后台执行数量">
            视图窗口：工蜂 {view.agentShown}/{view.agentTotal} · 任务 {view.taskShown}/{view.taskTotal} · 不限制后台执行数量
          </span>}
        </div>
        <DataBadge />
      </div>
      <Kpis />
      <div className="actions">
        <a className="btn hide-sm" href="/legacy/" title="打开蜂巢原版工作空间">工作空间</a>
        <a className="btn hide-sm" href="/work-screen/" title="查看蜂群工作与交付">工作大屏</a>
        <button className="btn primary" onClick={() => open('command')} title="向蜂巢提交目标（K）">
          <Icon name="spark" size={16} />
          <span className="label">新建目标</span>
          <kbd>K</kbd>
        </button>
        <SetupButton />
        <SimToggle />
        <SoundToggle />
        <button className="icon-btn hide-sm" onClick={() => toggle('studio')} title="调整界面与视觉效果（T）" aria-label="打开视觉设置">
          <Icon name="sliders" />
        </button>
        <button className="icon-btn hide-sm" onClick={() => toggle('help')} title="快捷键与图例（?）" aria-label="帮助">
          <Icon name="help" />
        </button>
        <button className="icon-btn hide-sm" onClick={toggleFullscreen} title="全屏（F）" aria-label="全屏">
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
    text = "正在连接";
    title = `正在连接 ${conn.info?.label ?? "数据源"}…`;
  } else if (conn.status === 'reconnecting') {
    cls += ' wait';
    text = "正在重连";
    title = conn.detail ?? "连接已断开，正在重试";
  } else if (conn.status === 'error' && effective !== 'simulated') {
    cls += ' err';
    text = "连接异常";
    title = conn.detail ?? "数据源报告异常";
  } else if (effective === 'simulated') {
    cls += ' sim';
    text = "模拟数据";
    title = "当前数值和事件均由内置模拟器生成。可通过 ?source=ws&url=wss://… 连接真实集群。";
  } else if (effective === 'replay') {
    cls += ' replay';
    text = "回放";
    title = "历史会话回放";
  } else {
    cls += ' live';
    text = "实时";
    title = `实时连接： ${conn.info?.label ?? 'cluster'}`;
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
    <div className="kpis" aria-label="集群运行指标">
      <Kpi label="活跃工蜂" value={`${m.activeAgents}`} unit={`/ ${m.totalAgents}`} series={history} pick={(p) => p.activeAgents} />
      <Kpi label="执行中" value={`${m.tasksInFlight}`} unit={`排队 ${m.queueDepth}`} series={history} pick={(p) => p.tasksInFlight} />
      <Kpi label="吞吐量" value={m.throughputPerMin.toFixed(1)} unit="/分钟" series={history} pick={(p) => p.throughputPerMin} />
      <Kpi label="P95 延迟" value={fmtMs(m.latencyP95Ms)} series={history} pick={(p) => p.latencyP95Ms} />
      <Kpi label="Token 用量" value={fmtNum(m.tokensPerSec)} unit="/秒" series={history} pick={(p) => p.tokensPerSec} />
      <Kpi label="错误率" value={fmtPct(m.errorRate)} series={history} pick={(p) => p.errorRate} alert={m.errorRate > 0.15} />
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
      <span className="kpi-value mono">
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
    <button className="icon-btn wide hide-sm" onClick={() => toggle('setup')} title="系统设置：模型、授权、蜂群和账户（S）">
      <Icon name="power" size={16} />
      <span>系统设置</span>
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
      title={paused ? "继续模拟（空格）" : "暂停模拟（空格）"}
      aria-label={paused ? "继续模拟" : "暂停模拟"}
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
      title={on ? "关闭提示音（M）" : "开启提示音（M）"}
      aria-label={on ? "关闭提示音" : "开启提示音"}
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
      ui.toast("当前浏览器不支持提示音", 'warn');
    }
  } else stage.sonifier?.disable();
}
