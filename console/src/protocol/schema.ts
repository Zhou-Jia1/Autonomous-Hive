/**
 * Alveary Hive Protocol — v1
 *
 * The single source of truth for every frame exchanged between the console
 * and a hive cluster backend. The mock simulator, the WebSocket transport,
 * the reference server and the tests all import from here.
 *
 * Human-readable spec: docs/PROTOCOL.md
 */
import { z } from 'zod';

export const PROTOCOL_VERSION = 1 as const;

/* ------------------------------------------------------------------ */
/* Domain                                                              */
/* ------------------------------------------------------------------ */

/** Functional role of an agent. The hive metaphor is visual only. */
export const Caste = z.enum([
  'orchestrator', // plans objectives, delegates, aggregates results
  'scout', //        research / retrieval
  'forager', //      tool execution, external calls
  'builder', //      synthesis: code, documents, plans
  'guard', //        verification, critique, policy checks
  'keeper', //       memory, indexing, context management
]);
export type Caste = z.infer<typeof Caste>;
export const CASTES = Caste.options;

export const AgentState = z.enum([
  'idle',
  'thinking', // planning / reasoning, no external effect yet
  'acting', //   executing a task (tool calls, generation)
  'waiting', //  blocked on another agent or a dependency
  'blocked', //  error / needs attention
  'paused', //   paused by an operator
  'offline',
]);
export type AgentState = z.infer<typeof AgentState>;

const Id = z.string().min(1).max(64);
const ShortText = z.string().max(240);

export const CellHint = z.object({ q: z.number().int(), r: z.number().int() });

/** Real task provenance is separate from visual agent/cell identifiers. */
const SourceTask = {
  sourceKind: z.enum(['native_task', 'colony']).optional(),
  sourceTaskId: Id.optional(),
  sourceRootTaskId: Id.optional(),
  sourceParentTaskId: Id.nullable().optional(),
  sourceEngine: z.string().max(48).optional(),
  sourceStatus: z.string().max(64).optional(),
};

export const ViewWindow = z.object({
  taskTotal: z.number().int().nonnegative(),
  taskShown: z.number().int().nonnegative(),
  agentTotal: z.number().int().nonnegative(),
  agentShown: z.number().int().nonnegative(),
  complete: z.boolean(),
});
export type ViewWindow = z.infer<typeof ViewWindow>;

export const Agent = z.object({
  ...SourceTask,
  id: Id,
  name: z.string().min(1).max(48),
  caste: Caste,
  state: AgentState,
  /** Access-limited projection; this is not proof the runtime node is offline. */
  projection_restricted: z.boolean().optional(),
  /** Free-form model / runtime label shown in the inspector. */
  model: z.string().max(48).optional(),
  taskId: Id.nullable().optional(),
  /** 0..1 utilisation estimate. */
  load: z.number().min(0).max(1),
  stats: z.object({
    done: z.number().int().nonnegative(),
    failed: z.number().int().nonnegative(),
    tokens: z.number().nonnegative(),
  }),
  /** Optional placement hint on the honeycomb (axial coordinates). */
  cell: CellHint.optional(),
});
export type Agent = z.infer<typeof Agent>;

export const TaskStatus = z.enum(['queued', 'assigned', 'running', 'done', 'failed', 'cancelled']);
export type TaskStatus = z.infer<typeof TaskStatus>;

export const Task = z.object({
  ...SourceTask,
  id: Id,
  /** null/absent = root objective. */
  parentId: Id.nullable().optional(),
  title: ShortText.min(1),
  caste: Caste,
  status: TaskStatus,
  assignee: Id.nullable().optional(),
  progress: z.number().min(0).max(1),
  priority: z.enum(['low', 'normal', 'high']).optional(),
  /** Execution stage within the parent objective (0-based). */
  phase: z.number().int().nonnegative().optional(),
  createdAt: z.number(),
  startedAt: z.number().optional(),
  endedAt: z.number().optional(),
});
export type Task = z.infer<typeof Task>;

