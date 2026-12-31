import { Command, type CommandResult, type HiveEvent } from '../protocol/schema';
import { HiveSimulator, type SimOptions } from '../sim/simulator';
import { Emitter, requestId, type ConnectionStatus, type HiveTransport, type TransportInfo } from './types';

/**
 * Runs the HiveSimulator inside the page. Emits exactly the same frames a
 * real backend would, so the rest of the console cannot tell the difference
 * (except via cluster.mode === "simulated", which the UI always surfaces).
 */
export class MockTransport implements HiveTransport {
  readonly info: TransportInfo = {
    kind: 'mock',
    label: "In-browser simulator",
    canPause: true,
    canSetSpeed: true,
    canSetWorkload: true,
  };

  private sim: HiveSimulator;
  private events = new Emitter<[HiveEvent]>();
  private status = new Emitter<[ConnectionStatus, string | undefined]>();
  private timer: ReturnType<typeof setInterval> | null = null;
  private last = 0;
  private paused = false;
  private speed = 1;
  private unsub: (() => void) | null = null;
  private onVis = () => {
    this.last = performance.now();
  };

  private showOpening: boolean;

  constructor({ replayOpening = false, ...opts }: SimOptions & { replayOpening?: boolean } = {}) {
    this.showOpening = replayOpening;
    // Fill 40 seconds of history before opening the offline demo. End at the
    // current time, and never replay this history on a reconnect.
    const now = opts.startTime ?? Date.now();
    this.sim = new HiveSimulator({ ...opts, startTime: now - (replayOpening ? 40_000 : 0) });
  }

  connect() {
    if (this.timer) return;
    this.status.emit('connecting', undefined);
    this.unsub = this.sim.onEvent((e) => this.events.emit(e));
    this.events.emit(this.sim.snapshot());
    if (this.showOpening) {
      this.showOpening = false;
      for (let step = 0; step < 800; step++) this.sim.step(0.05);
    }
    this.status.emit('open', this.info.label);
    this.last = performance.now();
    document.addEventListener('visibilitychange', this.onVis);
    this.timer = setInterval(() => this.pump(), 50);
  }

  disconnect() {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
    this.unsub?.();
    this.unsub = null;
    document.removeEventListener('visibilitychange', this.onVis);
    this.status.emit('closed', undefined);
  }

  private pump() {
    const now = performance.now();
    const dt = Math.min(0.25, (now - this.last) / 1000);
    this.last = now;
    // Background tabs: the simulation simply waits for the viewer to return.
    if (this.paused || document.hidden) return;
    this.sim.step(dt * this.speed);
  }

  onEvent(cb: (e: HiveEvent) => void) {
    return this.events.on(cb);
  }

  onStatus(cb: (s: ConnectionStatus, detail?: string) => void) {
    return this.status.on(cb);
  }

  async send(raw: unknown): Promise<CommandResult> {
    const id = requestId();
    const parsed = Command.safeParse(raw);
    if (!parsed.success) {
      return { requestId: id, ok: false, error: parsed.error.issues[0]?.message ?? "Invalid command" };
    }
    // a little latency so optimistic UI paths get exercised
    await new Promise((r) => setTimeout(r, 60 + Math.random() * 80));
    const res = this.sim.handle(parsed.data);
    return { requestId: id, ok: res.ok, ...(res.error ? { error: res.error } : {}), ...(res.ref ? { ref: res.ref } : {}) };
  }

  setPaused(paused: boolean) {
    this.paused = paused;
    this.last = performance.now();
  }

  setSpeed(multiplier: number) {
    this.speed = Math.max(0.1, Math.min(4, multiplier));
  }

  setWorkload(objectives: number) {
    this.sim.setAutoObjectives(objectives);
  }
}
