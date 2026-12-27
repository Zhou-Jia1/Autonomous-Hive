/**
 * HiveRenderer — Canvas 2D engine for the honeycomb view.
 *
 * Framework-free: React only creates it, feeds it settings and forwards
 * protocol events. Everything that moves on screen is driven by real (or
 * simulated) cluster events — there is no decorative timeline.
 *
 * Layers, back to front:
 *   backdrop bloom · lattice · activity trace · spare cells · message flights
 *   · cells (halo, base, progress fill, edge, glyph) · ripples · labels
 *   · motes · vignette · grain
 */
import type { Caste, HiveEvent, MessageKind } from '../protocol/schema';
import type { AgentView, HiveState } from '../state/reducer';
import type { VisualSettings } from '../state/settings';
import { STATE_LABEL } from '../ui/format';
import { SpringCamera } from './camera';
import { ActivityField } from './field';
import { CORNERS, SQRT3, fromPixel, hexPath } from './hex';
import { CombLayout, type Slot } from './layout';
import { PALETTES, rgba, type Palette, type RGB } from './palette';
import type { Insets, RendererHooks, StageRenderer } from './types';

export type { RendererHooks } from './types';

interface CellAnim {
  caste: Caste;
  glow: number;
  flash: number;
  flashColor: RGB;
  lastFlash: number;
  shake: number;
  prog: number;
  born: number;
  activity: number;
  phase: number;
}

interface Ghost {
  slot: Slot;
  caste: Caste;
  t: number;
}

interface Flight {
  from: string;
  to: string;
  kind: MessageKind;
  t: number;
  dur: number;
  bend: number;
  color: RGB;
  weight: number;
  arrived: boolean;
}

interface Ripple {
  x: number;
  y: number;
  t: number;
  dur: number;
  color: RGB;
  scale: number;
}

interface Wave {
  x: number;
  y: number;
  t: number;
  speed: number;
  life: number;
  color: RGB;
  strength: number;
}

interface Mote {
  x: number;
  y: number;
  depth: number;
  vx: number;
  vy: number;
  r: number;
  a: number;
  ph: number;
}

const GLOW: Record<AgentView['state'], number> = {
  idle: 0.06,
  thinking: 0.5,
  acting: 0.92,
  waiting: 0.3,
  blocked: 0.75,
  paused: 0,
  offline: 0,
};

const clamp01 = (v: number) => (v < 0 ? 0 : v > 1 ? 1 : v);
const easeOutBack = (t: number) => {
  const c = 1.6;
  return 1 + (c + 1) * Math.pow(t - 1, 3) + c * Math.pow(t - 1, 2);
};
const hash = (s: string) => {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
};
export const shortCode = (id: string) => id.toUpperCase().replace('-', '·');

export class HiveRenderer implements StageRenderer {
  private ctx: CanvasRenderingContext2D;
  private W = 1;
  private H = 1;
  private dpr = 1;
  private insets = { left: 0, right: 0, top: 0, bottom: 0 };
  private s: VisualSettings;
  private pal: Palette;
  private layout = new CombLayout();
  private anims = new Map<string, CellAnim>();
  private ghosts: Ghost[] = [];
  private flights: Flight[] = [];
  private ripples: Ripple[] = [];
  private waves: Wave[] = [];
  private motes: Mote[] = [];
  private field = new ActivityField(112);
  private cam = new SpringCamera();
  private fitZ = 40;
  private centre = { x: 0, y: 0 };
  private time = 0;
  private clock = 0;
  private raf = 0;
  private last = 0;
  private running = false;
  private frameN = 0;
  private hive: HiveState;
  private agentsRef: unknown = null;
  private intro = true;
  private hover: string | null = null;
  private selected: string | null = null;
  private highlighted: string | null = null;
  private voting = new Map<string, string>(); // agentId -> consensus id
  private reducedMotion = false;
  // director
  private manualUntil = 0;
  /** No new director shots while the viewer's pointer is exploring the comb. */
  private hoverHoldUntil = 0;
  private nextShot = 2.5;
  private lastShotAt = 0;
  private lastFocus: string | null = null;
  private shotKind: 'wide' | 'focus' | 'district' = 'wide';
  // performance
  private frameEma = 1 / 60;
  private quality = 2;
  private slowFor = 0;
  private fastFor = 0;
  // caches
  private sprites = new Map<string, HTMLCanvasElement>();
  private vignette: HTMLCanvasElement | null = null;
  private latticePattern: CanvasPattern | null = null;
  private grainPattern: CanvasPattern | null = null;
  private fieldCover = '';
  // input
  private pointers = new Map<number, { x: number; y: number }>();
  private drag: { x: number; y: number; cx: number; cy: number; moved: boolean } | null = null;
  private pinch: { d: number; lz: number } | null = null;
  private ro: ResizeObserver;
  private mq: MediaQueryList | null = null;
  private offs: (() => void)[] = [];

  constructor(
    private canvas: HTMLCanvasElement,
    private getHive: () => HiveState,
    settings: VisualSettings,
    private hooks: RendererHooks = {},
  ) {
    const ctx = canvas.getContext('2d', { alpha: false });
    if (!ctx) throw new Error("当前环境不支持二维画布");
    this.ctx = ctx;
    this.s = settings;
    this.pal = PALETTES[settings.theme];
    this.hive = getHive();
    try {
      this.mq = matchMedia('(prefers-reduced-motion: reduce)');
      this.reducedMotion = this.mq.matches;
      const onMq = () => (this.reducedMotion = !!this.mq?.matches);
      this.mq.addEventListener('change', onMq);
      this.offs.push(() => this.mq?.removeEventListener('change', onMq));
    } catch {
      /* older browsers */
    }
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(canvas);
    this.bindInput();
    const onVis = () => (document.hidden ? this.pause() : this.start());
    document.addEventListener('visibilitychange', onVis);
    this.offs.push(() => document.removeEventListener('visibilitychange', onVis));
    this.resize();
    this.buildMotes();
  }

  /* ================================================================ */
  /* Public API                                                         */
  /* ================================================================ */

  start() {
    if (this.running || document.hidden) return;
    this.running = true;
    this.last = performance.now();
    this.raf = requestAnimationFrame(this.frame);
  }

  pause() {
    this.running = false;
    cancelAnimationFrame(this.raf);
  }

  dispose() {
    this.pause();
    this.ro.disconnect();
    this.offs.forEach((f) => f());
  }

