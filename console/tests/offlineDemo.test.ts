import { afterEach, describe, expect, it, vi } from 'vitest';
import { MockTransport } from '../src/transport/MockTransport';
import { HiveSimulator } from '../src/sim/simulator';
import { initialHiveState, reduceAll } from '../src/state/reducer';
import type { HiveEvent } from '../src/protocol/schema';

afterEach(() => {vi.useRealTimers(); vi.unstubAllGlobals()});

describe('offline preview', () => {
  it('opens in a simulated review with replayable history, no API and no future events', () => {
    const now=1_800_000_000_000;
    vi.useFakeTimers();
    vi.stubGlobal('document', {hidden:false,addEventListener:vi.fn(),removeEventListener:vi.fn()});
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);
    const transport=new MockTransport({seed:27,startTime:now,autoObjectives:3,replayOpening:true});
    const events: HiveEvent[]=[];
    transport.onEvent(event=>events.push(event));
    transport.setPaused(true);
    try {
      transport.connect();
      const start=reduceAll(initialHiveState(),events);
      expect(transport.info.api).toBeUndefined();
      expect(events[0].type).toBe('cluster.snapshot');
      expect(events.every(e=>e.ts<=now)).toBe(true);
      expect(Object.values(start.agents).some(a=>a.caste==='guard' && a.taskId)).toBe(true);
      const count=events.length;
      vi.advanceTimersByTime(2000);
      expect(events.length).toBe(count);
      transport.setPaused(false);
      vi.advanceTimersByTime(35000);
      expect(events.some(e=>e.type==='consensus.vote')).toBe(true);
      expect(events.some(e=>e.type==='consensus.closed')).toBe(true);
      expect(fetchSpy).not.toHaveBeenCalled();
      const seen=events.length;
      transport.disconnect();
      transport.connect();
      expect(events.length).toBe(seen+1);
    } finally { transport.disconnect() }
    expect(vi.getTimerCount()).toBe(0);
  });
  it('splits a typed example, assigns reviewers and reaches a vote through local events', () => {
    const sim = new HiveSimulator({seed:27,autoObjectives:0,startTime:1_800_000_000_000});
    const events: HiveEvent[]=[];
    sim.onEvent(e=>events.push(e));
    const title='Compare two fictional delivery routes';
    const goal=sim.handle({type:'objective.submit',text:title,priority:'high'});
    expect(goal.ok).toBe(true);
    expect(goal.ref).toBeTruthy();
    for(let i=0;i<2400;i++)sim.step(0.05);
    const state=sim.snapshot().data;
    expect(state.cluster.mode).toBe('simulated');
    expect(state.tasks.find(t=>t.id===goal.ref)?.title).toBe(title);
    const stages=state.tasks.filter(t=>t.parentId===goal.ref);
    expect(new Set(stages.map(t=>t.phase)).size).toBeGreaterThanOrEqual(5);
    expect(stages.some(t=>t.caste==='guard' && t.assignee)).toBe(true);
    expect(events.some(e=>e.type==='consensus.opened' && e.data.taskId===goal.ref)).toBe(true);
    expect(events.some(e=>e.type==='consensus.closed')).toBe(true);
  });
});
