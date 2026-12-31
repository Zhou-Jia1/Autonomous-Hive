/**
 * Pure reducer: protocol events -> console state.
 * No DOM, no timers — unit-tested in tests/reducer.test.ts.
 */
import type { Agent, ClusterInfo, HiveEvent, Metrics, Task, ViewWindow } from '../protocol/schema';
import { countLabel, agentName, systemText, VOTE_LABEL } from '../i18n/en';

export type FeedKind = 'work' | 'message' | 'consensus' | 'colony' | 'log';
export type FeedLevel = 'info' | 'ok' | 'warn' | 'error';

export interface FeedItem {
  id: number;
  ts: number;
  kind: FeedKind;
  level: FeedLevel;
  text: string;
  agentId?: string;
  peerId?: string;
  taskId?: string;
}

export interface AgentView extends Agent {
  detail?: string;
  /** ts of last state change */
  since: number;
}

export interface ConsensusRound {
  id: string;
  topic: string;
  taskId?: string;
  participants: string[];
  quorum: number;
  votes: Record<string, 'approve' | 'reject' | 'abstain'>;
  outcome?: 'approved' | 'rejected' | 'no-quorum';
  openedAt: number;
}

export interface MetricPoint extends Metrics {
  ts: number;
}

export interface HiveState {
  cluster: ClusterInfo | null;
  agents: Record<string, AgentView>;
  agentOrder: string[];
  tasks: Record<string, Task>;
  /** Root objective ids, oldest first. */
  objectiveOrder: string[];
  children: Record<string, string[]>;
  feed: FeedItem[];
  metrics: Metrics | null;
  history: MetricPoint[];
  consensus: Record<string, ConsensusRound>;
  lastSeq: number;
  /** Latest cluster timestamp seen (ms). Use instead of Date.now() for elapsed times. */
  clock: number;
  totals: { messages: number; completed: number; failed: number };
  /** A display window only; never a limit on background execution. */
  view?: ViewWindow;
}

export const FEED_LIMIT = 300;
export const HISTORY_LIMIT = 240;
export const OBJECTIVE_LIMIT = 24;
export const CONSENSUS_LIMIT = 20;

export const initialHiveState = (): HiveState => ({
  cluster: null,
  agents: {},
  agentOrder: [],
  tasks: {},
  objectiveOrder: [],
  children: {},
  feed: [],
  metrics: null,
  history: [],
  consensus: {},
  lastSeq: 0,
  clock: 0,
  totals: { messages: 0, completed: 0, failed: 0 },
});

const nameOf = (s: HiveState, id: string | undefined | null) => agentName((id && s.agents[id]?.name) || id || 'Unknown worker');

function updateViewWindow(s: HiveState): HiveState {
  if (!s.view) return s;
  const agentShown = Object.keys(s.agents).length, taskShown = Object.keys(s.tasks).length;
  return { ...s, view: { ...s.view, agentShown, taskShown,
    ...(s.view.complete ? { agentTotal: agentShown, taskTotal: taskShown } : {}) } };
}

function pushFeed(s: HiveState, item: FeedItem): FeedItem[] {
  const feed = s.feed.length >= FEED_LIMIT ? s.feed.slice(s.feed.length - FEED_LIMIT + 1) : s.feed.slice();
  feed.push(item);
  return feed;
}

function readableFeed(s: HiveState, agents: Record<string, AgentView>, tasks: Record<string, Task>): FeedItem[] {
  return s.feed.filter(item => {
    // Log frames carry no task scope. Their text cannot be reauthorized from a
    // new snapshot, even if the named worker is still present for other work.
    if (item.kind === 'log' || (!item.taskId && item.kind !== 'colony') || (!item.taskId && !item.agentId && !item.peerId)) return false;
    if (item.taskId && !tasks[item.taskId]) return false;
    for (const id of [item.agentId, item.peerId]) {
      if (!id) continue;
      const current = agents[id], previous = s.agents[id];
      if (!current || current.projection_restricted) return false;
      if (!item.taskId && (previous?.taskId !== current.taskId || previous?.sourceTaskId !== current.sourceTaskId)) return false;
    }
    return true;
  });
}

