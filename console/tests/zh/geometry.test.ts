import { describe, expect, it } from 'vitest';
import { fromPixel, hexDistance, ring, toPixel } from '../../src/render/hex';
import { CASTE_WEDGES, CombLayout } from '../../src/zh/render/layout';
import type { AgentView } from '../../src/zh/state/reducer';
import { DEFAULTS, sanitizeSettings } from '../../src/zh/state/settings';
import { HiveEvent } from '../../src/protocol/schema';
import { initialHiveState, reduce } from '../../src/zh/state/reducer';

const agent = (id: string, caste: AgentView['caste']): AgentView => ({
  id,
  name: id,
  caste,
  state: 'idle',
  load: 0,
  stats: { done: 0, failed: 0, tokens: 0 },
  since: 0,
});

describe('hex math', () => {
  it('rings have 6k cells at distance k', () => {
    for (let k = 1; k <= 6; k++) {
      const cells = ring(k);
      expect(cells.length).toBe(6 * k);
      for (const c of cells) expect(hexDistance(c, { q: 0, r: 0 })).toBe(k);
    }
  });

  it('round-trips pixel <-> axial', () => {
    for (let q = -5; q <= 5; q++) {
      for (let r = -5; r <= 5; r++) {
        const p = toPixel(q, r);
        expect(fromPixel(p.x + 0.2, p.y - 0.2)).toEqual({ q, r });
      }
    }
  });
});

describe('comb layout', () => {
  it.each([500, 1000, 2000])('places all %s native task bees inside a bounded layout', count => {
    const agents = Object.fromEntries(Array.from({ length: count }, (_, index) => {
      const bee = { ...agent(`native-${index}`, 'builder'), sourceKind: 'native_task' as const, sourceTaskId: `task-${index}`, sourceStatus: 'queued' };
      return [bee.id, bee];
    }));
    const layout = new CombLayout(), order = Object.keys(agents);
    const result = layout.sync(agents, order);
    expect(result.added).toHaveLength(count);
    expect(layout.agentSlot.size).toBe(count);
    expect(new Set([...layout.agentSlot.values()].map(slot => slot.key)).size).toBe(count);
    expect(layout.rings).toBeLessThanOrEqual(28);
    expect(layout.all.length).toBeLessThanOrEqual(2437);
    for (const id of order) expect(layout.agentSlot.get(id)?.agentId).toBe(id);
  });

  it('appends capacity for 1000 bees without moving any of the original 500 slots', () => {
    const agents = Object.fromEntries(Array.from({ length: 500 }, (_, index) => [`bee-${index}`, agent(`bee-${index}`, 'builder')]));
    const layout = new CombLayout(); layout.sync(agents, Object.keys(agents));
    const original = new Map([...layout.agentSlot].map(([id, slot]) => [id, { slot, x: slot.x, y: slot.y, key: slot.key }]));
    const slots = [...layout.all];
    for (let index = 500; index < 1000; index++) agents[`bee-${index}`] = agent(`bee-${index}`, 'builder');
    const result = layout.sync(agents, Object.keys(agents));
    expect(result.added).toHaveLength(500); expect(layout.agentSlot.size).toBe(1000);
    slots.forEach((slot, index) => expect(layout.all[index]).toBe(slot));
    for (const [id, before] of original) {
      expect(layout.agentSlot.get(id)).toBe(before.slot);
      expect(layout.agentSlot.get(id)).toMatchObject({ x: before.x, y: before.y, key: before.key });
    }
  });

  it('has one real layout slot for every bee counted in a full protocol display window', () => {
    const agents = Array.from({ length: 1000 }, (_, index) => agent(`native-${index}`, 'builder'));
    const view = { agentTotal: 1000, agentShown: 1000, taskTotal: 0, taskShown: 0, complete: true };
    const frame = HiveEvent.parse({ v: 1, type: 'cluster.snapshot', seq: 1, ts: 1, data: {
      cluster: { id: 'native', name: 'native', mode: 'live', startedAt: 1 }, agents, tasks: [], view,
      metrics: { activeAgents: 0, totalAgents: 1000, tasksInFlight: 0, queueDepth: 0, throughputPerMin: 0, latencyP50Ms: 0, latencyP95Ms: 0, tokensPerSec: 0, errorRate: 0 },
    } });
    const state = reduce(initialHiveState(), frame), layout = new CombLayout();
    layout.sync(state.agents, state.agentOrder);
    expect(layout.agentSlot.size).toBe(state.view?.agentShown);
  });

  it('puts the orchestrator in the centre and castes in their districts', () => {
    const agents: Record<string, AgentView> = {};
    const order: string[] = [];
    const add = (a: AgentView) => ((agents[a.id] = a), order.push(a.id));
    for (let i = 0; i < 6; i++) add(agent(`sct-${i}`, 'scout'));
    add(agent('orc-01', 'orchestrator'));
    for (let i = 0; i < 12; i++) add(agent(`frg-${i}`, 'forager'));
    const layout = new CombLayout();
    const { added } = layout.sync(agents, order);
    expect(added.length).toBe(19);
    expect(layout.agentSlot.get('orc-01')).toMatchObject({ q: 0, r: 0 });
    for (let i = 0; i < 6; i++) expect(CASTE_WEDGES.scout).toContain(layout.agentSlot.get(`sct-${i}`)!.wedge);
    for (let i = 0; i < 12; i++) expect(CASTE_WEDGES.forager).toContain(layout.agentSlot.get(`frg-${i}`)!.wedge);
    // no two agents share a cell
    const keys = [...layout.agentSlot.values()].map((s) => s.key);
    expect(new Set(keys).size).toBe(keys.length);
  });

  it('frees cells when agents leave and reuses them', () => {
    const layout = new CombLayout();
    const agents: Record<string, AgentView> = { a: agent('a', 'guard'), b: agent('b', 'guard') };
    layout.sync(agents, ['a', 'b']);
    const cellA = layout.agentSlot.get('a')!.key;
    delete agents.a;
    const { removed } = layout.sync(agents, ['b']);
    expect(removed.map((r) => r.id)).toEqual(['a']);
    agents.c = agent('c', 'guard');
    layout.sync(agents, ['b', 'c']);
    expect(layout.agentSlot.get('c')!.key).toBe(cellA);
  });
});

describe('settings import', () => {
  it('clamps numbers, rejects wrong types and unknown keys', () => {
    const s = sanitizeSettings({ cellGlow: 99, theme: 'neon', director: 'yes', motes: -5, labels: 'always', evil: '<script>' });
    expect(s.cellGlow).toBe(2);
    expect(s.theme).toBe(DEFAULTS.theme);
    expect(s.director).toBe(DEFAULTS.director);
    expect(s.motes).toBe(0);
    expect(s.labels).toBe('always');
    expect('evil' in s).toBe(false);
  });
});
