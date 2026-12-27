import { useEffect, useRef, useState, type MouseEvent as ReactMouseEvent } from 'react';
import type { Caste } from '../protocol/schema';
import type { HiveState, MetricPoint } from '../state/reducer';
import { useHive, useUi } from '../state/stores';
import { telemetry } from '../state/telemetry';
import { useHub } from '../state/hub';
import { watchPrivateViewReset } from '../state/viewBoundary';
import { CASTE_META, CASTE_ORDER, fmtMs, fmtNum } from './format';
import { Icon } from './Icon';
import { agentName, TASK_LABEL } from '../i18n/zh';

const LOG_WINDOW = 150_000;
const MATRIX_WINDOW = 60_000;

/* ------------------------------------------------------------------ */
/* helpers                                                             */
/* ------------------------------------------------------------------ */

function cssVar(name: string) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || '#888';
}

function withAlpha(color: string, a: number) {
  const m = color.match(/^#([0-9a-f]{6})$/i);
  if (!m) return color;
  const n = parseInt(m[1], 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
}

/** Agents ordered by caste, then join order: shared by the log and the matrix. */
function laneOrder(hive: HiveState): string[] {
  const by = new Map<Caste, string[]>(CASTE_ORDER.map((c) => [c, []]));
  for (const id of hive.agentOrder) {
    const a = hive.agents[id];
    if (a) by.get(a.caste)!.push(id);
  }
  return CASTE_ORDER.flatMap((c) => by.get(c)!);
}

/** Canvas that repaints on resize, on an interval, and when deps change. */
function useCanvas(draw: (x: CanvasRenderingContext2D, W: number, H: number) => void, everyMs: number, deps: unknown[]) {
  const ref = useRef<HTMLCanvasElement>(null);
  const drawRef = useRef(draw);
  drawRef.current = draw;
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const paint = () => {
      const r = c.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = Math.round(r.width * dpr);
      const h = Math.round(r.height * dpr);
      if (c.width !== w || c.height !== h) {
        c.width = w;
        c.height = h;
      }
      const x = c.getContext('2d')!;
      x.setTransform(dpr, 0, 0, dpr, 0, 0);
      x.clearRect(0, 0, r.width, r.height);
      drawRef.current(x, r.width, r.height);
    };
    paint();
    const ro = new ResizeObserver(paint);
    ro.observe(c);
    const t = setInterval(paint, everyMs);
    return () => {
      ro.disconnect();
      clearInterval(t);
    };
  }, deps);
  return ref;
}

interface Tip {
  x: number;
  y: number;
  text: string;
}

function useDeckViewReset<T>(canvas: { current: HTMLCanvasElement | null }, geometry: { current: T | null }, setTip: (tip: Tip | null) => void) {
  const hub = useHub();
  useEffect(() => watchPrivateViewReset(hub, () => {
    geometry.current = null;
    setTip(null);
    const node = canvas.current;
    node?.getContext('2d')?.clearRect(0, 0, node.width, node.height);
  }), [hub, canvas, geometry, setTip]);
}

/* ------------------------------------------------------------------ */
/* Deck                                                                */
/* ------------------------------------------------------------------ */

export function Deck() {
  const open = useUi((s) => s.deckOpen);
  const toggle = useUi((s) => s.toggleDeck);
  return (
    <section className={`deck ${open ? 'open' : 'compact'}`} aria-label="蜂群运行监测">
      {open && <FlightLog />}
      {open && <CommsMatrix />}
      <Pulse onToggle={toggle} open={open} />
    </section>
  );
}

/* ------------------------------------------------------------------ */
/* Flight log: one lane per agent, one bar per task                    */
/* ------------------------------------------------------------------ */

