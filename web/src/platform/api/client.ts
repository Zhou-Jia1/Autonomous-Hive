// Centralized API layer. Pages call `api.*` only. Transport is either the
// in-browser contract mock or the real backend (default, /api/platform/v1),
// selected at runtime. Handles latency/failure simulation, timeouts,
// idempotency keys, safe retries, session expiry, streaming and an offline
// mutation queue with conflict detection.
import { browserPersistence, memoryPersistence } from "../core/db.ts";
import type { Runtime } from "../core/runtime.ts";
import { activePersonas, createOrg } from "../core/org.ts";
import type { StreamEvent } from "../core/ai-chat.ts";

export class ApiClientError extends Error {
  constructor(public status: number, public code: string, message: string, public fields: Array<{ field: string; code: string; message: string }> = [], public details: Record<string, unknown> = {}, public requestId = "", public retryable = false) {
    super(message);
  }
}

export interface ClientSettings {
  transport: "contract" | "backend";
  latency: [number, number];
  failRate: number;
  timeoutMs: number;
  forceOffline: boolean;
}

type Session = { user_id: string; assignment_id?: string; device: "desktop" | "tablet" | "mobile" };
interface QueueOwner { transport: ClientSettings["transport"]; user: string; assignment_id: string | null }
interface RequestScope extends QueueOwner { revision: number }
type FlushResult = { sent: number; conflicts: number; failed: number };
export interface QueuedMutation extends QueueOwner { id: string; method: string; path: string; body: unknown; idempotencyKey: string; at: string; label: string; status: "pending" | "conflict" | "failed"; error?: string }

type Listener = () => void;

const SETTINGS_KEY = "hy-platform-client";
const sandboxMode = typeof location !== "undefined" && new URLSearchParams(location.search).has("sandbox");
// The original hy-platform-offline-queue has no trusted transport or assignment.
// Leave those bytes untouched; never infer a destination from the current login.
const queuePrefix = (scope: QueueOwner) =>
  "hy-platform-offline-v2:" + JSON.stringify([sandboxMode, scope.transport, scope.user, scope.assignment_id]) + ":";

function loadSettings(): ClientSettings {
  const base: ClientSettings = { transport: sandboxMode ? "contract" : "backend", latency: [120, 380], failRate: 0, timeoutMs: 12000, forceOffline: false };
  try {
    const saved = JSON.parse(localStorage.getItem(SETTINGS_KEY) ?? "{}");
    return { ...base, ...saved, transport: sandboxMode || saved.transport === "contract" ? "contract" : "backend" };
  } catch { return base; }
}

export class ApiClient {
  settings: ClientSettings = loadSettings();
  private identity: Session = { user_id: "", device: "desktop" };
  private revision = 0;
  get session() { return this.identity; }
  set session(value: Session) {
    const changed = value.user_id !== this.identity.user_id || value.assignment_id !== this.identity.assignment_id;
    this.identity = value;
    if (changed) { this.revision++; this.liveIdentity = null; this.emit(); }
  }
  private scope(): RequestScope {
    return { transport: this.settings.transport, user: this.session.user_id, assignment_id: this.session.assignment_id || null, revision: this.revision };
  }
  private current(scope: RequestScope) {
    return this.revision === scope.revision && this.settings.transport === scope.transport &&
      this.session.user_id === scope.user && (this.session.assignment_id || null) === scope.assignment_id;
  }
  private assertCurrent(scope: RequestScope) {
    if (!this.current(scope)) throw new ApiClientError(0, "STALE_CONTEXT", "当前账户、任职或数据源已切换，已停止原请求。");
  }
  private rt: Runtime | null = null;
  private listeners = new Set<Listener>();
  onExpired: (() => void) | null = null;
  liveIdentity: { id: string; name: string; email: string } | null = null;

  get sandbox() { return sandboxMode; }

  subscribe(fn: Listener) { this.listeners.add(fn); return () => this.listeners.delete(fn); }
  emit() { this.listeners.forEach((l) => l()); }

