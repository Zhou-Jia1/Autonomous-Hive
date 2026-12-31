import { countLabel } from '../i18n/en';
/**
 * HiveSimulator — a deterministic, framework-free model of a multi-agent
 * cluster. It emits frames that conform to the Hive Protocol (src/protocol),
 * so it can stand in for a real backend both in the browser (MockTransport)
 * and over a socket (server/mock-server.ts).
 *
 * All data it produces is synthetic and is labelled `mode: "simulated"`.
 */
import {
  PROTOCOL_VERSION,
  type Agent,
  type AgentState,
  type Caste,
  type ClusterInfo,
  type Command,
  type EventData,
  type EventOf,
  type HiveEvent,
  type HiveEventType,
  type MessageKind,
  type Metrics,
  type Task,
} from '../protocol/schema';
import { Rng } from './rng';
import { CASTE_NAME, CASTE_PREFIX, FAILURES, LOGS, MODELS, OBJECTIVES, QUERIES, TASKS } from './vocab';

export interface SimOptions {
  seed?: number;
  clusterName?: string;
  colony?: Partial<Record<Caste, number>>;
  /** Number of auto-generated objectives kept in flight (0 disables). */
  autoObjectives?: number;
  /** Probability that a subtask fails and is retried. */
  failureRate?: number;
  /** Wall-clock origin for timestamps (ms since epoch). */
  startTime?: number;
}

export interface SimCommandResult {
  ok: boolean;
  error?: string;
  ref?: string;
}

interface SimAgent {
  a: Agent;
  busy: boolean;
  task: string | null;
  pausePending: boolean;
  retirePending: boolean;
  lastDispatch: number;
}

/**
 * Invariant: `t` only ever reflects what has already been emitted as events,
 * so a snapshot taken at any moment agrees with the event stream up to its seq.
 * In-flight intent (a delegation on its way, a result being reported) lives in
 * `agent` / `finishing` until the matching event goes out.
 */
interface SimTask {
  t: Task;
  objective: string;
  duration: number;
  lastTick: number;
  tokens: number;
  waiting: boolean;
  reported: boolean;
  retries: number;
  /** Agent reserved for this task (delegation may still be in flight). */
  agent: string | null;
  /** Result is travelling back to the orchestrator. */
  finishing: boolean;
}

interface SimObjective {
  rootId: string;
  phases: string[][];
  phase: number;
  consensusPhase: number;
  consensusPassed: boolean;
  revisions: number;
  state: 'planning' | 'running' | 'consensus' | 'done' | 'failed' | 'cancelled';
}

interface Timer {
  at: number;
  seq: number;
  fn: () => void;
}

const DEFAULT_COLONY: Record<Caste, number> = {
  orchestrator: 1,
  scout: 8,
  forager: 16,
  builder: 10,
  guard: 8,
  keeper: 6,
};

/** Seconds of focused work per task, by caste. */
const DURATION: Record<Caste, [number, number]> = {
  orchestrator: [2, 4],
  scout: [4, 9],
  forager: [2.5, 6],
  builder: [6, 12],
  guard: [3, 6.5],
  keeper: [2, 4],
};

const LOAD: Record<AgentState, [number, number]> = {
  idle: [0.02, 0.06],
  thinking: [0.42, 0.62],
  acting: [0.7, 0.96],
  waiting: [0.22, 0.34],
  blocked: [0.1, 0.2],
  paused: [0, 0],
  offline: [0, 0],
};

const TOKEN_RATE: Partial<Record<AgentState, [number, number]>> = {
  thinking: [30, 80],
  acting: [60, 150],
  waiting: [2, 8],
};

const MAX_AGENTS = 120;
const KEEP_OBJECTIVES = 16;

const pad2 = (n: number) => String(n).padStart(2, '0');
const r3 = (n: number) => Math.round(n * 1000) / 1000;

export class HiveSimulator {
  readonly cluster: ClusterInfo;

  private rng: Rng;
  private t = 0;
  private readonly t0: number;
  private seq = 0;
  private timerSeq = 0;
  private timers: Timer[] = [];
  private listeners = new Set<(e: HiveEvent) => void>();

  private agents = new Map<string, SimAgent>();
  private tasks = new Map<string, SimTask>();
  private objectives = new Map<string, SimObjective>();
  private counters: Record<Caste, number> = {
    orchestrator: 0,
    scout: 0,
    forager: 0,
    builder: 0,
    guard: 0,
    keeper: 0,
  };
  private n = { task: 0, msg: 0, obj: 0, cons: 0 };
  private recent: { at: number; ms: number; ok: boolean }[] = [];
  private tokenRate = 0;
  private autoObjectives: number;
  private failureRate: number;
  private spawnPending = false;
  private deck: string[] = [];
  private orcId = '';