function agentProjection(agent: AgentView): AgentView {
  return agent.projection_restricted ? { ...agent, name: 'Agent', state: 'offline', model: undefined,
    taskId: null, detail: undefined, sourceTaskId: undefined, sourceRootTaskId: undefined,
    sourceParentTaskId: undefined, sourceEngine: undefined, sourceStatus: undefined,
    load: 0, stats: { done: 0, failed: 0, tokens: 0 } } : agent;
}

function patchAgent(s: HiveState, id: string, patch: Partial<AgentView>): Record<string, AgentView> {
  const cur = s.agents[id];
  if (!cur) return s.agents;
  return { ...s.agents, [id]: agentProjection({ ...cur, ...patch }) };
}

function patchTask(s: HiveState, id: string, patch: Partial<Task>): Record<string, Task> {
  const cur = s.tasks[id];
  if (!cur) return s.tasks;
  return { ...s.tasks, [id]: { ...cur, ...patch } };
}

function fmtMs(ms: number) {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const m = Math.floor(ms / 60_000);
  return `${m}m ${Math.round((ms % 60_000) / 1000)}s`;
}

/** Drop the oldest finished objectives (and their subtasks) beyond the limit. */
function pruneObjectives(s: HiveState): HiveState {
  let legacyCount = s.objectiveOrder.filter(id => s.tasks[id]?.sourceKind !== 'native_task').length;
  if (legacyCount <= OBJECTIVE_LIMIT) return s;
  const order = s.objectiveOrder.slice();
  const tasks = { ...s.tasks };
  const children = { ...s.children };
  let i = 0;
  while (legacyCount > OBJECTIVE_LIMIT && i < order.length) {
    const id = order[i];
    const st = tasks[id]?.status;
    if (tasks[id]?.sourceKind !== 'native_task' && (st === 'done' || st === 'failed' || st === 'cancelled')) {
      for (const c of children[id] ?? []) delete tasks[c];
      delete children[id];
      delete tasks[id];
      order.splice(i, 1);
      legacyCount--;
    } else i++;
  }
  return { ...s, tasks, children, objectiveOrder: order };
}

