import type { Caste, HiveEvent } from '../../protocol/schema';
import type { HiveState } from '../state/reducer';

/**
 * Optional sonification: short synthesized tones for meaningful events.
 * - Off by default; only starts from an explicit user action.
 * - No audio files are bundled or streamed.
 * - Rate-limited, quiet, and suspended when the tab is hidden.
 */
const DEGREE: Record<Caste, number> = { orchestrator: 0, scout: 2, forager: 4, builder: 7, guard: 9, keeper: 12 };
const BASE_HZ = 220;
const hz = (semi: number) => BASE_HZ * Math.pow(2, semi / 12);

export class Sonifier {
  private ctx: AudioContext | null = null;
  private master: GainNode | null = null;
  private enabled = false;
  private volume = 0.5;
  private stamps: number[] = [];
  private onVis = () => {
    if (!this.ctx) return;
    if (document.hidden) void this.ctx.suspend();
    else if (this.enabled) void this.ctx.resume();
  };

  constructor(private getHive: () => HiveState) {
    document.addEventListener('visibilitychange', this.onVis);
  }

  /** Must be called from a user gesture (click / key). */
  async enable() {
    this.enabled = true;
    if (!this.ctx) {
      const AC = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!AC) return;
      this.ctx = new AC();
      this.master = this.ctx.createGain();
      this.master.gain.value = 0;
      // gentle echo for space
      const delay = this.ctx.createDelay(1);
      delay.delayTime.value = 0.23;
      const fb = this.ctx.createGain();
      fb.gain.value = 0.28;
      const lp = this.ctx.createBiquadFilter();
      lp.type = 'lowpass';
      lp.frequency.value = 2400;
      this.master.connect(lp);
      lp.connect(this.ctx.destination);
      lp.connect(delay);
      delay.connect(fb);
      fb.connect(delay);
      delay.connect(this.ctx.destination);
    }
    await this.ctx.resume();
    this.master!.gain.setTargetAtTime(this.volume * 0.5, this.ctx.currentTime, 0.2);
  }

  disable() {
    this.enabled = false;
    if (this.ctx && this.master) {
      this.master.gain.setTargetAtTime(0, this.ctx.currentTime, 0.1);
      setTimeout(() => !this.enabled && this.ctx?.suspend(), 400);
    }
  }

  setVolume(v: number) {
    this.volume = Math.max(0, Math.min(1, v));
    if (this.ctx && this.master && this.enabled) this.master.gain.setTargetAtTime(this.volume * 0.5, this.ctx.currentTime, 0.1);
  }

  dispose() {
    document.removeEventListener('visibilitychange', this.onVis);
    void this.ctx?.close();
  }

  ingest(e: HiveEvent) {
    if (!this.enabled || !this.ctx || this.ctx.state !== 'running') return;
    const hive = this.getHive();
    switch (e.type) {
      case 'task.completed': {
        const t = hive.tasks[e.data.id];
        if (!t) return;
        if (!t.parentId) return this.chord([0, 4, 7, 12], 0.9, 0.07);
        return this.note(hz(DEGREE[t.caste] + (Math.random() < 0.3 ? 12 : 0)), 0.22, 0.05, 'triangle');
      }
      case 'task.failed':
        return this.chord([-12, -11], 0.5, 0.05, 'sine');
      case 'consensus.closed':
        return e.data.outcome === 'approved' ? this.chord([7, 14], 0.6, 0.05) : this.chord([5, 0], 0.6, 0.05);
      case 'message.sent':
        if (e.data.kind === 'heartbeat') this.note(hz(-24), 0.16, 0.06, 'sine', true);
        return;
      default:
        return;
    }
  }

  private allow() {
    const now = performance.now();
    this.stamps = this.stamps.filter((t) => now - t < 1000);
    if (this.stamps.length >= 6) return false;
    this.stamps.push(now);
    return true;
  }

  private note(freq: number, dur: number, gain: number, type: OscillatorType = 'triangle', force = false) {
    if (!this.ctx || !this.master || (!force && !this.allow())) return;
    const t = this.ctx.currentTime;
    const o = this.ctx.createOscillator();
    const g = this.ctx.createGain();
    o.type = type;
    o.frequency.value = freq;
    g.gain.setValueAtTime(0, t);
    g.gain.linearRampToValueAtTime(gain, t + 0.012);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    o.connect(g);
    g.connect(this.master);
    o.start(t);
    o.stop(t + dur + 0.05);
  }

  private chord(semis: number[], dur: number, gain: number, type: OscillatorType = 'triangle') {
    if (!this.allow()) return;
    semis.forEach((s, i) => setTimeout(() => this.note(hz(s), dur, gain, type, true), i * 70));
  }
}
