/**
 * Minimal REST client for the autonomous-hive backend.
 *
 * The session lives in the backend's HttpOnly `hive_session` cookie (same origin,
 * SameSite=Strict). The console never reads, stores or forwards the token itself.
 */

import { systemText } from '../../i18n/zh';
import { useAccount } from '../state/account';
import { z } from 'zod';

const publicText = (limit: number) => z.string().transform(value => value.slice(0, limit)).nullish().catch(undefined);
/** Allow-list the public work-screen projection; never retain raw runtime records. */
const NativeTaskDetail = z.object({
  task: z.object({
    id: z.string().min(1).max(64), title: publicText(200), status: publicText(64), summary: publicText(3000),
    parent_id: publicText(64), root_id: publicText(64), engine: publicText(48), execution_engine: publicText(48),
    assistant_session_id: publicText(64), coding_run_id: publicText(64), security_project_id: publicText(64),
  }),
  decisions: z.array(z.object({ id: publicText(64), summary: publicText(1000), action: publicText(64), created_at: publicText(64) })).default([]).transform(rows => rows.slice(0, 40)),
  operations: z.array(z.object({ id: publicText(64), name: publicText(240), status: publicText(64), created_at: publicText(64) })).default([]).transform(rows => rows.slice(0, 40)),
  artifacts: z.array(z.object({ id: publicText(64), title: publicText(200), status: publicText(64), created_at: publicText(64) })).default([]).transform(rows => rows.slice(0, 40)),
});
export type NativeTaskDetail = z.infer<typeof NativeTaskDetail>;

export type NativeTaskDetailsState = {
  key?: string;
  status: 'idle' | 'loading' | 'ready' | 'unavailable' | 'error';
  detail?: NativeTaskDetail;
  error?: string;
};

export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(systemText(message));
    this.status = status;
  }
}

export interface HiveUser {
  user_id: string;
  tenant_id: string;
  name: string;
  email: string;
  role: 'admin' | 'member' | string;
}

export interface Provider {
  id: string;
  name: string;
  base_url: string;
  model: string;
  enabled: boolean;
  has_api_key: boolean;
  priority: number;
  max_output_tokens: number;
  timeout_seconds: number;
  output_token_parameter: 'max_tokens' | 'max_completion_tokens';
  version: number;
  routing?: ProviderProfile | null;
}

export interface ProviderProfile {
  api_format: 'openai' | 'openai-responses' | 'anthropic';
  reasoning_effort: 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | null;
  pricing: { currency: string; input_per_million: string; output_per_million: string } | null;
}

export type RoutingStrategy = 'priority' | 'economy' | 'latency';
export interface RoutingSettings {
  version: number;
  policy: {
    strategy: RoutingStrategy;
    review_strategy: RoutingStrategy | null;
    currency: string | null;
    max_estimated_cost: string | null;
    max_output_tokens: number | null;
    review_max_output_tokens: number | null;
    latency_target_ms: number | null;
  };
}

export interface RoutingPreview {
  provider_id: string;
  model: string;
  policy_version: number;
  eligible_count: number;
  selected_by: string;
  max_output_tokens: number;
  estimated_cost: string | null;
  currency: string | null;
  median_latency_ms: number | null;
  latency_target_met: boolean | null;
}

export interface RoutingUsage {
  record_id: string;
  mode: 'colony' | 'hive';
  model: string;
  tokens: number;
  created_at: string;
  routing: {
    stage: 'work' | 'review';
    latency_ms: number;
    input_tokens: number | null;
    output_tokens: number | null;
    currency?: string | null;
    usage_cost_at_configured_rates?: string | null;
  };
}

export interface ProviderDraft {
  name: string;
  base_url: string;
  model: string;
  api_key: string;
  output_token_parameter: 'max_tokens' | 'max_completion_tokens';
}

export interface ProviderTest {
  ok: boolean;
  model: string;
  base_url: string;
  latency_ms: number;
  tokens: number;
  usage_reported: boolean;
  message: string;
}

export interface Grant {
  id: string;
  name: string;
  tools: string[];
  domains: string[];
  revoked: boolean;
  expires_at: number | null;
  daily_tokens: number | null;
  created_at?: string;
}

export interface ColonyAgentView {
  id: string;
  handle: string;
  name: string;
  caste: string;
  state: string | null;
  detail: string | null;
  paused: boolean;
  retired: boolean;
  reputation: number;
  thresholds: Record<string, number> | null;
  specialisation: string[];
  stats: { turns?: number; tokens?: number; done?: number; failed?: number; work?: Record<string, number> } | null;
  load: number;
}

