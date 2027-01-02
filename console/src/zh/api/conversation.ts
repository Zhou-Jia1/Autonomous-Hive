import { useAccount } from '../state/account';
import { ApiError, HiveApi } from './hiveApi';

export type ChatMode = 'auto' | 'direct' | 'swarm';
export const MODE_LABELS = { auto: '自动', direct: '直答', swarm: '蜂群' } as const;
export type ChatSession = {
  id: string; title: string; assistant_id: string; provider_id: string; grant_id: string; updated_at: string;
};
export type ChatDirectory = {
  sessions: ChatSession[]; assistant_id: string | null; enabled: boolean;
  providers: {id: string; name: string; model: string}[]; grants: {id: string; name: string}[];
  next_offset: number | null;
};
export type ChatMessage = {
  id: string; turn_id: string; role: 'assistant' | 'user'; content: string; created_at: string;
  mode?: string; status: string; sequence: number; task_id?: string; error?: string;
  attachment_count?: number; memory_action?: 'saved' | 'known' | 'sensitive';
  tools?: {name: string; status: string}[];
  swarm?: { id: string; status: string; blocked_reason?: string; total: number; done: number;
    workers: {id: string; title: string; status: string; review: boolean}[] };
};
export type Thread = {
  session: ChatSession; messages: ChatMessage[]; cursor: number; next_before: number | null;
};
export type Preference = { id: string; content: string; version: number };
export type MemoryOverview = { items: Preference[]; suggestions: {content: string; count: number}[];
  next_offset?: number | null;
  learning?: {observed: number; verified: number; adopted: number} };
export type ChatEvent = {
  id: number; type: string;
  payload: {session_id: string; message_id?: string; turn_id?: string; text?: string; status?: string};
};
export type PendingAttachment = { file: File; id?: string };
const pi = encodeURIComponent;

export function isWorking(message: ChatMessage) {
  return message.role === 'assistant' && ['queued', 'running', 'streaming', 'waiting_task', 'waiting_tools'].includes(message.status);
}

/** A snapshot and all newer events share one durable session cursor. Never append another session's text. */
export function applyEvent(current: Thread, event: ChatEvent): Thread {
  const p = event.payload;
  if (current.session.id !== p.session_id || event.id <= current.cursor) return current;
  const messages = current.messages.map(m => {
    if (m.role !== 'assistant' || m.turn_id !== p.turn_id) return m;
    if (event.type === 'assistant.content_restricted')
      return { ...m, content: '此回复的来源已不可访问。', tools: [], swarm: undefined, status: 'restricted' };
    if (m.status === 'restricted') return m;
    if (event.type === 'assistant.text_delta' && p.message_id === m.id && typeof p.text === 'string' && isWorking(m))
      return { ...m, content: m.content + p.text, status: 'streaming' };
    if (event.type === 'assistant.turn_state' && p.status) return { ...m, status: p.status };
    return m;
  });
  return { ...current, messages, cursor: event.id };
}

export async function readChatEvents(stream: ReadableStream<Uint8Array>, onEvent: (event: ChatEvent) => void) {
  const reader = stream.getReader(), decoder = new TextDecoder();
  let buffer = '';
  try {
    for (;;) {
      const chunk = await reader.read();
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      let boundary: number;
      while ((boundary = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, boundary).trimEnd();
        buffer = buffer.slice(boundary + 1);
        if (!line.startsWith('data:')) continue;
        const event: ChatEvent = JSON.parse(line.slice(5));
        if (Number.isSafeInteger(event.id) && event.payload?.session_id) onEvent(event);
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export class ConversationApi {
  private readonly client: HiveApi;
  private readonly revision = useAccount.getState().revision;
  private readonly viewer = useAccount.getState().user?.user_id;
  constructor(private readonly base: string) {
    this.client = new HiveApi(base);
  }
  private request<T>(path: string, method = 'GET', body?: unknown, key?: string, signal?: AbortSignal) {
    if (!this.viewer || useAccount.getState().revision !== this.revision) {
      throw new DOMException('账号已切换', 'AbortError');
    }
    return this.client.assistant<T>(path, method, body, key, signal);
  }
  directory = (offset = 0, signal?: AbortSignal) =>
    this.request<ChatDirectory>(`/console?offset=${offset}`, 'GET', undefined, undefined, signal);
  open = (provider_id: string, grant_id: string, key: string) =>
    this.request<ChatSession>('/console/sessions', 'POST', {provider_id, grant_id}, key);
  thread = (id: string, before?: number, signal?: AbortSignal) =>
    this.request<Thread>('/console/sessions/' + pi(id) + (before ? '?before=' + before : ''), 'GET', undefined, undefined, signal);
  turn = (id: string, content: string, mode: ChatMode, files: PendingAttachment[], key: string) =>
    this.request<{turn_id: string; cursor: number}>('/console/sessions/' + pi(id) + '/turns', 'POST',
      {content, mode, attachments: files.map(f => ({id: f.id}))}, key);
  control = (id: string, action: 'stop' | 'resume') =>
    this.request('/turns/' + pi(id) + '/' + action, 'POST', action === 'stop' ? {stop_task: true} : {});
  upload(id: string, file: File) {
    const body = new FormData();
    body.append('file', file);
    return this.request<{id: string}>('/sessions/' + pi(id) + '/attachments', 'POST', body);
  }
  memories = (offset = 0) => this.request<MemoryOverview>('/console/memories?offset=' + offset);
  remember = (assistant_id: string, content: string, key: string) =>
    this.request('/memories', 'POST', {assistant_id, content, source: {kind: 'manual'}}, key);
  edit = (m: Preference, content: string) => this.request('/memories/' + pi(m.id), 'PATCH', {version: m.version, content}, crypto.randomUUID());
  forget = (m: Preference) => this.request('/memories/' + pi(m.id) + '?version=' + m.version, 'DELETE', undefined, crypto.randomUUID());

  async stream(id: string, cursor: number, signal: AbortSignal, onEvent: (e: ChatEvent) => void) {
    const current = () => this.revision === useAccount.getState().revision && !signal.aborted;
    if (!this.viewer || !current() || new URL(this.base || '/', location.href).origin !== location.origin) return;
    const res = await fetch(this.base + '/api/platform/v1/ai/sessions/' + pi(id) + '/events/stream?compact=true&after=' + cursor, {
      headers: { 'X-Expected-User-Id': this.viewer, Accept: 'text/event-stream' },
      credentials: 'same-origin', signal, cache: 'no-store', redirect: 'error',
    });
    if (!current()) { await res.body?.cancel(); return; }
    if (res.status === 401 || res.status === 409) {
      useAccount.getState().setUser(null);
      return;
    }
    if (!res.ok || !res.body || !res.headers.get('content-type')?.includes('text/event-stream'))
      throw new ApiError(res.status, '实时连接暂时不可用');
    await readChatEvents(res.body, e => { if (current() && e.payload.session_id === id) onEvent(e); });
  }
}
