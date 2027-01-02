import { describe, expect, it } from 'vitest';
import { Agent, HiveEvent } from '../../src/protocol/schema';
import { initialHiveState, reduce } from '../../src/zh/state/reducer';

const agent = { id: 'private-agent', name: 'PRIVATE-OBJECTIVE-TITLE', caste: 'builder' as const, state: 'acting' as const,
  model: 'PRIVATE-MODEL', taskId: 'PRIVATE-TASK', load: .8, stats: { done: 37, failed: 12, tokens: 198765 } };

describe('current protected agent projection', () => {
  it('preserves the explicit restricted marker in both snapshot and incremental protocol payloads', () => {
    expect(Agent.parse({ ...agent, projection_restricted: true }).projection_restricted).toBe(true);
    const event = HiveEvent.parse({ v: 1, seq: 2, ts: 1002, type: 'agent.state', data: { id: agent.id, state: 'offline', projection_restricted: true } });
    expect(event.type === 'agent.state' && event.data.projection_restricted).toBe(true);
  });
  it('withdraws old inspector values even when a restricted incremental frame omits their fields', () => {
    const joined = HiveEvent.parse({ v: 1, seq: 1, ts: 1001, type: 'agent.joined', data: { agent } });
    const before = reduce(initialHiveState(), joined);
    before.agents[agent.id].detail = 'PRIVATE-EXECUTION-DETAIL';
    const restricted = HiveEvent.parse({ v: 1, seq: 2, ts: 1002, type: 'agent.state', data: { id: agent.id, state: 'offline', projection_restricted: true } });
    const after = reduce(before, restricted).agents[agent.id];
    expect(after.taskId).toBeNull(); expect(after.model).toBeUndefined(); expect(after.detail).toBeUndefined();
    expect(after.stats).toEqual({ done: 0, failed: 0, tokens: 0 });
    expect(JSON.stringify(after)).not.toContain('PRIVATE-');
    expect(before.agents[agent.id].model).toBe('PRIVATE-MODEL');
  });
});