export interface ColonyOverview {
  agents: ColonyAgentView[];
  regulation: boolean;
  limits: Record<string, [number, number]>;
  division_of_labour: number;
  castes: string[];
}

export interface Mission {
  id: string;
  status: string;
}

export interface Material {
  id: string;
  name: string;
  bytes: number;
  sha256: string;
}

/** Turns FastAPI error bodies (a string or a list of validation issues) into one sentence. */
function detail(body: unknown): string | null {
  const envelope = (body as { error?: { message?: unknown } } | null)?.error;
  if (typeof envelope?.message === 'string') return envelope.message;
  const d = (body as { detail?: unknown } | null)?.detail;
  if (typeof d === 'string') return d;
  if (d && typeof d === 'object' && 'code' in d) {
    if (d.code === 'model_cost_budget') return '没有符合费用上限的模型，请检查单价、币种和单次上限。';
    if (d.code === 'no_available_provider') return '当前没有可用连接，请检查启用状态或稍后重试。';
  }
  if (Array.isArray(d) && d.length) {
    const first = d[0] as { loc?: unknown[]; msg?: string };
    const field = Array.isArray(first.loc) ? first.loc.filter((p) => p !== 'body').join('.') : '';
    return [field, first.msg].filter(Boolean).join(': ') || null;
  }
  return null;
}

export interface BillingReport {
  task_runs?: {
    coverage: {total: number; eligible: number; paired: number; unpaired: number;
      exclusions: Record<string, number>; legacy_calls: number};
    comparisons: Array<{currency: string; pairs: number; priority: string; economy: string; difference: string;
      priority_calls: number; economy_calls: number; cheaper: number; equal: number; costlier: number}>;
  } | null;
  batches: Array<{ id: string; provider_id: string; created_at: string; count: number }>;
  counts: Record<string, number>; total: number; matched: number; offset: number;
  calls: number; calls_without_id: number; calls_without_bill: number;
  totals: Array<{ currency: string; billed: string; matched: string; unmatched: string; priced_count: number;
    configured: string | null; comparable_billed: string | null; difference: string | null }>;
  items: Array<{ batch_id: string; line: number; status: string; model: string; currency: string;
    amount: string; input_tokens: number; output_tokens: number; difference?: string }>;
  comparisons: Array<{ currency: string; stage: string; pairs: number; priority: string; economy: string; difference: string }>;
}

const billingPath = '/api/providers/routing/billing';

export class HiveApi {
  constructor(private readonly base: string) {}

  private async call<T>(path: string, method = 'GET', body?: unknown, options: { signal?: AbortSignal; cache?: RequestCache; key?: string } = {}): Promise<T> {
    const account = useAccount.getState();
    const local = !this.base || (typeof location !== 'undefined' && new URL(this.base, location.href).origin === location.origin);
    const viewer = local && !path.startsWith('/api/auth/') ? account.user?.user_id : undefined;
    const headers: Record<string, string> = {};
    if (options.key) headers['Idempotency-Key'] = options.key;
    if (viewer) headers['X-Expected-User-Id'] = viewer;
    if (body !== undefined && !(body instanceof FormData)) headers['Content-Type'] = 'application/json';
    let res: Response;
    try {
      res = await fetch(this.base + path, {
        method,
        credentials: 'same-origin',
        headers: Object.keys(headers).length ? headers : undefined,
        cache: 'no-store',
        body: body instanceof FormData ? body : body === undefined ? undefined : JSON.stringify(body),
        signal: options.signal,
      });
    } catch (error) {
      if (options.signal?.aborted || (error instanceof Error && error.name === 'AbortError')) throw error;
      throw new ApiError(0, "无法连接蜂巢后端");
    }
    let data: unknown = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    if (viewer) {
      if (useAccount.getState().revision !== account.revision) throw new DOMException('工作区已切换', 'AbortError');
      const code = (data as { error?: { code?: unknown } } | null)?.error?.code;
      if (res.status === 401 || (res.status === 409 && (code === 'SESSION_CHANGED' || (path.startsWith('/api/platform/v1/ai/') && code === 'REQUEST_REJECTED') || detail(data) === '当前登录账号已更换，请刷新工作区。'))) {
        useAccount.getState().setUser(null);
      }
    }
    if (!res.ok) throw new ApiError(res.status, detail(data) ?? `请求失败（HTTP ${res.status})`);
    return data as T;
  }

