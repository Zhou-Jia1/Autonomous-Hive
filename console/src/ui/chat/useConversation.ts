import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError } from '../../api/hiveApi';
import { DemoConversationApi } from '../../api/demoConversation';
import {
  ConversationApi, applyEvent, isWorking, type ChatDirectory, type ChatMode, type ChatSession,
  type PendingAttachment, type Thread,
} from '../../api/conversation';

type Draft = { text: string; files: PendingAttachment[]; mode: ChatMode; key: string;
  tokenLimit: string; costLimit: string; currency: string };
const blank = (): Draft => ({ text: '', files: [], mode: 'auto', key: crypto.randomUUID(),
  tokenLimit: '', costLimit: '', currency: 'USD' });
const same = (a?: ChatSession, b?: ChatSession) => a && b && a.id === b.id;
export const failure = (e: unknown) => e instanceof ApiError ? e.message : 'Connection interrupted. Try again.';

export function mergeSnapshot(previous: Thread | null, next: Thread): Thread {
  if (!previous || !same(previous.session, next.session)) return next;
  if (previous.cursor > next.cursor) return previous;
  // Keep explicitly paged-in turns, while replacing the entire live tail.
  const first = next.messages[0]?.sequence;
  if (!next.next_before || !first) return next;
  const older = previous.messages.filter(m => m.sequence < first);
  if (!older.length || older[older.length - 1].sequence !== first - 1) return next;
  return { ...next, next_before: previous.next_before, messages: [...older, ...next.messages] };
}

