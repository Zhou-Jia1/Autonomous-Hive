import * as THREE from 'three';
import { LINES_FRAG, LINES_VERT, POINTS_FRAG, POINTS_VERT } from './shaders';

/** Pre-allocated point cloud rewritten every frame (CPU-driven, cheap at these sizes). */
export class PointsPool {
  readonly object: THREE.Points;
  readonly material: THREE.ShaderMaterial;
  private pos: Float32Array;
  private col: Float32Array;
  private size: Float32Array;
  private geo: THREE.BufferGeometry;
  n = 0;

  constructor(
    readonly cap: number,
    shared: { uScale: THREE.IUniform<number>; uFogDensity: THREE.IUniform<number> },
  ) {
    this.pos = new Float32Array(cap * 3);
    this.col = new Float32Array(cap * 4);
    this.size = new Float32Array(cap);
    this.geo = new THREE.BufferGeometry();
    this.geo.setAttribute('position', new THREE.BufferAttribute(this.pos, 3).setUsage(THREE.DynamicDrawUsage));
    this.geo.setAttribute('aColor', new THREE.BufferAttribute(this.col, 4).setUsage(THREE.DynamicDrawUsage));
    this.geo.setAttribute('aSize', new THREE.BufferAttribute(this.size, 1).setUsage(THREE.DynamicDrawUsage));
    this.material = new THREE.ShaderMaterial({
      vertexShader: POINTS_VERT,
      fragmentShader: POINTS_FRAG,
      uniforms: { uScale: shared.uScale, uFogDensity: shared.uFogDensity },
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });
    this.object = new THREE.Points(this.geo, this.material);
    this.object.frustumCulled = false;
  }

  begin() {
    this.n = 0;
  }

  push(x: number, y: number, z: number, r: number, g: number, b: number, a: number, s: number) {
    if (this.n >= this.cap || a <= 0.003) return;
    const i = this.n++;
    this.pos[i * 3] = x;
    this.pos[i * 3 + 1] = y;
    this.pos[i * 3 + 2] = z;
    this.col[i * 4] = r;
    this.col[i * 4 + 1] = g;
    this.col[i * 4 + 2] = b;
    this.col[i * 4 + 3] = a;
    this.size[i] = s;
  }

  end() {
    this.geo.setDrawRange(0, this.n);
    for (const name of ['position', 'aColor', 'aSize']) {
      const attr = this.geo.getAttribute(name) as THREE.BufferAttribute;
      attr.needsUpdate = true;
    }
  }

  setBlending(additive: boolean) {
    this.material.blending = additive ? THREE.AdditiveBlending : THREE.NormalBlending;
    this.material.needsUpdate = true;
  }

  dispose() {
    this.geo.dispose();
    this.material.dispose();
  }
}

/** Pre-allocated line segments with per-vertex RGBA. */
export class LinePool {
  readonly object: THREE.LineSegments;
  readonly material: THREE.ShaderMaterial;
  private pos: Float32Array;
  private col: Float32Array;
  private geo: THREE.BufferGeometry;
  n = 0;

  constructor(
    readonly capVerts: number,
    shared: { uFogDensity: THREE.IUniform<number> },
  ) {
    this.pos = new Float32Array(capVerts * 3);
    this.col = new Float32Array(capVerts * 4);
    this.geo = new THREE.BufferGeometry();
    this.geo.setAttribute('position', new THREE.BufferAttribute(this.pos, 3).setUsage(THREE.DynamicDrawUsage));
    this.geo.setAttribute('aColor', new THREE.BufferAttribute(this.col, 4).setUsage(THREE.DynamicDrawUsage));
    this.material = new THREE.ShaderMaterial({
      vertexShader: LINES_VERT,
      fragmentShader: LINES_FRAG,
      uniforms: { uFogDensity: shared.uFogDensity },
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });
    this.object = new THREE.LineSegments(this.geo, this.material);
    this.object.frustumCulled = false;
  }

  begin() {
    this.n = 0;
  }

  /** One segment. */
  seg(ax: number, ay: number, az: number, bx: number, by: number, bz: number, r: number, g: number, b: number, a0: number, a1: number) {
    if (this.n + 2 > this.capVerts) return;
    let i = this.n;
    this.pos.set([ax, ay, az, bx, by, bz], i * 3);
    this.col.set([r, g, b, a0, r, g, b, a1], i * 4);
    i += 2;
    this.n = i;
  }

  end() {
    this.geo.setDrawRange(0, this.n);
    (this.geo.getAttribute('position') as THREE.BufferAttribute).needsUpdate = true;
    (this.geo.getAttribute('aColor') as THREE.BufferAttribute).needsUpdate = true;
  }

  setBlending(additive: boolean) {
    this.material.blending = additive ? THREE.AdditiveBlending : THREE.NormalBlending;
    this.material.needsUpdate = true;
  }

  dispose() {
    this.geo.dispose();
    this.material.dispose();
  }
}