export const Metrics = z.object({
  activeAgents: z.number().int().nonnegative(),
  totalAgents: z.number().int().nonnegative(),
  tasksInFlight: z.number().int().nonnegative(),
  queueDepth: z.number().int().nonnegative(),
  throughputPerMin: z.number().nonnegative(),
  latencyP50Ms: z.number().nonnegative(),
  latencyP95Ms: z.number().nonnegative(),
  tokensPerSec: z.number().nonnegative(),
  errorRate: z.number().min(0).max(1),
});
export type Metrics = z.infer<typeof Metrics>;

export const MessageKind = z.enum([
  'delegate', //  orchestrator -> agent: here is a task
  'report', //    agent -> requester: result
  'query', //     agent -> agent: request information
  'vote', //      agent -> orchestrator: consensus ballot
  'heartbeat', // orchestrator -> all: liveness pulse
  'broadcast', // any -> all: announcement
]);
export type MessageKind = z.infer<typeof MessageKind>;

/** Target "*" means every agent. */
const Target = z.union([Id, z.literal('*')]);

export const ClusterInfo = z.object({
  id: Id,
  name: z.string().min(1).max(64),
  /** "simulated" MUST be used for any synthetic / demo data. */
  mode: z.enum(['live', 'simulated', 'replay']),
  startedAt: z.number(),
  region: z.string().max(48).optional(),
});
export type ClusterInfo = z.infer<typeof ClusterInfo>;

/* ------------------------------------------------------------------ */
/* Server -> client events                                             */
/* ------------------------------------------------------------------ */

const frame = <T extends string, D extends z.ZodType>(type: T, data: D) =>
  z.object({
    v: z.literal(PROTOCOL_VERSION),
    seq: z.number().int().nonnegative(),
    ts: z.number(),
    type: z.literal(type),
    data,
  });

export const EventSchemas = {
  'cluster.snapshot': frame(
    'cluster.snapshot',
    z.object({
      cluster: ClusterInfo,
      agents: z.array(Agent).max(2000),
      tasks: z.array(Task).max(5000),
      metrics: Metrics,
      view: ViewWindow.optional(),
    }),
  ),
  'agent.joined': frame('agent.joined', z.object({ agent: Agent })),
  'agent.state': frame(
    'agent.state',
    z.object({
      ...SourceTask,
      id: Id,
      state: AgentState,
      taskId: Id.nullable().optional(),
      load: z.number().min(0).max(1).optional(),
      detail: ShortText.optional(),
      projection_restricted: z.boolean().optional(),
    }),
  ),
  'agent.left': frame('agent.left', z.object({ id: Id, reason: ShortText.optional() })),
  'task.created': frame('task.created', z.object({ task: Task })),
  'task.assigned': frame('task.assigned', z.object({ id: Id, agentId: Id })),
  'task.progress': frame(
    'task.progress',
    z.object({ id: Id, progress: z.number().min(0).max(1), note: ShortText.optional() }),
  ),
  'task.completed': frame(
    'task.completed',
    z.object({
      id: Id,
      durationMs: z.number().nonnegative(),
      tokens: z.number().nonnegative().optional(),
      summary: ShortText.optional(),
    }),
  ),
  'task.failed': frame(
    'task.failed',
    z.object({ id: Id, error: ShortText, retryable: z.boolean() }),
  ),
  'task.cancelled': frame('task.cancelled', z.object({ id: Id, reason: ShortText.optional() })),
  'message.sent': frame(
    'message.sent',
    z.object({
      id: Id,
      from: Id,
      to: Target,
      kind: MessageKind,
      taskId: Id.optional(),
      summary: ShortText.optional(),
      /** Payload size hint in bytes, drives visual weight. */
      bytes: z.number().nonnegative().optional(),
    }),
  ),
  'consensus.opened': frame(
    'consensus.opened',
    z.object({
      id: Id,
      topic: ShortText,
      taskId: Id.optional(),
      participants: z.array(Id).max(200),
      quorum: z.number().int().positive(),
    }),
  ),
  'consensus.vote': frame(
    'consensus.vote',
    z.object({
      id: Id,
      agentId: Id,
      vote: z.enum(['approve', 'reject', 'abstain']),
      reason: ShortText.optional(),
    }),
  ),
  'consensus.closed': frame(
    'consensus.closed',
    z.object({ id: Id, outcome: z.enum(['approved', 'rejected', 'no-quorum']) }),
  ),
  'metrics.sample': frame('metrics.sample', Metrics),
  log: frame(
    'log',
    z.object({
      level: z.enum(['debug', 'info', 'warn', 'error']),
      agentId: Id.optional(),
      text: ShortText,
    }),
  ),
} as const;

