import { describe, expect, it } from 'vitest';
import type { HiveEvent } from '../src/protocol/schema';
import { FEED_LIMIT, initialHiveState, objectiveView, reduce, reduceAll } from '../src/state/reducer';
import { HiveSimulator } from '../src/sim/simulator';

const ev = (seq: number, type: string, data: unknown): HiveEvent => ({ v: 1, seq, ts: 1000 + seq, type, data }) as HiveEvent;

const snapshot = ev(1, 'cluster.snapshot', {
  cluster: { id: 'c1', name: 'test', mode: 'simulated', startedAt: 0 },
  agents: [
    { id: 'orc-01', name: 'Orchestrator', caste: 'orchestrator', state: 'idle', load: 0, stats: { done: 0, failed: 0, tokens: 0 } },
    { id: 'sct-01', name: 'Scout 01', caste: 'scout', state: 'idle', load: 0, stats: { done: 0, failed: 0, tokens: 0 } },
  ],
  tasks: [],
  metrics: {
    activeAgents: 0,
    totalAgents: 2,
    tasksInFlight: 0,
    queueDepth: 0,
    throughputPerMin: 0,
    latencyP50Ms: 0,
    latencyP95Ms: 0,
    tokensPerSec: 0,
    errorRate: 0,
  },
});

