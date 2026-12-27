import {
  PROTOCOL_VERSION,
  Command,
  EventSchemas,
  ServerFrame,
  isHiveEvent,
  type ClientFrame,
  type CommandResult,
  type HiveEvent,
} from '../protocol/schema';
import { Emitter, requestId, type ConnectionStatus, type HiveTransport, type TransportInfo } from './types';

export interface WebSocketTransportOptions {
  url: string;
  /** Called on every (re)connect. Only invoked for hosts in `trustedHosts`. */
  getToken?: () => string | undefined | Promise<string | undefined>;
  /** Hosts allowed to receive the auth token. Defaults to localhost only. */
  trustedHosts?: string[];
  clientName?: string;
  commandTimeoutMs?: number;
  /** Close and reconnect when nothing arrives for this long. */
  idleTimeoutMs?: number;
  pingIntervalMs?: number;
  maxFrameBytes?: number;
  /** Display label (defaults to the host). */
  label?: string;
  /** REST base of a hive backend that serves this socket ('' = same origin). */
  api?: string;
}

const DEFAULTS = {
  clientName: 'alveary-console/0.1',
  commandTimeoutMs: 10_000,
  idleTimeoutMs: 35_000,
  pingIntervalMs: 15_000,
  maxFrameBytes: 4 * 1024 * 1024,
};

/**
 * Production transport: one duplex WebSocket carrying the Hive Protocol.
 *  - validates every inbound frame against the shared schema
 *  - de-duplicates by seq, detects gaps and requests a resync
 *  - resumes from the last applied seq after reconnecting
 *  - exponential back-off with jitter, idle watchdog, ping/pong
 */
export class WebSocketTransport implements HiveTransport {
  readonly info: TransportInfo;

  private opts: Required<Omit<WebSocketTransportOptions, 'getToken' | 'trustedHosts' | 'label' | 'api'>> &
    Pick<WebSocketTransportOptions, 'getToken'> & { trustedHosts: string[] };
  /** Code of the last server error frame, e.g. "unauthorized". Cleared on a successful snapshot. */
  lastErrorCode: string | null = null;
  private ws: WebSocket | null = null;
  private events = new Emitter<[HiveEvent]>();
  private status = new Emitter<[ConnectionStatus, string | undefined]>();
  private lastSeq = 0;
  private awaitingSnapshot = true;
  private attempts = 0;
  private wanted = false;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private idleTimer: ReturnType<typeof setTimeout> | null = null;
  private syncTimer: ReturnType<typeof setTimeout> | null = null;
  private invalidFrames = 0;
  private pending = new Map<string, { resolve: (r: CommandResult) => void; timer: ReturnType<typeof setTimeout> }>();
  /** Round-trip latency from the last ping, ms. */
  rttMs: number | null = null;

  constructor(options: WebSocketTransportOptions) {
    const url = new URL(options.url);
    if (url.protocol !== 'ws:' && url.protocol !== 'wss:') throw new Error("WebSocket 地址必须使用 ws:// 或 wss://");
    this.opts = {
      ...DEFAULTS,
      ...options,
      url: url.toString(),
      trustedHosts: options.trustedHosts ?? ['localhost', '127.0.0.1', '[::1]'],
    };
    this.info = {
      kind: 'websocket',
      label: options.label ?? url.host,
      canPause: false,
      canSetSpeed: false,
      canSetWorkload: false,
      ...(options.api !== undefined ? { api: options.api } : {}),
    };
  }

  connect() {
    if (this.wanted && (this.ws || this.reconnectTimer)) return;
    this.wanted = true;
    this.open();
  }

  disconnect() {
    if (!this.wanted && !this.ws && !this.reconnectTimer) return;
    this.wanted = false;
    this.clearTimers();
    const socket = this.ws;
    this.ws = null;
    socket?.close(1000, 'client closing');
    this.settlePending();
    this.status.emit('closed', undefined);
  }

  private settlePending() {
    for (const [id, p] of this.pending) {
      clearTimeout(p.timer);
      p.resolve({ requestId: id, ok: false, error: "连接已断开，命令结果尚未确认，请先核对任务状态。" });
    }
    this.pending.clear();
  }

