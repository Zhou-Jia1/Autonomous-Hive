import { afterEach, describe, expect, it, vi } from 'vitest';
import { useAccount } from '../../src/zh/state/account';
import { HiveHub } from '../../src/zh/state/hub';
import { useHive, useUi } from '../../src/zh/state/stores';
import { initialHiveState, reduce, reduceAll } from '../../src/zh/state/reducer';
import { telemetry } from '../../src/state/telemetry';
import { Emitter, type ConnectionStatus, type HiveTransport } from '../../src/transport/types';
import type { HiveEvent } from '../../src/protocol/schema';
import type { HiveUser } from '../../src/zh/api/hiveApi';
import { ApiError, HiveApi } from '../../src/zh/api/hiveApi';
import * as auth from '../../src/zh/ui/AuthGate';

const user = (id: string): HiveUser => ({ tenant_id: 'same-tenant', user_id: id, name: id, email: '', role: 'member' });
const event = (seq: number, type: string, data: unknown): HiveEvent => ({ v: 1, seq, ts: 1000 + seq, type, data } as HiveEvent);
const task = (id: string, title: string) => ({ id, title, caste: 'builder', status: 'running', progress: 0, createdAt: 1, sourceKind: 'native_task' });
const bee = (id: string, taskId: string) => ({ id, name: id, caste: 'builder', state: 'acting', taskId, sourceKind: 'native_task',
  sourceTaskId: taskId, load: 1, stats: { done: 0, failed: 0, tokens: 0 } });
const snapshot = (seq: number, id: string, title: string) => event(seq, 'cluster.snapshot', {
  cluster: { id: 'tenant-cluster', name: 'Tenant', mode: 'live', startedAt: 1 }, agents: [bee(`bee-${id}`, id)], tasks: [task(id, title)],
  metrics: { activeAgents: 1, totalAgents: 1, tasksInFlight: 1, queueDepth: 0, throughputPerMin: 0, latencyP50Ms: 0, latencyP95Ms: 0, tokensPerSec: 0, errorRate: 0 },
});
function transport() {
  const events = new Emitter<[HiveEvent]>(), statuses = new Emitter<[ConnectionStatus, string | undefined]>();
  const source = { info: { kind: 'websocket' as const, api: '', label: 'test', canPause: false, canSetSpeed: false, canSetWorkload: false },
    connect: vi.fn(), disconnect: vi.fn(), reconnect: vi.fn(),
    onEvent: events.on.bind(events), onStatus: statuses.on.bind(statuses), send: vi.fn(async () => ({ requestId: 'cmd', ok: true })),
  } satisfies HiveTransport;
  return { source, events };
}
const hubs: HiveHub[] = [];
afterEach(() => { hubs.splice(0).forEach(hub => hub.stop()); useAccount.getState().setUser(null); useHive.setState({ hive: initialHiveState() });
  useUi.setState({ selected: null, highlighted: null, toasts: [] }); vi.useRealTimers(); });

