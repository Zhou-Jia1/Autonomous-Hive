import { describe, expect, it } from 'vitest';
import { Agent, Task, ClientFrame, Command, HiveEvent, ServerFrame, type HiveEvent as HiveEventT } from '../../src/protocol/schema';
import { HiveSimulator } from '../../src/zh/sim/simulator';

function run(seed: number, seconds: number, dt = 0.05) {
  const sim = new HiveSimulator({ seed, startTime: 1_700_000_000_000 });
  const events: HiveEventT[] = [sim.snapshot()];
  sim.onEvent((e) => events.push(e));
  for (let t = 0; t < seconds; t += dt) sim.step(dt);
  return { sim, events };
}

describe('Hive Protocol schema', () => {
  it('preserves optional native task provenance without changing legacy parent semantics', () => {
    const source = { sourceKind: 'native_task', sourceTaskId: 'real-child', sourceRootTaskId: 'real-root',
      sourceParentTaskId: 'real-parent', sourceEngine: 'future-engine', sourceStatus: 'waiting_approval' };
    const agent = Agent.parse({ id: 'native-bee', name: 'Worker', caste: 'builder', state: 'blocked', load: 0,
      stats: { done: 0, failed: 0, tokens: 0 }, ...source, futureField: true });
    expect(agent).toMatchObject(source);
    const task = Task.parse({ id: 'real-child', parentId: 'real-root', title: 'Task', caste: 'builder', status: 'running',
      progress: 0, createdAt: 1, ...source });
    expect(task).toMatchObject({ ...source, parentId: 'real-root' });
    expect(Agent.safeParse({ ...agent, sourceTaskId: 'x'.repeat(65) }).success).toBe(false);
    expect(Agent.safeParse({ ...agent, sourceKind: 'invented' }).success).toBe(false);
    const state = HiveEvent.parse({ v: 1, seq: 2, ts: 3, type: 'agent.state', data: { id: agent.id, state: 'waiting', ...source } });
    expect(state.data).toMatchObject(source);
  });

  it('preserves bounded display-window counts on snapshots', () => {
    const sim = new HiveSimulator({ seed: 1 });
    const snapshot = sim.snapshot();
    const view = { taskTotal: 6000, taskShown: 5000, agentTotal: 2200, agentShown: 2000, complete: false };
    expect(HiveEvent.parse({ ...snapshot, data: { ...snapshot.data, view } }).data).toMatchObject({ view });
  });

  it('accepts a well-formed event and rejects malformed ones', () => {
    const ok = { v: 1, seq: 3, ts: 1, type: 'task.progress', data: { id: 't-1', progress: 0.5 } };
    expect(HiveEvent.safeParse(ok).success).toBe(true);
    expect(HiveEvent.safeParse({ ...ok, v: 2 }).success).toBe(false); // wrong version
    expect(HiveEvent.safeParse({ ...ok, data: { id: 't-1', progress: 1.5 } }).success).toBe(false); // out of range
    expect(HiveEvent.safeParse({ ...ok, type: 'task.exploded' }).success).toBe(false); // unknown type
    expect(HiveEvent.safeParse({ ...ok, data: { id: '', progress: 0.1 } }).success).toBe(false); // empty id
  });

  it('validates commands and client frames', () => {
    expect(Command.safeParse({ type: 'objective.submit', text: 'Audit the thing' }).success).toBe(true);
    expect(Command.safeParse({ type: 'objective.submit', text: '天气' }).success).toBe(true);
    expect(Command.safeParse({ type: 'objective.submit', text: '雨' }).success).toBe(true);
    expect(Command.safeParse({ type: 'objective.submit', text: '  ' }).success).toBe(false);
    expect(Command.safeParse({ type: 'agent.spawn', caste: 'wizard' }).success).toBe(false);
    expect(ClientFrame.safeParse({ v: 1, type: 'hello', data: { client: 'test', resumeFrom: 10 } }).success).toBe(true);
    expect(ClientFrame.safeParse({ v: 1, type: 'command', id: 'r1', data: { type: 'task.cancel', taskId: 't-1' } }).success).toBe(true);
  });

  it('distinguishes control frames from ordered events', () => {
    expect(ServerFrame.safeParse({ v: 1, type: 'pong', t: 5 }).success).toBe(true);
    expect(ServerFrame.safeParse({ v: 1, type: 'command.result', data: { requestId: 'r', ok: true } }).success).toBe(true);
  });
});

describe('HiveSimulator conformance', () => {
  const { sim, events } = run(11, 150);

  it('emits only schema-valid frames', () => {
    const bad = events.map((e) => [e, HiveEvent.safeParse(e)] as const).filter(([, r]) => !r.success);
    expect(bad.map(([e, r]) => `${e.type}: ${r.error?.issues[0]?.message}`)).toEqual([]);
  });

  it('numbers events with strictly increasing, gap-free seq', () => {
    for (let i = 2; i < events.length; i++) expect(events[i].seq).toBe(events[i - 1].seq + 1);
  });

  it('completes objectives end to end, including consensus', () => {
    const types = new Set(events.map((e) => e.type));
    for (const t of ['task.created', 'task.assigned', 'task.progress', 'task.completed', 'message.sent', 'consensus.opened', 'consensus.vote', 'consensus.closed', 'metrics.sample']) {
      expect(types.has(t as HiveEventT['type']), t).toBe(true);
    }
    const roots = events.filter((e) => e.type === 'task.created' && !e.data.task.parentId).map((e) => (e.type === 'task.created' ? e.data.task.id : ''));
    const doneRoots = events.filter((e) => e.type === 'task.completed' && roots.includes(e.data.id));
    expect(doneRoots.length).toBeGreaterThan(0);
  });

  it('marks its data as simulated', () => {
    expect(sim.snapshot().data.cluster.mode).toBe('simulated');
  });

  it('is deterministic for a given seed', () => {
    const a = run(5, 30).events.map((e) => JSON.stringify(e));
    const b = run(5, 30).events.map((e) => JSON.stringify(e));
    expect(a).toEqual(b);
    const c = run(6, 30).events.map((e) => JSON.stringify(e));
    expect(c).not.toEqual(a);
  });

  it('handles operator commands', () => {
    const s = new HiveSimulator({ seed: 3, autoObjectives: 0 });
    const spawned = s.handle({ type: 'agent.spawn', caste: 'scout' });
    expect(spawned.ok).toBe(true);
    expect(s.snapshot().data.agents.some((a) => a.id === spawned.ref)).toBe(true);
    expect(s.handle({ type: 'agent.pause', agentId: 'orc-01' }).ok).toBe(false);
    expect(s.handle({ type: 'agent.pause', agentId: spawned.ref! }).ok).toBe(true);
    expect(s.snapshot().data.agents.find((a) => a.id === spawned.ref)?.state).toBe('paused');
    expect(s.handle({ type: 'agent.resume', agentId: spawned.ref! }).ok).toBe(true);
    const obj = s.handle({ type: 'objective.submit', text: 'Write the quarterly summary' });
    expect(obj.ok).toBe(true);
    expect(s.handle({ type: 'task.cancel', taskId: obj.ref! }).ok).toBe(true);
    expect(s.snapshot().data.tasks.find((t) => t.id === obj.ref)?.status).toBe('cancelled');
    expect(s.handle({ type: 'agent.retire', agentId: 'nope' }).ok).toBe(false);
  });
});
