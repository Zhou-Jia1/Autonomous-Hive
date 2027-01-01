/** The offline tour has no account, transport, secrets, persistent storage or model. */
import type { ChatDirectory, ChatEvent, ChatMessage, ChatMode, ChatSession, MemoryOverview, Preference, Thread } from './conversation';

const timestamp = () => new Date().toISOString();
const id = () => crypto.randomUUID();

export class DemoConversationApi {
  private readonly sessions = new Map<string, Thread>();
  private readonly notify = new Map<string, Set<(e: ChatEvent) => void>>();
  private readonly scheduled = new Map<string, ReturnType<typeof setTimeout>>();
  private readonly memoriesById = new Map<string, Preference>();

  async directory(): Promise<ChatDirectory> {
    return {enabled: true, assistant_id: 'tour', next_offset: null,
      sessions: Array.from(this.sessions.values(), t => structuredClone(t.session)).reverse(),
      providers:[{id:'local', name:'Tour', model:'Scripted · no model'}],
      grants:[{id:'demo', name:'Offline'}]};
  }

  async open(provider_id: string, grant_id: string): Promise<ChatSession> {
    const session = {id:id(), assistant_id:'tour', title:'New demo chat', updated_at:timestamp(), provider_id, grant_id};
    this.sessions.set(session.id, {session, messages: [], cursor: 0, next_before: null});
    return structuredClone(session);
  }

  async thread(key: string) { return structuredClone(this.sessions.get(key)!); }

  private emit(t: Thread) {
    t.session.updated_at = timestamp();
    const event = {id:++t.cursor, type:'chat.refresh', payload:{session_id:t.session.id}};
    this.notify.get(t.session.id)?.forEach(send => send(event));
  }

  async turn(key: string, content: string, mode: ChatMode) {
    const t = this.sessions.get(key)!;
    if (!t.messages.length) t.session.title = content.slice(0, 64);
    const shared = {mode, turn_id:id(), created_at:timestamp()};
    const msg: ChatMessage = {...shared, id:id(), role:'assistant', status:'queued', content:'', sequence:t.messages.length+2};
    t.messages.push({...shared, id:id(), role:'user', status:'completed', content, sequence:t.messages.length+1}, msg);
    const remember = /^remember\s*:\s*(.+)$/i.exec(content);
    if (remember) {
      await this.remember('tour', remember[1].slice(0,600));
      msg.content = 'Saved for this offline tour. Reload the page to clear it.';
      msg.status = 'completed';
      this.emit(t);
      return;
    }
    if (mode !== 'direct') {
      msg.swarm = {id:shared.turn_id, status:'running', total:3, done:0,
        workers:['Read the release brief', 'Draft the launch checklist', 'Verify every claim'].map((title, i) => ({
          id:id(), title, review:i === 2, status:'pending',
        }))};
    }
    this.play(t, msg);
  }

  private play(t: Thread, msg: ChatMessage) {
    const step = () => {
      this.scheduled.delete(msg.turn_id);
      const job = msg.swarm;
      if (job && job.done < job.total) {
        msg.status = 'waiting_task';
        job.status = 'running';
        const worker = job.workers[job.done];
        if (worker.status === 'running') { worker.status = 'completed'; job.done++; }
        else worker.status = 'running';
        this.scheduled.set(msg.turn_id, setTimeout(step, 540));
      } else {
        if (job) job.status = 'completed';
        msg.status = 'completed';
        msg.content = job
          ? '**Example handoff**\nThe draft is ready for review. Check the archive, verify its checksum and try the offline console before publishing.\n\nThis is a scripted tour. No work was sent or executed.'
          : 'This is a scripted Direct reply. In a live hive, Direct answers without tools. Choose Swarm to preview a three-worker handoff.';
        const preference = Array.from(this.memoriesById.values()).at(-1);
        if (preference) msg.content += '\n\nDemo preference: ' + preference.content;
      }
      this.emit(t);
    };
    step();
  }

  async control(turn: string, action: 'stop' | 'resume') {
    for (const t of this.sessions.values()) {
      const msg = t.messages.find(m => m.role === 'assistant' && m.turn_id === turn);
      if (!msg || msg.status === 'completed') continue;
      clearTimeout(this.scheduled.get(turn));
      this.scheduled.delete(turn);
      if (action === 'resume') this.play(t, msg);
      else {
        msg.status = 'stopped';
        msg.error = 'Tour paused.';
        if (msg.swarm) msg.swarm.status = 'paused';
        this.emit(t);
      }
      if (action === 'resume') delete msg.error;
    }
  }

  async memories(): Promise<MemoryOverview> {
    return {items: structuredClone([...this.memoriesById.values()]), suggestions:[], next_offset:null};
  }
  async remember(_assistant: string, content: string) {
    const key = id();
    this.memoriesById.set(key, {id:key, content, version:1});
  }
  async edit(m: Preference, content: string) { this.memoriesById.set(m.id, {...m, content, version:m.version+1}); }
  async forget(m: Preference) { this.memoriesById.delete(m.id); }

  async stream(key: string, cursor: number, signal: AbortSignal, onEvent: (e: ChatEvent) => void) {
    if (signal.aborted) return;
    const subscribers = this.notify.get(key) ?? new Set();
    this.notify.set(key, subscribers);
    subscribers.add(onEvent);
    const last = this.sessions.get(key)!.cursor;
    if (last > cursor) onEvent({id:last, type:'chat.refresh', payload:{session_id:key}});
    await new Promise<void>(resolve => {
      const finish = () => { subscribers.delete(onEvent); resolve(); };
      if (signal.aborted) finish();
      else signal.addEventListener('abort', finish, {once:true});
    });
  }
}