  constructor(opts: SimOptions = {}) {
    const seed = opts.seed ?? 7;
    this.rng = new Rng(seed);
    this.t0 = opts.startTime ?? Date.now();
    this.autoObjectives = opts.autoObjectives ?? 2;
    this.failureRate = opts.failureRate ?? 0.045;
    this.cluster = {
      id: `sim-${seed}`,
      name: opts.clusterName ?? 'colony-alpha',
      mode: 'simulated',
      startedAt: this.t0,
      region: 'Local',
    };

    const colony = { ...DEFAULT_COLONY, ...opts.colony, orchestrator: 1 };
    for (const caste of Object.keys(colony) as Caste[]) {
      for (let i = 0; i < colony[caste]; i++) this.createAgent(caste);
    }

    // periodic processes
    this.every(1, () => this.emitMetrics());
    this.every(6, () => this.message(this.orcId, '*', 'heartbeat', undefined, 'Heartbeat'));
    this.every(1, () => this.maybeSpawnObjective());
    this.after(this.rng.range(6, 10), () => this.randomLog());

    // get the colony busy quickly
    if (this.autoObjectives > 0) {
      this.after(0.6, () => this.createObjective(this.nextTitle(), 'normal'));
      if (this.autoObjectives > 1) this.after(3.5, () => this.createObjective(this.nextTitle(), 'normal'));
    }
  }

  /* ---------------------------------------------------------------- */
  /* Public API                                                         */
  /* ---------------------------------------------------------------- */

  onEvent(cb: (e: HiveEvent) => void): () => void {
    this.listeners.add(cb);
    return () => this.listeners.delete(cb);
  }

  get lastSeq(): number {
    return this.seq;
  }

  get now(): number {
    return this.t0 + this.t * 1000;
  }

  setAutoObjectives(n: number) {
    this.autoObjectives = Math.max(0, Math.min(6, Math.round(n)));
  }

  /** Full state as a snapshot frame. Its seq is the last emitted seq. */
  snapshot(): EventOf<'cluster.snapshot'> {
    const liveObjectives = new Set(this.objectives.keys());
    const tasks: Task[] = [];
    for (const st of this.tasks.values()) {
      if (liveObjectives.has(st.objective)) tasks.push({ ...st.t });
    }
    return {
      v: PROTOCOL_VERSION,
      seq: this.seq,
      ts: Math.round(this.now),
      type: 'cluster.snapshot',
      data: {
        cluster: { ...this.cluster },
        agents: [...this.agents.values()].map((s) => cloneAgent(s.a)),
        tasks,
        metrics: this.metrics(),
      },
    };
  }

  /** Advance simulated time by `dt` seconds. */
  step(dt: number) {
    if (!(dt > 0)) return;
    const start = this.t;
    const end = start + Math.min(dt, 0.5);
    while (this.timers.length && this.timers[0].at <= end) {
      const tm = this.timers.shift()!;
      if (tm.at > this.t) this.t = tm.at;
      tm.fn();
    }
    this.t = end;
    this.accrueTokens(end - start);
    this.dispatch();
  }