  assistant<T>(path: string, method = 'GET', body?: unknown, key?: string, signal?: AbortSignal) {
    if (!useAccount.getState().user || (this.base && new URL(this.base, location.href).origin !== location.origin)) {
      throw new ApiError(401, '请先登录当前蜂巢工作空间');
    }
    return this.call<T>('/api/platform/v1/ai' + path, method, body, { signal, key });
  }

  me = async (signal?: AbortSignal) => {
    const user = await this.call<HiveUser>('/api/auth/me', 'GET', undefined, { signal, cache: 'no-store' });
    if (!user?.tenant_id || !user.user_id) throw new ApiError(502, '登录状态响应不完整');
    return user;
  };
  login = (email: string, password: string) => this.call<HiveUser>('/api/auth/login', 'POST', { email, password });
  register = (p: { email: string; password: string; name: string; team_name: string; invite_token?: string }) =>
    this.call<HiveUser>('/api/auth/register', 'POST', p);
  logout = () => this.call<{ ok: boolean }>('/api/auth/logout', 'POST');
  invite = () => this.call<{ token: string }>('/api/invitations', 'POST');

  providers = () => this.call<Provider[]>('/api/providers');
  createProvider = (p: ProviderDraft) => this.call<Provider>('/api/providers', 'POST', p);
  updateProvider = (id: string, changes: Partial<ProviderDraft & { enabled: boolean; routing: ProviderProfile; priority: number; expected_version: number }>) =>
    this.call<Provider>(`/api/providers/${encodeURIComponent(id)}`, 'PATCH', changes);
  routing = () => this.call<RoutingSettings>('/api/providers/routing');
  saveRouting = (settings: RoutingSettings) => this.call<RoutingSettings>('/api/providers/routing', 'PUT', settings);
  routePreview = (input_tokens: number, is_verifier: boolean, mode: 'colony' | 'hive') =>
    this.call<RoutingPreview>('/api/providers/route-preview', 'POST', { input_tokens, is_verifier, mode });
  routingUsage = () => this.call<RoutingUsage[]>('/api/providers/routing/usage?limit=5');
  billing = (offset: number, batch: string) => this.call<BillingReport>(
    billingPath + '?limit=15&offset=' + offset + (batch ? '&batch_id=' + encodeURIComponent(batch) : ''));
  billingTemplate = () => this.base + billingPath + '/template';
  importBill = (provider: string, file: File) => {
    const data = new FormData();
    data.append('file', file);
    return this.call<{ batch_id: string | null; accepted: number; duplicates: number }>(
      billingPath + '/import/' + encodeURIComponent(provider), 'POST', data);
  };
  voidBill = (id: string) => this.call<{ void: boolean }>(
    billingPath + '/batches/' + encodeURIComponent(id) + '/void', 'POST');
  /** Probe a draft (base_url/model/api_key) or a saved provider (provider_id). */
  testProvider = (p: Partial<ProviderDraft> & { provider_id?: string }) => this.call<ProviderTest>('/api/providers/test', 'POST', p);
  listModels = (p: Partial<ProviderDraft> & { provider_id?: string }) =>
    this.call<{ models: { id: string }[]; base_url: string }>('/api/providers/models', 'POST', p);

  grants = () => this.call<Grant[]>('/api/grants');
  createGrant = (p: { name: string; tools: string[]; daily_tokens?: number | null }) => this.call<Grant>('/api/grants', 'POST', p);
  revokeGrant = (id: string) => this.call<Grant>(`/api/grants/${encodeURIComponent(id)}/revoke`, 'POST');

  colony = () => this.call<ColonyOverview>('/api/colony');
  colonySettings = (p: { regulation?: boolean }) => this.call<unknown>('/api/colony/settings', 'PATCH', p);

  nativeTaskDetail = async (sourceTaskId: string, signal?: AbortSignal): Promise<NativeTaskDetail> => {
    if (this.base) {
      const origin = typeof location !== 'undefined' ? location.origin : undefined;
      if (!origin || new URL(this.base, origin).origin !== origin) throw new ApiError(0, '任务详情仅允许同源读取');
    }
    if (!sourceTaskId || sourceTaskId.length > 64) throw new ApiError(0, '任务来源标识无效');
    const raw = await this.call<unknown>(`/api/platform/v1/work-screen/tasks/${encodeURIComponent(sourceTaskId)}`, 'GET', undefined, { signal, cache: 'no-store' });
    const result = NativeTaskDetail.safeParse(raw);
    if (!result.success || result.data.task.id !== sourceTaskId) throw new ApiError(0, '任务详情与当前工蜂不匹配');
    return result.data;
  };