  setSettings(next: VisualSettings) {
    const prev = this.s;
    this.s = next;
    if (prev.theme !== next.theme) {
      this.pal = PALETTES[next.theme];
      this.sprites.clear();
      this.buildStatics();
    }
    if (prev.maxDpr !== next.maxDpr || prev.quality !== next.quality) {
      if (next.quality === 'high') this.quality = 2;
      if (next.quality === 'low') this.quality = 0;
      this.resize();
    }
    if (prev.vignette !== next.vignette) this.buildVignette();
    if (prev.motes !== next.motes) this.buildMotes();
    if (!next.director && prev.director) this.shotKind = 'focus';
    if (next.director && !prev.director) this.nextShot = this.clock + 0.6;
  }

  setInsets(insets: Insets) {
    const i = this.insets;
    if (i.left === insets.left && i.right === insets.right && i.top === insets.top && i.bottom === insets.bottom) return;
    this.insets = { ...insets };
    this.computeFit();
    this.buildVignette();
  }

  setSelected(id: string | null) {
    this.selected = id;
    if (id) this.focusAgent(id);
    else this.nextShot = this.clock + 2.5;
  }

  setHighlight(id: string | null) {
    this.highlighted = id;
  }

  focusAgent(id: string, depth = Math.max(1.9, this.s.directorDepth)) {
    const slot = this.layout.agentSlot.get(id);
    if (!slot) return;
    this.cam.target(slot.x, slot.y, Math.log(Math.max(this.cam.zoom, depth)), 3.2);
    this.lastFocus = id;
    this.lastShotAt = this.clock;
  }

  fit() {
    this.cam.target(this.centre.x, this.centre.y, 0, 3);
    this.manualUntil = this.clock + 6;
    this.shotKind = 'wide';
  }

  zoomBy(f: number) {
    this.zoomAt(this.vx(), this.vy(), f, true);
    this.markManual();
  }

  /** Current screen position of an agent (CSS px), or null if unknown. */
  agentScreen(id: string): { x: number; y: number; r: number } | null {
    const slot = this.layout.agentSlot.get(id);
    if (!slot) return null;
    return { x: this.sx(slot.x), y: this.sy(slot.y), r: this.zAbs() };
  }

  ingest(e: HiveEvent) {
    switch (e.type) {
      case 'cluster.snapshot':
        this.intro = true;
        this.agentsRef = null;
        this.flights = [];
        this.voting.clear();
        break;
      case 'message.sent':
        this.spawnFlight(e.data.id, e.data.from, e.data.to, e.data.kind, e.data.bytes ?? 1000);
        break;
      case 'task.assigned':
        this.bump(e.data.agentId, 0.6);
        break;
      case 'task.completed': {
        const t = this.getHive().tasks[e.data.id];
        if (!t) break;
        if (!t.parentId) {
          const orc = this.orchestratorSlot();
          if (orc) {
            this.ripple(orc.x, orc.y, this.pal.ok, 1.6, 2.4);
            this.ripple(orc.x, orc.y, this.pal.ok, 1.6, 1.4, 0.25);
            this.wave(orc.x, orc.y, this.pal.ok, 0.55, 11);
          }
        } else if (t.assignee) {
          const slot = this.layout.agentSlot.get(t.assignee);
          if (slot) {
            this.ripple(slot.x, slot.y, this.pal.ok, 1, 0.9);
            this.field.deposit(slot.x, slot.y, 0.9);
          }
          this.bump(t.assignee, 1);
        }
        break;
      }
      case 'task.failed': {
        const t = this.getHive().tasks[e.data.id];
        const id = t?.parentId ? t.assignee : null;
        if (!id) break;
        const slot = this.layout.agentSlot.get(id);
        const a = this.anims.get(id);
        if (slot) {
          this.ripple(slot.x, slot.y, this.pal.fail, 1.2, 1.1);
          this.field.deposit(slot.x, slot.y, 2.2, true);
        }
        if (a && !this.reducedMotion) a.shake = 1;
        this.flash(id, this.pal.fail, 0.9);
        this.bump(id, 3);
        this.urgent(id);
        break;
      }
      case 'consensus.opened':
        for (const p of e.data.participants) {
          this.voting.set(p, e.data.id);
          this.bump(p, 1.5);
        }
        break;
      case 'consensus.vote':
        this.flash(e.data.agentId, e.data.vote === 'reject' ? this.pal.fail : this.pal.vote, 0.8);
        break;
      case 'consensus.closed': {
        for (const [agent, cid] of this.voting) if (cid === e.data.id) this.voting.delete(agent);
        const orc = this.orchestratorSlot();
        if (orc) this.wave(orc.x, orc.y, e.data.outcome === 'approved' ? this.pal.vote : this.pal.fail, 0.6, 10);
        break;
      }
      case 'agent.state':
        if (e.data.state === 'blocked') this.flash(e.data.id, this.pal.fail, 0.6);
        break;
      default:
        break;
    }
  }

  /* ================================================================ */
  /* Frame loop                                                         */
  /* ================================================================ */

  private frame = (now: number) => {
    if (!this.running) return;
    this.raf = requestAnimationFrame(this.frame);
    const rdt = Math.min(0.05, Math.max(0.001, (now - this.last) / 1000));
    this.last = now;
    this.clock += rdt;
    const dt = rdt * this.s.animSpeed;
    this.time += dt;
    this.frameN++;

    this.syncHive();
    this.updateDirector(rdt);
    this.cam.update(rdt);
    this.updateCells(dt);
    this.updateFlights(dt);
    this.updateEffects(dt);
    const every = this.quality === 2 ? 1 : this.quality === 1 ? 2 : 3;
    if (this.frameN % every === 0) {
      this.field.step(dt * every, this.s.fieldPersistence, this.s.fieldSpread);
      if (this.s.fieldStrength > 0) this.field.render(this.pal, this.s.fieldStrength);
    }
    this.draw();
    this.trackPerf(rdt);
  };

  private syncHive() {
    const hive = this.getHive();
    this.hive = hive;
    if (hive.agents === this.agentsRef) return;
    this.agentsRef = hive.agents;
    const { added, removed } = this.layout.sync(hive.agents, hive.agentOrder);
    for (const id of added) {
      const slot = this.layout.agentSlot.get(id)!;
      this.anims.set(id, {
        caste: hive.agents[id].caste,
        glow: 0,
        flash: 0,
        flashColor: this.pal.ok,
        lastFlash: -1,
        shake: 0,
        prog: 0,
        born: this.time + (this.intro ? slot.ring * 0.11 + (hash(id) % 7) * 0.02 : 0),
        activity: 0,
        phase: (hash(id) % 628) / 100,
      });
    }
    for (const r of removed) {
      const a = this.anims.get(r.id);
      this.anims.delete(r.id);
      if (this.selected === r.id) this.hooks.onSelect?.(null);
      this.ghosts.push({ slot: r.slot, caste: a?.caste ?? this.guessCaste(r.slot), t: 0 });
    }
    if (added.length || removed.length) {
      this.computeFit();
      const b = this.layout.bounds;
      const cx = (b.minX + b.maxX) / 2;
      const cy = (b.minY + b.maxY) / 2;
      const rad = Math.max(b.maxX - b.minX, b.maxY - b.minY) / 2 + 3;
      const cover = `${cx.toFixed(1)},${cy.toFixed(1)},${rad.toFixed(1)}`;
      if (cover !== this.fieldCover) {
        this.fieldCover = cover;
        this.field.cover(cx, cy, rad);
      }
      if (this.intro) {
        this.cam.set(this.centre.x, this.centre.y, Math.log(0.82));
        this.cam.target(this.centre.x, this.centre.y, 0, 1.6);
        this.nextShot = this.clock + 5;
      }
      if (added.length) this.intro = false;
    }
  }