function FlightLog() {
  const theme = useUi((s) => s.settings.theme);
  const [tip, setTip] = useState<Tip | null>(null);
  const geo = useRef<{ lanes: string[]; gutter: number; top: number; lh: number; t0: number; W: number } | null>(null);

  const ref = useCanvas(
    (x, W, H) => {
      const hive = useHive.getState().hive;
      const { selected, highlighted } = useUi.getState();
      const now = hive.clock;
      const lanes = laneOrder(hive);
      if (!now || !lanes.length) return;
      const t0 = now - LOG_WINDOW;
      const gutter = 58;
      const top = 2;
      const bottom = 13;
      const lh = (H - top - bottom) / lanes.length;
      const span = W - gutter - 4;
      const tx = (t: number) => gutter + ((t - t0) / LOG_WINDOW) * span;
      geo.current = { lanes, gutter, top, lh, t0, W };
      const line = cssVar('--line');
      const text3 = cssVar('--text-3');
      const laneIdx = new Map(lanes.map((id, i) => [id, i]));

      // time grid
      x.font = '500 9.5px "IBM Plex Mono", monospace';
      x.textBaseline = 'alphabetic';
      x.fillStyle = text3;
      x.strokeStyle = line;
      x.lineWidth = 1;
      for (let s = 0; s <= 150; s += 30) {
        const gx = Math.round(tx(now - s * 1000)) + 0.5;
        x.beginPath();
        x.moveTo(gx, top);
        x.lineTo(gx, H - bottom + 2);
        x.stroke();
        x.textAlign = s === 0 ? 'right' : 'center';
        x.fillText(s === 0 ? '现在' : `−${s}秒`, gx, H - 1);
      }

      // caste bands + labels
      let i = 0;
      for (const caste of CASTE_ORDER) {
        const n = lanes.filter((id) => hive.agents[id]?.caste === caste).length;
        if (!n) continue;
        const y0 = top + i * lh;
        const col = cssVar(`--c-${caste}`);
        x.fillStyle = col;
        x.fillRect(gutter - 6, y0 + 0.5, 3, n * lh - 1);
        if (n * lh >= 9) {
          x.fillStyle = text3;
          x.textAlign = 'right';
          x.textBaseline = 'middle';
          x.font = '500 9.5px "Space Grotesk", sans-serif';
          x.fillText(caste === 'orchestrator' ? "协调" : CASTE_META[caste].label, gutter - 11, y0 + (n * lh) / 2);
        }
        i += n;
      }

      // selected / highlighted lane
      for (const [id, a] of [
        [selected, 0.16],
        [highlighted, 0.08],
      ] as const) {
        const li = id ? laneIdx.get(id) : undefined;
        if (li === undefined) continue;
        x.fillStyle = withAlpha(cssVar('--honey'), a);
        x.fillRect(gutter, top + li * lh, span, Math.max(1, lh));
      }

      // task bars
      for (const t of Object.values(hive.tasks)) {
        if (!t.parentId || !t.assignee || !t.startedAt) continue;
        const end = t.endedAt ?? now;
        if (end < t0) continue;
        const li = laneIdx.get(t.assignee);
        if (li === undefined) continue;
        const x0 = Math.max(gutter, tx(t.startedAt));
        const x1 = Math.max(x0 + 1.5, tx(end));
        const y = top + li * lh + (lh > 4 ? 0.75 : 0);
        const h = Math.max(1, lh - (lh > 4 ? 1.5 : 0.4));
        const col = cssVar(`--c-${t.caste}`);
        const running = t.status === 'running' || t.status === 'assigned';
        x.fillStyle =
          t.status === 'failed' ? cssVar('--err') : t.status === 'cancelled' ? withAlpha(text3, 0.5) : withAlpha(col, running ? 0.95 : 0.5);
        x.fillRect(x0, y, x1 - x0, h);
        if (running) {
          x.fillStyle = '#fff';
          x.globalAlpha = 0.85;
          x.fillRect(x1 - 1.5, y, 1.5, h);
          x.globalAlpha = 1;
        }
      }

      // message ticks on the sender's lane
      const msgs = telemetry.since(t0);
      const start = Math.max(0, msgs.length - 2500);
      x.globalAlpha = 0.75;
      for (let k = start; k < msgs.length; k++) {
        const m = msgs[k];
        const li = laneIdx.get(m.from);
        if (li === undefined) continue;
        x.fillStyle = m.kind === 'query' ? cssVar('--c-scout') : m.kind === 'vote' ? cssVar('--vote') : withAlpha(cssVar('--text'), 0.5);
        x.fillRect(Math.round(tx(m.ts)), top + li * lh, 1, Math.max(1, lh * 0.55));
      }
      x.globalAlpha = 1;

      // now line
      const nx = Math.round(tx(now)) - 0.5;
      x.fillStyle = withAlpha(cssVar('--honey'), 0.9);
      x.fillRect(nx, top, 1.5, H - top - bottom);
    },
    400,
    [theme],
  );

  const locate = (e: ReactMouseEvent<HTMLCanvasElement>) => {
    const g = geo.current;
    if (!g) return null;
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    const li = Math.floor((py - g.top) / g.lh);
    const id = g.lanes[li];
    if (!id || px < g.gutter) return id ? { id, px, py, t: null } : null;
    const t = g.t0 + ((px - g.gutter) / (g.W - g.gutter - 4)) * LOG_WINDOW;
    return { id, px, py, t };
  };

  useDeckViewReset(ref, geo, setTip);

  const onMove = (e: ReactMouseEvent<HTMLCanvasElement>) => {
    const hit = locate(e);
    if (!hit) return setTip(null);
    const hive = useHive.getState().hive;
    const agent = hive.agents[hit.id];
    let text = agentName(agent?.name ?? hit.id);
    if (hit.t !== null) {
      const task = Object.values(hive.tasks).find(
        (t) => t.assignee === hit.id && t.parentId && t.startedAt && t.startedAt <= hit.t! && (t.endedAt ?? hive.clock) >= hit.t!,
      );
      if (task) text += ` · ${task.title} · ${TASK_LABEL[task.status]} · ${fmtMs((task.endedAt ?? hive.clock) - task.startedAt!)}`;
    }
    setTip({ x: hit.px, y: hit.py, text });
    useUi.getState().highlight(hit.id);
  };

  return (
    <div className="deck-panel log">
      <header>
        <h3>执行时间线</h3>
        <span className="mono">全部工蜂 · 最近 2.5 分钟</span>
      </header>
      <div className="deck-canvas">
        <canvas
          ref={ref}
          onMouseMove={onMove}
          onMouseLeave={() => (setTip(null), useUi.getState().highlight(null))}
          onClick={(e) => {
            const hit = locate(e);
            if (hit) useUi.getState().select(hit.id);
          }}
          role="img"
          aria-label="最近两分半内各工蜂的任务时间线"
        />
        {tip && <DeckTip tip={tip} />}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Comms matrix: who talks to whom                                     */
/* ------------------------------------------------------------------ */

function CommsMatrix() {
  const theme = useUi((s) => s.settings.theme);
  const [tip, setTip] = useState<Tip | null>(null);
  const geo = useRef<{ lanes: string[]; x0: number; y0: number; cell: number; counts: Map<number, number> } | null>(null);

  const ref = useCanvas(
    (x, W, H) => {
      const hive = useHive.getState().hive;
      const sel = useUi.getState().selected;
      const lanes = laneOrder(hive);
      const n = lanes.length;
      if (!n || !hive.clock) return;
      const band = 4;
      const size = Math.min(W, H) - band - 2;
      const cell = size / n;
      const x0 = (W - size - band) / 2 + band;
      const y0 = (H - size - band) / 2 + band;
      const idx = new Map(lanes.map((id, i) => [id, i]));
      const counts = new Map<number, number>();
      let max = 1;
      for (const m of telemetry.since(hive.clock - MATRIX_WINDOW)) {
        const a = idx.get(m.from);
        const b = idx.get(m.to);
        if (a === undefined || b === undefined) continue;
        const k = a * n + b;
        const v = (counts.get(k) ?? 0) + 1;
        counts.set(k, v);
        if (v > max) max = v;
      }
      geo.current = { lanes, x0, y0, cell, counts };

      // frame + caste bands
      x.fillStyle = cssVar('--surface-2');
      x.fillRect(x0, y0, size, size);
      let i = 0;
      for (const caste of CASTE_ORDER) {
        const k = lanes.filter((id) => hive.agents[id]?.caste === caste).length;
        if (!k) continue;
        x.fillStyle = cssVar(`--c-${caste}`);
        x.fillRect(x0 + i * cell, y0 - band, k * cell - 0.5, band - 1);
        x.fillRect(x0 - band, y0 + i * cell, band - 1, k * cell - 0.5);
        // district grid lines
        x.fillStyle = cssVar('--line');
        x.fillRect(x0 + i * cell, y0, 0.5, size);
        x.fillRect(x0, y0 + i * cell, size, 0.5);
        i += k;
      }
      const honey = cssVar('--honey');
      for (const [k, v] of counts) {
        const a = Math.floor(k / n);
        const b = k % n;
        x.fillStyle = withAlpha(honey, 0.25 + 0.75 * Math.sqrt(v / max));
        x.fillRect(x0 + b * cell, y0 + a * cell, Math.max(1, cell - 0.4), Math.max(1, cell - 0.4));
      }
      const si = sel ? idx.get(sel) : undefined;
      if (si !== undefined) {
        x.strokeStyle = cssVar('--text');
        x.lineWidth = 1;
        x.strokeRect(x0 + 0.5, y0 + si * cell + 0.5, size - 1, cell);
        x.strokeRect(x0 + si * cell + 0.5, y0 + 0.5, cell, size - 1);
      }
    },
    500,
    [theme],
  );

  useDeckViewReset(ref, geo, setTip);

  const onMove = (e: ReactMouseEvent<HTMLCanvasElement>) => {
    const g = geo.current;
    if (!g) return;
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top;
    const col = Math.floor((px - g.x0) / g.cell);
    const row = Math.floor((py - g.y0) / g.cell);
    const n = g.lanes.length;
    if (col < 0 || row < 0 || col >= n || row >= n) return setTip(null);
    const hive = useHive.getState().hive;
    const from = agentName(hive.agents[g.lanes[row]]?.name ?? g.lanes[row]);
    const to = agentName(hive.agents[g.lanes[col]]?.name ?? g.lanes[col]);
    const v = g.counts.get(row * n + col) ?? 0;
    setTip({ x: px, y: py, text: `${from} → ${to} · 最近 60 秒内 ${v} 条通信` });
  };

  return (
    <div className="deck-panel matrix">
      <header>
        <h3>通信矩阵</h3>
        <span className="mono">发送方 ↓ 接收方 →</span>
      </header>
      <div className="deck-canvas">
        <canvas
          ref={ref}
          onMouseMove={onMove}
          onMouseLeave={() => setTip(null)}
          onClick={(e) => {
            const g = geo.current;
            if (!g) return;
            const r = e.currentTarget.getBoundingClientRect();
            const row = Math.floor((e.clientY - r.top - g.y0) / g.cell);
            if (g.lanes[row]) useUi.getState().select(g.lanes[row]);
          }}
          role="img"
          aria-label="最近一分钟工蜂之间的通信矩阵"
        />
        {tip && <DeckTip tip={tip} />}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Pulse: throughput, tokens, queue                                    */
/* ------------------------------------------------------------------ */

const PULSE_WINDOW = 180;

function Pulse({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  const history = useHive((s) => s.hive.history);
  const theme = useUi((s) => s.settings.theme);
  const last = history[history.length - 1];
  const ref = useCanvas((x, W, H) => paintPulse(x, W, H, useHive.getState().hive.history.slice(-PULSE_WINDOW)), 1000, [theme]);

  return (
    <div className="deck-panel pulse-panel">
      <header>
        <h3>运行脉搏</h3>
        <button className="mini-btn" onClick={onToggle} title={open ? "收起监测面板（B）" : "展开监测面板（B）"} aria-label={open ? "收起监测面板" : "展开监测面板"}>
          <Icon name={open ? 'chevronDown' : 'chevronRight'} size={14} />
        </button>
      </header>
      <div className="pulse-body">
        <div className="pulse-legend">
          <span className="lg tp">
            <i />
            
            吞吐量 <b className="mono">{last ? last.throughputPerMin.toFixed(1) : '—'}</b>
            <small>/分钟</small>
          </span>
          <span className="lg tk">
            <i />
            
            Token 用量 <b className="mono">{last ? fmtNum(last.tokensPerSec) : '—'}</b>
            <small>/秒</small>
          </span>
          <span className="lg q">
            <i />
            
            排队数 <b className="mono">{last ? last.queueDepth : '—'}</b>
            <small />
          </span>
        </div>
        <div className="deck-canvas">
          <canvas ref={ref} role="img" aria-label="最近三分钟的吞吐量、Token 速率和排队深度" />
        </div>
      </div>
    </div>
  );
}

function paintPulse(x: CanvasRenderingContext2D, W: number, H: number, pts: MetricPoint[]) {
  x.strokeStyle = cssVar('--line');
  x.lineWidth = 1;
  for (let i = 1; i < 4; i++) {
    const y = Math.round((H * i) / 4) + 0.5;
    x.beginPath();
    x.moveTo(0, y);
    x.lineTo(W, y);
    x.stroke();
  }
  if (pts.length < 2) return;
  const step = W / (PULSE_WINDOW - 1);
  const x0 = W - (pts.length - 1) * step;
  const maxOf = (f: (p: MetricPoint) => number) => Math.max(1e-6, ...pts.map(f)) * 1.15;
  const qMax = Math.max(4, maxOf((p) => p.queueDepth));
  x.fillStyle = cssVar('--chart-queue');
  pts.forEach((p, i) => {
    const h = (p.queueDepth / qMax) * H * 0.9;
    x.fillRect(x0 + i * step - 1, H - h, 2, h);
  });
  const tMax = Math.max(2, maxOf((p) => p.throughputPerMin));
  const honey = cssVar('--honey');
  const g = x.createLinearGradient(0, 0, 0, H);
  g.addColorStop(0, withAlpha(honey, 0.38));
  g.addColorStop(1, withAlpha(honey, 0));
  x.beginPath();
  x.moveTo(x0, H);
  pts.forEach((p, i) => x.lineTo(x0 + i * step, H - (p.throughputPerMin / tMax) * H * 0.92));
  x.lineTo(x0 + (pts.length - 1) * step, H);
  x.closePath();
  x.fillStyle = g;
  x.fill();
  x.beginPath();
  pts.forEach((p, i) => (i ? x.lineTo : x.moveTo).call(x, x0 + i * step, H - (p.throughputPerMin / tMax) * H * 0.92));
  x.strokeStyle = honey;
  x.lineWidth = 1.6;
  x.stroke();
  const kMax = maxOf((p) => p.tokensPerSec);
  x.beginPath();
  pts.forEach((p, i) => (i ? x.lineTo : x.moveTo).call(x, x0 + i * step, H - (p.tokensPerSec / kMax) * H * 0.85 - 2));
  x.strokeStyle = cssVar('--c-scout');
  x.lineWidth = 1.2;
  x.setLineDash([3, 3]);
  x.stroke();
  x.setLineDash([]);
}

function DeckTip({ tip }: { tip: Tip }) {
  return (
    <div className="deck-tip" style={{ left: tip.x, top: tip.y }}>
      {tip.text}
    </div>
  );
}