  createMission = (p: { title: string; goal: string; mode: 'colony'; priority: number; grant_id: string; max_steps: number; start_paused: true }) =>
    this.call<Mission>('/api/tasks', 'POST', p);
  mission = (id: string) => this.call<Mission>(`/api/tasks/${encodeURIComponent(id)}`);
  controlMission = (id: string, action: 'resume' | 'cancel') => this.call<Mission>(`/api/tasks/${encodeURIComponent(id)}/control`, 'POST', {action});
  materials = (id: string) => this.call<Material[]>(`/api/tasks/${encodeURIComponent(id)}/materials`);
  uploadMaterial = (id: string, file: File) => {
    const body = new FormData();
    body.append('file', file);
    return this.call<Material>(`/api/tasks/${encodeURIComponent(id)}/materials`, 'POST', body);
  };
}

/** One selected bee at a time. No cross-selection or cross-account detail cache. */
export class NativeTaskDetailsReader {
  state: NativeTaskDetailsState = { status: 'idle' };
  private epoch = 0;
  private controller: AbortController | null = null;

  constructor(private readonly api: Pick<HiveApi, 'nativeTaskDetail'>, private readonly changed: (state: NativeTaskDetailsState) => void) {}

  clear() {
    this.epoch++;
    this.controller?.abort();
    this.controller = null;
    this.publish({ status: 'idle' });
  }

  private publish(state: NativeTaskDetailsState) {
    this.state = state;
    this.changed(state);
  }

  async load(taskId: string, key: string) {
    this.clear();
    const epoch = this.epoch, controller = new AbortController();
    this.controller = controller;
    this.publish({ key, status: 'loading' });
    try {
      const detail = await this.api.nativeTaskDetail(taskId, controller.signal);
      if (controller.signal.aborted || epoch !== this.epoch) return;
      this.publish({ key, status: 'ready', detail });
    } catch (error) {
      if (controller.signal.aborted || epoch !== this.epoch) return;
      this.controller = null;
      controller.abort();
      this.epoch++;
      const denied = error instanceof ApiError && [401, 403, 404].includes(error.status);
      this.publish({ key, status: denied ? 'unavailable' : 'error',
        error: denied ? '当前任务已不可读取，请重新核对权限或任务是否存在。' : '暂时无法读取任务详情。' });
    }
  }
}

/** Routes and query names are supported by the existing workspaces. */
export function nativeWorkspaceLink(task: NativeTaskDetail['task'] | undefined, sourceEngine?: string): string {
  const engine = sourceEngine ?? task?.engine;
  if (task?.assistant_session_id) return `/assistant/?session=${encodeURIComponent(task.assistant_session_id)}`;
  if (engine === 'assistant' || task?.execution_engine === 'assistant_workspace') return '/assistant/';
  if (task?.security_project_id) return `/security/?project=${encodeURIComponent(task.security_project_id)}`;
  if (engine === 'security') return '/security/';
  if (engine === 'coding') return '/legacy/coding.html';
  return '/work-screen/';
}

/**
 * Tools a standard console authorization grants. Mirrors the backend's default
 * grant; shown to the operator before anything is created.
 */
export const STANDARD_TOOLS: { id: string; label: string }[] = [
  { id: 'files.read', label: "读取任务工作区文件" },
  { id: 'files.write', label: "写入任务工作区文件" },
  { id: 'files.list', label: "列出任务工作区文件" },
  { id: 'artifacts.read', label: "读取当前任务产生的证据" },
  { id: 'evidence.search', label: "检索当前任务已有的证据" },
  { id: 'json.query', label: "查询 JSON 数据" },
  { id: 'web.search', label: "搜索公开网页，无需凭据" },
  { id: 'web.read', label: "读取公开网页，仅限 GET 且不发送凭据" },
  { id: 'image.ocr', label: "通过本地 OCR 读取图片文字" },
  { id: 'capabilities.search', label: "发现与任务匹配的已授权能力" },
  { id: 'materials.list', label: "列出任务附件" },
  { id: 'materials.copy', label: "将任务附件复制到工蜂工作区" },
  { id: 'knowledge.search', label: "检索团队知识库" },
  { id: 'knowledge.read', label: "读取知识片段，并重新检查来源权限" },
];
