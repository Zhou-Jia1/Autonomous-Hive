import { afterEach, describe, expect, it, vi } from 'vitest';
import { useAccount } from '../../src/zh/state/account';
import { applyEvent, ConversationApi, isWorking, readChatEvents, type ChatEvent, type ChatMessage, type Thread } from '../../src/zh/api/conversation';
import { mergeSnapshot } from '../../src/zh/ui/chat/useConversation';

const session = { id: 's', assistant_id: 'a', title: '项目', provider_id: 'p', grant_id: 'g', updated_at: '' };
const message = (sequence: number): ChatMessage => ({
  id: 'm' + sequence, turn_id: 'turn' + Math.ceil(sequence / 2), sequence, role: sequence % 2 ? 'user' : 'assistant',
  status: sequence === 4 ? 'running' : 'completed', content: sequence === 4 ? '蜂' : '历史', created_at: '',
});
const thread = (): Thread => ({session, cursor: 8, next_before: null, messages: [1,2,3,4].map(message)});
const delta = (id = 9): ChatEvent => ({
  id, type: 'assistant.text_delta', payload: {session_id: 's', turn_id: 'turn2', message_id: 'm4', text: '巢🐝'},
});

afterEach(() => { useAccount.getState().setUser(null); vi.unstubAllGlobals(); });

describe('蜂巢实时对话', () => {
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
    expect(() => api.turn('s', '旧草稿', 'auto', [], 'key')).toThrow('账号已切换');
    expect(() => api.memories()).toThrow('账号已切换');
    expect(fetch).not.toHaveBeenCalled();
  });
});

