import type { PerspectiveCamera } from 'three';

/** Critically damped scalar spring. */
class Spring {
  x: number;
  t: number;
  v = 0;
  constructor(x: number) {
    this.x = this.t = x;
  }
  set(x: number) {
    this.x = this.t = x;
    this.v = 0;
  }
  step(dt: number, w: number) {
    const n = Math.max(1, Math.ceil((dt * w) / 0.4));
    const h = dt / n;
    for (let i = 0; i < n; i++) {
      this.v += (w * w * (this.t - this.x) - 2 * w * this.v) * h;
      this.x += this.v * h;
    }
  }
}

/**
 * Orbit camera around a ground target: azimuth, polar angle (0 = straight
 * down) and distance, each spring-smoothed so every move eases in and out.
 */
export class CameraRig {
  readonly tx = new Spring(0);
  readonly tz = new Spring(0);
  readonly dist = new Spring(40);
  readonly az = new Spring(0.7);
  readonly pol = new Spring(0.9);
  omega = 1.2;
  lookY = 0.5;

  static readonly POL_MIN = 0.12;
  static readonly POL_MAX = 1.38;
  static readonly DIST_MIN = 3.2;
  static readonly DIST_MAX = 140;

  snap(x: number, z: number, dist: number, az: number, pol: number) {
    this.tx.set(x);
    this.tz.set(z);
    this.dist.set(clamp(dist, CameraRig.DIST_MIN, CameraRig.DIST_MAX));
    this.az.set(az);
    this.pol.set(clamp(pol, CameraRig.POL_MIN, CameraRig.POL_MAX));
  }

  aim(x: number, z: number, dist: number, az: number, pol: number, omega: number) {
    this.tx.t = x;
    this.tz.t = z;
    this.dist.t = clamp(dist, CameraRig.DIST_MIN, CameraRig.DIST_MAX);
    // take the short way round
    const d = ((az - this.az.x + Math.PI) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI) - Math.PI;
    this.az.t = this.az.x + d;
    this.pol.t = clamp(pol, CameraRig.POL_MIN, CameraRig.POL_MAX);
    this.omega = omega;
  }

  /** Freeze where we are (pointer down). */
  hold() {
    for (const s of [this.tx, this.tz, this.dist, this.az, this.pol]) s.set(s.x);
  }

  orbitBy(dAz: number, dPol: number) {
    this.az.set(this.az.x + dAz);
    this.pol.set(clamp(this.pol.x + dPol, CameraRig.POL_MIN, CameraRig.POL_MAX));
  }

  panBy(dx: number, dz: number) {
    this.tx.set(this.tx.x + dx);
    this.tz.set(this.tz.x + dz);
  }

  zoomTo(dist: number) {
    this.dist.t = clamp(dist, CameraRig.DIST_MIN, CameraRig.DIST_MAX);
  }

  update(dt: number) {
    const w = this.omega;
    this.tx.step(dt, w);
    this.tz.step(dt, w);
    this.dist.step(dt, Math.max(w, 6));
    this.az.step(dt, w);
    this.pol.step(dt, w);
  }

  apply(cam: PerspectiveCamera) {
    const d = this.dist.x;
    const sp = Math.sin(this.pol.x);
    cam.position.set(
      this.tx.x + d * sp * Math.sin(this.az.x),
      this.lookY + d * Math.cos(this.pol.x),
      this.tz.x + d * sp * Math.cos(this.az.x),
    );
    cam.lookAt(this.tx.x, this.lookY, this.tz.x);
  }
}

const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v));
