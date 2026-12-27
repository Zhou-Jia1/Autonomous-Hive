import type { Palette } from './palette';

/**
 * Activity trace: a low-resolution scalar field in world space. Work and
 * message traffic deposit "heat" that spreads and fades, so busy routes stay
 * visible for a few seconds (inspired by stigmergy in real colonies).
 * Two channels: warm (work) and alert (failures).
 */
export class ActivityField {
  readonly canvas: HTMLCanvasElement;
  private ctx: CanvasRenderingContext2D;
  private img: ImageData;
  private warm: Float32Array;
  private alert: Float32Array;
  private tmp: Float32Array;
  readonly n: number;
  /** world-space square covered by the field */
  x0 = -10;
  y0 = -10;
  span = 20;

  constructor(n = 112) {
    this.n = n;
    this.canvas = document.createElement('canvas');
    this.canvas.width = this.canvas.height = n;
    this.ctx = this.canvas.getContext('2d')!;
    this.img = this.ctx.createImageData(n, n);
    this.warm = new Float32Array(n * n);
    this.alert = new Float32Array(n * n);
    this.tmp = new Float32Array(n * n);
  }

  /** Re-centre the field on a square of half-width `radius` (clears it). */
  cover(cx: number, cy: number, radius: number) {
    this.x0 = cx - radius;
    this.y0 = cy - radius;
    this.span = radius * 2;
    this.warm.fill(0);
    this.alert.fill(0);
  }

  deposit(wx: number, wy: number, amount: number, alert = false) {
    if (!(amount > 0)) return;
    const n = this.n;
    const gx = ((wx - this.x0) / this.span) * (n - 1);
    const gy = ((wy - this.y0) / this.span) * (n - 1);
    const ix = Math.floor(gx);
    const iy = Math.floor(gy);
    if (ix < 1 || iy < 1 || ix >= n - 2 || iy >= n - 2) return;
    const fx = gx - ix;
    const fy = gy - iy;
    const a = alert ? this.alert : this.warm;
    const i = iy * n + ix;
    a[i] += amount * (1 - fx) * (1 - fy);
    a[i + 1] += amount * fx * (1 - fy);
    a[i + n] += amount * (1 - fx) * fy;
    a[i + n + 1] += amount * fx * fy;
  }

  step(dt: number, memory: number, spread: number) {
    const decay = Math.exp(-dt / Math.max(0.05, memory));
    const k = Math.min(0.24, spread * dt * 7);
    this.diffuse(this.warm, decay, k);
    this.diffuse(this.alert, decay * 0.985, k);
  }

  private diffuse(a: Float32Array, decay: number, k: number) {
    const n = this.n;
    const t = this.tmp;
    for (let y = 1; y < n - 1; y++) {
      const row = y * n;
      for (let x = 1; x < n - 1; x++) {
        const i = row + x;
        const v = a[i];
        const avg = (a[i - 1] + a[i + 1] + a[i - n] + a[i + n]) * 0.25;
        t[i] = (v + (avg - v) * k) * decay;
      }
    }
    a.set(t);
  }

  render(p: Palette, strength: number) {
    const d = this.img.data;
    const { warm, alert } = this;
    const [wr, wg, wb] = p.fieldWarm;
    const [hr, hg, hb] = p.fieldHot;
    const [ar, ag, ab] = p.fieldAlert;
    const s = strength * 0.9;
    for (let i = 0, j = 0; i < warm.length; i++, j += 4) {
      const tw = 1 - Math.exp(-warm[i] * s);
      const ta = 1 - Math.exp(-alert[i] * s * 1.4);
      if (tw < 0.004 && ta < 0.004) {
        d[j + 3] = 0;
        continue;
      }
      const h = tw * tw;
      const m = ta / (tw + ta + 1e-6);
      d[j] = (wr + (hr - wr) * h) * (1 - m) + ar * m;
      d[j + 1] = (wg + (hg - wg) * h) * (1 - m) + ag * m;
      d[j + 2] = (wb + (hb - wb) * h) * (1 - m) + ab * m;
      d[j + 3] = Math.min(255, (tw + ta) * 200);
    }
    this.ctx.putImageData(this.img, 0, 0);
  }
}