export function reduce(s: HiveState, e: HiveEvent): HiveState {
  if (e.type !== 'cluster.snapshot' && e.seq <= s.lastSeq) return s; // duplicate / replayed
  const base = { ...s, lastSeq: Math.max(s.lastSeq, e.seq), clock: Math.max(s.clock, e.ts) };

  switch (e.type) {
    case 'cluster.snapshot': {
      const { cluster, agents, tasks, metrics, view } = e.data;
      const agentMap: Record<string, AgentView> = {};
      for (const a of agents) agentMap[a.id] = agentProjection({ ...a, since: e.ts });
      const taskMap: Record<string, Task> = {};
      const children: Record<string, string[]> = {};
      const roots: Task[] = [];
      for (const t of tasks) {
        taskMap[t.id] = t;
        if (t.parentId) (children[t.parentId] ??= []).push(t.id);
        else roots.push(t);
      }
      roots.sort((a, b) => a.createdAt - b.createdAt);
      const sameCluster = s.cluster?.id === cluster.id;
      const next: HiveState = {
        ...base,
        lastSeq: e.seq,
        clock: e.ts,
        cluster,
        agents: agentMap,
        agentOrder: agents.map((a) => a.id),
        tasks: taskMap,
        children,
        objectiveOrder: roots.map((t) => t.id),
        metrics,
        view,
        history: sameCluster ? s.history : [],
        consensus: {},
        feed: sameCluster ? readableFeed(s, agentMap, taskMap) : [],
      };
      next.feed = pushFeed(next, {
        id: e.seq,
        ts: e.ts,
        kind: 'colony',
        level: 'info',
        text: `Synced with ${cluster.name} · ${countLabel(agents.length, 'agent')}`,
      });
      return next;
    }

    case 'agent.joined': {
      const a = e.data.agent;
      const exists = !!s.agents[a.id];
      const since = exists && s.agents[a.id].state === a.state ? s.agents[a.id].since : e.ts;
      const next: HiveState = {
        ...base,
        agents: { ...s.agents, [a.id]: agentProjection({ ...a, since }) },
        agentOrder: exists ? s.agentOrder : [...s.agentOrder, a.id],
      };
      if (!exists) next.feed = pushFeed(next, { id: e.seq, ts: e.ts, kind: 'colony', level: 'info', text: `${agentName(a.name)} joined the colony`, agentId: a.id });
      return updateViewWindow(next);
    }

    case 'agent.state': {
      const { id, state, taskId, load, detail, projection_restricted, ...source } = e.data;
      const cur = s.agents[id];
      if (!cur) return base;
      const patch: Partial<AgentView> = { state, detail, ...source };
      if (projection_restricted !== undefined) patch.projection_restricted = projection_restricted;
      if (taskId !== undefined) patch.taskId = taskId;
      if (load !== undefined) patch.load = load;
      if (state !== cur.state) patch.since = e.ts;
      const next: HiveState = { ...base, agents: patchAgent(s, id, patch) };
      if (state !== cur.state && (state === 'paused' || cur.state === 'paused')) {
        next.feed = pushFeed(next, {
          id: e.seq,
          ts: e.ts,
          kind: 'colony',
          level: 'info',
          text: state === 'paused' ? `${agentName(cur.name)} paused` : `${agentName(cur.name)} resumed`,
          agentId: id,
        });
      }
      return next;
    }

    case 'agent.left': {
      const { id, reason } = e.data;
      const cur = s.agents[id];
      if (!cur) return base;
      const agents = { ...s.agents };
      delete agents[id];
      const next: HiveState = { ...base, agents, agentOrder: s.agentOrder.filter((x) => x !== id) };
      next.feed = pushFeed(next, {
        id: e.seq,
        ts: e.ts,
        kind: 'colony',
        level: 'info',
        text: `${agentName(cur.name)} left${reason ? ` · ${systemText(reason)}` : ''}`,
      });
      return updateViewWindow(next);
    }

    case 'task.created': {
      const t = e.data.task;
      let next: HiveState = { ...base, tasks: { ...s.tasks, [t.id]: t } };
      const previous = s.tasks[t.id];
      if ((previous?.parentId ?? null) !== (t.parentId ?? null)) {
        if (previous?.parentId) {
          next.children = { ...s.children, [previous.parentId]: (s.children[previous.parentId] ?? []).filter(id => id !== t.id) };
        }
        next.objectiveOrder = s.objectiveOrder.filter(id => id !== t.id);
      }
      if (t.parentId) {
        const list = next.children[t.parentId] ?? [];
        if (!list.includes(t.id)) next.children = { ...next.children, [t.parentId]: [...list, t.id] };
      } else if (!next.objectiveOrder.includes(t.id)) {
        next.objectiveOrder = [...next.objectiveOrder, t.id];
        if (!previous) next.feed = pushFeed(next, {
          id: e.seq,
          ts: e.ts,
          kind: 'work',
          level: 'info',
          text: `New objective: ${t.title}`,
          taskId: t.id,
        });
        next = pruneObjectives(next);
      }
      return updateViewWindow(next);
    }

    case 'task.assigned': {
      const { id, agentId } = e.data;
      return { ...base, tasks: patchTask(s, id, { assignee: agentId, status: 'assigned' }) };
    }

    case 'task.progress': {
      const { id, progress } = e.data;
      const cur = s.tasks[id];
      if (!cur) return base;
      const patch: Partial<Task> = { progress };
      if (cur.status === 'queued' || cur.status === 'assigned') {
        patch.status = 'running';
        patch.startedAt = cur.startedAt ?? e.ts;
      }
      return { ...base, tasks: patchTask(s, id, patch) };
    }

    case 'task.completed': {
      const { id, durationMs, tokens } = e.data;
      const cur = s.tasks[id];
      const next: HiveState = {
        ...base,
        tasks: patchTask(s, id, { status: 'done', progress: 1, endedAt: e.ts }),
        totals: { ...s.totals, completed: s.totals.completed + (cur?.parentId ? 1 : 0) },
      };
      if (cur?.parentId && cur.assignee && s.agents[cur.assignee]) {
        const a = s.agents[cur.assignee];
        next.agents = patchAgent(s, a.id, {
          stats: { ...a.stats, done: a.stats.done + 1, tokens: a.stats.tokens + (tokens ?? 0) },
        });
      }
      if (cur) {
        next.feed = pushFeed(next, cur.parentId
          ? {
              id: e.seq,
              ts: e.ts,
              kind: 'work',
              level: 'ok',
              text: `${nameOf(s, cur.assignee)} finished “${cur.title}”${durationMs > 0 ? ` in ${fmtMs(durationMs)}` : ''}`,
              agentId: cur.assignee ?? undefined,
              taskId: id,
            }
          : {
              id: e.seq,
              ts: e.ts,
              kind: 'work',
              level: 'ok',
              text: `Objective complete: ${cur.title}${durationMs > 0 ? ` · ${fmtMs(durationMs)}` : ''}`,
              taskId: id,
            });
      }
      return next;
    }

    case 'task.failed': {
      const { id, error } = e.data;
      const cur = s.tasks[id];
      const next: HiveState = {
        ...base,
        tasks: patchTask(s, id, { status: 'failed', endedAt: e.ts }),
        totals: { ...s.totals, failed: s.totals.failed + 1 },
      };
      if (cur?.assignee && cur.parentId && s.agents[cur.assignee]) {
        const a = s.agents[cur.assignee];
        next.agents = patchAgent(s, a.id, { stats: { ...a.stats, failed: a.stats.failed + 1 } });
      }
      next.feed = pushFeed(next, {
        id: e.seq,
        ts: e.ts,
        kind: 'work',
        level: 'error',
        text: cur ? `${cur.parentId ? nameOf(s, cur.assignee) + ' failed' : 'Objective failed'} “${cur.title}” · ${systemText(error)}` : `Task failed · ${systemText(error)}`,
        agentId: cur?.parentId ? cur.assignee ?? undefined : undefined,
        taskId: id,
      });
      return next;
    }

    case 'task.cancelled': {
      const { id, reason } = e.data;
      const cur = s.tasks[id];
      const next: HiveState = { ...base, tasks: patchTask(s, id, { status: 'cancelled', endedAt: e.ts }) };
      if (cur && !cur.parentId) {
        next.feed = pushFeed(next, {
          id: e.seq,
          ts: e.ts,
          kind: 'work',
          level: 'warn',
          text: `Objective cancelled: ${cur.title}${reason ? ` · ${reason}` : ''}`,
          taskId: id,
        });
      }
      return next;
    }

    case 'message.sent': {
      const { from, to, kind, summary, taskId } = e.data;
      const next: HiveState = { ...base, totals: { ...s.totals, messages: s.totals.messages + 1 } };
      if (kind === 'delegate' || kind === 'query' || kind === 'broadcast') {
        const target = to === '*' ? "all agents" : nameOf(s, to);
        const verb = kind === 'delegate' ? 'delegated to' : kind === 'query' ? 'asked' : 'announced to';
        next.feed = pushFeed(next, {
          id: e.seq,
          ts: e.ts,
          kind: 'message',
          level: 'info',
          text: `${nameOf(s, from)} ${verb} ${target}${summary ? ` · ${systemText(summary)}` : ''}`,
          agentId: from,
          peerId: to === '*' ? undefined : to,
          taskId,
        });
      }
      return next;
    }

    case 'consensus.opened': {
      const d = e.data;
      const consensus = { ...s.consensus, [d.id]: { ...d, votes: {}, openedAt: e.ts } };
      const ids = Object.keys(consensus);
      if (ids.length > CONSENSUS_LIMIT) delete consensus[ids[0]];
      const next: HiveState = { ...base, consensus };
      next.feed = pushFeed(next, {
        id: e.seq,
        ts: e.ts,
        kind: 'consensus',
        level: 'info',
        text: `Consensus opened · ${systemText(d.topic)} · quorum ${d.quorum}${d.participants.length ? ` · ${d.participants.length} ${d.participants.length === 1 ? 'participant' : 'participants'}` : ''}`,
        taskId: d.taskId,
      });
      return next;
    }

    case 'consensus.vote': {
      const { id, agentId, vote, reason } = e.data;
      const round = s.consensus[id];
      const next: HiveState = round
        ? { ...base, consensus: { ...s.consensus, [id]: { ...round, votes: { ...round.votes, [agentId]: vote } } } }
        : base;
      next.feed = pushFeed(next, {
        id: e.seq,
        ts: e.ts,
        kind: 'consensus',
        level: vote === 'reject' ? 'warn' : 'info',
        text: `${nameOf(s, agentId)} ${vote === 'abstain' ? 'abstained' : `voted to ${vote}`}${reason ? ` · ${systemText(reason)}` : ''}`,
        agentId,
        taskId: round?.taskId,
      });
      return next;
    }

    case 'consensus.closed': {
      const { id, outcome } = e.data;
      const round = s.consensus[id];
      const next: HiveState = round ? { ...base, consensus: { ...s.consensus, [id]: { ...round, outcome } } } : base;
      next.feed = pushFeed(next, {
        id: e.seq,
        ts: e.ts,
        kind: 'consensus',
        level: outcome === 'approved' ? 'ok' : 'warn',
        text: `Consensus · ${VOTE_LABEL[outcome]}${round ? ` · ${systemText(round.topic)}` : ''}`,
        taskId: round?.taskId,
      });
      return next;
    }

    case 'metrics.sample': {
      const point: MetricPoint = { ...e.data, ts: e.ts };
      const history = s.history.length >= HISTORY_LIMIT ? s.history.slice(1) : s.history.slice();
      history.push(point);
      return { ...base, metrics: e.data, history };
    }

    case 'log': {
      const { level, text, agentId } = e.data;
      if (level === 'debug') return base;
      const next: HiveState = { ...base };
      next.feed = pushFeed(next, {
        id: e.seq,
        ts: e.ts,
        kind: 'log',
        level: level === 'error' ? 'error' : level === 'warn' ? 'warn' : 'info',
        text: agentId ? `${nameOf(s, agentId)} · ${systemText(text)}` : systemText(text),
        agentId,
      });
      return next;
    }
  }
}

