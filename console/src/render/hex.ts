/** Pointy-top hexagon math on axial coordinates (q, r). */

export const SQRT3 = Math.sqrt(3);

export interface Axial {
  q: number;
  r: number;
}

/** Neighbour directions; index doubles as the "side" of a ring walk. */
export const DIRS: readonly Axial[] = [
  { q: 1, r: 0 },
  { q: 1, r: -1 },
  { q: 0, r: -1 },
  { q: -1, r: 0 },
  { q: -1, r: 1 },
  { q: 0, r: 1 },
];

/** Unit corner offsets for a pointy-top hexagon (circumradius 1). */
export const CORNERS: readonly [number, number][] = Array.from({ length: 6 }, (_, i) => {
  const a = (Math.PI / 180) * (60 * i - 30);
  return [Math.cos(a), Math.sin(a)] as [number, number];
});

export const hexKey = (q: number, r: number) => `${q},${r}`;

export function toPixel(q: number, r: number, size = 1) {
  return { x: size * SQRT3 * (q + r / 2), y: size * 1.5 * r };
}

export function roundAxial(fq: number, fr: number): Axial {
  const fs = -fq - fr;
  let q = Math.round(fq);
  let r = Math.round(fr);
  const s = Math.round(fs);
  const dq = Math.abs(q - fq);
  const dr = Math.abs(r - fr);
  const ds = Math.abs(s - fs);
  if (dq > dr && dq > ds) q = -r - s;
  else if (dr > ds) r = -q - s;
  return { q: q === 0 ? 0 : q, r: r === 0 ? 0 : r };
}

export function fromPixel(x: number, y: number, size = 1): Axial {
  return roundAxial(((SQRT3 / 3) * x - y / 3) / size, ((2 / 3) * y) / size);
}

export function hexDistance(a: Axial, b: Axial) {
  return (Math.abs(a.q - b.q) + Math.abs(a.q + a.r - b.q - b.r) + Math.abs(a.r - b.r)) / 2;
}

export interface RingCell extends Axial {
  /** 0..5 side of the ring walk (= wedge sector), -1 for the centre. */
  side: number;
  index: number;
}

/** Cells of ring k, walked side by side starting at the bottom-left corner. */
export function ring(k: number): RingCell[] {
  if (k === 0) return [{ q: 0, r: 0, side: -1, index: 0 }];
  const out: RingCell[] = [];
  let q = DIRS[4].q * k;
  let r = DIRS[4].r * k;
  for (let side = 0; side < 6; side++) {
    for (let j = 0; j < k; j++) {
      out.push({ q, r, side, index: j });
      q += DIRS[side].q;
      r += DIRS[side].r;
    }
  }
  return out;
}

/** Trace a hexagon path (does not begin/close the path). */
export function hexPath(ctx: CanvasRenderingContext2D, cx: number, cy: number, radius: number) {
  ctx.moveTo(cx + CORNERS[0][0] * radius, cy + CORNERS[0][1] * radius);
  for (let i = 1; i < 6; i++) ctx.lineTo(cx + CORNERS[i][0] * radius, cy + CORNERS[i][1] * radius);
  ctx.closePath();
}
