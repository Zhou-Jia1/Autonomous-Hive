import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import type { HiveEvent } from '../src/protocol/schema';
import { WebSocketTransport } from '../src/transport/WebSocketTransport';
import { startMockServer } from '../server/mock-server';

import { once } from 'node:events';
let server: ReturnType<typeof startMockServer>;

beforeAll(async () => {
  server = startMockServer({ port: 0, speed: 4, seed: 9, token: 'demo-token' });
  await server.ready;
});
afterAll(async () => {
  await server.close();
});

const waitFor = async (cond: () => boolean, ms = 5000) => {
  const t0 = Date.now();
  while (!cond()) {
    if (Date.now() - t0 > ms) throw new Error('timed out');
    await new Promise((r) => setTimeout(r, 20));
  }
};

describe('WebSocketTransport ↔ reference server', () => {
  it('handshakes, receives a snapshot, streams ordered events and runs commands', async () => {
    const t = new WebSocketTransport({ url: server.url, getToken: () => 'demo-token' });
    const events: HiveEvent[] = [];
    const statuses: string[] = [];
    t.onEvent((e) => events.push(e));
    t.onStatus((s) => statuses.push(s));
    t.connect();

    await waitFor(() => events.some((e) => e.type === 'cluster.snapshot'));
    expect(events[0].type).toBe('cluster.snapshot');
    expect(statuses).toContain('open');

    await waitFor(() => events.length > 20);
    for (let i = 2; i < events.length; i++) expect(events[i].seq).toBe(events[i - 1].seq + 1);

    const res = await t.send({ type: 'agent.spawn', caste: 'keeper' });
    expect(res.ok).toBe(true);
    await waitFor(() => events.some((e) => e.type === 'agent.joined' && e.data.agent.id === res.ref));

    const bad = await t.send({ type: 'agent.pause', agentId: 'orc-01' });
    expect(bad.ok).toBe(false);
    expect(bad.error).toMatch(/orchestrator/i);

    t.disconnect();
  });

  it('refuses a client without the token', async () => {
    const t = new WebSocketTransport({ url: server.url });
    const statuses: { s: string; d?: string }[] = [];
    t.onStatus((s, d) => statuses.push({ s, d }));
    t.connect();
    await waitFor(() => statuses.some((x) => x.s === 'error' && /token/i.test(x.d ?? '')));
    t.disconnect();
  });

  it('stops retrying after an unauthorized close and recovers with reconnect()', async () => {
    let token = 'wrong-token';
    const t = new WebSocketTransport({ url: server.url, getToken: () => token });
    const events: HiveEvent[] = [];
    const statuses: string[] = [];
    t.onEvent((e) => events.push(e));
    t.onStatus((s) => statuses.push(s));
    t.connect();
    await waitFor(() => t.lastErrorCode === 'unauthorized' && statuses.at(-1) === 'error');
    const settled = statuses.length;
    await new Promise((r) => setTimeout(r, 1200));
    expect(statuses.slice(settled)).not.toContain('reconnecting'); // no retry loop against a sign-in wall

    token = 'demo-token';
    t.reconnect();
    await waitFor(() => events.some((e) => e.type === 'cluster.snapshot'));
    expect(t.lastErrorCode).toBeNull();
    t.disconnect();
  });

  it('skips unknown event types without breaking ordering (forward compatibility)', async () => {
    const { WebSocketServer } = await import('ws');
    const wss = new WebSocketServer({ host: '127.0.0.1', port: 0 });
    await once(wss, 'listening');
    const address = wss.address();
    if (typeof address !== 'object' || !address) throw new Error('No test port');
    wss.on('connection', (ws) => {
      ws.on('message', () => {
        const snap = server.sim.snapshot();
        ws.send(JSON.stringify({ ...snap, seq: 10 }));
        ws.send(JSON.stringify({ v: 1, seq: 11, ts: 1, type: 'agent.dreamed', data: { id: 'x' } }));
        ws.send(JSON.stringify({ v: 1, seq: 12, ts: 2, type: 'log', data: { level: 'info', text: 'still here' } }));
      });
    });
    const t = new WebSocketTransport({ url: `ws://127.0.0.1:${address.port}` });
    const events: HiveEvent[] = [];
    t.onEvent((e) => events.push(e));
    t.connect();
    await waitFor(() => events.some((e) => e.type === 'log'));
    expect(events.map((e) => e.seq)).toEqual([10, 12]);
    t.disconnect();
    await new Promise<void>((r) => wss.close(() => r()));
  });

  it('never sends the token to an untrusted host', async () => {
    let asked = false;
    const t = new WebSocketTransport({
      url: server.url.replace('localhost', '127.0.0.1'),
      trustedHosts: ['example.internal'],
      getToken: () => {
        asked = true;
        return 'demo-token';
      },
    });
    const statuses: string[] = [];
    t.onStatus((s) => statuses.push(s));
    t.connect();
    await waitFor(() => statuses.includes('error'));
    expect(asked).toBe(false);
    t.disconnect();
  });
});