export function reduceAll(s: HiveState, events: readonly HiveEvent[]): HiveState {
  let out = s;
  for (const e of events) out = reduce(out, e);
  return out;
}

/* ------------------------------------------------------------------ */
/* Selectors                                                           */
/* ------------------------------------------------------------------ */

export interface ObjectiveView {
  root: Task;
  subtasks: Task[];
  phases: { index: number; caste: Task['caste']; total: number; done: number }[];
  done: number;
  total: number;
  stage: 'queued' | 'paused' | 'blocked' | 'waiting' | 'planning' | 'running' | 'review' | 'done' | 'failed' | 'cancelled';
}

function objectiveStage(root: Task, childCount: number, reviewing: boolean): ObjectiveView['stage'] {
  if (root.sourceStatus === 'blocked') return 'blocked';
  if (root.sourceStatus === 'paused') return 'paused';
  if (root.sourceStatus?.startsWith('waiting_')) return 'waiting';
  if (root.status === 'done' || root.status === 'failed' || root.status === 'cancelled') return root.status;
  if (root.status === 'queued' || (root.sourceKind === 'native_task' && root.sourceStatus === 'queued')) return 'queued';
  if (reviewing) return 'review';
  // The simulator explicitly begins with a planning phase. A real task can run without children.
  if (!root.sourceKind && !childCount) return 'planning';
  return 'running';
}

export function objectiveView(s: HiveState, rootId: string): ObjectiveView | null {
  const root = s.tasks[rootId];
  if (!root) return null;
  const subtasks = (s.children[rootId] ?? []).map((id) => s.tasks[id]).filter(Boolean) as Task[];
  const byPhase = new Map<number, Task[]>();
  for (const t of subtasks) {
    const p = t.phase ?? 0;
    if (!byPhase.has(p)) byPhase.set(p, []);
    byPhase.get(p)!.push(t);
  }
  const phases = [...byPhase.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([index, list]) => {
      const live = list.filter((t) => t.status !== 'failed');
      return {
        index,
        caste: list[0].caste,
        total: live.length,
        done: live.filter((t) => t.status === 'done' || t.status === 'cancelled').length,
      };
    });
  const live = subtasks.filter((t) => t.status !== 'failed');
  const done = live.filter((t) => t.status === 'done' || t.status === 'cancelled').length;
  const reviewing = Object.values(s.consensus).some((c) => c.taskId === rootId && !c.outcome);
  const stage = objectiveStage(root, subtasks.length, reviewing);
  return { root, subtasks, phases, done, total: live.length, stage };
}
