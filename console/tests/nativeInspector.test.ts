import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import * as inspector from '../src/ui/Inspector';
import { HiveApi, NativeTaskDetailsReader, nativeWorkspaceLink, type NativeTaskDetail } from '../src/api/hiveApi';
import { useAccount } from '../src/state/account';
import { useHive, useUi } from '../src/state/stores';
import { initialHiveState, type AgentView } from '../src/state/reducer';
import type { HiveUser } from '../src/api/hiveApi';
import { HubContext, type HiveHub } from '../src/state/hub';
import { ObjectivesPanel } from '../src/ui/ObjectivesPanel';
import { TopBar } from '../src/ui/TopBar';

vi.mock('../src/ui/stageApi', () => ({ stage: { renderer: null }, toggleFullscreen: vi.fn() }));
// The existing test harness is Node-only. Keep the real stores/subscriptions while
// reading their current snapshots for server-rendered controls (no DOM library).
vi.mock('../src/state/stores', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/state/stores')>();
  return { ...actual,
    useHive: Object.assign((select: (state: ReturnType<typeof actual.useHive.getState>) => unknown) => select(actual.useHive.getState()), actual.useHive),
    useUi: Object.assign((select: (state: ReturnType<typeof actual.useUi.getState>) => unknown) => select(actual.useUi.getState()), actual.useUi),
  };
});
vi.mock('../src/state/account', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/state/account')>();
  return { useAccount: Object.assign((select: (state: ReturnType<typeof actual.useAccount.getState>) => unknown) => select(actual.useAccount.getState()), actual.useAccount) };
});
const cleanups: (() => void)[] = [];

const user = { tenant_id: 'tenant', user_id: 'viewer', name: 'User', email: '', role: 'member' } satisfies HiveUser;
const native = { id: 'virtual-bee', name: 'Native bee', caste: 'builder', state: 'blocked', sourceKind: 'native_task', sourceTaskId: 'real-task',
  sourceRootTaskId: 'real-root', sourceParentTaskId: 'real-parent', sourceStatus: 'waiting_approval', sourceEngine: 'coding',
  taskId: 'display-task', load: 0, stats: { done: 0, failed: 0, tokens: 0 }, since: 0 } satisfies AgentView;
const detail = { task: { id: 'real-task', title: 'Actual task', status: 'waiting_approval', summary: 'Latest public progress', parent_id: 'real-parent', root_id: 'real-root' },
  decisions: [{ id: 'd', summary: 'Public decision', action: 'delegate' }], operations: [{ id: 'o', name: 'files.read', status: 'succeeded' }],
  artifacts: [{ id: 'a', title: 'Public delivery', status: 'ready' }] } satisfies NativeTaskDetail;
const deferred = <T,>() => { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done; }); return { promise, resolve }; };
function begin(agent: AgentView = native) {
  useAccount.getState().setUser(user);
  useHive.setState(s => ({ hive: { ...s.hive, agents: { [agent.id]: agent }, agentOrder: [agent.id] },
    connection: { status: 'open', info: { kind: 'websocket', api: '', label: 'test', canPause: false, canSetSpeed: false, canSetWorkload: false } } }));
  useUi.getState().select(agent.id);
  const api = new HiveApi(''), reader = new NativeTaskDetailsReader(api, () => {});
  const watch = (inspector as unknown as { watchNativeTaskDetails?: (reader: NativeTaskDetailsReader) => () => void }).watchNativeTaskDetails;
  expect(watch, 'Inspector must bind selection and identity to its reader').toBeTypeOf('function');
  const stop = watch!(reader);
  cleanups.push(stop);
  return { reader, stop };
}
afterEach(() => { cleanups.splice(0).forEach(stop => stop()); vi.unstubAllGlobals(); vi.useRealTimers(); vi.restoreAllMocks(); useUi.getState().select(null); useAccount.getState().setUser(null); });

