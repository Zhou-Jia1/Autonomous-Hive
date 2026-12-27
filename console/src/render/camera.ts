/**
 * Critically damped spring camera. Position in world units, zoom in log
 * space relative to "fit" (lz = 0 shows the whole colony).
 */
export class SpringCamera {
  x = 0;
  y = 0;
  lz = 0;
  tx = 0;
  ty = 0;
  tlz = 0;
  private vx = 0;
  private vy = 0;
  private vlz = 0;
  omega = 3;

  static readonly MIN_LZ = Math.log(0.55);
  static readonly MAX_LZ = Math.log(7);

  get zoom() {
    return Math.exp(this.lz);
  }

  /** Jump immediately (drag, wheel). */
  set(x: number, y: number, lz = this.lz) {
    lz = clampLz(lz);
    this.x = this.tx = x;
    this.y = this.ty = y;
    this.lz = this.tlz = lz;
    this.vx = this.vy = this.vlz = 0;
  }

  /** Glide toward a target. Lower omega = slower, more cinematic. */
  target(x: number, y: number, lz: number, omega = 3) {
    this.tx = x;
    this.ty = y;
    this.tlz = clampLz(lz);
    this.omega = omega;
  }

  update(dt: number) {
    const w = this.omega;
    const k = w * w;
    const c = 2 * w;
    // sub-step for stability at high omega
    const n = Math.max(1, Math.ceil((dt * w) / 0.5));
    const h = dt / n;
    for (let i = 0; i < n; i++) {
      this.vx += (k * (this.tx - this.x) - c * this.vx) * h;
      this.vy += (k * (this.ty - this.y) - c * this.vy) * h;
      this.vlz += (k * (this.tlz - this.lz) - c * this.vlz) * h;
      this.x += this.vx * h;
      this.y += this.vy * h;
      this.lz += this.vlz * h;
    }
  }
}

function clampLz(lz: number) {
  return Math.max(SpringCamera.MIN_LZ, Math.min(SpringCamera.MAX_LZ, lz));
}