  private guessCaste(slot: Slot): Caste {
    if (slot.ring === 0) return 'orchestrator';
    return (['forager', 'forager', 'builder', 'scout', 'guard', 'keeper'] as Caste[])[slot.wedge] ?? 'forager';
  }

  /* ================================================================ */
  /* Camera director                                                    */
  /* ================================================================ */

  private updateDirector(rdt: number) {
    const decay = Math.exp(-rdt / 6);
    for (const a of this.anims.values()) a.activity *= decay;
    if (this.selected) {
      const slot = this.layout.agentSlot.get(this.selected);
      if (slot && this.clock > this.manualUntil) this.cam.target(slot.x, slot.y, this.cam.tlz, 3.2);
      return;
    }
    if (!this.s.director || this.reducedMotion) return;
    if (this.clock < this.manualUntil || this.clock < this.nextShot || this.clock < this.hoverHoldUntil) return;
    this.pickShot();
  }

  private pickShot() {
    const pace = this.s.directorPace;
    this.nextShot = this.clock + pace * (0.75 + Math.random() * 0.5);
    this.lastShotAt = this.clock;
    if (!this.anims.size) return;
    const goWide = this.shotKind !== 'wide' && Math.random() < 0.38;
    if (goWide) {
      this.shotKind = 'wide';
      this.cam.target(this.centre.x, this.centre.y, Math.log(0.95 + Math.random() * 0.15), 1.3);
      return;
    }
    let best: string | null = null;
    let score = -1;
    for (const [id, a] of this.anims) {
      if (id === this.lastFocus) continue;
      const sc = a.activity + Math.random() * 0.4;
      if (sc > score) {
        score = sc;
        best = id;
      }
    }
    if (!best) return;
    const slot = this.layout.agentSlot.get(best);
    const agent = this.hive.agents[best];
    if (!slot || !agent) return;
    this.lastFocus = best;
    if (Math.random() < 0.3 && agent.caste !== 'orchestrator') {
      const c = this.layout.districtCentre(agent.caste);
      if (c) {
        this.shotKind = 'district';
        this.cam.target(c.x, c.y, Math.log(this.s.directorDepth * 0.62), 1.2);
        return;
      }
    }
    this.shotKind = 'focus';
    const depth = this.s.directorDepth * (0.85 + Math.random() * 0.25);
    this.cam.target(slot.x, slot.y, Math.log(depth), 1.25);
  }

  private urgent(id: string) {
    if (!this.s.director || this.reducedMotion || this.selected || this.clock < this.manualUntil) return;
    if (this.clock - this.lastShotAt < 3) return;
    const slot = this.layout.agentSlot.get(id);
    if (!slot) return;
    this.shotKind = 'focus';
    this.lastFocus = id;
    this.lastShotAt = this.clock;
    this.nextShot = this.clock + Math.max(5, this.s.directorPace * 0.8);
    this.cam.target(slot.x, slot.y, Math.log(this.s.directorDepth * 0.9), 1.8);
  }

  private markManual() {
    this.manualUntil = this.clock + 12;
    this.nextShot = Math.max(this.nextShot, this.manualUntil);
    this.hooks.onManual?.();
  }

  /* ================================================================ */
  /* Simulation of visual state                                         */
  /* ================================================================ */

  private bump(id: string, amount: number) {
    const a = this.anims.get(id);
    if (a) a.activity += amount;
  }

  /** Brief brightening of one cell; rate-limited for photosensitive safety. */
  private flash(id: string, color: RGB, amount: number) {
    const a = this.anims.get(id);
    if (!a) return;
    const minGap = this.reducedMotion ? 1.2 : 0.4;
    if (this.time - a.lastFlash < minGap) return;
    a.lastFlash = this.time;
    a.flash = Math.max(a.flash, amount * (this.reducedMotion ? 0.4 : 1));
    a.flashColor = color;
  }

  private ripple(x: number, y: number, color: RGB, scale: number, dur: number, delay = 0) {
    if (this.reducedMotion && this.ripples.length > 4) return;
    this.ripples.push({ x, y, t: -delay, dur, color, scale });
    if (this.ripples.length > 60) this.ripples.shift();
  }

  private wave(x: number, y: number, color: RGB, strength: number, speed: number) {
    const b = this.layout.bounds;
    const reach = Math.hypot(b.maxX - b.minX, b.maxY - b.minY) / 2 + 2;
    this.waves.push({
      x,
      y,
      t: 0,
      speed,
      life: reach / speed,
      color,
      strength: this.reducedMotion ? strength * 0.35 : strength,
    });
    if (this.waves.length > 8) this.waves.shift();
  }

  private orchestratorSlot(): Slot | null {
    for (const [id, slot] of this.layout.agentSlot) if (this.hive.agents[id]?.caste === 'orchestrator') return slot;
    return null;
  }

  private spawnFlight(id: string, from: string, to: string, kind: MessageKind, bytes: number) {
    const src = this.layout.agentSlot.get(from);
    if (!src) return;
    if (to === '*') {
      if (kind === 'heartbeat' && !this.s.heartbeatWave) return;
      this.wave(src.x, src.y, this.pal.message[kind], kind === 'heartbeat' ? 0.32 : 0.6, kind === 'heartbeat' ? 8 : 10);
      return;
    }
    const dst = this.layout.agentSlot.get(to);
    if (!dst || dst === src) return;
    const dist = Math.hypot(dst.x - src.x, dst.y - src.y);
    const h = hash(id);
    const cap = this.quality === 0 ? 90 : 220;
    if (this.flights.length >= cap) this.flights.shift();
    this.flights.push({
      from,
      to,
      kind,
      t: 0,
      dur: (0.5 + dist * 0.055) / this.s.flightSpeed,
      bend: (h & 1 ? 1 : -1) * (0.1 + ((h >> 1) % 100) / 500),
      color: this.pal.message[kind],
      weight: 0.7 + Math.min(1, bytes / 8000) * 0.7,
      arrived: false,
    });
    this.bump(from, 0.3);
    this.bump(to, 0.2);
  }