describe('account and snapshot data isolation', () => {
  it('checks the live viewer and never lets old REST failures sign out the new viewer', async () => {
    const client = new HiveApi('');
    const fetcher = vi.fn().mockImplementation(() => Response.json({ error: { code: 'SESSION_CHANGED' } }, { status: 409 }));
    vi.stubGlobal('fetch', fetcher);
    try {
      useAccount.getState().setUser(user('a'));
      const old = client.providers();
      useAccount.getState().setUser(user('b'));
      await expect(old).rejects.toMatchObject({ name: 'AbortError' });
      expect(useAccount.getState().user?.user_id).toBe('b');
      expect(fetcher.mock.calls[0][1].headers['X-Expected-User-Id']).toBe('a');
      await expect(client.providers()).rejects.toMatchObject({ status: 409 });
      expect(useAccount.getState().status).toBe('signed-out');
    } finally { vi.unstubAllGlobals(); }
  });

  it('starts a single authenticated subscription after identity resolution', () => {
    useAccount.setState({ user: null, status: 'unknown' });
    const { source } = transport(), hub = new HiveHub(source);
    hubs.push(hub); hub.start(); hub.start();
    expect(source.connect).not.toHaveBeenCalled();
    useAccount.getState().setUser(user('a')); useAccount.getState().setUser(user('a'));
    expect(source.reconnect).toHaveBeenCalledTimes(1);
  });

  it('retries an unavailable initial identity and drops a stale response after focus', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('window', new EventTarget()); vi.stubGlobal('document', new EventTarget());
    useAccount.setState({ user: null, status: 'unknown' });
    let finish!: (user: HiveUser) => void;
    const slow = new Promise<HiveUser>(done => { finish = done; });
    const me = vi.fn().mockRejectedValueOnce(new ApiError(503, 'offline'))
      .mockResolvedValueOnce(user('a')).mockReturnValueOnce(slow).mockResolvedValueOnce(user('b'));
    const stop = auth.watchHiveAccount({ me });
    try {
      await vi.advanceTimersByTimeAsync(3_001);
      expect(useAccount.getState().user?.user_id).toBe('a');
      window.dispatchEvent(new Event('focus')); window.dispatchEvent(new Event('online'));
      finish(user('a')); await vi.advanceTimersByTimeAsync(1);
      expect(useAccount.getState().user?.user_id).toBe('b');
      stop(); window.dispatchEvent(new Event('focus')); await vi.advanceTimersByTimeAsync(30_000);
      expect(me).toHaveBeenCalledTimes(4); expect(vi.getTimerCount()).toBe(0);
    } finally { stop(); vi.unstubAllGlobals(); }
  });

  it.each(['success', '401'])('ignores an old initial account check %s after a newer sign-in', async outcome => {
    const refresh = (auth as unknown as { refreshHiveAccount?: (api: Pick<HiveApi, 'me'>, live?: () => boolean) => Promise<void> }).refreshHiveAccount;
    expect(refresh, 'initial session checks must use an identity revision').toBeTypeOf('function');
    useAccount.getState().setUser(user('a'));
    let resolve!: (value: HiveUser) => void, reject!: (error: Error) => void;
    const response = new Promise<HiveUser>((done, fail) => { resolve = done; reject = fail; });
    const pending = refresh!({ me: () => response });
    useAccount.getState().setUser(user('b')); useHive.getState().apply([snapshot(1, 'b', 'Current B task')]);
    if (outcome === 'success') resolve(user('a')); else reject(new ApiError(401, 'Expired old A session'));
    await pending;
    expect(useAccount.getState().user?.user_id).toBe('b'); expect(useAccount.getState().status).toBe('signed-in');
    expect(Object.keys(useHive.getState().hive.tasks)).toEqual(['b']);
  });

  it('still expires the current identity on a current 401 account check', async () => {
    const refresh = (auth as unknown as { refreshHiveAccount?: (api: Pick<HiveApi, 'me'>) => Promise<void> }).refreshHiveAccount;
    expect(refresh).toBeTypeOf('function'); useAccount.getState().setUser(user('a'));
    await refresh!({ me: async () => { throw new ApiError(401, 'Expired current session'); } });
    expect(useAccount.getState().status).toBe('signed-out');
  });

  it('ignores an account check after its owner is unmounted', async () => {
    const refresh = (auth as unknown as { refreshHiveAccount?: (api: Pick<HiveApi, 'me'>, live: () => boolean) => Promise<void> }).refreshHiveAccount;
    expect(refresh).toBeTypeOf('function'); useAccount.getState().setUser(user('a'));
    await refresh!({ me: async () => user('b') }, () => false);
    expect(useAccount.getState().user?.user_id).toBe('a');
  });

  it('immediately clears same-tenant account A data and selection when B signs in', () => {
    useAccount.getState().setUser(user('a')); useHive.getState().apply([snapshot(1, 'a', 'PRIVATE-A-TITLE')]);
    useUi.setState({ selected: 'bee-a', highlighted: 'bee-a' }); useUi.getState().toast('PRIVATE-A-TOAST');
    telemetry.messages.push({ ts: 1, from: 'PRIVATE-A-BEE', to: 'other', kind: 'report' });
    useAccount.getState().setUser(user('b'));
    expect(useHive.getState().hive).toEqual(initialHiveState());
    expect(useUi.getState()).toMatchObject({ selected: null, highlighted: null, toasts: [] });
    expect(telemetry.messages).toEqual([]);
  });

  it('clears signed-out data immediately without waiting for a new socket snapshot', () => {
    useAccount.getState().setUser(user('a')); useHive.getState().apply([snapshot(1, 'a', 'PRIVATE-A-TITLE')]);
    useUi.getState().select('bee-a'); useAccount.getState().setUser(null);
    expect(useHive.getState().hive.agents).toEqual({}); expect(useHive.getState().hive.feed).toEqual([]); expect(useUi.getState().selected).toBeNull();
  });

  it('keeps the current view for a same-identity user refresh', () => {
    useAccount.getState().setUser(user('a')); useHive.getState().apply([snapshot(1, 'a', 'Current')]);
    const before = useHive.getState().hive; useAccount.getState().setUser({ ...user('a'), name: 'Updated profile' });
    expect(useHive.getState().hive).toBe(before);
  });

  it('drops queued A frames and ignores old deltas until B has a new snapshot', async () => {
    vi.useFakeTimers(); useAccount.getState().setUser(user('a'));
    const { source, events } = transport(), hub = new HiveHub(source); hubs.push(hub); hub.start();
    events.emit(snapshot(1, 'a', 'PRIVATE-A-TITLE'));
    events.emit(event(2, 'log', { level: 'info', agentId: 'bee-a', text: 'PRIVATE-A-QUEUED' }));
    useAccount.getState().setUser(user('b'));
    expect(useHive.getState().hive.feed).toEqual([]);
    events.emit(event(3, 'task.created', { task: task('late-a', 'PRIVATE-A-LATE-DELTA') }));
    await vi.advanceTimersByTimeAsync(80); expect(useHive.getState().hive.tasks).toEqual({});
    events.emit(snapshot(1, 'b', 'Current B task')); await vi.advanceTimersByTimeAsync(80);
    expect(Object.keys(useHive.getState().hive.tasks)).toEqual(['b']); expect(JSON.stringify(useHive.getState().hive)).not.toContain('PRIVATE-A');
    expect(source.disconnect).toHaveBeenCalled();
  });

  it('does not surface an old command result toast to the new account', async () => {
    useAccount.getState().setUser(user('a')); const { source } = transport();
    let resolve!: (value: { requestId: string; ok: boolean }) => void;
    source.send.mockImplementation(() => new Promise(done => { resolve = done; }));
    const hub = new HiveHub(source); hubs.push(hub);
    const pending = hub.command({ type: 'objective.submit', text: 'Private work' }, 'PRIVATE-A-COMMAND-SUMMARY');
    useAccount.getState().setUser(user('b')); resolve({ requestId: 'cmd', ok: true }); await pending;
    expect(useUi.getState().toasts).toEqual([]);
  });

  it('withdraws revoked child activity and unattributable logs from same-account snapshots', () => {
    const base = snapshot(1, 'root', 'Visible root');
    if (base.type !== 'cluster.snapshot') throw new Error('fixture');
    const child = { ...task('private-child', 'PRIVATE-CHILD-TITLE'), parentId: 'root', assignee: 'private-bee' };
    let state = reduceAll(initialHiveState(), [{ ...base, data: { ...base.data, tasks: [...base.data.tasks, child as typeof base.data.tasks[number]],
      agents: [...base.data.agents, bee('private-bee', child.id) as typeof base.data.agents[number]] } },
      event(2, 'task.completed', { id: child.id, durationMs: 1 }),
      event(3, 'message.sent', { id: 'm', from: 'private-bee', to: 'bee-root', kind: 'delegate', taskId: child.id, summary: 'PRIVATE-CHILD-SUMMARY' }),
      event(4, 'log', { level: 'info', text: 'PRIVATE-UNATTRIBUTED-LOG' }),
      event(5, 'log', { level: 'info', agentId: 'bee-root', text: 'PRIVATE-UNSCOPED-BUSINESS-LOG' }),
      event(6, 'task.completed', { id: 'root', durationMs: 1 }),
    ]);
    expect(JSON.stringify(state.feed)).toContain('PRIVATE-CHILD');
    state = reduce(state, { ...base, seq: 7, ts: 1007 });
    expect(JSON.stringify(state.feed)).not.toContain('PRIVATE');
    expect(state.feed.some(row => row.taskId === 'root')).toBe(true);
  });

  it('does not retain unscoped business summaries merely because their root worker remains visible', () => {
    const base = snapshot(1, 'root', 'Visible root');
    let state = reduceAll(initialHiveState(), [base,
      event(2, 'message.sent', { id: 'm', from: 'bee-root', to: 'bee-root', kind: 'query', summary: 'PRIVATE-UNSCOPED-CHILD-SUMMARY' }),
      event(3, 'consensus.opened', { id: 'review', topic: 'PRIVATE-CHILD-REVIEW', taskId: 'revoked-child', participants: ['bee-root'], quorum: 1 }),
      event(4, 'consensus.vote', { id: 'review', agentId: 'bee-root', vote: 'reject', reason: 'PRIVATE-CHILD-REASON' }),
    ]);
    expect(JSON.stringify(state.feed)).toContain('PRIVATE'); state = reduce(state, { ...base, seq: 5, ts: 1005 });
    expect(JSON.stringify(state.feed)).not.toContain('PRIVATE');
  });
});