  handle(cmd: Command): SimCommandResult {
    switch (cmd.type) {
      case 'objective.submit': {
        const text = cmd.text.replace(/\s+/g, ' ').trim().slice(0, 200);
        if (!text) return { ok: false, error: 'Enter an objective.' };
        const ref = this.createObjective(text, cmd.priority ?? 'high');
        return { ok: true, ref };
      }
      case 'agent.pause': {
        const ag = this.agents.get(cmd.agentId);
        if (!ag) return { ok: false, error: 'Unknown agent' };
        if (ag.a.caste === 'orchestrator') return { ok: false, error: 'The orchestrator cannot be paused' };
        if (ag.a.state === 'paused') return { ok: true };
        if (ag.busy) {
          ag.pausePending = true;
          this.log('info', `${ag.a.name} will pause after this task`, ag.a.id);
        } else this.setState(ag, 'paused', null, 'Paused by operator');
        return { ok: true };
      }
      case 'agent.resume': {
        const ag = this.agents.get(cmd.agentId);
        if (!ag) return { ok: false, error: 'Unknown agent' };
        if (ag.pausePending) {
          ag.pausePending = false;
          return { ok: true };
        }
        if (ag.a.state !== 'paused') return { ok: false, error: 'Agent is not paused' };
        this.setState(ag, 'idle', null, 'Resumed by operator');
        return { ok: true };
      }
      case 'agent.spawn': {
        if (cmd.caste === 'orchestrator') return { ok: false, error: 'Only one orchestrator is supported' };
        if (this.agents.size >= MAX_AGENTS) return { ok: false, error: `Colony is at capacity (${MAX_AGENTS})` };
        const ag = this.createAgent(cmd.caste);
        this.emit('agent.joined', { agent: cloneAgent(ag.a) });
        this.log('info', `${ag.a.name} joined the colony`, ag.a.id);
        return { ok: true, ref: ag.a.id };
      }
      case 'agent.retire': {
        const ag = this.agents.get(cmd.agentId);
        if (!ag) return { ok: false, error: 'Unknown agent' };
        if (ag.a.caste === 'orchestrator') return { ok: false, error: 'The orchestrator cannot be retired' };
        if (ag.busy) {
          ag.retirePending = true;
          this.log('info', `${ag.a.name} will retire after this task`, ag.a.id);
        } else this.removeAgent(ag, 'Retired by operator');
        return { ok: true };
      }
      case 'task.cancel': {
        const st = this.tasks.get(cmd.taskId);
        if (!st) return { ok: false, error: 'Unknown task' };
        if (isTerminal(st.t.status)) return { ok: false, error: `Task is already ${st.t.status}` };
        if (st.finishing) return { ok: false, error: 'Task is already completing' };
        const obj = this.objectives.get(st.objective);
        if (st.t.id === st.objective && obj) this.cancelObjective(obj, 'Cancelled by operator');
        else {
          this.cancelTask(st, 'Cancelled by operator');
          if (obj) this.advance(obj);
        }
        return { ok: true };
      }
    }
  }

  /* ---------------------------------------------------------------- */
  /* Event + timer plumbing                                             */
  /* ---------------------------------------------------------------- */

  private emit<T extends HiveEventType>(type: T, data: EventData<T>) {
    const e = { v: PROTOCOL_VERSION, seq: ++this.seq, ts: Math.round(this.now), type, data } as unknown as HiveEvent;
    for (const l of this.listeners) l(e);
  }