  private updateCells(dt: number) {
    const hive = this.hive;
    const k = 1 - Math.exp(-dt * 5);
    for (const [id, a] of this.anims) {
      const ag = hive.agents[id];
      if (!ag) continue;
      a.glow += (GLOW[ag.state] - a.glow) * k;
      a.flash *= Math.exp(-dt * 3.2);
      a.shake *= Math.exp(-dt * 5);
      const task = ag.taskId ? hive.tasks[ag.taskId] : undefined;
      const working = ag.state === 'acting' || ag.state === 'waiting' || ag.state === 'thinking';
      const target = task && working ? task.progress : 0;
      if (target < a.prog - 0.25) a.prog = target;
      else a.prog += (target - a.prog) * (1 - Math.exp(-dt * 3));
      const slot = this.layout.agentSlot.get(id);
      if (!slot) continue;
      if (ag.state === 'acting') this.field.deposit(slot.x, slot.y, 0.6 * dt);
      else if (ag.state === 'thinking') this.field.deposit(slot.x, slot.y, 0.25 * dt);
      else if (ag.state === 'blocked') this.field.deposit(slot.x, slot.y, 0.7 * dt, true);
    }
    for (const g of this.ghosts) g.t += dt;
    this.ghosts = this.ghosts.filter((g) => g.t < 0.9);
  }

  private updateFlights(dt: number) {
    const keep: Flight[] = [];
    const trail = this.s.trailLength;
    for (const f of this.flights) {
      const A = this.layout.agentSlot.get(f.from);
      const B = this.layout.agentSlot.get(f.to);
      if (!A || !B) continue;
      f.t += dt / f.dur;
      if (f.t < 1) {
        const p = this.curve(A, B, f.bend, f.t);
        this.field.deposit(p.x, p.y, 1.5 * dt * f.weight);
      } else if (!f.arrived) {
        f.arrived = true;
        this.flash(f.to, f.color, f.kind === 'report' ? 0.5 : 0.35);
        this.field.deposit(B.x, B.y, 0.35 * f.weight);
      }
      if (f.t < 1 + trail) keep.push(f);
    }
    this.flights = keep;
  }

  private updateEffects(dt: number) {
    for (const r of this.ripples) r.t += dt;
    this.ripples = this.ripples.filter((r) => r.t < r.dur);
    for (const w of this.waves) w.t += dt;
    this.waves = this.waves.filter((w) => w.t < w.life + 0.4);
    if (this.reducedMotion) return;
    for (const m of this.motes) {
      m.ph += dt * 0.4;
      m.x += (m.vx + Math.sin(m.ph) * 4) * dt;
      m.y += (m.vy + Math.cos(m.ph * 0.7) * 3) * dt;
    }
  }

  private curve(A: Slot, B: Slot, bend: number, t: number) {
    const mx = (A.x + B.x) / 2;
    const my = (A.y + B.y) / 2;
    const dx = B.x - A.x;
    const dy = B.y - A.y;
    const cx = mx - dy * bend;
    const cy = my + dx * bend;
    const u = 1 - t;
    return { x: u * u * A.x + 2 * u * t * cx + t * t * B.x, y: u * u * A.y + 2 * u * t * cy + t * t * B.y };
  }

  private trackPerf(rdt: number) {
    this.frameEma = this.frameEma * 0.95 + rdt * 0.05;
    if (this.s.quality !== 'auto') return;
    if (this.frameEma > 1 / 38) {
      this.slowFor += rdt;
      this.fastFor = 0;
    } else if (this.frameEma < 1 / 56) {
      this.fastFor += rdt;
      this.slowFor = 0;
    }
    if (this.slowFor > 2.5 && this.quality > 0) {
      this.quality--;
      this.slowFor = 0;
      this.resize();
    } else if (this.fastFor > 8 && this.quality < 2) {
      this.quality++;
      this.fastFor = 0;
      this.resize();
    }
  }

  /* ================================================================ */
  /* Geometry                                                           */
  /* ================================================================ */

  private vx() {
    return this.insets.left + (this.W - this.insets.left - this.insets.right) / 2;
  }
  private vy() {
    return this.insets.top + (this.H - this.insets.top - this.insets.bottom) / 2;
  }
  private zAbs() {
    return this.fitZ * this.cam.zoom;
  }
  private sx(wx: number) {
    return this.vx() + (wx - this.cam.x) * this.zAbs();
  }
  private sy(wy: number) {
    return this.vy() + (wy - this.cam.y) * this.zAbs();
  }
  private toWorld(px: number, py: number) {
    const z = this.zAbs();
    return { x: this.cam.x + (px - this.vx()) / z, y: this.cam.y + (py - this.vy()) / z };
  }

  private computeFit() {
    const b = this.layout.bounds;
    const availW = Math.max(160, this.W - this.insets.left - this.insets.right);
    const availH = Math.max(160, this.H - this.insets.top - this.insets.bottom);
    this.fitZ = Math.max(4, Math.min(availW / (b.maxX - b.minX), availH / (b.maxY - b.minY)) * 0.92);
    this.centre = { x: (b.minX + b.maxX) / 2, y: (b.minY + b.maxY) / 2 };
  }

  private resize() {
    const rect = this.canvas.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return;
    this.W = rect.width;
    this.H = rect.height;
    const cap = this.quality === 0 ? 1 : this.s.maxDpr;
    this.dpr = Math.min(window.devicePixelRatio || 1, cap);
    this.canvas.width = Math.round(this.W * this.dpr);
    this.canvas.height = Math.round(this.H * this.dpr);
    this.computeFit();
    this.buildStatics();
  }

  private hitTest(px: number, py: number): string | null {
    const w = this.toWorld(px, py);
    const h = fromPixel(w.x, w.y);
    return this.layout.slotAt(h.q, h.r)?.agentId ?? null;
  }

  private zoomAt(px: number, py: number, factor: number, smooth = false) {
    const w = this.toWorld(px, py);
    const lz = Math.max(SpringCamera.MIN_LZ, Math.min(SpringCamera.MAX_LZ, this.cam.tlz + Math.log(factor)));
    const z = this.fitZ * Math.exp(lz);
    const nx = w.x - (px - this.vx()) / z;
    const ny = w.y - (py - this.vy()) / z;
    if (smooth) this.cam.target(nx, ny, lz, 9);
    else this.cam.set(nx, ny, lz);
  }

  /* ================================================================ */
  /* Input                                                              */
  /* ================================================================ */