describe('native Inspector integration', () => {
  it('keeps only one refresh timer when quickly returning to a previous bee', async () => {
    vi.useFakeTimers();
    const oldA = deferred<Response>(), oldB = deferred<Response>(), newA = deferred<Response>();
    const fetcher = vi.fn().mockReturnValueOnce(oldA.promise).mockReturnValueOnce(oldB.promise).mockReturnValueOnce(newA.promise)
      .mockImplementation(async () => new Response(JSON.stringify(detail), { status: 200 })); vi.stubGlobal('fetch', fetcher);
    const { stop } = begin();
    const other = { ...native, id: 'other-bee', sourceTaskId: 'other-task' };
    useHive.setState(s => ({ hive: { ...s.hive, agents: { ...s.hive.agents, [other.id]: other } } }));
    useUi.getState().select(other.id); useUi.getState().select(native.id);
    newA.resolve(new Response(JSON.stringify(detail), { status: 200 })); await vi.advanceTimersByTimeAsync(0);
    oldA.resolve(new Response(JSON.stringify(detail), { status: 200 })); await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(5000); expect(fetcher).toHaveBeenCalledTimes(4);
    stop(); oldB.resolve(new Response(JSON.stringify({ ...detail, task: { ...detail.task, id: 'other-task' } }), { status: 200 }));
    await vi.advanceTimersByTimeAsync(0);
  });

  it('never reads native REST details for a legacy cell even if it contains a mission provenance ID', () => {
    const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher);
    const { reader, stop } = begin({ ...native, sourceKind: 'colony', taskId: 'cell-id' });
    expect(fetcher).not.toHaveBeenCalled(); expect(reader.state.status).toBe('idle'); stop();
  });

  it.each(['selection', 'identity', 'disconnect', 'permission'] as const)('immediately aborts and clears native details on %s change', async change => {
    const response = deferred<Response>(), fetcher = vi.fn().mockReturnValue(response.promise); vi.stubGlobal('fetch', fetcher);
    const { reader, stop } = begin();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher.mock.calls[0][0]).toBe('/api/platform/v1/work-screen/tasks/real-task');
    if (change === 'selection') useUi.getState().select(null);
    if (change === 'identity') useAccount.getState().setUser({ ...user, user_id: 'other-viewer' });
    if (change === 'disconnect') useHive.getState().setConnection('reconnecting');
    if (change === 'permission') useHive.setState(s => ({ hive: { ...s.hive, agents: { [native.id]: { ...native, projection_restricted: true } } } }));
    expect((fetcher.mock.calls[0][1] as RequestInit).signal?.aborted).toBe(true);
    expect(reader.state.detail).toBeUndefined();
    stop(); response.resolve(new Response(JSON.stringify(detail), { status: 200 }));
    await new Promise(resolve => setTimeout(resolve, 0)); expect(reader.state.status).toBe('idle');
  });

  it('polls only the selected authorized task and stops polling after permission denial', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify(detail), { status: 200 }))
      .mockResolvedValueOnce(new Response('{}', { status: 403 })); vi.stubGlobal('fetch', fetcher);
    const { reader, stop } = begin();
    await vi.advanceTimersByTimeAsync(0); expect(reader.state.status).toBe('ready');
    await vi.advanceTimersByTimeAsync(5000); expect(reader.state.status).toBe('unavailable');
    await vi.advanceTimersByTimeAsync(30000); expect(fetcher).toHaveBeenCalledTimes(2); stop();
  });

  it('renders public decision, tool and delivery summaries with true parent and root metadata', () => {
    const component = (inspector as unknown as { NativeTaskRecords?: React.ComponentType<{ detail: NativeTaskDetail }> }).NativeTaskRecords;
    expect(component).toBeTypeOf('function');
    const html = renderToStaticMarkup(createElement(component!, { detail }));
    for (const value of ['Public decision', 'delegate', 'files.read', 'succeeded', 'Public delivery', 'real-parent', 'real-root']) expect(html).toContain(value);
    expect(html).not.toContain('virtual-bee');
  });

  it('routes only to workspaces included in Hive', () => {
    expect(nativeWorkspaceLink({ ...detail.task, assistant_session_id: 'session / id' }, 'assistant')).toBe('/assistant/?session=session%20%2F%20id');
    expect(nativeWorkspaceLink({ ...detail.task, security_project_id: 'project / id' }, 'security')).toBe('/security/?project=project%20%2F%20id');
    expect(nativeWorkspaceLink(undefined, 'coding')).toBe('/legacy/coding.html');
    expect(nativeWorkspaceLink(undefined, 'hive')).toBe('/work-screen/');
  });
});

function render(component: React.ComponentType) {
  return renderToStaticMarkup(createElement(HubContext.Provider, { value: {} as HiveHub }, createElement(component)));
}

describe('native console controls and display-window disclosure', () => {
  it('opens the unified application directory with all workspaces', () => {
    const html = render(TopBar);
    expect(html).toMatch(/<a\b[^>]*href="\/legacy\/"[^>]*>Workspace<\/a>/);
    expect(html).toMatch(/<a\b[^>]*href="\/work-screen\/"[^>]*>Work screen<\/a>/);
    for (const path of ['/security/', '/enterprise', '/platform/', '/assistant/', '/report/', '/console/zh/']) {
      expect(html).toContain('href="' + path + '"');
    }
  });

  it('shows actual native state and engine without colony pause or retirement controls', () => {
    useHive.setState(s => ({ hive: { ...initialHiveState(), agents: { [native.id]: native } }, connection: { ...s.connection, status: 'open' } }));
    useUi.getState().select(native.id);
    const html = render(inspector.Inspector);
    expect(html).toContain('waiting_approval'); expect(html).toContain('coding');
    expect(html).not.toContain('Retire'); expect(html).not.toContain('Pause'); expect(html).toContain('/legacy/coding.html');
  });

  it('hides native task cancel/report controls and links to the work screen', () => {
    const root = { id: 'real-task', title: 'Native objective', caste: 'builder' as const, status: 'queued' as const,
      progress: 0, createdAt: 1, sourceKind: 'native_task' as const, sourceStatus: 'waiting_approval', sourceEngine: 'coding' };
    useHive.setState(s => ({ hive: { ...initialHiveState(), tasks: { [root.id]: root }, objectiveOrder: [root.id] }, connection: { ...s.connection,
      info: { kind: 'websocket', api: '', label: 'test', canPause: false, canSetSpeed: false, canSetWorkload: false } } }));
    const html = render(ObjectivesPanel);
    expect(html).not.toContain('Cancel objective'); expect(html).not.toContain('/legacy/');
    expect(html).toContain('/work-screen/'); expect(html).toContain('waiting_approval');
  });

  it('discloses incomplete display windows without implying a runtime execution cap', () => {
    useHive.setState(s => ({ hive: { ...initialHiveState(), view: { agentShown: 2000, agentTotal: 2200, taskShown: 5000, taskTotal: 6000, complete: false } }, connection: s.connection }));
    const html = render(TopBar);
    expect(html).toContain('In view: workers'); expect(html).toContain('No limit on background work'); expect(html).toContain('2000/2200'); expect(html).toContain('5000/6000');
  });
});