export const HiveEvent = z.discriminatedUnion('type', [
  EventSchemas['cluster.snapshot'],
  EventSchemas['agent.joined'],
  EventSchemas['agent.state'],
  EventSchemas['agent.left'],
  EventSchemas['task.created'],
  EventSchemas['task.assigned'],
  EventSchemas['task.progress'],
  EventSchemas['task.completed'],
  EventSchemas['task.failed'],
  EventSchemas['task.cancelled'],
  EventSchemas['message.sent'],
  EventSchemas['consensus.opened'],
  EventSchemas['consensus.vote'],
  EventSchemas['consensus.closed'],
  EventSchemas['metrics.sample'],
  EventSchemas.log,
]);
export type HiveEvent = z.infer<typeof HiveEvent>;
export type HiveEventType = HiveEvent['type'];
export type EventOf<T extends HiveEventType> = Extract<HiveEvent, { type: T }>;
export type EventData<T extends HiveEventType> = EventOf<T>['data'];

/* ------------------------------------------------------------------ */
/* Client -> server commands                                           */
/* ------------------------------------------------------------------ */

export const Command = z.discriminatedUnion('type', [
  z.object({
    type: z.literal('objective.submit'),
    text: z.string().trim().min(1).max(240),
    priority: z.enum(['low', 'normal', 'high']).optional(),
  }),
  z.object({ type: z.literal('agent.pause'), agentId: Id }),
  z.object({ type: z.literal('agent.resume'), agentId: Id }),
  z.object({ type: z.literal('agent.spawn'), caste: Caste }),
  z.object({ type: z.literal('agent.retire'), agentId: Id }),
  z.object({ type: z.literal('task.cancel'), taskId: Id }),
]);
export type Command = z.infer<typeof Command>;
export type CommandType = Command['type'];

export const CommandResult = z.object({
  requestId: Id,
  ok: z.boolean(),
  error: ShortText.optional(),
  /** Optional id of the entity created by the command. */
  ref: Id.optional(),
});
export type CommandResult = z.infer<typeof CommandResult>;

/* ------------------------------------------------------------------ */
/* Wire frames (WebSocket)                                             */
/* ------------------------------------------------------------------ */

/** Client -> server */
export const ClientFrame = z.discriminatedUnion('type', [
  z.object({
    v: z.literal(PROTOCOL_VERSION),
    type: z.literal('hello'),
    data: z.object({
      client: z.string().max(64),
      /** Last seq the client applied; server replays newer events or sends a snapshot. */
      resumeFrom: z.number().int().nonnegative().optional(),
      /** Short-lived auth token. Browsers cannot set WS headers. */
      token: z.string().max(4096).optional(),
    }),
  }),
  z.object({
    v: z.literal(PROTOCOL_VERSION),
    type: z.literal('command'),
    id: Id,
    data: Command,
  }),
  z.object({ v: z.literal(PROTOCOL_VERSION), type: z.literal('resync') }),
  z.object({ v: z.literal(PROTOCOL_VERSION), type: z.literal('ping'), t: z.number() }),
]);
export type ClientFrame = z.infer<typeof ClientFrame>;

/** Server -> client control frames (not part of the ordered event stream). */
export const ServerControlFrame = z.discriminatedUnion('type', [
  z.object({ v: z.literal(PROTOCOL_VERSION), type: z.literal('command.result'), data: CommandResult }),
  z.object({ v: z.literal(PROTOCOL_VERSION), type: z.literal('pong'), t: z.number() }),
  z.object({
    v: z.literal(PROTOCOL_VERSION),
    type: z.literal('error'),
    data: z.object({ code: z.string().max(64), message: ShortText }),
  }),
]);
export type ServerControlFrame = z.infer<typeof ServerControlFrame>;

export const ServerFrame = z.union([HiveEvent, ServerControlFrame]);
export type ServerFrame = z.infer<typeof ServerFrame>;

export function isHiveEvent(f: ServerFrame): f is HiveEvent {
  return 'seq' in f;
}