  private bindInput() {
    const c = this.canvas;
    const pos = (e: PointerEvent | WheelEvent | MouseEvent) => {
      const r = c.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    };
    const down = (e: PointerEvent) => {
      if (e.button !== 0 && e.pointerType === 'mouse') return;
      c.setPointerCapture(e.pointerId);
      const p = pos(e);
      this.pointers.set(e.pointerId, p);
      // stop any camera glide so the cell under the pointer stays put
      this.cam.set(this.cam.x, this.cam.y, this.cam.lz);
      if (this.pointers.size === 1) this.drag = { x: p.x, y: p.y, cx: this.cam.x, cy: this.cam.y, moved: false };
      else if (this.pointers.size === 2) {
        const [a, b] = [...this.pointers.values()];
        this.pinch = { d: Math.hypot(a.x - b.x, a.y - b.y), lz: this.cam.lz };
        this.drag = null;
      }
    };
    const move = (e: PointerEvent) => {
      const p = pos(e);
      if (this.pointers.has(e.pointerId)) {
        this.pointers.set(e.pointerId, p);
        if (this.pinch && this.pointers.size === 2) {
          const [a, b] = [...this.pointers.values()];
          const d = Math.hypot(a.x - b.x, a.y - b.y);
          const f = Math.exp(this.pinch.lz - this.cam.lz) * (d / Math.max(1, this.pinch.d));
          this.zoomAt((a.x + b.x) / 2, (a.y + b.y) / 2, f);
          this.markManual();
          return;
        }
        if (this.drag) {
          const dx = p.x - this.drag.x;
          const dy = p.y - this.drag.y;
          if (!this.drag.moved && Math.hypot(dx, dy) > 4) this.drag.moved = true;
          if (this.drag.moved) {
            const z = this.zAbs();
            this.cam.set(this.drag.cx - dx / z, this.drag.cy - dy / z);
            this.markManual();
            c.style.cursor = 'grabbing';
          }
          return;
        }
      }
      const id = this.hitTest(p.x, p.y);
      this.hover = id;
      this.hoverHoldUntil = this.clock + 2.5;
      c.style.cursor = id ? 'pointer' : 'grab';
      this.hooks.onHover?.(id, p.x, p.y);
    };
    const up = (e: PointerEvent) => {
      const p = pos(e);
      const wasDrag = this.drag;
      this.pointers.delete(e.pointerId);
      if (this.pointers.size < 2) this.pinch = null;
      if (wasDrag && !wasDrag.moved && this.pointers.size === 0) {
        const id = this.hitTest(p.x, p.y);
        this.hooks.onSelect?.(id);
      }
      if (this.pointers.size === 0) this.drag = null;
      c.style.cursor = this.hover ? 'pointer' : 'grab';
    };
    const leave = () => {
      if (this.pointers.size) return;
      this.hover = null;
      this.hooks.onHover?.(null, 0, 0);
    };
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const p = pos(e);
      const delta = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
      this.zoomAt(p.x, p.y, Math.exp(-delta * 0.0016));
      this.markManual();
    };
    const dbl = (e: MouseEvent) => {
      const p = pos(e);
      const id = this.hitTest(p.x, p.y);
      if (id) this.hooks.onSelect?.(id);
      else this.fit();
    };
    c.addEventListener('pointerdown', down);
    c.addEventListener('pointermove', move);
    c.addEventListener('pointerup', up);
    c.addEventListener('pointercancel', up);
    c.addEventListener('pointerleave', leave);
    c.addEventListener('wheel', wheel, { passive: false });
    c.addEventListener('dblclick', dbl);
    this.offs.push(() => {
      c.removeEventListener('pointerdown', down);
      c.removeEventListener('pointermove', move);
      c.removeEventListener('pointerup', up);
      c.removeEventListener('pointercancel', up);
      c.removeEventListener('pointerleave', leave);
      c.removeEventListener('wheel', wheel);
      c.removeEventListener('dblclick', dbl);
    });
  }

  /* ================================================================ */
  /* Static caches                                                      */
  /* ================================================================ */

  private buildStatics() {
    this.buildLattice();
    this.buildVignette();
    this.buildGrain();
  }

  private sprite(c: RGB): HTMLCanvasElement {
    const key = c.join(',');
    let s = this.sprites.get(key);
    if (s) return s;
    s = document.createElement('canvas');
    s.width = s.height = 128;
    const x = s.getContext('2d')!;
    const g = x.createRadialGradient(64, 64, 0, 64, 64, 64);
    g.addColorStop(0, rgba(c, 0.85));
    g.addColorStop(0.25, rgba(c, 0.4));
    g.addColorStop(0.6, rgba(c, 0.1));
    g.addColorStop(1, rgba(c, 0));
    x.fillStyle = g;
    x.fillRect(0, 0, 128, 128);
    this.sprites.set(key, s);
    return s;
  }

  private buildLattice() {
    const L = 26;
    const h = Math.round(L * SQRT3);
    const t = document.createElement('canvas');
    t.width = L;
    t.height = h;
    const x = t.getContext('2d')!;
    x.fillStyle = rgba(this.pal.lattice, 1);
    for (const [px, py] of [
      [0, 0],
      [L, 0],
      [0, h],
      [L, h],
      [L / 2, h / 2],
    ]) {
      x.beginPath();
      x.arc(px, py, 0.9, 0, Math.PI * 2);
      x.fill();
    }
    this.latticePattern = this.ctx.createPattern(t, 'repeat');
  }

  private buildVignette() {
    const w = Math.max(1, Math.round(this.W / 2));
    const h = Math.max(1, Math.round(this.H / 2));
    const v = document.createElement('canvas');
    v.width = w;
    v.height = h;
    const x = v.getContext('2d')!;
    const cx = this.vx() / 2;
    const cy = this.vy() / 2;
    const r = Math.hypot(Math.max(cx, w - cx), Math.max(cy, h - cy));
    const g = x.createRadialGradient(cx, cy, r * 0.35, cx, cy, r);
    g.addColorStop(0, rgba(this.pal.vignette, 0));
    g.addColorStop(1, rgba(this.pal.vignette, 0.92));
    x.fillStyle = g;
    x.fillRect(0, 0, w, h);
    this.vignette = v;
  }

  private buildGrain() {
    const n = 160;
    const t = document.createElement('canvas');
    t.width = t.height = n;
    const x = t.getContext('2d')!;
    const img = x.createImageData(n, n);
    for (let i = 0; i < img.data.length; i += 4) {
      const v = Math.random() * 255;
      img.data[i] = img.data[i + 1] = img.data[i + 2] = v;
      img.data[i + 3] = 40;
    }
    x.putImageData(img, 0, 0);
    this.grainPattern = this.ctx.createPattern(t, 'repeat');
  }

  private buildMotes() {
    const n = Math.round(this.s.motes);
    this.motes = Array.from({ length: n }, () => ({
      x: Math.random() * 2000,
      y: Math.random() * 1400,
      depth: 1.15 + Math.random() * 0.8,
      vx: -3 + Math.random() * 6,
      vy: -4 + Math.random() * 3,
      r: 0.6 + Math.random() * 1.6,
      a: 0.08 + Math.random() * 0.22,
      ph: Math.random() * 10,
    }));
  }

  /* ================================================================ */
  /* Drawing                                                            */
  /* ================================================================ */

  private draw() {
    const { ctx, pal, s } = this;
    const z = this.zAbs();
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, this.W, this.H);

    // backdrop bloom around the colony
    const ccx = this.sx(this.centre.x);
    const ccy = this.sy(this.centre.y);
    const b = this.layout.bounds;
    const rad = (Math.max(b.maxX - b.minX, b.maxY - b.minY) / 2) * z * 1.5;
    const g = ctx.createRadialGradient(ccx, ccy, 0, ccx, ccy, Math.max(10, rad));
    g.addColorStop(0, rgba(pal.bloom, pal.bloomAlpha));
    g.addColorStop(1, rgba(pal.bloom, 0));
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, this.W, this.H);

    // lattice (parallax 0.35)
    if (s.lattice > 0 && this.latticePattern) {
      const pz = 0.75 + 0.25 * Math.pow(this.cam.zoom, 0.5);
      const ox = -this.cam.x * z * 0.35;
      const oy = -this.cam.y * z * 0.35;
      this.latticePattern.setTransform(new DOMMatrix([pz, 0, 0, pz, ox, oy]));
      ctx.globalAlpha = s.lattice * (pal.name === 'night' ? 0.16 : 0.22);
      ctx.fillStyle = this.latticePattern;
      ctx.fillRect(0, 0, this.W, this.H);
      ctx.globalAlpha = 1;
    }

    // activity trace
    if (s.fieldStrength > 0) {
      const f = this.field;
      ctx.globalCompositeOperation = pal.fieldOp;
      ctx.imageSmoothingEnabled = true;
      ctx.drawImage(f.canvas, this.sx(f.x0), this.sy(f.y0), f.span * z, f.span * z);
      ctx.globalCompositeOperation = 'source-over';
    }

    const rCell = z * (1 - s.cellGap);
    const margin = z * 2;
    const visible = (slot: Slot) => {
      const x = this.sx(slot.x);
      const y = this.sy(slot.y);
      return x > -margin && y > -margin && x < this.W + margin && y < this.H + margin;
    };

    // spare capacity
    if (s.showSpare) {
      const maxRing = this.layout.maxRing;
      for (const [ringOff, alpha] of [
        [0, 0.13],
        [1, 0.07],
      ] as const) {
        ctx.beginPath();
        let any = false;
        for (const slot of this.layout.all) {
          if (slot.agentId) continue;
          const inner = slot.ring <= maxRing;
          if ((ringOff === 0) !== inner || slot.ring > maxRing + 1) continue;
          if (!visible(slot)) continue;
          hexPath(ctx, this.sx(slot.x), this.sy(slot.y), rCell);
          any = true;
        }
        if (any) {
          ctx.strokeStyle = rgba(pal.spare, alpha * (pal.name === 'day' ? 2 : 1));
          ctx.lineWidth = 1;
          ctx.stroke();
        }
      }
    }

    this.drawFlights(z);
    this.drawCells(rCell, visible);
    this.drawRipples(z);
    this.drawMotes(z);

    // vignette + grain
    if (s.vignette > 0 && this.vignette) {
      ctx.globalAlpha = s.vignette;
      ctx.drawImage(this.vignette, 0, 0, this.W, this.H);
      ctx.globalAlpha = 1;
    }
    if (s.grain > 0 && this.grainPattern && this.quality > 0) {
      this.grainPattern.setTransform(new DOMMatrix([1, 0, 0, 1, (this.frameN * 37) % 160, (this.frameN * 61) % 160]));
      ctx.globalCompositeOperation = 'overlay';
      ctx.globalAlpha = s.grain;
      ctx.fillStyle = this.grainPattern;
      ctx.fillRect(0, 0, this.W, this.H);
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = 'source-over';
    }
  }

  private drawFlights(z: number) {
    const { ctx, pal, s } = this;
    if (!this.flights.length) return;
    const N = this.quality === 2 ? 12 : this.quality === 1 ? 8 : 5;
    const zs = Math.max(0.8, Math.min(2.4, z / this.fitZ));
    ctx.globalCompositeOperation = pal.glowOp;
    ctx.lineCap = 'round';
    for (const f of this.flights) {
      const A = this.layout.agentSlot.get(f.from);
      const B = this.layout.agentSlot.get(f.to);
      if (!A || !B) continue;
      const head = Math.min(1, f.t);
      const tail = Math.max(0, f.t - s.trailLength);
      if (head <= tail) continue;
      const fade = f.t > 1 ? 1 - (f.t - 1) / s.trailLength : 1;
      let prev = this.curve(A, B, f.bend, tail);
      for (let i = 1; i <= N; i++) {
        const u = tail + ((head - tail) * i) / N;
        const p = this.curve(A, B, f.bend, u);
        const k = i / N;
        ctx.strokeStyle = rgba(f.color, k * k * 0.85 * fade);
        ctx.lineWidth = (0.5 + 1.8 * k) * f.weight * zs;
        ctx.beginPath();
        ctx.moveTo(this.sx(prev.x), this.sy(prev.y));
        ctx.lineTo(this.sx(p.x), this.sy(p.y));
        ctx.stroke();
        prev = p;
      }
      if (f.t < 1 && s.messageGlow > 0) {
        const hx = this.sx(prev.x);
        const hy = this.sy(prev.y);
        const r = (5 + 7 * s.messageGlow) * zs * f.weight;
        ctx.globalAlpha = Math.min(1, 0.7 * s.messageGlow * pal.glowScale + 0.2);
        ctx.drawImage(this.sprite(f.color), hx - r, hy - r, r * 2, r * 2);
        ctx.globalAlpha = 1;
      }
    }
    ctx.globalCompositeOperation = 'source-over';
  }

  private waveBoost(x: number, y: number) {
    let b = 0;
    for (const w of this.waves) {
      const d = Math.hypot(x - w.x, y - w.y);
      const front = w.t * w.speed;
      const fade = 1 - w.t / (w.life + 0.4);
      const off = (d - front) / 1.3;
      b += w.strength * Math.exp(-off * off) * fade;
    }
    return b;
  }

  private drawCells(rCell: number, visible: (s: Slot) => boolean) {
    const { ctx, pal, s, hive } = this;
    const labelMin = s.labels === 'off' ? Infinity : s.labels === 'always' ? 13 : 24;
    const lw = Math.max(1, Math.min(3, rCell * 0.07));
    const rings: { id: string; cx: number; cy: number; rr: number }[] = [];

    // ghosts of departed agents
    for (const g of this.ghosts) {
      if (!visible(g.slot)) continue;
      const k = 1 - g.t / 0.9;
      ctx.beginPath();
      hexPath(ctx, this.sx(g.slot.x), this.sy(g.slot.y), rCell * (0.6 + 0.4 * k));
      ctx.strokeStyle = rgba(pal.caste[g.caste], 0.6 * k);
      ctx.lineWidth = lw;
      ctx.stroke();
    }

    for (const [id, slot] of this.layout.agentSlot) {
      const ag = hive.agents[id];
      const a = this.anims.get(id);
      if (!ag || !a || !visible(slot)) continue;
      const bt = clamp01((this.time - a.born) / 0.55);
      if (bt <= 0) continue;
      const scale = easeOutBack(bt);
      const col = pal.caste[ag.caste];
      const shake = a.shake > 0.01 ? Math.sin(this.time * 55) * a.shake * rCell * 0.08 : 0;
      const cx = this.sx(slot.x) + shake;
      const cy = this.sy(slot.y);
      const rr = rCell * scale;
      const boost = this.waveBoost(slot.x, slot.y);
      let glow = a.glow;
      if (ag.state === 'thinking' && !this.reducedMotion) glow *= 0.72 + 0.28 * Math.sin(this.time * 3.1 + a.phase);
      const lit = clamp01(glow + boost + a.flash * 0.7);
      const isOrc = ag.caste === 'orchestrator';

      // halo
      if (s.cellGlow > 0 && lit > 0.04 && (this.quality > 0 || ag.state === 'acting')) {
        const hr = rr * 2.4;
        ctx.globalCompositeOperation = pal.glowOp;
        ctx.globalAlpha = Math.min(1, (glow * 0.5 + boost * 0.6) * s.cellGlow * pal.glowScale);
        ctx.drawImage(this.sprite(ag.state === 'blocked' ? pal.fail : col), cx - hr, cy - hr, hr * 2, hr * 2);
        if (a.flash > 0.03) {
          ctx.globalAlpha = Math.min(1, a.flash * 0.8 * s.cellGlow * pal.glowScale);
          ctx.drawImage(this.sprite(a.flashColor), cx - hr, cy - hr, hr * 2, hr * 2);
        }
        ctx.globalAlpha = 1;
        ctx.globalCompositeOperation = 'source-over';
      }

      // base
      ctx.beginPath();
      hexPath(ctx, cx, cy, rr);
      ctx.fillStyle = pal.cellBase;
      ctx.fill();

      // progress fill: the cell fills from the bottom as its task advances
      if (s.honeyFill && a.prog > 0.01) {
        const level = cy + rr - 2 * rr * a.prog;
        const wobble = this.reducedMotion ? 0 : Math.sin(this.time * 2.2 + a.phase) * rr * 0.025;
        ctx.save();
        ctx.beginPath();
        hexPath(ctx, cx, cy, rr);
        ctx.clip();
        ctx.fillStyle = rgba(col, (pal.name === 'night' ? 0.2 : 0.16) + 0.22 * glow);
        ctx.fillRect(cx - rr, level + wobble, rr * 2, cy + rr - level + 2);
        ctx.strokeStyle = rgba(col, 0.85);
        ctx.lineWidth = Math.max(1, rr * 0.035);
        ctx.beginPath();
        ctx.moveTo(cx - rr, level + wobble * 1.4);
        ctx.lineTo(cx + rr, level - wobble);
        ctx.stroke();
        ctx.restore();
      }

      // edge
      ctx.beginPath();
      hexPath(ctx, cx, cy, rr);
      if (ag.state === 'paused' || ag.state === 'offline') {
        ctx.setLineDash([Math.max(2, rr * 0.12), Math.max(2, rr * 0.1)]);
        ctx.strokeStyle = rgba(pal.textDim, 0.6);
      } else if (ag.state === 'blocked') {
        ctx.strokeStyle = rgba(pal.fail, 0.65 + 0.3 * Math.sin(this.time * 5));
      } else {
        ctx.strokeStyle = rgba(col, 0.28 + 0.62 * lit);
      }
      ctx.lineWidth = isOrc ? lw * 1.6 : lw;
      ctx.stroke();
      ctx.setLineDash([]);
      if (isOrc) {
        ctx.beginPath();
        hexPath(ctx, cx, cy, rr * 0.82);
        ctx.strokeStyle = rgba(col, 0.25 + 0.4 * lit);
        ctx.lineWidth = Math.max(1, lw * 0.6);
        ctx.stroke();
      }

      // rings are drawn after every cell so neighbours never cover them
      if (this.voting.has(id) || id === this.selected || id === this.highlighted || id === this.hover) {
        rings.push({ id, cx, cy, rr });
      }

      // glyph + labels
      const showCode = rr >= labelMin;
      const showDetail = rr >= 58 && s.labels !== 'off';
      const gy = showDetail ? cy - rr * 0.34 : showCode ? cy - rr * 0.14 : cy;
      const gs = Math.max(2.2, rr * (showDetail ? 0.17 : 0.26));
      const ink = ag.state === 'paused' || ag.state === 'offline' ? rgba(pal.textDim, 0.7) : rgba(col, 0.55 + 0.45 * lit);
      drawGlyph(ctx, ag.caste, cx, gy, gs, ink, Math.max(1, gs * 0.22));
      if (ag.state === 'blocked') {
        ctx.fillStyle = rgba(pal.fail, 1);
        ctx.font = `700 ${Math.max(9, rr * 0.3)}px "IBM Plex Mono", ui-monospace, monospace`;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText('!', cx + rr * 0.5, cy - rr * 0.42);
      }

      if (showCode) {
        const fs = Math.max(8, Math.min(13, rr * 0.2));
        ctx.font = `500 ${fs}px "IBM Plex Mono", ui-monospace, monospace`;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillStyle = rgba(pal.text, 0.55 + 0.4 * lit);
        ctx.fillText(isOrc ? "协调蜂" : shortCode(id), cx, showDetail ? cy - rr * 0.06 : cy + rr * 0.32, rr * 1.5);
      }
      if (showDetail) {
        const fs = Math.max(8, Math.min(11, rr * 0.13));
        ctx.font = `400 ${fs}px "IBM Plex Mono", ui-monospace, monospace`;
        ctx.fillStyle = rgba(ag.state === 'blocked' ? pal.fail : pal.textDim, 0.95);
        ctx.fillText(STATE_LABEL[ag.state], cx, cy + rr * 0.16, rr * 1.4);
        const task = ag.taskId ? hive.tasks[ag.taskId] : undefined;
        if (task) {
          ctx.fillStyle = rgba(pal.text, 0.8);
          ctx.font = `400 ${fs}px "Space Grotesk", system-ui, sans-serif`;
          ctx.fillText(ellipsize(ctx, task.title, rr * 1.42), cx, cy + rr * 0.36, rr * 1.45);
        }
        // load meter
        const mw = rr * 0.9;
        const my = cy + rr * 0.58;
        ctx.fillStyle = rgba(pal.textDim, 0.25);
        ctx.fillRect(cx - mw / 2, my, mw, 2);
        ctx.fillStyle = rgba(col, 0.9);
        ctx.fillRect(cx - mw / 2, my, mw * ag.load, 2);
      }
    }

    // overlay rings: consensus participation, selection, hover / list highlight
    for (const { id, cx, cy, rr } of rings) {
      if (this.voting.has(id)) {
        ctx.save();
        ctx.beginPath();
        hexPath(ctx, cx, cy, rr * 1.12);
        ctx.setLineDash([rr * 0.18, rr * 0.12]);
        ctx.lineDashOffset = this.reducedMotion ? 0 : -this.time * rr * 0.6;
        ctx.strokeStyle = rgba(pal.vote, 0.85);
        ctx.lineWidth = Math.max(1, lw * 0.8);
        ctx.stroke();
        ctx.restore();
      }
      const ringed = id === this.selected ? 1 : id === this.highlighted || id === this.hover ? 0.6 : 0;
      if (ringed) {
        const sel = id === this.selected;
        ctx.beginPath();
        hexPath(ctx, cx, cy, rr * (sel ? 1.2 + (this.reducedMotion ? 0 : 0.025 * Math.sin(this.time * 4)) : 1.1));
        ctx.strokeStyle = rgba(pal.select, ringed);
        ctx.lineWidth = Math.max(1.4, lw * (sel ? 1.2 : 0.8));
        ctx.stroke();
        if (sel) {
          // corner ticks for a "locked on" read
          ctx.strokeStyle = rgba(pal.select, 0.9);
          ctx.lineWidth = Math.max(1.4, lw);
          ctx.beginPath();
          for (const [ux, uy] of CORNERS) {
            const ox = cx + ux * rr * 1.32;
            const oy = cy + uy * rr * 1.32;
            ctx.moveTo(ox, oy);
            ctx.lineTo(cx + ux * rr * 1.44, cy + uy * rr * 1.44);
          }
          ctx.stroke();
        }
      }
    }
  }

  private drawRipples(z: number) {
    const { ctx } = this;
    if (!this.ripples.length) return;
    for (const r of this.ripples) {
      if (r.t < 0) continue;
      const k = r.t / r.dur;
      const e = 1 - Math.pow(1 - k, 3);
      ctx.beginPath();
      hexPath(ctx, this.sx(r.x), this.sy(r.y), z * (0.95 + 1.3 * r.scale * e));
      ctx.strokeStyle = rgba(r.color, (1 - k) * 0.75);
      ctx.lineWidth = Math.max(1, 2.2 * (1 - k));
      ctx.stroke();
    }
  }

  private drawMotes(z: number) {
    if (!this.motes.length || this.quality === 0) return;
    const { ctx, pal } = this;
    const W = this.W + 80;
    const H = this.H + 80;
    const count = this.quality === 1 ? Math.ceil(this.motes.length / 2) : this.motes.length;
    ctx.globalCompositeOperation = pal.glowOp;
    for (let i = 0; i < count; i++) {
      const m = this.motes[i];
      const par = (m.depth - 1) * 0.5;
      let x = (m.x - this.cam.x * z * par) % W;
      let y = (m.y - this.cam.y * z * par) % H;
      if (x < 0) x += W;
      if (y < 0) y += H;
      ctx.fillStyle = rgba(pal.mote, m.a * (pal.name === 'day' ? 0.6 : 1));
      ctx.beginPath();
      ctx.arc(x - 40, y - 40, m.r * m.depth, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalCompositeOperation = 'source-over';
  }
}

/* ------------------------------------------------------------------ */
/* Caste glyphs (shared visual language with the DOM <CasteGlyph>)     */
/* ------------------------------------------------------------------ */

export function drawGlyph(
  ctx: CanvasRenderingContext2D,
  caste: Caste,
  x: number,
  y: number,
  g: number,
  color: string,
  lw: number,
) {
  ctx.save();
  ctx.translate(x, y);
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = lw;
  ctx.lineJoin = 'round';
  ctx.lineCap = 'round';
  ctx.beginPath();
  switch (caste) {
    case 'orchestrator': {
      for (let i = 0; i < 6; i++) {
        const [cx, cy] = CORNERS[i];
        if (i === 0) ctx.moveTo(cx * g, cy * g);
        else ctx.lineTo(cx * g, cy * g);
      }
      ctx.closePath();
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(0, 0, g * 0.32, 0, Math.PI * 2);
      ctx.fill();
      break;
    }
    case 'scout':
      ctx.moveTo(0, -g);
      ctx.lineTo(g * 0.75, 0);
      ctx.lineTo(0, g);
      ctx.lineTo(-g * 0.75, 0);
      ctx.closePath();
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(0, 0, g * 0.18, 0, Math.PI * 2);
      ctx.fill();
      break;
    case 'forager':
      ctx.arc(0, 0, g * 0.85, 0, Math.PI * 2);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(g * 0.3, -g * 0.3, g * 0.26, 0, Math.PI * 2);
      ctx.fill();
      break;
    case 'builder':
      ctx.rect(-g * 0.8, -g * 0.8, g * 1.6, g * 1.6);
      ctx.stroke();
      ctx.beginPath();
      ctx.rect(-g * 0.3, -g * 0.3, g * 0.6, g * 0.6);
      ctx.fill();
      break;
    case 'guard':
      ctx.moveTo(-g * 0.8, -g * 0.75);
      ctx.lineTo(g * 0.8, -g * 0.75);
      ctx.lineTo(g * 0.8, 0);
      ctx.quadraticCurveTo(g * 0.8, g * 0.7, 0, g);
      ctx.quadraticCurveTo(-g * 0.8, g * 0.7, -g * 0.8, 0);
      ctx.closePath();
      ctx.stroke();
      break;
    case 'keeper':
      for (const yy of [-0.6, 0, 0.6]) {
        ctx.moveTo(-g * 0.8, yy * g);
        ctx.lineTo(g * 0.8, yy * g);
      }
      ctx.stroke();
      break;
  }
  ctx.restore();
}

function ellipsize(ctx: CanvasRenderingContext2D, text: string, max: number) {
  if (ctx.measureText(text).width <= max) return text;
  let lo = 0;
  let hi = text.length;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (ctx.measureText(text.slice(0, mid) + '…').width <= max) lo = mid;
    else hi = mid - 1;
  }
  return text.slice(0, Math.max(1, lo)) + '…';
}
