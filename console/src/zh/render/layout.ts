import type { Caste } from '../../protocol/schema';
import type { AgentView } from '../state/reducer';
import { hexKey, ring, toPixel } from '../../render/hex';

/**
 * Honeycomb placement. The orchestrator sits in the centre; every other
 * caste owns one or two wedge-shaped "districts" so roles read at a glance.
 *
 *   wedge 3 (top) ........ scouts
 *   wedge 2 (upper-right)  builders
 *   wedges 1, 0 (lower-right, bottom)  foragers
 *   wedge 5 (lower-left) . keepers
 *   wedge 4 (upper-left) . guards
 */
export const CASTE_WEDGES: Record<Caste, number[]> = {
  orchestrator: [],
  scout: [3],
  builder: [2],
  forager: [1, 0],
  keeper: [5],
  guard: [4],
};

export interface Slot {
  key: string;
  q: number;
  r: number;
  ring: number;
  wedge: number;
  x: number;
  y: number;
  agentId: string | null;
}

function ringsFor(count: number) {
  return count <= 1 ? 0 : Math.ceil((Math.sqrt(12 * count - 3) - 3) / 6);
}

// Protocol snapshots contain at most 2000 bees. Padding is visual spare space.
const MAX_RINGS = ringsFor(2000) + 2;
export const MAX_COMB_SLOTS = 1 + 3 * MAX_RINGS * (MAX_RINGS + 1);

export class CombLayout {
  readonly slots = new Map<string, Slot>();
  readonly agentSlot = new Map<string, Slot>();
  private wedges: Slot[][] = [[], [], [], [], [], []];
  private ordered: Slot[] = [];
  rings = 0;
  maxRing = 0;
  bounds = { minX: -2, maxX: 2, minY: -2, maxY: 2 };

  constructor() {
    this.ensureRings(4);
  }

  get all(): readonly Slot[] {
    return this.ordered;
  }

  private ensureRings(n: number) {
    n = Math.min(n, MAX_RINGS);
    for (let k = this.rings === 0 && !this.slots.size ? 0 : this.rings + 1; k <= n; k++) {
      for (const c of ring(k)) {
        const p = toPixel(c.q, c.r);
        const s: Slot = { key: hexKey(c.q, c.r), q: c.q, r: c.r, ring: k, wedge: c.side, x: p.x, y: p.y, agentId: null };
        this.slots.set(s.key, s);
        this.ordered.push(s);
        if (c.side >= 0) this.wedges[c.side].push(s);
      }
      this.rings = k;
    }
  }

  slotAt(q: number, r: number) {
    return this.slots.get(hexKey(q, r));
  }

  /** Diff against the current agent set. Returns which ids were added / removed. */
  sync(agents: Record<string, AgentView>, order: readonly string[]) {
    const added: string[] = [];
    const removed: { id: string; slot: Slot }[] = [];
    this.ensureRings(ringsFor(Math.min(2000, Object.keys(agents).length)));
    for (const [id, slot] of this.agentSlot) {
      if (!agents[id]) {
        slot.agentId = null;
        this.agentSlot.delete(id);
        removed.push({ id, slot });
      }
    }
    // orchestrators first so they claim the centre
    const ids = [...order].sort((a, b) => Number(agents[b]?.caste === 'orchestrator') - Number(agents[a]?.caste === 'orchestrator'));
    for (const id of ids) {
      const a = agents[id];
      if (!a || this.agentSlot.has(id)) continue;
      const slot = this.place(a);
      if (slot) {
        slot.agentId = id;
        this.agentSlot.set(id, slot);
        added.push(id);
      }
    }
    if (added.length || removed.length) this.measure();
    return { added, removed };
  }

  private place(a: AgentView): Slot | null {
    if (a.cell) {
      const hinted = this.slotAt(a.cell.q, a.cell.r);
      if (hinted && !hinted.agentId) return hinted;
    }
    const centre = this.slotAt(0, 0)!;
    if (a.caste === 'orchestrator' && !centre.agentId) return centre;
    const wedges = CASTE_WEDGES[a.caste];
    if (wedges.length) {
      for (let k = 1; k <= this.rings; k++) {
        for (const w of wedges) {
          for (const s of this.wedges[w]) {
            if (s.ring === k && !s.agentId) return s;
          }
        }
      }
    } else for (const s of this.ordered) if (!s.agentId && s.ring > 0) return s;
    // A visual district is a preference, not a separate per-role capacity cap.
    for (const s of this.ordered) if (!s.agentId) return s;
    return null;
  }

  private measure() {
    let maxRing = 0;
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const s of this.agentSlot.values()) {
      maxRing = Math.max(maxRing, s.ring);
      minX = Math.min(minX, s.x);
      maxX = Math.max(maxX, s.x);
      minY = Math.min(minY, s.y);
      maxY = Math.max(maxY, s.y);
    }
    if (!this.agentSlot.size) {
      minX = minY = -2;
      maxX = maxY = 2;
    }
    this.maxRing = maxRing;
    this.ensureRings(maxRing + 2);
    this.bounds = { minX: minX - 1.4, maxX: maxX + 1.4, minY: minY - 1.6, maxY: maxY + 1.6 };
  }

  /** Centroid of a caste's district (for "district" camera shots). */
  districtCentre(caste: Caste): { x: number; y: number } | null {
    let x = 0;
    let y = 0;
    let n = 0;
    for (const s of this.agentSlot.values()) {
      if (s.agentId && s.wedge >= 0 && CASTE_WEDGES[caste].includes(s.wedge)) {
        x += s.x;
        y += s.y;
        n++;
      }
    }
    return n ? { x: x / n, y: y / n } : null;
  }
}