  /** Drop the socket and start over with a fresh snapshot, e.g. after signing in or out. */
  reconnect() {
    this.disconnect();
    this.wanted = true;
    this.attempts = 0;
    this.lastSeq = 0;
    this.awaitingSnapshot = true;
    this.lastErrorCode = null;
    this.open();
  }

  onEvent(cb: (e: HiveEvent) => void) {
    return this.events.on(cb);
  }

  onStatus(cb: (s: ConnectionStatus, detail?: string) => void) {
    return this.status.on(cb);
  }

  send(raw: unknown): Promise<CommandResult> {
    const id = requestId();
    const parsed = Command.safeParse(raw);
    if (!parsed.success) return Promise.resolve({ requestId: id, ok: false, error: "命令无效" });
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      return Promise.resolve({ requestId: id, ok: false, error: "尚未连接集群" });
    }
    if (this.awaitingSnapshot) return Promise.resolve({ requestId: id, ok: false, error: "正在同步蜂群，请稍后再试。" });
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        resolve({ requestId: id, ok: false, error: "等待集群响应超时，请先核对任务状态。" });
      }, this.opts.commandTimeoutMs);
      this.pending.set(id, { resolve, timer });
      this.write({ v: PROTOCOL_VERSION, type: 'command', id, data: parsed.data });
    });
  }

  /* ------------------------------------------------------------------ */

  private open() {
    this.clearTimers();
    this.status.emit(
      this.attempts ? 'reconnecting' : 'connecting',
      this.attempts ? `正在重新连接：${this.info.label}（第 ${this.attempts} 次）` : this.info.label,
    );
    let ws: WebSocket;
    try {
      ws = new WebSocket(this.opts.url);
    } catch (err) {
      this.status.emit('error', (err as Error).message);
      return this.scheduleReconnect();
    }
    this.ws = ws;
    this.bumpIdle(); // Covers TCP setup and a stalled token provider as well.
    ws.onopen = () => { if (this.wanted && ws === this.ws) void this.handshake(ws); };
    ws.onmessage = (m) => { if (this.wanted && ws === this.ws) this.onMessage(m); };
    ws.onerror = () => { if (this.wanted && ws === this.ws) this.status.emit('error', "连接异常"); };
    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.clearTimers();
      this.settlePending();
      // 4401 = not signed in, 4403 = origin refused. Retrying cannot fix either;
      // the app signs in and calls reconnect().
      if (ev.code === 4401 || ev.code === 4403) {
        this.lastErrorCode = ev.code === 4401 ? 'unauthorized' : 'forbidden';
        this.status.emit(
          'error',
          ev.code === 4401 ? "请登录后查看蜂群" : "此页面未获准连接蜂巢",
        );
        return;
      }
      if (this.wanted) this.scheduleReconnect();
    };
  }

  private async handshake(ws: WebSocket) {
    let token: string | undefined;
    const host = new URL(this.opts.url).hostname;
    if (this.opts.getToken && this.opts.trustedHosts.some((h) => h.replace(/^\[|\]$/g, '') === host.replace(/^\[|\]$/g, ''))) {
      try {
        token = await this.opts.getToken();
      } catch {
        token = undefined;
      }
    }
    if (ws !== this.ws || ws.readyState !== WebSocket.OPEN) return;
    // A dropped connection during resync still needs a baseline. Replaying
    // deltas from the old cursor would silently skip the missing state.
    this.awaitingSnapshot ||= this.lastSeq === 0;
    if (this.awaitingSnapshot) this.waitForSnapshot(ws);
    this.write({
      v: PROTOCOL_VERSION,
      type: 'hello',
      data: {
        client: this.opts.clientName,
        ...(!this.awaitingSnapshot ? { resumeFrom: this.lastSeq } : {}),
        ...(token ? { token } : {}),
      },
    });
    if (!this.awaitingSnapshot) this.status.emit('open', this.info.label);
    this.pingTimer = setInterval(() => this.write({ v: PROTOCOL_VERSION, type: 'ping', t: performance.now() }), this.opts.pingIntervalMs);
    this.bumpIdle();
  }

  private onMessage(m: MessageEvent) {
    this.bumpIdle();
    if (typeof m.data !== 'string' || m.data.length > this.opts.maxFrameBytes) return this.reject('oversized or binary frame');
    let json: unknown;
    try {
      json = JSON.parse(m.data);
    } catch {
      return this.reject('malformed JSON');
    }
    const parsed = ServerFrame.safeParse(json);
    if (!parsed.success) {
      const env = (json ?? {}) as { v?: unknown; seq?: unknown; type?: unknown };
      if (env.v !== undefined && env.v !== PROTOCOL_VERSION) {
        this.status.emit('error', `协议版本 v${String(env.v)} 不受支持，所需版本为 v${PROTOCOL_VERSION})`);
      } else if (!this.awaitingSnapshot && typeof env.seq === 'number' && env.seq > this.lastSeq &&
          (env.seq !== this.lastSeq + 1 || typeof env.type !== 'string' || Object.hasOwn(EventSchemas, env.type))) {
        this.resync();
      } else if (!this.awaitingSnapshot && typeof env.seq === 'number' && env.seq === this.lastSeq + 1) {
        // An event this client does not understand (e.g. a newer type): skip it
        // but keep the sequence intact so we do not fall into a resync loop.
        this.lastSeq = env.seq;
      }
      return this.reject(parsed.error.issues[0]?.message ?? 'schema mismatch');
    }
    const f = parsed.data;
    if (!isHiveEvent(f)) {
      if (f.type === 'command.result') {
        const p = this.pending.get(f.data.requestId);
        if (p) {
          clearTimeout(p.timer);
          this.pending.delete(f.data.requestId);
          p.resolve(f.data);
        }
      } else if (f.type === 'pong') {
        this.rttMs = Math.max(0, performance.now() - f.t);
      } else if (f.type === 'error') {
        this.lastErrorCode = f.data.code;
        this.status.emit('error', f.data.message);
      }
      return;
    }

    if (f.type === 'cluster.snapshot') {
      const recovering = this.awaitingSnapshot;
      if (this.syncTimer) clearTimeout(this.syncTimer);
      this.syncTimer = null;
      this.attempts = 0;
      this.lastErrorCode = null;
      this.awaitingSnapshot = false;
      this.lastSeq = f.seq;
      if (recovering) this.status.emit('open', this.info.label);
      return this.events.emit(f);
    }
    if (this.awaitingSnapshot) return; // ignore deltas until we have a baseline
    if (f.seq <= this.lastSeq) return; // duplicate
    if (f.seq > this.lastSeq + 1) {
      // gap: we missed something; ask for a fresh snapshot
      this.resync();
      return;
    }
    this.lastSeq = f.seq;
    this.attempts = 0;
    this.events.emit(f);
  }

  private resync() {
    if (!this.ws || this.awaitingSnapshot) return;
    this.awaitingSnapshot = true;
    this.waitForSnapshot(this.ws);
    this.write({ v: PROTOCOL_VERSION, type: 'resync' });
  }

  private waitForSnapshot(socket: WebSocket) {
    // Heartbeats prove transport liveness, never snapshot delivery.
    this.syncTimer = setTimeout(() => {
      if (this.ws === socket && this.awaitingSnapshot) socket.close(4000, 'snapshot timeout');
    }, this.opts.idleTimeoutMs);
    this.status.emit(this.attempts ? 'reconnecting' : 'connecting', '正在同步蜂群数据');
  }

  private reject(reason: string) {
    this.invalidFrames++;
    if (this.invalidFrames <= 5) console.warn(`[alveary] dropped frame: ${reason}`);
  }

  private write(frame: ClientFrame) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(frame));
  }

  private bumpIdle() {
    if (this.idleTimer) clearTimeout(this.idleTimer);
    this.idleTimer = setTimeout(() => this.ws?.close(4000, 'idle timeout'), this.opts.idleTimeoutMs);
  }

  private scheduleReconnect() {
    if (!this.wanted) return;
    const base = Math.min(15_000, 500 * 2 ** this.attempts++);
    const delay = base * (0.6 + Math.random() * 0.8);
    this.status.emit('reconnecting', `将在 ${Math.round(delay / 1000)} 秒后重试`);
    this.reconnectTimer = setTimeout(() => this.open(), delay);
  }

  private clearTimers() {
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.pingTimer) clearInterval(this.pingTimer);
    if (this.idleTimer) clearTimeout(this.idleTimer);
    if (this.syncTimer) clearTimeout(this.syncTimer);
    this.reconnectTimer = this.pingTimer = this.idleTimer = this.syncTimer = null;
  }
}