describe('reducer', () => {
  it('treats agent.joined replacements as updates without duplicate joins or resetting unchanged state duration', () => {
    let s = reduce(initialHiveState(), snapshot);
    const before = s.agents['sct-01'];
    s = reduce(s, ev(2, 'agent.joined', { agent: { ...before, sourceKind: 'native_task', sourceStatus: 'queued', sourceTaskId: 'real-task' } }));
    expect(s.agentOrder.filter(id => id === before.id)).toHaveLength(1);
    expect(s.feed).toHaveLength(1);
    expect(s.agents[before.id].since).toBe(before.since);
    s = reduce(s, ev(3, 'agent.joined', { agent: { ...s.agents[before.id], state: 'acting', sourceStatus: 'running' } }));
    expect(s.agents[before.id].since).toBe(1003);
    expect(s.feed).toHaveLength(1);
  });

  it('updates complete display counts for live additions, replacements and departures', () => {
    const view = { taskTotal: 0, taskShown: 0, agentTotal: 2, agentShown: 2, complete: true };
    let s = reduce(initialHiveState(), ev(1, 'cluster.snapshot', { ...(snapshot.type === 'cluster.snapshot' ? snapshot.data : {}), view }));
    const task = { id: 'n', title: 'Native', caste: 'builder', status: 'running', progress: 0, createdAt: 1, sourceKind: 'native_task' };
    s = reduce(s, ev(2, 'task.created', { task }));
    s = reduce(s, ev(3, 'task.created', { task: { ...task, progress: .5 } }));
    expect(s.view).toMatchObject({ taskTotal: 1, taskShown: 1 });
    const agent = { ...s.agents['sct-01'], id: 'native' };
    s = reduce(s, ev(4, 'agent.joined', { agent }));
    s = reduce(s, ev(5, 'agent.joined', { agent }));
    expect(s.view).toMatchObject({ agentTotal: 3, agentShown: 3 });
    s = reduce(s, ev(6, 'agent.left', { id: 'native' }));
    expect(s.view).toMatchObject({ agentTotal: 2, agentShown: 2 });
  });

  it('moves upserted tasks between roots and parents without stale indexes or duplicates', () => {
    const task = { id: 'native-task', title: 'Native', caste: 'builder', status: 'running', progress: 0, createdAt: 1,
      sourceKind: 'native_task', sourceTaskId: 'native-task', sourceRootTaskId: 'root-1', sourceParentTaskId: 'parent-1' };
    let s = reduceAll(initialHiveState(), [snapshot, ev(2, 'task.created', { task })]);
    expect(s.objectiveOrder).toContain(task.id);
    s = reduce(s, ev(3, 'task.created', { task: { ...task, parentId: 'root-1' } }));
    expect(s.objectiveOrder).not.toContain(task.id);
    expect(s.children['root-1']).toEqual([task.id]);
    s = reduce(s, ev(4, 'task.created', { task: { ...task, parentId: 'root-2', sourceParentTaskId: 'parent-2' } }));
    expect(s.children['root-1'] ?? []).not.toContain(task.id);
    expect(s.children['root-2']).toEqual([task.id]);
    s = reduce(s, ev(5, 'task.created', { task: { ...task, parentId: null } }));
    expect(s.children['root-2'] ?? []).not.toContain(task.id);
    expect(s.objectiveOrder.filter(id => id === task.id)).toHaveLength(1);
    expect(s.tasks[task.id]).toMatchObject({ sourceParentTaskId: 'parent-1' });
  });

  it('retains completed native objectives beyond the legacy demo history limit', () => {
    let s = reduce(initialHiveState(), snapshot);
    for (let index = 0; index < 30; index++) s = reduce(s, ev(index + 2, 'task.created', { task: {
      id: `native-${index}`, title: 'Finished native task', caste: 'builder', status: 'done', progress: 1, createdAt: index,
      sourceKind: 'native_task', sourceTaskId: `native-${index}`,
    } }));
    expect(s.objectiveOrder).toHaveLength(30);
    expect(Object.keys(s.tasks)).toHaveLength(30);
  });

  it('withdraws all private native provenance when projection becomes restricted', () => {
    let s = reduce(initialHiveState(), ev(1, 'agent.joined', { agent: { id: 'native-bee', name: 'Private', caste: 'builder',
      state: 'acting', load: 1, stats: { done: 0, failed: 0, tokens: 0 }, sourceKind: 'native_task', sourceTaskId: 'PRIVATE-id',
      sourceRootTaskId: 'PRIVATE-root', sourceParentTaskId: 'PRIVATE-parent', sourceEngine: 'coding', sourceStatus: 'PRIVATE-status' } }));
    s = reduce(s, ev(2, 'agent.state', { id: 'native-bee', state: 'offline', projection_restricted: true }));
    expect(JSON.stringify(s.agents['native-bee'])).not.toContain('PRIVATE');
    expect(s.agents['native-bee']).not.toHaveProperty('sourceTaskId', 'PRIVATE-id');
  });

  it('replaces native display windows and removes previous tasks and bees on snapshot', () => {
    const view = { taskTotal: 4000, taskShown: 0, agentTotal: 100, agentShown: 0, complete: false };
    let s = reduceAll(initialHiveState(), [snapshot, ev(2, 'task.created', { task: { id: 'gone', title: 'Old', caste: 'builder',
      status: 'done', progress: 1, createdAt: 1, sourceKind: 'native_task' } })]);
    s = reduce(s, ev(3, 'cluster.snapshot', { ...(snapshot.type === 'cluster.snapshot' ? snapshot.data : {}), agents: [], tasks: [], view }));
    expect(s.agents).toEqual({}); expect(s.tasks).toEqual({}); expect(s.children).toEqual({}); expect(s.objectiveOrder).toEqual([]);
    expect(s).toMatchObject({ view });
  });

  it('applies a snapshot', () => {
    const s = reduce(initialHiveState(), snapshot);
    expect(s.agentOrder).toEqual(['orc-01', 'sct-01']);
    expect(s.lastSeq).toBe(1);
    expect(s.cluster?.mode).toBe('simulated');
  });

  it('shows an unclaimed colony objective as queued and follows reported lifecycle changes without children', () => {
    const root = { id: 'o-1', title: 'Check tools', caste: 'orchestrator', status: 'queued', sourceKind: 'colony',
      sourceStatus: 'queued', progress: 0, createdAt: 1 };
    let state = reduceAll(initialHiveState(), [snapshot, ev(2, 'task.created', {task: root})]);
    expect(objectiveView(state, root.id)).toMatchObject({ stage: 'queued', subtasks: [], done: 0, total: 0 });
    state = reduce(state, ev(3, 'task.progress', { id: root.id, progress: 0 }));
    expect(objectiveView(state, root.id)?.stage).toBe('running');
    state = reduce(state, ev(4, 'task.created', { task: { ...root, status: 'running', sourceStatus: 'paused' } }));
    expect(objectiveView(state, root.id)?.stage).toBe('paused');
    state = reduce(state, ev(5, 'task.created', { task: { ...root, status: 'failed', sourceStatus: 'blocked' } }));
    expect(objectiveView(state, root.id)?.stage).toBe('blocked');
    state = reduce(state, ev(6, 'task.created', { task: root }));
    expect(objectiveView(state, root.id)?.stage).toBe('queued');
    expect(state.objectiveOrder).toEqual([root.id]);
  });

  it('tracks a task lifecycle and credits the assignee', () => {
    const s = reduceAll(initialHiveState(), [
      snapshot,
      ev(2, 'task.created', { task: { id: 'o-1', title: 'Root', caste: 'orchestrator', status: 'running', progress: 0, createdAt: 1 } }),
      ev(3, 'task.created', { task: { id: 't-1', parentId: 'o-1', title: 'Look around', caste: 'scout', status: 'queued', progress: 0, phase: 0, createdAt: 1 } }),
      ev(4, 'task.assigned', { id: 't-1', agentId: 'sct-01' }),
      ev(5, 'task.progress', { id: 't-1', progress: 0.4 }),
    ]);
    expect(s.tasks['t-1'].status).toBe('running');
    expect(s.children['o-1']).toEqual(['t-1']);
    expect(s.objectiveOrder).toEqual(['o-1']);
    const done = reduce(s, ev(6, 'task.completed', { id: 't-1', durationMs: 1200, tokens: 300 }));
    expect(done.tasks['t-1'].status).toBe('done');
    expect(done.agents['sct-01'].stats).toEqual({ done: 1, failed: 0, tokens: 300 });
    expect(done.totals.completed).toBe(1);
    const view = objectiveView(done, 'o-1')!;
    expect(view.done).toBe(1);
    expect(view.total).toBe(1);
    expect(view.phases[0]).toMatchObject({ caste: 'scout', done: 1, total: 1 });
  });

  it('ignores duplicate / replayed events', () => {
    const s = reduceAll(initialHiveState(), [snapshot, ev(2, 'agent.state', { id: 'sct-01', state: 'acting', load: 0.9 })]);
    const again = reduce(s, ev(2, 'agent.state', { id: 'sct-01', state: 'idle', load: 0 }));
    expect(again).toBe(s);
    expect(again.agents['sct-01'].state).toBe('acting');
  });

  it('removes agents and keeps the feed bounded', () => {
    let s = reduce(initialHiveState(), snapshot);
    s = reduce(s, ev(2, 'agent.left', { id: 'sct-01', reason: 'test' }));
    expect(s.agents['sct-01']).toBeUndefined();
    expect(s.agentOrder).toEqual(['orc-01']);
    for (let i = 0; i < FEED_LIMIT + 50; i++) s = reduce(s, ev(3 + i, 'log', { level: 'info', text: `line ${i}` }));
    expect(s.feed.length).toBe(FEED_LIMIT);
    expect(s.feed[s.feed.length - 1].text).toBe(`line ${FEED_LIMIT + 49}`);
  });

  it('stays consistent with the simulator over a long run', () => {
    const sim = new HiveSimulator({ seed: 21, startTime: 0 });
    const events: HiveEvent[] = [sim.snapshot()];
    sim.onEvent((e) => events.push(e));
    for (let t = 0; t < 200; t += 0.05) sim.step(0.05);
    const state = reduceAll(initialHiveState(), events);
    const truth = sim.snapshot().data;
    expect(Object.keys(state.agents).sort()).toEqual(truth.agents.map((a) => a.id).sort());
    for (const a of truth.agents) {
      expect(state.agents[a.id].state, a.id).toBe(a.state);
      expect(state.agents[a.id].stats.done, a.id).toBe(a.stats.done);
      expect(state.agents[a.id].stats.failed, a.id).toBe(a.stats.failed);
      expect(state.agents[a.id].stats.tokens, a.id).toBe(a.stats.tokens);
    }
    let compared = 0;
    for (const t of truth.tasks) {
      if (!state.tasks[t.id]) continue;
      compared++;
      expect(state.tasks[t.id].status, t.id).toBe(t.status);
      expect(state.tasks[t.id].assignee ?? null, t.id).toBe(t.assignee ?? null);
    }
    expect(compared).toBeGreaterThan(20);
    expect(state.lastSeq).toBe(sim.lastSeq);
  });
});

it('does not show zero participants as a denominator for open reviews', () => {
  const start = reduce(initialHiveState(), snapshot);
  const open = (participants: string[]) => reduce(start, ev(2, 'consensus.opened', {
    id: 'review-1', topic: 'candidate', quorum: 2, participants,
  })).feed.find(item => item.kind === 'consensus')?.text;
  expect(open([])).toContain('quorum 2');
  expect(open([])).not.toContain('2/0');
  expect(open(['a', 'b', 'c'])).toContain('3 participants');
});
