import { afterEach, describe, expect, it, vi } from 'vitest';
import * as narration from '../../src/zh/ui/Narration';
import { useAccount } from '../../src/zh/state/account';
import { useHive, useUi } from '../../src/zh/state/stores';
import { initialHiveState } from '../../src/zh/state/reducer';
import { Emitter, type HiveTransport } from '../../src/transport/types';
import type { HiveEvent } from '../../src/protocol/schema';
import { HiveHub } from '../../src/zh/state/hub';
import { watchPrivateViewReset } from '../../src/zh/state/viewBoundary';

type Caption = { text: string; id: number };
type Watch = (hub: Pick<HiveHub, 'subscribe'>, publish: (caption: Caption | null) => void) => () => void;
const event = (seq: number, type: string, data: unknown): HiveEvent => ({ v: 1, seq, ts: seq, type, data } as HiveEvent);
const joined = (seq: number, name: string) => event(seq, 'agent.joined', { agent: { id: `bee-${seq}`, name, caste: 'builder', state: 'idle', load: 0, stats: { done: 0, failed: 0, tokens: 0 } } });
const snapshot = event(10, 'cluster.snapshot', { cluster: { id: 'same-tenant', name: 'Current', mode: 'live', startedAt: 1 }, agents: [], tasks: [],
  metrics: { activeAgents: 0, totalAgents: 0, tasksInFlight: 0, queueDepth: 0, throughputPerMin: 0, latencyP50Ms: 0, latencyP95Ms: 0, tokensPerSec: 0, errorRate: 0 } });
const user = (id: string) => ({ tenant_id: 'same-tenant', user_id: id, name: id, email: '', role: 'member' });
const stops: (() => void)[] = [];
function begin() {
  vi.useFakeTimers(); useAccount.getState().setUser(user('a'));
  useHive.getState().setInfo({ kind: 'websocket', api: '', label: 'test', canPause: false, canSetSpeed: false, canSetWorkload: false });
  const events = new Emitter<[HiveEvent]>(), hub = { subscribe: events.on.bind(events) };
  const publish = vi.fn<(caption: Caption | null) => void>();
  const watch = (narration as unknown as { watchCaptions?: Watch }).watchCaptions;
  expect(watch, 'captions must expose an invalidatable event queue').toBeTypeOf('function');
  const stop = watch!(hub, publish); stops.push(stop);
  return { events, hub, publish, stop };
}
afterEach(() => { stops.splice(0).forEach(stop => stop()); useAccount.getState().setUser(null); useHive.setState({ hive: initialHiveState() });
  vi.useRealTimers(); vi.restoreAllMocks(); });

