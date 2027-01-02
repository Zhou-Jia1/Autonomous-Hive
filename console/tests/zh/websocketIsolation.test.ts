import { afterEach, describe, expect, it, vi } from 'vitest';
import { WebSocketTransport } from '../../src/zh/transport/WebSocketTransport';
import type { HiveEvent } from '../../src/protocol/schema';

class Socket {
  static readonly OPEN = 1; static instances: Socket[] = [];
  readyState = 0; sent: string[] = [];
  onopen: (() => void) | null = null; onmessage: ((event: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null; onclose: ((event: { code: number }) => void) | null = null;
  constructor(_url: string) { Socket.instances.push(this); }
  open() { this.readyState = Socket.OPEN; this.onopen?.(); }
  send(data: string) { this.sent.push(data); }
  message(data: unknown) { this.onmessage?.({ data: JSON.stringify(data) }); }
  close() { this.readyState = 3; this.onclose?.({ code: 1000 }); }
}
const snapshot = (name: string, seq = 1) => ({ v: 1, type: 'cluster.snapshot', seq, ts: 1, data: {
  cluster: { id: name, name, mode: 'live', startedAt: 1 }, agents: [], tasks: [],
  metrics: { activeAgents: 0, totalAgents: 0, tasksInFlight: 0, queueDepth: 0, throughputPerMin: 0, latencyP50Ms: 0, latencyP95Ms: 0, tokensPerSec: 0, errorRate: 0 },
} });
const transports: WebSocketTransport[] = [];
function begin() {
  vi.useFakeTimers(); Socket.instances = []; vi.stubGlobal('WebSocket', Socket);
  const transport = new WebSocketTransport({ url: 'ws://localhost/hive', api: '' }); transports.push(transport);
  const events: HiveEvent[] = [], statuses: string[] = [];
  transport.onEvent(event => events.push(event)); transport.onStatus(status => statuses.push(status)); transport.connect(); Socket.instances[0].open();
  return { transport, events, statuses, old: Socket.instances[0] };
}
afterEach(() => { transports.splice(0).forEach(transport => transport.disconnect()); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('superseded socket isolation', () => {
  it('rejects old socket snapshots, errors and close events after reconnect', () => {
    const { transport, events, statuses, old } = begin(); transport.reconnect(); const current = Socket.instances[1]; current.open();
    old.message(snapshot('PRIVATE-OLD-ACCOUNT', 100)); old.onerror?.(); old.onclose?.({ code: 4401 });
    expect(events).toEqual([]); expect(statuses.at(-1)).toBe('connecting'); expect(transport.lastErrorCode).toBeNull();
    current.message(snapshot('current-account')); expect(events).toHaveLength(1);
    expect(statuses.at(-1)).toBe('open');
    expect(events[0].type === 'cluster.snapshot' && events[0].data.cluster.name).toBe('current-account');
  });

  it('cannot complete a new socket command from an old socket receipt', async () => {
    const { transport, old } = begin(); transport.reconnect(); const current = Socket.instances[1]; current.open();
    current.message(snapshot('current-account'));
    const pending = transport.send({ type: 'agent.spawn', caste: 'builder' }), received = vi.fn(); void pending.then(received);
    const command = JSON.parse(current.sent.at(-1)!);
    old.message({ v: 1, type: 'command.result', data: { requestId: command.id, ok: true, ref: 'PRIVATE-OLD-RECEIPT' } });
    await Promise.resolve(); expect(received).not.toHaveBeenCalled();
    current.message({ v: 1, type: 'command.result', data: { requestId: command.id, ok: true, ref: 'current' } });
    expect(await pending).toMatchObject({ ref: 'current' });
  });

  it('rejects every late socket message after disconnect', () => {
    const { transport, events, old } = begin(); transport.disconnect(); old.message(snapshot('PRIVATE-LATE-SNAPSHOT'));
    expect(events).toEqual([]);
  });

  it('cannot be kept online by heartbeats without receiving a baseline', async () => {
    const { transport, statuses, old } = begin();
    transport.connect(); expect(Socket.instances).toHaveLength(1);
    expect(statuses).not.toContain('open');
    expect((await transport.send({ type: 'agent.spawn', caste: 'builder' })).ok).toBe(false);
    for (let n = 1; n <= 3; n++) {
      vi.advanceTimersByTime(10_000);
      old.message({ v: 1, type: 'pong', t: 10 * n });
    }
    vi.advanceTimersByTime(6_000);
    expect(Socket.instances).toHaveLength(2);
    expect(statuses).not.toContain('open');
    Socket.instances[1].open(); Socket.instances[1].message(snapshot('fresh'));
    expect(statuses.at(-1)).toBe('open');
  });

  it.each([2, 4])('requests one snapshot for damaged seq %i and does not resume a broken cursor', seq => {
    const { statuses, old, events } = begin(); old.message(snapshot('start'));
    old.message({ v: 1, type: 'task.created', seq, ts: 1, data: {} });
    old.message({ v: 1, type: 'log', seq: 5, ts: 1, data: { level: 'info', text: 'skip' } });
    expect(old.sent.filter(raw => JSON.parse(raw).type === 'resync')).toHaveLength(1);
    expect(statuses.at(-1)).not.toBe('open'); expect(events).toHaveLength(1);
    old.close(); vi.advanceTimersByTime(1_000);
    const next = Socket.instances[1]; next.open();
    expect(JSON.parse(next.sent[0]).data).not.toHaveProperty('resumeFrom');
    next.message(snapshot('fresh', 6)); expect(events.at(-1)?.seq).toBe(6);
    expect(statuses.at(-1)).toBe('open');
  });

  it('settles in-flight commands on unexpected close and never replays them', async () => {
    const { transport, old } = begin(); old.message(snapshot('start'));
    const outcome = transport.send({ type: 'agent.spawn', caste: 'builder' });
    old.close();
    expect(await outcome).toMatchObject({ ok: false, error: expect.stringContaining('核对') });
    vi.advanceTimersByTime(1_000);
    const next = Socket.instances[1]; next.open();
    expect(JSON.parse(next.sent[0]).data.resumeFrom).toBe(1);
    expect(next.sent).toHaveLength(1);
  });
});