  saveSettings(next: Partial<ClientSettings>) {
    if (next.transport && next.transport !== this.settings.transport) {
      this.revision++;
      this.liveIdentity = null;
    }
    this.settings = { ...this.settings, ...next };
    try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(this.settings)); } catch { /* storage unavailable */ }
    this.emit();
  }

  get online(): boolean {
    return !this.settings.forceOffline && (typeof navigator === "undefined" || navigator.onLine);
  }

  resetContractData() {
    browserPersistence().clear();
    this.rt = null;
    this.emit();
  }

  newKey(): string {
    return typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `k-${Date.now()}-${Math.random().toString(36).slice(2)}`;
  }

  async request<T>(method: string, path: string, opts: { body?: unknown; query?: Record<string, unknown>; idempotencyKey?: string; signal?: AbortSignal; timeoutMs?: number; retries?: number; queueOffline?: string } = {}): Promise<T> {
    const scope = this.scope();
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(opts.query ?? {})) {
      if (v === undefined || v === null || v === "" || (Array.isArray(v) && !v.length)) continue;
      qs.set(k, Array.isArray(v) ? v.join(",") : String(v));
    }
    const full = qs.toString() ? `${path}${path.includes("?") ? "&" : "?"}${qs}` : path;
    const key = method === "GET" ? undefined : opts.idempotencyKey ?? this.newKey();
    if (!this.online) {
      if (method !== "GET" && opts.queueOffline) {
        this.enqueue({ method, path: full, body: opts.body, idempotencyKey: key!, label: opts.queueOffline });
        throw new ApiClientError(202, "QUEUED_OFFLINE", "当前离线，操作已加入待同步队列，联网后自动提交");
      }
      throw new ApiClientError(0, "OFFLINE", "网络不可用，请检查连接后重试", [], {}, "", true);
    }
    const attempts = method === "GET" || key ? (opts.retries ?? (method === "GET" ? 2 : 1)) : 0;
    let last: ApiClientError | null = null;
    for (let attempt = 0; attempt <= attempts; attempt++) {
      try {
        this.assertCurrent(scope);
        if (opts.signal?.aborted) throw new ApiClientError(0, "ABORTED", "已取消");
        const data = await this.once<T>(scope, method, full, opts.body, key, opts.signal, opts.timeoutMs ?? this.settings.timeoutMs);
        this.assertCurrent(scope);
        return data;
      } catch (error) {
        this.assertCurrent(scope);
        const e = error as ApiClientError;
        if (e.code === "ABORTED" || e.status === 401 || !e.retryable || attempt === attempts) throw e;
        last = e;
        await abortableSleep(300 * 2 ** attempt, opts.signal);
      }
    }
    throw last!;
  }

  private async once<T>(scope: RequestScope, method: string, full: string, body: unknown, key: string | undefined, signal: AbortSignal | undefined, timeoutMs: number): Promise<T> {
    if (scope.transport === "backend") return this.viaBackend<T>(scope, method, full, body, key, signal, timeoutMs);
    const [lo, hi] = this.settings.latency;
    const delay = lo + Math.random() * (hi - lo);
    await abortableSleep(Math.min(delay, timeoutMs + 50), signal);
    this.assertCurrent(scope);
    if (delay > timeoutMs) throw new ApiClientError(0, "TIMEOUT", `请求超时（>${Math.round(timeoutMs / 1000)} 秒）。若是提交操作，系统会用同一幂等键安全重试`, [], {}, "", true);
    if (this.settings.failRate > 0 && Math.random() < this.settings.failRate) throw new ApiClientError(503, "SIMULATED_FAILURE", "模拟的网络/服务故障（可在“运行设置”中关闭）", [], {}, "", true);
    const [path, qs = ""] = full.split("?");
    const query: Record<string, string> = {};
    for (const [k, v] of new URLSearchParams(qs)) query[k] = v;
    if (method === "GET" && path === "/session/personas") {
      // The first visit and account switcher only read the directory.
      // Visiting the sign-in page must not populate a demo database.
      const org = this.rt?.p.db.org ?? (sandboxMode ? null : browserPersistence().load()?.org);
      return activePersonas(org ?? createOrg()) as T;
    }
    if (!this.rt) {
      const { createBrowserDemo } = await import("./browser-demo.ts");
      this.assertCurrent(scope);
      if (signal?.aborted) throw new ApiClientError(0, "ABORTED", "已取消");
      this.rt ??= createBrowserDemo(sandboxMode ? memoryPersistence() : browserPersistence());
    }
    const res = this.rt.server.handle({ method, path, query, body: body === undefined ? undefined : JSON.parse(JSON.stringify(body)), session: { user_id: this.session.user_id, assignment_id: this.session.assignment_id, device: this.session.device }, idempotencyKey: key });
    if (res.status >= 400) throw toError(res.status, res.body);
    return JSON.parse(JSON.stringify(res.body)) as T;
  }

  private async viaBackend<T>(scope: RequestScope, method: string, full: string, body: unknown, key: string | undefined, signal: AbortSignal | undefined, timeoutMs: number): Promise<T> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const abort = () => controller.abort();
    signal?.addEventListener("abort", abort, { once: true });
    try {
      const response = await fetch(`/api/platform/v1${full}`, {
        method, credentials: "same-origin", cache: "no-store", signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...(key ? { "Idempotency-Key": key } : {}),
          ...(scope.assignment_id ? { "X-Assignment-Id": scope.assignment_id } : {}),
          ...(method === "GET" ? { "X-Platform-View": "workspace" } : {}),
          ...(scope.user ? { "X-Expected-User-Id": scope.user } : {}),
        },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      if (response.ok && response.headers?.get?.("content-type")?.startsWith("text/csv")) {
        const content = await response.blob();
        this.assertCurrent(scope);
        controller.signal.throwIfAborted();
        const name = response.headers.get("Content-Disposition")?.split("filename*=UTF-8''")[1];
        return { content, filename: name ? decodeURIComponent(name) : "导出.csv",
          rows: Number(response.headers.get("X-Export-Rows")),
          masked: decodeURIComponent(response.headers.get("X-Export-Masked") || "").split(",").filter(Boolean),
          truncated: false } as T;
      }
      const data = response.status === 204 ? null : await response.json().catch(() => undefined);
      this.assertCurrent(scope);
      controller.signal.throwIfAborted();
      if (response.status === 401 || (response.status === 409 && data?.error?.code === "SESSION_CHANGED")) {
        this.onExpired?.();
      }
      if (!response.ok) {
        if (response.status === 404 && !data?.error) throw new ApiClientError(404, "NOT_IMPLEMENTED_BY_BACKEND", "后端尚未实现该契约接口（请切回“契约模拟”或等待后端交付）");
        throw toError(response.status, data ?? {});
      }
      if (data === undefined) throw new ApiClientError(502, "INVALID_RESPONSE", "后端未返回有效回执，请核对操作状态。", [], {}, "", true);
      return data as T;
    } catch (error) {
      if (error instanceof ApiClientError) throw error;
      if (signal?.aborted) throw new ApiClientError(0, "ABORTED", "已取消");
      if (controller.signal.aborted) throw new ApiClientError(0, "TIMEOUT", "请求超时", [], {}, "", true);
      throw new ApiClientError(0, "NETWORK", "无法连接后端服务", [], {}, "", true);
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
    }
  }

  get<T>(path: string, query?: Record<string, unknown>, signal?: AbortSignal) { return this.request<T>("GET", path, { query, signal }); }
  post<T>(path: string, body?: unknown, opts: { idempotencyKey?: string; queueOffline?: string } = {}) { return this.request<T>("POST", path, { body, ...opts }); }
  patch<T>(path: string, body: unknown, opts: { idempotencyKey?: string } = {}) { return this.request<T>("PATCH", path, { body, ...opts }); }
  put<T>(path: string, body: unknown) { return this.request<T>("PUT", path, { body }); }
  del<T>(path: string, query?: Record<string, unknown>) { return this.request<T>("DELETE", path, { query }); }

  /** Streaming chat turn: replays planned events and token chunks; abort stops output. */
  async streamChat(sessionId: string, content: string, attachments: unknown[], onEvent: (e: StreamEvent & { partial?: string }) => void, signal: AbortSignal): Promise<{ assistantId: string; stopped: boolean }> {
    const scope = this.scope();
    const res = await this.post<{ user: unknown; assistant: { id: string; content: string }; events: StreamEvent[] }>(`/ai/sessions/${sessionId}/messages`, { content, attachments });
    for (const e of res.events) {
      this.assertCurrent(scope);
      if (signal.aborted) break;
      onEvent(e);
      await abortableSleep(e.type === "agent" ? 220 : 140, signal).catch(() => undefined);
    }
    const text = res.assistant.content;
    let shown = "";
    for (let i = 0; i < text.length && !signal.aborted; i += 3) {
      this.assertCurrent(scope);
      shown = text.slice(0, i + 3);
      onEvent({ type: "token", text: shown, partial: shown });
      await abortableSleep(18, signal).catch(() => undefined);
    }
    this.assertCurrent(scope);
    if (signal.aborted) {
      await this.post(`/ai/sessions/${sessionId}/messages/${res.assistant.id}/stop`, { partial: shown });
      return { assistantId: res.assistant.id, stopped: true };
    }
    onEvent({ type: "done" });
    return { assistantId: res.assistant.id, stopped: false };
  }

  // ---------------------------------------------------------------- offline queue
  private readQueue(scope: RequestScope): QueuedMutation[] {
    const rows: QueuedMutation[] = [];
    if (!scope.user) return rows;
    const prefix = queuePrefix(scope);
    try {
      for (const key of Object.keys(localStorage)) {
        if (!key.startsWith(prefix)) continue;
        try {
          const row = JSON.parse(localStorage.getItem(key) ?? "null") as QueuedMutation | null;
          if (row && row.user === scope.user && row.transport === scope.transport && row.assignment_id === scope.assignment_id &&
              row.id && key === prefix + row.id && row.idempotencyKey && typeof row.at === "string" &&
              ["POST", "PATCH", "PUT", "DELETE"].includes(row.method) && typeof row.path === "string" &&
              row.path.startsWith("/") && !row.path.includes("..") && !row.path.includes("\\")) rows.push(row);
        } catch { /* Preserve unreadable items without replaying them. */ }
      }
    } catch { /* Storage is disabled. Enqueue explicitly reports write failures. */ }
    return rows.sort((a, b) => a.at.localeCompare(b.at));
  }

  queue() { return this.readQueue(this.scope()); }

  private enqueue(item: Pick<QueuedMutation, "method" | "path" | "body" | "idempotencyKey" | "label">) {
    const scope = this.scope();
    if (!scope.user) throw new ApiClientError(401, "LOGIN_REQUIRED", "登录后才能保存离线操作。");
    const queued = this.readQueue(scope);
    const existing = queued.find(q => q.idempotencyKey === item.idempotencyKey);
    if (existing) {
      if (existing.method === item.method && existing.path === item.path && JSON.stringify(existing.body) === JSON.stringify(item.body)) return;
      throw new ApiClientError(409, "IDEMPOTENCY_CONFLICT", "同一提交标识对应不同内容，请核对离线记录。");
    }
    const last = Date.parse(queued.at(-1)?.at ?? "");
    const at = new Date(Math.max(Date.now(), Number.isFinite(last) ? last + 1 : 0)).toISOString();
    const row: QueuedMutation = {
      ...item, id: this.newKey(), user: scope.user, transport: scope.transport, assignment_id: scope.assignment_id,
      at, status: "pending",
    };
    try {
      localStorage.setItem(queuePrefix(scope) + row.id, JSON.stringify(row));
    } catch {
      throw new ApiClientError(0, "OFFLINE_STORAGE_FAILED", "无法保存离线操作，请保留当前内容并在联网后重试。");
    }
    this.emit();
  }

  private flushing = new Map<string, Promise<FlushResult>>();
  /** Coalesce same-context callers, and serialize tabs when Web Locks are available. */
  flushQueue(): Promise<FlushResult> {
    const scope = this.scope();
    const name = queuePrefix(scope), key = name + scope.revision;
    const pending = this.flushing.get(key);
    if (pending) return pending;
    const run = () => this.flushOnce(scope);
    const next = Promise.resolve().then(() =>
      typeof navigator !== "undefined" && navigator.locks ? navigator.locks.request(name, run) : run()
    ).finally(() => { this.flushing.delete(key); });
    this.flushing.set(key, next);
    return next;
  }

  private async flushOnce(scope: RequestScope): Promise<FlushResult> {
    const result = { sent: 0, conflicts: 0, failed: 0 };
    if (!this.current(scope) || !this.online) return result;
    for (const row of this.readQueue(scope)) {
      if (!this.current(scope) || !this.online) break;
      if (row.status !== "pending") continue;
      const key = queuePrefix(scope) + row.id;
      const before = JSON.stringify(row);
      // Clear or update just this record. A second tab may delete it or enqueue
      // other work during the await; never replace an entire queue snapshot.
      if (localStorage.getItem(key) !== before) continue;
      let outcome: "sent" | "conflicts" | "failed" = "sent";
      try {
        await this.request(row.method, row.path, { body: row.body, idempotencyKey: row.idempotencyKey, retries: 0 });
      } catch (error) {
        const e = error as ApiClientError;
        if (!this.current(scope) || e.retryable || e.status === 401 || e.code === "SESSION_CHANGED" || e.code === "STALE_CONTEXT") break;
        outcome = e.status === 409 ? "conflicts" : "failed";
        row.status = outcome === "conflicts" ? "conflict" : "failed";
        row.error = e.message;
      }
      if (!this.current(scope)) break;
      if (localStorage.getItem(key) !== before) continue;
      if (outcome === "sent") localStorage.removeItem(key);
      else localStorage.setItem(key, JSON.stringify(row));
      result[outcome]++;
      this.emit();
    }
    return result;
  }

  dropQueued(id: string) {
    if (!this.session.user_id || !id) return;
    localStorage.removeItem(queuePrefix(this.scope()) + id);
    this.emit();
  }

  /** Explicit logout clears this user's current source, never another source's pending writes. */
  clearUserLocalData(user: string) {
    if (!user || user !== this.session.user_id) return;
    const prefix = "hy-platform-offline-v2:" + JSON.stringify([sandboxMode, this.settings.transport, user]).slice(0, -1) + ",";
    try {
      for (const key of Object.keys(localStorage)) {
        const contractCache = this.settings.transport === "contract" && (key.startsWith(`hy-platform-me:${user}:`) || key === `hy-cart-${user}`);
        if (contractCache || key.startsWith(prefix)) {
          localStorage.removeItem(key);
        }
      }
    } catch { /* storage unavailable */ }
    this.emit();
  }

  private liveProbe = 0;
  /** Probe the existing (published) backend for live identity. */
  async probeLive(): Promise<boolean> {
    const scope = this.scope(), serial = ++this.liveProbe;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 1500);
    try {
      const r = await fetch("/api/auth/me", { credentials: "same-origin", signal: controller.signal, cache: "no-store" });
      const me = r.ok ? await r.json() : null;
      if (serial !== this.liveProbe || !this.current(scope)) return false;
      if (!me?.user_id || (scope.transport === "backend" && scope.user && scope.user !== me.user_id)) {
        this.liveIdentity = null; return false;
      }
      this.liveIdentity = { id: me.user_id, name: me.name, email: me.email };
      return true;
    } catch {
      if (serial === this.liveProbe && this.current(scope)) this.liveIdentity = null;
      return false;
    } finally {
      clearTimeout(timer);
    }
  }

  /** A demo identity is never proof of the account behind the live cookie. */
  async liveRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
    const scope = this.scope();
    const user = scope.transport === "backend" ? scope.user : this.liveIdentity?.id;
    const headers = new Headers(init.headers);
    if (!headers.has("Content-Type") && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
    if (user) headers.set("X-Expected-User-Id", user);
    const r = await fetch(`/api${path}`, { ...init, credentials: "same-origin", cache: "no-store", headers });
    const data = r.status === 204 ? null : await r.json().catch(() => undefined);
    this.assertCurrent(scope);
    if (scope.transport === "contract" && user !== this.liveIdentity?.id) {
      throw new ApiClientError(0, "STALE_CONTEXT", "当前后端账户已切换。");
    }
    if (!r.ok) throw new ApiClientError(r.status, "LIVE_ERROR", typeof data?.detail === "string" ? data.detail : `HTTP ${r.status}`);
    if (data === undefined) throw new ApiClientError(502, "INVALID_RESPONSE", "后端未返回有效回执，请核对操作状态。");
    return data as T;
  }
}

function toError(status: number, body: unknown): ApiClientError {
  const e = (body as { error?: { code: string; message: string; fields?: []; details?: Record<string, unknown>; request_id?: string; retryable?: boolean } }).error;
  const transient = status === 408 || status === 429 || status >= 500;
  if (!e) return new ApiClientError(status, "HTTP_ERROR", `请求失败（HTTP ${status}）`, [], {}, "", transient);
  return new ApiClientError(status, e.code, e.message, e.fields ?? [], e.details ?? {}, e.request_id ?? "", !!e.retryable || transient);
}

function abortableSleep(ms: number, signal?: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal?.aborted) return reject(new ApiClientError(0, "ABORTED", "已取消"));
    const cancel = () => { clearTimeout(t); reject(new ApiClientError(0, "ABORTED", "已取消")); };
    const t = setTimeout(() => { signal?.removeEventListener("abort", cancel); resolve(); }, ms);
    signal?.addEventListener("abort", cancel, { once: true });
  });
}

export const api = new ApiClient();

/** Published endpoints of the existing backend, used directly in live panels. */
export async function liveFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  return api.liveRequest<T>(path, init);
}
