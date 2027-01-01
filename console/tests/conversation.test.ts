import { afterEach, describe, expect, it, vi } from 'vitest';
import { useAccount } from '../src/state/account';
import { applyEvent, ConversationApi, isWorking, readChatEvents, type ChatEvent, type ChatMessage, type Thread } from '../src/api/conversation';
import { mergeSnapshot } from '../src/ui/chat/useConversation';
import { DemoConversationApi } from '../src/api/demoConversation';

const session = { id: 's', assistant_id: 'a', title: '项目', provider_id: 'p', grant_id: 'g', updated_at: '' };
const message = (sequence: number): ChatMessage => ({
  id: 'm' + sequence, turn_id: 'turn' + Math.ceil(sequence / 2), sequence, role: sequence % 2 ? 'user' : 'assistant',
  status: sequence === 4 ? 'running' : 'completed', content: sequence === 4 ? '蜂' : '历史', created_at: '',
});
const thread = (): Thread => ({session, cursor: 8, next_before: null, messages: [1,2,3,4].map(message)});
const delta = (id = 9): ChatEvent => ({
  id, type: 'assistant.text_delta', payload: {session_id: 's', turn_id: 'turn2', message_id: 'm4', text: '巢🐝'},
});

afterEach(() => { useAccount.getState().setUser(null); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('Hive Chat', () => {
  it('uses one authenticated request for attachments and preserves exact decimal limits', async () => {
    const fetch = vi.fn(async (_path:string, _init:RequestInit) => new Response('{}'));
    vi.stubGlobal('fetch',fetch);
    useAccount.getState().setUser({user_id:'actor',name:'A',email:'',role:'member',tenant_id:'t'});
    const api = new ConversationApi('');
    await api.open('@policy','grant','thread-key');
    expect(JSON.parse(fetch.mock.calls[0][1].body as string)).toEqual({provider_id:null,grant_id:'grant'});
    await api.turn('s','Summarize','auto',[{file:new File(['a'],'a.txt')}],'turn-key',{
      token_budget:4000, cost_budget:{amount:'0.0000001',currency:'USD'},
    });
    expect(fetch).toHaveBeenCalledTimes(2);
    const [path,init] = fetch.mock.calls[1];
    expect(path).toBe('/api/chat/sessions/s/files');
    expect(init.headers).toMatchObject({'X-Expected-User-Id':'actor','Idempotency-Key':'turn-key'});
    expect(init.credentials).toBe('same-origin');
    expect(init.redirect).toBe('error');
    const body = init.body as FormData;
    expect(JSON.parse(String(body.get('message'))).cost_budget.amount).toBe('0.0000001');
    expect(body.getAll('files')).toHaveLength(1);
  });

  it('keeps the offline demo in memory with cancellable updates and no transport', async () => {
    vi.useFakeTimers();
    const fetch = vi.fn(); vi.stubGlobal('fetch',fetch);
    const demo = new DemoConversationApi();
    const room = await demo.open('local','demo');
    const abort = new AbortController(), events:ChatEvent[] = [];
    const finished = demo.stream(room.id,0,abort.signal,e=>events.push(e));
    await demo.turn(room.id,'Release plan','swarm');
    const initial = await demo.thread(room.id);
    const worker = initial.messages[1];
    await demo.control(worker.turn_id,'stop');
    await vi.runAllTimersAsync();
    expect((await demo.thread(room.id)).messages[1].status).toBe('stopped');
    await demo.control(worker.turn_id,'resume');
    await vi.runAllTimersAsync();
    const last = await demo.thread(room.id);
    expect(last.messages[1].swarm?.done).toBe(3);
    expect(worker.swarm?.done).toBe(0);
    expect(events.at(-1)?.id).toBe(last.cursor);
    abort.abort(); await finished;
    await demo.turn(room.id,'Remember: concise','auto');
    expect((await demo.memories()).items[0].content).toBe('concise');
    expect((await new DemoConversationApi().memories()).items).toEqual([]);
    expect(events.at(-1)?.id).toBe(last.cursor);
    expect(fetch).not.toHaveBeenCalled();
  });

  it('decodes multibyte SSE fragments bit by bit and ignores keepalives and partial frames', async () => {
    const wire = ': heartbeat\r\nid: 9\r\ndata: ' + JSON.stringify(delta()) + '\r\n\ndata: {"incomplete"';
    const bytes = new TextEncoder().encode(wire);
    const stream = new ReadableStream<Uint8Array>({
      start(controller) { for (const b of bytes) controller.enqueue(Uint8Array.of(b)); controller.close(); },
    });
    const events: ChatEvent[] = [];
    await readChatEvents(stream, e => events.push(e));
    expect(events).toEqual([delta()]);
    expect(stream.locked).toBe(false);
  });

  it('applies each delta once to the right assistant, never to a completed or foreign turn', () => {
    const original = thread();
    const fresh = applyEvent(original, delta());
    expect(fresh.messages[3].content).toBe('蜂巢🐝');
    expect(original.messages[3].content).toBe('蜂');
    expect(applyEvent(fresh, delta())).toBe(fresh);
    const foreign = delta(10); foreign.payload.session_id = 'another';
    expect(applyEvent(fresh, foreign)).toBe(fresh);
    const old = delta(10); old.payload.turn_id = 'turn1'; old.payload.message_id = 'm2';
    expect(applyEvent(fresh, old).messages).toEqual(fresh.messages);
    const terminal = applyEvent(fresh, {id: 11, type: 'assistant.turn_state', payload: {
      session_id: 's', turn_id: 'turn2', status: 'completed',
    }});
    expect(isWorking(terminal.messages[3])).toBe(false);
    expect(applyEvent(terminal, delta(12)).messages).toEqual(terminal.messages);
  });

  it('removes work and text on revocation and never resurrects it from another delta', () => {
    const original = thread();
    original.messages[3].swarm = {id: 'root', done: 0, total: 0, status: 'running', workers: []};
    const redacted = applyEvent(original, { ...delta(), type: 'assistant.content_restricted' });
    expect(redacted.messages[3].swarm).toBeUndefined();
    expect(redacted.messages[3].status).toBe('restricted');
    expect(applyEvent(redacted, delta(10)).messages[3].content).not.toContain('蜂');
  });

  it('discards late snapshots and keeps paged history only when contiguous', () => {
    const live = applyEvent(thread(), delta());
    expect(mergeSnapshot(live, thread())).toBe(live);
    const tail = {...thread(), messages: [3,4].map(message), next_before: 3, cursor: 11};
    const merged = mergeSnapshot(live, tail);
    expect(merged.messages.map(m => m.sequence)).toEqual([1,2,3,4]);
    expect(merged.next_before).toBeNull();
    const gap = {...tail, messages: [7,8].map(message), next_before: 7};
    expect(mergeSnapshot(live, gap)).toBe(gap);
    const other = {...tail, session: {...session, id: 'another'}};
    expect(mergeSnapshot(live, other)).toBe(other);
  });

  it('cancels a malformed stream before retrying from a snapshot', async () => {
    const cancel = vi.fn();
    const source = new ReadableStream<Uint8Array>({
      start(c) { c.enqueue(new TextEncoder().encode('data: invalid\n\n')); }, cancel,
    });
    await expect(readChatEvents(source, () => {})).rejects.toThrow();
    expect(cancel).toHaveBeenCalledOnce();
    expect(source.locked).toBe(false);
  });

  it('invalidates the old chat client on logout, including after returning to the same user', () => {
    const fetch = vi.fn(); vi.stubGlobal('fetch', fetch);
    const viewer = { user_id: 'u', name: 'U', email: '', role: 'member', tenant_id: 't' };
    useAccount.getState().setUser(viewer);
    const api = new ConversationApi('');
    useAccount.getState().setUser(null);
    useAccount.getState().setUser(viewer);
    expect(() => api.turn('s', '旧草稿', 'auto', [], 'key')).toThrow('Account changed');
    expect(() => api.memories()).toThrow('Account changed');
    expect(fetch).not.toHaveBeenCalled();
  });
});