export function useConversation(base: string, opened: boolean, settingsOpen: boolean) {
  const api = useMemo(() => import.meta.env.MODE === 'offline' ? new DemoConversationApi() : new ConversationApi(base), [base]);
  const [directory, setDirectory] = useState<ChatDirectory>();
  const [selected, setSelected] = useState<ChatSession>();
  const [thread, setThread] = useState<Thread | null>(null);
  const [draft, setDraft] = useState<Draft>(blank);
  const [error, setError] = useState('');
  const [pending, setPending] = useState('');
  const [reconnecting, setReconnecting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [provider, setProvider] = useState('');
  const [grant, setGrant] = useState('');
  const drafts = useRef(new Map<string, Draft>());
  const key = useRef(crypto.randomUUID());
  const sendLock = useRef(false);
  const current = useRef<string | undefined>(undefined);
  const active = useRef(true);
  const lastFetch = useRef(0);
  const streamCursor = useRef(0);
  const id = selected?.id;
  const messages = thread?.messages ?? [];
  const jobs = messages.filter(isWorking);
  const hasJobs = jobs.length > 0;
  const delegated = jobs.some(m => m.status === 'waiting_task');
  const providerId = selected ? (selected.provider_id ?? '@policy') : provider || directory?.providers[0]?.id || '';
  const grantId = selected?.grant_id || grant || directory?.grants[0]?.id || '';
  const connection = providerId === '@policy' && directory?.routing_available
    ? {id:providerId, name:'Routing policy', model:'My eligible models'}
    : directory?.providers.find(p => p.id === providerId);
  const permission = directory?.grants.find(p => p.id === grantId);
  const setup = !directory ? '' : !directory.enabled ? 'Chat is unavailable.'
    : !connection ? 'Add a model in Settings or start a new chat.'
    : !permission ? 'Choose an active grant in Settings.' : '';

  const load = useCallback(async (offset = 0) => {
    const serial = ++lastFetch.current;
    try {
      const next = await api.directory(offset);
      if (!active.current || serial !== lastFetch.current) return;
      setDirectory(old => {
        if (!offset || !old) return next;
        const sessions = new Map([...old.sessions, ...next.sessions].map(s => [s.id, s]));
        return { ...next, sessions: [...sessions.values()] };
      });
      if (current.current === undefined) {
        current.current = next.sessions[0]?.id || '';
        setSelected(next.sessions[0]);
      }
    } catch (e) {
      if (active.current && serial === lastFetch.current) setError(failure(e));
    } finally {
      if (active.current && serial === lastFetch.current) setLoading(false);
    }
  }, [api]);

  const refresh = useCallback(async (sid: string, signal?: AbortSignal) => {
    const next = await api.thread(sid, undefined, signal);
    if (signal?.aborted || !active.current || current.current !== sid) return;
    streamCursor.current = Math.max(streamCursor.current, next.cursor);
    setThread(old => mergeSnapshot(old, next));
    setSelected(next.session);
    setDirectory(old => old && ({
      ...old, assistant_id: next.session.assistant_id,
      sessions: [next.session, ...old.sessions.filter(s => !same(s, next.session))],
    }));
  }, [api]);
  useEffect(() => {
    active.current = true;
    void load();
    return () => { active.current = false; };
  }, [load]);
  const wasSetup = useRef(false);
  useEffect(() => {
    if (!settingsOpen && wasSetup.current) void load();
    wasSetup.current = settingsOpen;
  }, [settingsOpen, load]);

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    const read = () => {
      if (document.hidden) return;
      void refresh(id, controller.signal).catch(e => {
        if (!controller.signal.aborted) setError(failure(e));
      });
    };
    read();
    document.addEventListener('visibilitychange', read);
    window.addEventListener('focus', read);
    return () => {
      controller.abort();
      document.removeEventListener('visibilitychange', read);
      window.removeEventListener('focus', read);
    };
  }, [id, refresh, opened]);

  // Fetch the live tail before subscribing. A long thread must not replay an
  // entire archived stream from event zero every time it is reopened.
  const watch = !!thread && thread.session.id === id && (hasJobs || opened);
  useEffect(() => {
    setReconnecting(false);
    if (!id || !watch) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let update: ReturnType<typeof setTimeout> | undefined;
    let attempt = 0;
    const snapshot = async () => {
      try {
        await refresh(id, signal);
        if (!signal.aborted) setReconnecting(false);
      } catch (e) {
        if (!signal.aborted && e instanceof ApiError && [401,403,404].includes(e.status)) {
          setThread(null);
          setError(failure(e));
          controller.abort();
        }
      }
    };
    const reconnect = async () => {
      if (signal.aborted) return;
      try {
        await api.stream(id, streamCursor.current, signal, event => {
          if (signal.aborted || current.current !== id) return;
          attempt = 0;
          setReconnecting(false);
          if (event.type === 'assistant.text_delta' || event.type === 'assistant.content_restricted') {
            setThread(old => old ? applyEvent(old, event) : old);
          } else if (event.type === 'assistant.turn_state' && ['completed', 'stopped', 'failed', 'interrupted'].includes(event.payload.status || '')) {
            clearTimeout(update);
            update = undefined;
            void snapshot();
          } else if (event.type !== 'assistant.usage' && !update) {
            update = setTimeout(() => { update = undefined; void snapshot(); }, 80);
          }
        });
      } catch { /* reconnect from a durable cursor, never resubmit a turn */ }
      if (!signal.aborted) {
        setReconnecting(true);
        await snapshot();
        if (!signal.aborted) timer = setTimeout(reconnect, Math.min(12000, 650 * 2 ** attempt++));
      }
    };
    void reconnect();
    return () => { controller.abort(); clearTimeout(timer); clearTimeout(update); };
  }, [id, api, watch, refresh]);

  // Changing from waiting_task to streaming must not abort an in-flight
  // completion snapshot. Reconcile counts independently of the SSE lifetime.
  useEffect(() => {
    if (!id || !watch) return;
    const controller = new AbortController();
    const interval = setInterval(() => {
      if (!document.hidden) void refresh(id, controller.signal).catch(() => {});
    }, delegated ? 3000 : hasJobs ? 12000 : 45000);
    return () => { controller.abort(); clearInterval(interval); };
  }, [id, watch, refresh, delegated, hasJobs]);

  function choose(session?: ChatSession) {
    if (sendLock.current || (session && session.id === current.current)) return;
    drafts.current.set(id || '', draft);
    const newId = session?.id || '';
    const saved = drafts.current.get(newId);
    setDraft(saved || blank());
    current.current = newId;
    key.current = crypto.randomUUID();
    streamCursor.current = 0;
    setError('');
    setThread(null);
    setSelected(session);
    if (!session) {
      setProvider(connection?.id || '');
      setGrant(permission?.id || '');
    }
  }

  function change(changes: Partial<Draft>) {
    setDraft(old => ({ ...old, ...changes, key: crypto.randomUUID() }));
  }

  async function ensureSession() {
    if (selected) return selected;
    const session = await api.open(providerId, grantId, key.current);
    if (!active.current) throw new DOMException('Workspace changed', 'AbortError');
    drafts.current.delete('');
    current.current = session.id;
    setSelected(session);
    return session;
  }

  async function send() {
    const text = draft.text.trim();
    if (sendLock.current || !text || setup || !directory || loading) return;
    const {tokenLimit, costLimit, currency} = draft;
    if (tokenLimit && (!/^[1-9]\d{2,8}$/.test(tokenLimit) || Number(tokenLimit) > 100000000))
      return setError('Set a whole token limit from 100 to 100,000,000 or leave it blank.');
    if (costLimit && (!/^(?:0|[1-9]\d{0,11})(?:\.\d{1,15})?$/.test(costLimit) || !/^[A-Z]{3}$/.test(currency)))
      return setError('Check the amount and three-letter currency under Choose mode.');
    sendLock.current = true;
    setPending(text);
    setBusy(true);
    setError('');
    let accepted = false;
    const files = draft.files.map(f => ({...f}));
    try {
      const session = await ensureSession();
      await api.turn(session.id, text, draft.mode, files, draft.key, {
        token_budget: tokenLimit ? Number(tokenLimit) : undefined,
        cost_budget: costLimit ? {amount:costLimit, currency} : undefined,
      });
      if (!active.current || current.current !== session.id) return;
      accepted = true;
      drafts.current.delete(session.id);
      setDraft({ ...blank(), mode: draft.mode });
      await refresh(session.id);
    } catch (e) {
      if (!accepted) setDraft(old => ({...old, files}));
      setError(accepted ? 'Message received. Refresh the chat to load the reply.' : failure(e));
    } finally {
      setPending('');
      sendLock.current = false;
      setBusy(false);
    }
  }

  async function run(action: () => Promise<unknown>) {
    if (sendLock.current) return;
    sendLock.current = true;
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (e) { setError(failure(e)); }
    finally { setBusy(false); sendLock.current = false; }
  }
  const control = (turn: string, action: 'stop' | 'resume') => run(async () => {
    await api.control(turn, action);
    if (id) await refresh(id);
  });
  const older = () => run(async () => {
    if (!id || !thread?.next_before) return;
    const prev = await api.thread(id, thread.next_before);
    if (current.current !== id) return;
    setThread(old => !old ? old : ({
      ...old, next_before: prev.next_before,
      messages: [...prev.messages.filter(m => m.sequence < old.messages[0].sequence), ...old.messages],
    }));
  });
  const retry = () => run(async () => { await load(); if (id) await refresh(id); });
  return { api, directory, selected, thread, messages, jobs, draft, pending, error, setup, grantId, providerId,
    connection, permission, loading, busy, reconnecting, setGrant, setProvider, choose, change, send, control,
    older, retry, setError, load, refresh, ensureSession };
}

export type Conversation = ReturnType<typeof useConversation>;