describe('narration and local text buffer isolation', () => {
  it.each(['agent.left', 'restricted agent.state'])('cannot repaint private Deck data between %s invalidation and the normal 80ms batch', async type => {
    vi.useFakeTimers(); useAccount.getState().setUser(user('a'));
    const events = new Emitter<[HiveEvent]>();
    const transport: HiveTransport = {
      info: { kind: 'websocket', api: '', label: 'test', canPause: false, canSetSpeed: false, canSetWorkload: false },
      connect() {}, disconnect() {}, onEvent: events.on.bind(events), onStatus: () => () => {},
      send: async () => ({ requestId: 'unused', ok: true }),
    };
    const hub = new HiveHub(transport); stops.push(() => hub.stop()); hub.start();
    const agent = joined(1, 'PRIVATE-DECK-AGENT').data as { agent: unknown };
    if (snapshot.type !== 'cluster.snapshot') throw new Error('fixture');
    events.emit({ ...snapshot, data: { ...snapshot.data, agents: [agent.agent as typeof snapshot.data.agents[number]] } });

    // Exercise the actual hub + shared Deck invalidation with a canvas transcript.
    // As in Deck.useCanvas, every timer draw reads the current store and rebuilds
    // its hit-test geometry; a draw in the 80ms window must not see old labels.
    const canvas = { pixels: '', clearRect() { this.pixels = ''; }, fillText(text: string) { this.pixels += text; } };
    let geometry: { id: string; name: string }[] = [], tip: string | null = 'PRIVATE-DECK-AGENT';
    const paint = () => {
      canvas.clearRect();
      const hive = useHive.getState().hive;
      geometry = hive.agentOrder.map(id => hive.agents[id]).filter(Boolean).map(agent => ({ id: agent.id, name: agent.name }));
      for (const cell of geometry) canvas.fillText(cell.name);
    };
    paint(); expect(canvas.pixels).toContain('PRIVATE-DECK-AGENT');
    const off = watchPrivateViewReset(hub, () => { canvas.clearRect(); geometry = []; tip = null; }); stops.push(off);
    const timer = setInterval(paint, 10); stops.push(() => clearInterval(timer));
    events.emit(event(11, 'agent.state', { id: 'bee-1', state: 'acting', detail: 'PRIVATE-OLD-DETAIL' }));
    events.emit(type === 'agent.left' ? event(12, 'agent.left', { id: 'bee-1' }) :
      event(12, 'agent.state', { id: 'bee-1', state: 'offline', projection_restricted: true }));
    expect(canvas.pixels).toBe(''); expect(tip).toBeNull();
    await vi.advanceTimersByTimeAsync(10);
    expect(canvas.pixels).not.toContain('PRIVATE'); expect(JSON.stringify(geometry)).not.toContain('PRIVATE');
    expect(useHive.getState().hive.lastSeq).toBe(12);
    await vi.advanceTimersByTimeAsync(500);
    expect(canvas.pixels).not.toContain('PRIVATE'); expect(tip).toBeNull();
  });

  it.each(['logout', 'same-tenant account switch', 'authorization snapshot', 'restricted worker'])(
    'clears current caption, queued captions and old timers on %s', async boundary => {
      const { events, publish } = begin();
      events.emit(joined(1, 'PRIVATE-CURRENT-MARKER')); events.emit(joined(2, 'PRIVATE-QUEUED-MARKER'));
      expect(publish.mock.calls.at(-1)?.[0]?.text).toContain('PRIVATE-CURRENT-MARKER');
      if (boundary === 'logout') useAccount.getState().setUser(null);
      if (boundary === 'same-tenant account switch') useAccount.getState().setUser(user('b'));
      if (boundary === 'authorization snapshot') { useHive.getState().apply([snapshot]); events.emit(snapshot); }
      if (boundary === 'restricted worker') events.emit(event(3, 'agent.state', { id: 'bee-1', state: 'offline', projection_restricted: true }));
      expect(publish.mock.calls.at(-1)?.[0]).toBeNull();
      const count = publish.mock.calls.length; await vi.advanceTimersByTimeAsync(15000);
      expect(publish).toHaveBeenCalledTimes(count); expect(publish.mock.calls.at(-1)?.[0]).toBeNull();
    },
  );

  it('cannot resurrect old captions after director visibility is toggled and a new account receives work', async () => {
    const { events, publish } = begin();
    events.emit(joined(1, 'PRIVATE-OLD-CURRENT')); events.emit(joined(2, 'PRIVATE-OLD-QUEUED'));
    useUi.getState().setSetting('director', false); useAccount.getState().setUser(user('b'));
    const reset = publish.mock.calls.length;
    useUi.getState().setSetting('director', true); events.emit(joined(3, 'Current B bee')); await vi.advanceTimersByTimeAsync(15000);
    expect(JSON.stringify(publish.mock.calls.slice(reset))).not.toContain('PRIVATE-OLD');
    expect(JSON.stringify(publish.mock.calls.slice(reset))).toContain('Current B bee');
  });

  it('blocks caption events while a hive account is signed out and clears its subscription on disposal', () => {
    const { events, publish, stop } = begin(); useAccount.getState().setUser(null); const reset = publish.mock.calls.length;
    events.emit(joined(1, 'PRIVATE-LATE-EVENT')); expect(publish).toHaveBeenCalledTimes(reset);
    stop(); const disposed = publish.mock.calls.length;
    useAccount.getState().setUser(user('b')); events.emit(joined(2, 'After disposal')); expect(publish).toHaveBeenCalledTimes(disposed);
  });

  it('uses the same synchronous invalidation boundary for other local business text and geometry caches', () => {
    const { events, hub } = begin();
    const watch = watchPrivateViewReset;
    expect(watch).toBeTypeOf('function');
    let tip: string | null = 'PRIVATE-TASK-TITLE', geometry: string[] | null = ['PRIVATE-BEE'];
    const reset = vi.fn(() => { tip = null; geometry = null; }), stop = watch!(hub, reset); stops.push(stop);
    useAccount.getState().setUser(user('b')); expect(tip).toBeNull(); expect(geometry).toBeNull();
    tip = 'PRIVATE-REVOKED-TITLE'; geometry = ['PRIVATE-REVOKED-BEE']; events.emit(snapshot);
    expect(tip).toBeNull(); expect(geometry).toBeNull(); expect(reset).toHaveBeenCalled();
  });
});