  private after(sec: number, fn: () => void) {
    const at = this.t + Math.max(0, sec);
    const tm: Timer = { at, seq: ++this.timerSeq, fn };
    let lo = 0;
    let hi = this.timers.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (this.timers[mid].at <= at) lo = mid + 1;
      else hi = mid;
    }
    this.timers.splice(lo, 0, tm);
  }

  private every(sec: number, fn: () => void) {
    const loop = () => {
      fn();
      this.after(sec, loop);
    };
    this.after(sec, loop);
  }

  private flight() {
    return this.rng.range(0.6, 1.0);
  }

  private message(from: string, to: string, kind: MessageKind, taskId?: string, summary?: string) {
    this.emit('message.sent', {
      id: `m-${(++this.n.msg).toString(36)}`,
      from,
      to,
      kind,
      ...(taskId ? { taskId } : {}),
      ...(summary ? { summary: summary.slice(0, 240) } : {}),
      bytes: Math.round(this.rng.range(200, kind === 'report' ? 9000 : 2400)),
    });
  }

  private log(level: 'info' | 'warn' | 'error', text: string, agentId?: string) {
    this.emit('log', { level, text, ...(agentId ? { agentId } : {}) });
  }

  /* ---------------------------------------------------------------- */
  /* Agents                                                             */
  /* ---------------------------------------------------------------- */

  private createAgent(caste: Caste): SimAgent {
    const n = ++this.counters[caste];
    const id = `${CASTE_PREFIX[caste]}-${pad2(n)}`;
    const a: Agent = {
      id,
      name: caste === 'orchestrator' ? "Orchestrator" : `${CASTE_NAME[caste]} ${pad2(n)}`,
      caste,
      state: 'idle',
      model: this.rng.pick(MODELS[caste]),
      taskId: null,
      load: r3(this.rng.range(...LOAD.idle)),
      stats: { done: 0, failed: 0, tokens: 0 },
    };
    const sa: SimAgent = { a, busy: false, task: null, pausePending: false, retirePending: false, lastDispatch: -1 };
    this.agents.set(id, sa);
    if (caste === 'orchestrator') this.orcId = id;
    return sa;
  }

  private removeAgent(ag: SimAgent, reason: string) {
    this.agents.delete(ag.a.id);
    this.emit('agent.left', { id: ag.a.id, reason });
  }

  private setState(ag: SimAgent, state: AgentState, taskId: string | null, detail?: string) {
    ag.a.state = state;
    ag.a.taskId = taskId;
    ag.a.load = r3(this.rng.range(...LOAD[state]));
    this.emit('agent.state', {
      id: ag.a.id,
      state,
      taskId,
      load: ag.a.load,
      ...(detail ? { detail } : {}),
    });
  }

  private release(ag: SimAgent) {
    ag.busy = false;
    ag.task = null;
    if (!this.agents.has(ag.a.id)) return;
    if (ag.retirePending) return this.removeAgent(ag, 'Retired by operator');
    if (ag.pausePending) {
      ag.pausePending = false;
      return this.setState(ag, 'paused', null, 'Paused by operator');
    }
    this.setState(ag, 'idle', null);
  }

  private pickAgent(caste: Caste): SimAgent | null {
    let best: SimAgent | null = null;
    let bestScore = Infinity;
    for (const ag of this.agents.values()) {
      if (ag.a.caste !== caste || ag.busy || ag.a.state !== 'idle' || ag.retirePending || ag.pausePending) continue;
      const score = ag.lastDispatch + this.rng.range(0, 4);
      if (score < bestScore) {
        bestScore = score;
        best = ag;
      }
    }
    return best;
  }

  private randomAgent(caste: Caste, exclude?: string): SimAgent | null {
    const pool = [...this.agents.values()].filter(
      (a) => a.a.caste === caste && a.a.id !== exclude && a.a.state !== 'offline' && a.a.state !== 'paused',
    );
    return pool.length ? this.rng.pick(pool) : null;
  }

  private refreshOrchestrator() {
    const orc = this.agents.get(this.orcId);
    if (!orc) return;
    let planning = 0;
    let running = 0;
    for (const o of this.objectives.values()) {
      if (o.state === 'planning') planning++;
      else if (o.state === 'running' || o.state === 'consensus') running++;
    }
    const want: AgentState = planning ? 'thinking' : running ? 'acting' : 'idle';
    if (orc.a.state !== want) {
      const detail =
        want === 'thinking' ? 'Planning objective' : want === 'acting' ? `Coordinating ${countLabel(running, 'objective')}` : undefined;
      this.setState(orc, want, null, detail);
    }
  }

  private accrueTokens(dt: number) {
    let rate = 0;
    for (const ag of this.agents.values()) {
      const band = TOKEN_RATE[ag.a.state];
      if (!band) continue;
      const r = this.rng.range(band[0], band[1]);
      rate += r;
      // agent totals are credited on task.completed, matching the client reducer
      if (ag.task) {
        const st = this.tasks.get(ag.task);
        if (st) st.tokens += r * dt;
      }
    }
    this.tokenRate = this.tokenRate * 0.8 + rate * 0.2;
  }

  /* ---------------------------------------------------------------- */
  /* Objectives                                                         */
  /* ---------------------------------------------------------------- */

  private nextTitle(): string {
    if (!this.deck.length) this.deck = this.rng.shuffle([...OBJECTIVES]);
    return this.deck.pop()!;
  }

  private maybeSpawnObjective() {
    if (this.autoObjectives <= 0 || this.spawnPending) return;
    let active = 0;
    for (const o of this.objectives.values()) {
      if (o.state === 'planning' || o.state === 'running' || o.state === 'consensus') active++;
    }
    if (active >= this.autoObjectives) return;
    this.spawnPending = true;
    this.after(this.rng.range(2, 6), () => {
      this.spawnPending = false;
      this.createObjective(this.nextTitle(), 'normal');
    });
  }

  private createObjective(title: string, priority: 'low' | 'normal' | 'high'): string {
    const id = `o-${++this.n.obj}`;
    const root: Task = {
      id,
      parentId: null,
      title,
      caste: 'orchestrator',
      status: 'running',
      assignee: this.orcId,
      progress: 0,
      priority,
      phase: 0,
      createdAt: Math.round(this.now),
      startedAt: Math.round(this.now),
    };
    this.tasks.set(id, this.wrap(root, id));
    const obj: SimObjective = {
      rootId: id,
      phases: [],
      phase: 0,
      consensusPhase: 0,
      consensusPassed: false,
      revisions: 0,
      state: 'planning',
    };
    this.objectives.set(id, obj);
    this.emit('task.created', { task: { ...root } });
    this.log('info', `Objective received: ${title}`, this.orcId);
    this.refreshOrchestrator();
    this.after(this.rng.range(1.2, 2.2), () => this.plan(obj));
    this.pruneObjectives();
    return id;
  }

  private plan(obj: SimObjective) {
    if (obj.state !== 'planning') return;
    const take = (caste: Exclude<Caste, 'orchestrator'>, a: number, b: number) =>
      this.rng.shuffle([...TASKS[caste]]).slice(0, this.rng.int(a, b));
    const survey: [Caste, string][] = take('scout', 1, 3).map((t) => ['scout', t]);
    if (this.rng.chance(0.6)) survey.push(['keeper', "Recall related episodes"]);
    const gather: [Caste, string][] = take('forager', 2, 4).map((t, i) => [
      'forager',
      t === 'Execute test shard' ? `${t} ${i + 1}/8` : t,
    ]);
    const synth: [Caste, string][] = take('builder', 1, 2).map((t) => ['builder', t]);
    const verify: [Caste, string][] = take('guard', 1, 2).map((t) => ['guard', t]);
    const archive: [Caste, string][] = [['keeper', this.rng.pick(["Index new artifacts", "Write summary to long-term memory"])]];

    const phases = [survey, gather, synth, verify, archive];
    obj.phases = phases.map((specs, p) => specs.map(([caste, title]) => this.createSubtask(obj, caste, title, p)));
    obj.consensusPhase = 4;
    obj.state = 'running';
    const total = obj.phases.reduce((n, p) => n + p.length, 0);
    this.log('info', `Planned ${countLabel(total, 'subtask')} across ${countLabel(phases.length, 'stage')}`, this.orcId);
    this.refreshOrchestrator();
  }

  private createSubtask(obj: SimObjective, caste: Caste, title: string, phase: number, retries = 0): string {
    const root = this.tasks.get(obj.rootId)!.t;
    const id = `t-${(++this.n.task).toString(36)}`;
    const task: Task = {
      id,
      parentId: obj.rootId,
      title,
      caste,
      status: 'queued',
      assignee: null,
      progress: 0,
      priority: root.priority,
      phase,
      createdAt: Math.round(this.now),
    };
    const st = this.wrap(task, obj.rootId);
    st.retries = retries;
    this.tasks.set(id, st);
    this.emit('task.created', { task: { ...task } });
    return id;
  }

  private wrap(t: Task, objective: string): SimTask {
    return { t, objective, duration: 1, lastTick: 0, tokens: 0, waiting: false, reported: false, retries: 0, agent: null, finishing: false };
  }

  private dispatch() {
    const order = [...this.objectives.values()]
      .filter((o) => o.state === 'running')
      .sort((a, b) => prio(this.tasks.get(b.rootId)!.t.priority) - prio(this.tasks.get(a.rootId)!.t.priority));
    for (const obj of order) {
      const ids = obj.phases[obj.phase];
      if (!ids) continue;
      for (const id of ids) {
        const st = this.tasks.get(id);
        if (!st || st.t.status !== 'queued' || st.agent) continue;
        const ag = this.pickAgent(st.t.caste);
        if (ag) this.delegate(st, ag);
      }
    }
  }

  private live(st: SimTask, ag: SimAgent) {
    return !isTerminal(st.t.status) && !st.finishing && ag.task === st.t.id && this.agents.has(ag.a.id);
  }

  private delegate(st: SimTask, ag: SimAgent) {
    ag.busy = true;
    ag.task = st.t.id;
    ag.lastDispatch = this.t;
    st.agent = ag.a.id;
    this.message(this.orcId, ag.a.id, 'delegate', st.t.id, st.t.title);
    this.after(this.flight(), () => {
      if (!this.live(st, ag)) return;
      st.t.status = 'assigned';
      st.t.assignee = ag.a.id;
      this.emit('task.assigned', { id: st.t.id, agentId: ag.a.id });
      this.setState(ag, 'thinking', st.t.id, 'Reading the brief');
      this.after(this.rng.range(0.6, 2.0), () => this.beginWork(st, ag));
    });
  }

  private beginWork(st: SimTask, ag: SimAgent) {
    if (!this.live(st, ag)) return;
    st.t.status = 'running';
    st.t.startedAt = Math.round(this.now);
    st.t.progress = 0.02;
    st.duration = this.rng.range(...DURATION[st.t.caste]);
    st.lastTick = this.t;
    this.setState(ag, 'acting', st.t.id);
    this.emit('task.progress', { id: st.t.id, progress: st.t.progress });
    if (this.rng.chance(0.55)) this.after(st.duration * this.rng.range(0.2, 0.6), () => this.query(st, ag));
    this.after(this.rng.range(0.5, 1.0), () => this.tick(st, ag));
  }

  private tick(st: SimTask, ag: SimAgent) {
    if (!this.live(st, ag)) return;
    if (st.waiting) {
      st.lastTick = this.t;
      this.after(0.3, () => this.tick(st, ag));
      return;
    }
    st.t.progress = Math.min(1, st.t.progress + ((this.t - st.lastTick) / st.duration) * this.rng.range(0.7, 1.3));
    st.lastTick = this.t;
    if (st.t.progress >= 1) return this.finish(st, ag);
    this.emit('task.progress', { id: st.t.id, progress: r3(st.t.progress) });
    this.after(this.rng.range(0.6, 1.2), () => this.tick(st, ag));
  }

  private query(st: SimTask, ag: SimAgent) {
    if (!this.live(st, ag) || st.waiting) return;
    const target = this.randomAgent(this.rng.pick(QUERIES[st.t.caste]), ag.a.id);
    if (!target) return;
    const wait = this.rng.chance(0.45);
    this.message(ag.a.id, target.a.id, 'query', st.t.id, `Context requested: ${st.t.title}`);
    if (wait) {
      st.waiting = true;
      this.setState(ag, 'waiting', st.t.id, `Waiting for ${target.a.name}`);
    }
    this.after(this.flight() + this.rng.range(0.3, 1.1), () => {
      if (!this.agents.has(target.a.id) || !this.agents.has(ag.a.id)) {
        st.waiting = false;
        return;
      }
      this.message(target.a.id, ag.a.id, 'report', st.t.id, 'Context returned');
      this.after(this.flight(), () => {
        if (st.waiting && this.live(st, ag)) {
          st.waiting = false;
          st.lastTick = this.t;
          this.setState(ag, 'acting', st.t.id);
        }
      });
    });
  }

  private finish(st: SimTask, ag: SimAgent) {
    const obj = this.objectives.get(st.objective);
    const durationMs = Math.round(this.now - (st.t.startedAt ?? st.t.createdAt));
    if (this.rng.chance(this.failureRate)) {
      st.t.status = 'failed';
      st.t.endedAt = Math.round(this.now);
      this.emit('task.failed', { id: st.t.id, error: this.rng.pick(FAILURES), retryable: true });
      this.recent.push({ at: this.t, ms: durationMs, ok: false });
      ag.a.stats.failed++;
      ag.task = null;
      this.setState(ag, 'blocked', null, 'Last task failed');
      this.after(this.rng.range(1.5, 2.6), () => {
        if (ag.a.state === 'blocked' && !ag.task) this.release(ag);
      });
      if (obj && (obj.state === 'running' || obj.state === 'consensus')) {
        const base = st.t.title.replace(/ · retry \d+$/, '');
        const retryId = this.createSubtask(obj, st.t.caste, `${base} · retry ${st.retries + 1}`, st.t.phase ?? obj.phase, st.retries + 1);
        const list = obj.phases[st.t.phase ?? obj.phase];
        const i = list?.indexOf(st.t.id) ?? -1;
        if (list && i >= 0) list[i] = retryId;
        this.log('warn', `“${base}” failed and was requeued`, this.orcId);
      }
      return;
    }

    st.finishing = true;
    const tokens = Math.round(st.tokens);
    this.message(ag.a.id, this.orcId, 'report', st.t.id, `Result: ${st.t.title}`);
    this.release(ag);
    this.after(this.flight(), () => {
      st.finishing = false;
      st.reported = true;
      st.t.status = 'done';
      st.t.progress = 1;
      st.t.endedAt = Math.round(this.now);
      ag.a.stats.done++;
      ag.a.stats.tokens += tokens;
      this.recent.push({ at: this.t, ms: durationMs, ok: true });
      this.emit('task.completed', {
        id: st.t.id,
        durationMs,
        tokens,
        summary: `${st.t.title} · Approved`,
      });
      if (obj) this.advance(obj);
    });
  }

  private cancelTask(st: SimTask, reason: string) {
    if (st.finishing) return; // result already on its way; let it land
    const was = st.agent ? this.agents.get(st.agent) : undefined;
    st.t.status = 'cancelled';
    st.t.endedAt = Math.round(this.now);
    st.waiting = false;
    this.emit('task.cancelled', { id: st.t.id, reason });
    if (was && was.task === st.t.id) this.release(was);
  }

  private cancelObjective(obj: SimObjective, reason: string) {
    for (const phase of obj.phases) {
      for (const id of phase) {
        const st = this.tasks.get(id);
        if (st && !isTerminal(st.t.status)) this.cancelTask(st, reason);
      }
    }
    obj.state = 'cancelled';
    const root = this.tasks.get(obj.rootId)!;
    if (!isTerminal(root.t.status)) {
      root.t.status = 'cancelled';
      root.t.endedAt = Math.round(this.now);
      this.emit('task.cancelled', { id: obj.rootId, reason });
    }
    this.refreshOrchestrator();
  }

  /** Called whenever a subtask settles; moves the objective forward. */
  private advance(obj: SimObjective) {
    if (obj.state !== 'running') return;
    const root = this.tasks.get(obj.rootId)!;
    let total = 0;
    let settled = 0;
    for (const phase of obj.phases) {
      for (const id of phase) {
        total++;
        const s = this.tasks.get(id);
        if (s && (s.reported || s.t.status === 'cancelled')) settled++;
      }
    }
    const progress = total ? r3(settled / total) : 0;
    if (progress !== root.t.progress && progress < 1) {
      root.t.progress = progress;
      this.emit('task.progress', { id: obj.rootId, progress });
    }

    const ids = obj.phases[obj.phase] ?? [];
    const phaseDone = ids.every((id) => {
      const s = this.tasks.get(id);
      return !s || s.reported || s.t.status === 'cancelled';
    });
    if (!phaseDone) return;
    obj.phase++;
    if (obj.phase === obj.consensusPhase && !obj.consensusPassed) return this.openConsensus(obj);
    if (obj.phase >= obj.phases.length) return this.completeObjective(obj);
    root.t.phase = obj.phase;
  }

  private openConsensus(obj: SimObjective) {
    obj.state = 'consensus';
    const root = this.tasks.get(obj.rootId)!;
    const pool = this.rng.shuffle(
      [...this.agents.values()].filter((a) => a.a.caste === 'guard' && a.a.state !== 'offline' && a.a.state !== 'paused'),
    );
    const voters = pool.slice(0, Math.min(3, pool.length));
    if (!voters.length) {
      obj.consensusPassed = true;
      obj.state = 'running';
      return;
    }
    const id = `c-${++this.n.cons}`;
    const quorum = Math.floor(voters.length / 2) + 1;
    this.emit('consensus.opened', {
      id,
      topic: `Review result: ${root.t.title}`,
      taskId: obj.rootId,
      participants: voters.map((v) => v.a.id),
      quorum,
    });
    this.message(this.orcId, '*', 'broadcast', obj.rootId, 'Consensus round opened');
    let cast = 0;
    let approve = 0;
    for (const v of voters) {
      this.after(this.rng.range(0.8, 2.8), () => {
        const roll = this.rng.next();
        const vote = roll < 0.86 ? 'approve' : roll < 0.95 ? 'reject' : 'abstain';
        this.message(v.a.id, this.orcId, 'vote', obj.rootId, vote);
        this.after(this.flight(), () => {
          if (obj.state !== 'consensus') return;
          cast++;
          if (vote === 'approve') approve++;
          this.emit('consensus.vote', {
            id,
            agentId: v.a.id,
            vote,
            ...(vote === 'reject' ? { reason: 'Evidence for a key claim is thin' } : {}),
          });
          if (cast === voters.length) this.closeConsensus(obj, id, approve >= quorum);
        });
      });
    }
  }

  private closeConsensus(obj: SimObjective, id: string, approved: boolean) {
    this.emit('consensus.closed', { id, outcome: approved ? 'approved' : 'rejected' });
    const root = this.tasks.get(obj.rootId)!;
    if (approved) {
      obj.consensusPassed = true;
      obj.state = 'running';
      root.t.phase = obj.phase;
      return;
    }
    if (obj.revisions < 1) {
      obj.revisions++;
      const at = obj.consensusPhase;
      const revise = [this.createSubtask(obj, 'builder', 'Revise the draft using the review feedback', at)];
      const recheck = [this.createSubtask(obj, 'guard', 'Recheck the revision', at + 1)];
      obj.phases.splice(at, 0, revise, recheck);
      // shift the phase index of later subtasks
      for (let p = at + 2; p < obj.phases.length; p++) {
        for (const tid of obj.phases[p]) {
          const s = this.tasks.get(tid);
          if (s) s.t.phase = p;
        }
      }
      obj.consensusPhase = at + 2;
      obj.phase = at;
      obj.state = 'running';
      root.t.phase = obj.phase;
      this.log('warn', `“${root.t.title}” needs changes. Revising…`, this.orcId);
      return;
    }
    obj.state = 'failed';
    for (const phase of obj.phases) {
      for (const tid of phase) {
        const s = this.tasks.get(tid);
        if (s && !isTerminal(s.t.status)) this.cancelTask(s, 'Objective rejected');
      }
    }
    root.t.status = 'failed';
    root.t.endedAt = Math.round(this.now);
    this.emit('task.failed', { id: obj.rootId, error: 'Rejected twice by review', retryable: false });
    this.refreshOrchestrator();
  }

  private completeObjective(obj: SimObjective) {
    obj.state = 'done';
    const root = this.tasks.get(obj.rootId)!;
    let tokens = 0;
    let n = 0;
    for (const phase of obj.phases) {
      for (const id of phase) {
        const s = this.tasks.get(id);
        if (s?.reported) {
          tokens += s.tokens;
          n++;
        }
      }
    }
    root.t.status = 'done';
    root.t.progress = 1;
    root.t.endedAt = Math.round(this.now);
    this.emit('task.completed', {
      id: obj.rootId,
      durationMs: Math.round(this.now - root.t.createdAt),
      tokens: Math.round(tokens),
      summary: `${countLabel(n, 'subtask')} · Review passed`,
    });
    this.log('info', `Objective complete: ${root.t.title}`, this.orcId);
    this.refreshOrchestrator();
  }

  private pruneObjectives() {
    if (this.objectives.size <= KEEP_OBJECTIVES) return;
    for (const [id, obj] of this.objectives) {
      if (this.objectives.size <= KEEP_OBJECTIVES) break;
      if (obj.state === 'done' || obj.state === 'failed' || obj.state === 'cancelled') {
        this.objectives.delete(id);
        for (const [tid, st] of this.tasks) if (st.objective === id) this.tasks.delete(tid);
      }
    }
  }

  /* ---------------------------------------------------------------- */
  /* Metrics + ambient                                                  */
  /* ---------------------------------------------------------------- */

  private metrics(): Metrics {
    let active = 0;
    for (const ag of this.agents.values()) {
      if (ag.a.state === 'thinking' || ag.a.state === 'acting' || ag.a.state === 'waiting') active++;
    }
    let inFlight = 0;
    let queued = 0;
    for (const st of this.tasks.values()) {
      if (st.t.parentId == null) continue;
      if (st.t.status === 'assigned' || st.t.status === 'running') inFlight++;
      else if (st.t.status === 'queued') queued++;
    }
    const horizon = 60;
    this.recent = this.recent.filter((r) => this.t - r.at <= horizon);
    const ok = this.recent.filter((r) => r.ok);
    const span = Math.max(10, Math.min(horizon, this.t));
    const durations = ok.map((r) => r.ms).sort((a, b) => a - b);
    const q = (p: number) => (durations.length ? durations[Math.min(durations.length - 1, Math.floor(p * durations.length))] : 0);
    return {
      activeAgents: active,
      totalAgents: this.agents.size,
      tasksInFlight: inFlight,
      queueDepth: queued,
      throughputPerMin: Math.round((ok.length / span) * 60 * 10) / 10,
      latencyP50Ms: q(0.5),
      latencyP95Ms: q(0.95),
      tokensPerSec: Math.round(this.tokenRate),
      errorRate: this.recent.length ? r3(this.recent.filter((r) => !r.ok).length / this.recent.length) : 0,
    };
  }

  private emitMetrics() {
    this.emit('metrics.sample', this.metrics());
  }

  private randomLog() {
    const entry = this.rng.pick(LOGS);
    const ag = this.randomAgent(entry.caste);
    this.log(entry.level, entry.text, ag?.a.id);
    this.after(this.rng.range(7, 16), () => this.randomLog());
  }
}

function cloneAgent(a: Agent): Agent {
  return { ...a, stats: { ...a.stats, tokens: Math.round(a.stats.tokens) } };
}

function isTerminal(s: Task['status']) {
  return s === 'done' || s === 'failed' || s === 'cancelled';
}

function prio(p: Task['priority']) {
  return p === 'high' ? 2 : p === 'low' ? 0 : 1;
}
