import { afterEach, describe, expect, it, vi } from 'vitest';
import * as apiModule from '../src/api/hiveApi';

type Detail = { task: { id: string; title: string }; decisions: { summary?: string }[]; operations: { name?: string }[]; artifacts: { title?: string }[] };
type ReaderState = { key?: string; status: string; detail?: Detail; error?: string };
type Reader = { state: ReaderState; load(id: string, key: string): Promise<void>; clear(): void };
type NativeApi = apiModule.HiveApi & { nativeTaskDetail(id: string, signal?: AbortSignal): Promise<Detail> };
const payload = (id: string) => ({ task: { id, title: `Task ${id}`, status: 'running', summary: 'Public progress', engine: 'coding',
  parent_id: 'real-parent', root_id: 'real-root', scratchpad: 'PRIVATE-SCRATCHPAD', chain_of_thought: 'PRIVATE-CHAIN' },
  decisions: [{ id: 'decision', summary: 'Public decision', action: 'delegate', created_at: 'now', reasoning: 'PRIVATE-REASONING' }],
  operations: [{ id: 'operation', name: 'files.read', status: 'succeeded', arguments: { path: 'PRIVATE-PATH' }, receipt: 'PRIVATE-RECEIPT', execution_outcome: { raw: 'PRIVATE-OUTCOME' } }],
  artifacts: [{ id: 'artifact', title: 'Public artifact', status: 'ready', output: 'PRIVATE-OUTPUT' }], private_extra: 'PRIVATE-EXTRA' });
const deferred = <T,>() => { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done; }); return { promise, resolve }; };
function setup() {
  const api = new apiModule.HiveApi('') as NativeApi;
  expect(api.nativeTaskDetail, 'native task detail API must exist').toBeTypeOf('function');
  const constructor = (apiModule as unknown as { NativeTaskDetailsReader?: new (api: NativeApi, changed: (state: ReaderState) => void) => Reader }).NativeTaskDetailsReader;
  expect(constructor, 'Inspector must have an abortable detail reader').toBeTypeOf('function');
  const changed = vi.fn<(state: ReaderState) => void>();
  return { api, changed, reader: new constructor!(api, changed) };
}
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('native task details API and Inspector request lifecycle', () => {
  it('uses only a same-origin cookie GET with real source task ID, no-store and abort signal', async () => {
    const fetcher = vi.fn(async () => new Response(JSON.stringify(payload('real/task')), { status: 200 }));
    vi.stubGlobal('fetch', fetcher);
    const { api } = setup(), abort = new AbortController();
    const result = await api.nativeTaskDetail('real/task', abort.signal);
    expect(fetcher).toHaveBeenCalledWith('/api/platform/v1/work-screen/tasks/real%2Ftask', expect.objectContaining({
      method: 'GET', credentials: 'same-origin', cache: 'no-store', signal: abort.signal,
    }));
    expect(result.task.id).toBe('real/task');
  });

  it('keeps only public task, decision, tool and artifact summaries from the response', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(payload('a')), { status: 200 })));
    const { api } = setup(), result = await api.nativeTaskDetail('a');
    expect(JSON.stringify(result)).not.toContain('PRIVATE');
    expect(result.decisions[0].summary).toBe('Public decision');
    expect(result.operations[0].name).toBe('files.read');
    expect(result.artifacts[0].title).toBe('Public artifact');
  });

  it('refuses cross-origin bases before sending the session request', async () => {
    const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher);
    const api = new apiModule.HiveApi('https://other.example') as NativeApi;
    expect(api.nativeTaskDetail).toBeTypeOf('function');
    await expect(api.nativeTaskDetail('real-task')).rejects.toThrow('same origin');
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('aborts the old selection and ignores its late successful response', async () => {
    const a = deferred<Response>(), b = deferred<Response>();
    const fetcher = vi.fn().mockReturnValueOnce(a.promise).mockReturnValueOnce(b.promise); vi.stubGlobal('fetch', fetcher);
    const { reader } = setup();
    const first = reader.load('a', 'viewer:bee-a'), second = reader.load('b', 'viewer:bee-b');
    expect((fetcher.mock.calls[0][1] as RequestInit).signal?.aborted).toBe(true);
    b.resolve(new Response(JSON.stringify(payload('b')), { status: 200 })); await second;
    expect(reader.state).toMatchObject({ key: 'viewer:bee-b', status: 'ready', detail: { task: { id: 'b' } } });
    a.resolve(new Response(JSON.stringify(payload('a')), { status: 200 })); await first;
    expect(reader.state.detail?.task.id).toBe('b');
  });

  it.each(['identity reset', 'disconnect', 'restricted projection', 'selection cleared'])('clears all data on %s and rejects a late response', async () => {
    const response = deferred<Response>(); vi.stubGlobal('fetch', vi.fn().mockReturnValue(response.promise));
    const { reader, changed } = setup(), pending = reader.load('a', 'old-viewer:bee-a');
    reader.clear(); const calls = changed.mock.calls.length;
    expect(reader.state).toEqual({ status: 'idle' });
    response.resolve(new Response(JSON.stringify(payload('a')), { status: 200 })); await pending;
    expect(reader.state).toEqual({ status: 'idle' }); expect(changed).toHaveBeenCalledTimes(calls);
  });

  it.each([401, 403, 404])('withdraws earlier data and stops on HTTP %s without a detail cache', async status => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(new Response(JSON.stringify(payload('a')), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'Denied' }), { status })));
    const { reader } = setup(); await reader.load('a', 'viewer:a'); expect(reader.state.status).toBe('ready');
    await reader.load('a', 'viewer:a');
    expect(reader.state.status).toBe('unavailable'); expect(reader.state.detail).toBeUndefined();
    expect(JSON.stringify(reader.state)).not.toContain('Public decision');
  });

  it('does not accept a mismatched task response into the selected bee', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(payload('another-task')), { status: 200 })));
    const { reader } = setup(); await reader.load('a', 'viewer:a');
    expect(reader.state.status).toBe('error'); expect(reader.state.detail).toBeUndefined();
  });
});
