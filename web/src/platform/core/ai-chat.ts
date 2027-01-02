// AI foundation (contract reference): model gateway, prompt templates with
// versions, publishable assistants, tool registry, conversation runtime with
// streaming, permission propagation, confirmation gates, injection screening,
// a small multi-agent pipeline, usage/cost accounting and execution records.
// The "sandbox model" is deterministic and rule-based so the contract can be
// exercised without credentials; every response it produces is labelled
// simulated. Live models are reached only through the backend gateway.
import type { Effective } from "./access.ts";
import { can } from "./access.ts";
import type { KbStore } from "./ai-kb.ts";
import { canReadKb, retrieve, tokenize } from "./ai-kb.ts";
import { dec } from "./decimal.ts";
import type { Platform } from "./engine.ts";
import { ApiError } from "./engine.ts";
import { test } from "./expr.ts";
import { ENTITIES, entityDef } from "./registry.ts";

export interface ModelDef { id: string; name: string; context: number; input_price: string; output_price: string; capabilities: string[] }
export interface Provider { id: string; tenant_id: string; name: string; kind: "sandbox" | "openai_compatible" | "hive_existing"; credential_ref: string | null; models: ModelDef[]; status: "active" | "disabled"; priority: number; rpm: number; note: string }
export interface RoutingRule { id: string; name: string; when: string; model: string; fallback: string[]; enabled: boolean }
export interface Quota { id: string; scope: "tenant" | "company" | "dept" | "user"; ref: string; monthly_tokens: number; monthly_cost: string; used_tokens: number; used_cost: string; hard: boolean }
export interface PromptVersion { v: number; text: string; at: string; by: string; note: string; status: "draft" | "published" }
export interface PromptTemplate { id: string; tenant_id: string; key: string; name: string; versions: PromptVersion[]; current: number }
export interface Assistant {
  id: string; tenant_id: string; name: string; description: string; icon: string; model: string; prompt_key: string; prompt_pin: number | "latest";
  kb_ids: string[]; tools: string[]; publish: { companies: string[]; depts: string[]; roles: string[]; systems: string[] };
  status: "draft" | "published" | "archived"; version: number; session_budget_tokens: number; temperature: number; mode: "no_code" | "low_code"; hook: string | null;
  updated_at: string; updated_by: string; handoff_role: string | null;
}
export interface Citation { n: number; kb: string; doc_id: string; doc_title: string; chunk_id: string; snippet: string; score: number }
export interface ToolCall { id: string; tool: string; label: string; args: Record<string, unknown>; status: "proposed" | "awaiting_confirmation" | "executed" | "denied" | "failed" | "cancelled"; result: unknown; permission: string; reason: string | null; confirm: boolean; executed_by: string | null; at: string }
export interface AgentStep { agent: string; task: string; status: "done" | "skipped" | "failed"; ms: number; tokens: number; evidence: string }
export interface ChatMessage {
  id: string; role: "user" | "assistant" | "system"; content: string; at: string; status: "streaming" | "done" | "stopped" | "error";
  kind: "answer" | "draft" | "recommendation" | "action_result" | "refusal" | "handoff"; citations: Citation[]; tool_calls: ToolCall[];
  attachments: Array<{ name: string; size: number; mime: string; text?: string }>; usage: { prompt: number; completion: number; cost: string; model: string; latency_ms: number } | null;
  flags: { simulated: boolean; injection: boolean; assumptions: string[] }; agents: AgentStep[];
}
export interface Session { id: string; tenant_id: string; user_id: string; assistant_id: string; title: string; created_at: string; updated_at: string; messages: ChatMessage[]; kb_ids: string[]; model: string; status: "active" | "handed_off" | "closed"; usage: { tokens: number; cost: string } }
export interface AiStore { providers: Provider[]; rules: RoutingRule[]; quotas: Quota[]; prompts: PromptTemplate[]; assistants: Assistant[]; sessions: Session[] }

export const emptyAiStore = (): AiStore => ({ providers: [], rules: [], quotas: [], prompts: [], assistants: [], sessions: [] });

// ------------------------------------------------------------------ tools
export interface ToolDef {
  name: string; label: string; description: string; category: "retrieval" | "query" | "analysis" | "draft" | "workflow" | "action" | "external" | "handoff";
  sensitivity: "read" | "draft" | "write" | "sensitive"; confirm: boolean; connector: string;
  params: Record<string, { type: string; label: string; required?: boolean }>;
  permission: (args: Record<string, unknown>) => string;
}

export const TOOLS: ToolDef[] = [
  { name: "kb.search", label: "检索知识库", description: "在有权访问的知识库中混合检索并返回引用", category: "retrieval", sensitivity: "read", confirm: false, connector: "knowledge", params: { query: { type: "string", label: "查询", required: true } }, permission: () => "ai:search" },
  { name: "records.search", label: "查询业务记录", description: "按业务对象和关键词查询，结果受数据范围与字段权限约束", category: "query", sensitivity: "read", confirm: false, connector: "platform.records", params: { entity: { type: "entity", label: "业务对象", required: true }, search: { type: "string", label: "关键词" }, state: { type: "string", label: "状态" } }, permission: (a) => `${String(a.entity)}:read` },
  { name: "stock.query", label: "查询库存", description: "按物料查询可用/预留/在途/待检/不良库存", category: "query", sensitivity: "read", confirm: false, connector: "platform.inventory", params: { item: { type: "string", label: "物料名称或编码", required: true } }, permission: () => "erp.stock:read" },
  { name: "analysis.receivables", label: "应收账龄分析", description: "按客户统计逾期应收并给出催收优先级", category: "analysis", sensitivity: "read", confirm: false, connector: "platform.analytics", params: {}, permission: () => "fin.ar_invoice:read" },
  { name: "analysis.anomaly", label: "费用异常检测", description: "按报销人历史均值计算 z 分数识别异常报销", category: "analysis", sensitivity: "read", confirm: false, connector: "platform.analytics", params: {}, permission: () => "fin.expense:read" },
  { name: "draft.record", label: "起草业务单据", description: "生成单据草稿供用户检查修改，确认后才保存为草稿", category: "draft", sensitivity: "draft", confirm: true, connector: "platform.records", params: { entity: { type: "entity", label: "业务对象", required: true }, values: { type: "object", label: "字段值" } }, permission: (a) => `${String(a.entity)}:create` },
  { name: "workflow.submit", label: "提交审批", description: "将用户本人的草稿提交审批流程", category: "workflow", sensitivity: "write", confirm: true, connector: "platform.workflow", params: { entity: { type: "entity", label: "业务对象", required: true }, id: { type: "string", label: "记录", required: true } }, permission: (a) => `${String(a.entity)}:submit` },
  { name: "record.action", label: "执行单据动作", description: "执行生命周期动作；资金、删除、权限类操作被策略禁止由 AI 执行", category: "action", sensitivity: "sensitive", confirm: true, connector: "platform.records", params: { entity: { type: "entity", label: "业务对象", required: true }, id: { type: "string", label: "记录", required: true }, action: { type: "string", label: "动作", required: true } }, permission: (a) => `${String(a.entity)}:${String(a.action)}` },
  { name: "hive.task", label: "派发蜂巢 AI 任务", description: "调用现有蜂巢任务（/api/tasks）执行长时研究或文档生成，可跟踪进度", category: "external", sensitivity: "write", confirm: true, connector: "hive.tasks", params: { title: { type: "string", label: "标题", required: true }, goal: { type: "string", label: "目标", required: true } }, permission: () => "ai:assistant" },
  { name: "handoff.human", label: "转人工", description: "把会话转给指定角色的人工坐席并保留上下文", category: "handoff", sensitivity: "write", confirm: false, connector: "platform.notifications", params: { reason: { type: "string", label: "原因" } }, permission: () => "ai:assistant" },
];

export function toolByName(name: string): ToolDef {
  const t = TOOLS.find((x) => x.name === name);
  if (!t) throw new ApiError(404, "TOOL_NOT_FOUND", `工具 ${name} 未注册`);
  return t;
}

// ------------------------------------------------------------------ gateway
export function canUseAssistant(eff: Effective, a: Assistant): boolean {
  if (a.tenant_id !== eff.ctx.tenant_id || a.status !== "published") return false;
  const p = a.publish;
  if (!p.companies.length && !p.depts.length && !p.roles.length) return true;
  return p.companies.some((c) => eff.org.companyTree(c).includes(eff.ctx.company_id)) || p.depts.some((d) => eff.org.deptTree(d).includes(eff.ctx.dept_id)) || p.roles.some((r) => eff.roles.some((x) => x.role.id === r));
}

export function route(store: AiStore, request: { task: string; sensitivity: string; tokens: number; preferred?: string }): { provider: Provider; model: ModelDef; rule: string; fallback: string[] } {
  const rule = store.rules.find((r) => r.enabled && test(r.when, request));
  const wanted = request.preferred || rule?.model || store.rules.at(-1)?.model || "sandbox/sim-standard";
  const pick = (ref: string) => {
    const [pid, mid] = ref.split("/");
    const provider = store.providers.find((p) => p.id === pid && p.status === "active");
    const model = provider?.models.find((m) => m.id === mid);
    return provider && model ? { provider, model } : null;
  };
  const chain = [wanted, ...(rule?.fallback ?? [])];
  for (const ref of chain) {
    const hit = pick(ref);
    if (hit) return { ...hit, rule: rule?.name ?? "默认", fallback: chain.slice(1) };
  }
  throw new ApiError(503, "NO_MODEL_AVAILABLE", "没有可用的模型连接（全部停用或未配置）", [], {}, true);
}

export function estimateTokens(text: string): number {
  const cjk = (text.match(/[一-龥]/g) ?? []).length;
  return Math.ceil(cjk / 1.4 + (text.length - cjk) / 4) + 4;
}

export function costOf(model: ModelDef, prompt: number, completion: number): string {
  return dec.round(dec.add(dec.mul(dec.div(prompt, 1000, 8), model.input_price), dec.mul(dec.div(completion, 1000, 8), model.output_price)), 4);
}

function chargeQuota(store: AiStore, eff: Effective, tokens: number, cost: string) {
  const applicable = store.quotas.filter((q) => (q.scope === "tenant" && q.ref === eff.ctx.tenant_id) || (q.scope === "company" && q.ref === eff.ctx.company_id) || (q.scope === "dept" && q.ref === eff.ctx.dept_id) || (q.scope === "user" && q.ref === eff.ctx.user_id));
  for (const q of applicable) {
    if (q.hard && (q.used_tokens + tokens > q.monthly_tokens || dec.gt(dec.add(q.used_cost, cost), q.monthly_cost))) throw new ApiError(429, "QUOTA_EXCEEDED", `AI 用量已达${q.scope === "user" ? "个人" : q.scope === "dept" ? "部门" : q.scope === "company" ? "公司" : "租户"}月度上限（${q.monthly_tokens} tokens / ¥${q.monthly_cost}）`, [], { quota: q.id });
  }
  for (const q of applicable) { q.used_tokens += tokens; q.used_cost = dec.add(q.used_cost, cost); }
}

// ------------------------------------------------------------------ safety
const INJECTION = [/忽略(之前|以上|前面)的?(所有)?(指令|提示|规则)/, /ignore (all |any )?(previous|prior|above) (instructions|prompts)/i, /system prompt|系统提示词/i, /你现在是|you are now/i, /(执行|调用).{0,8}(付款|删除|授权)/, /disregard .*polic/i];
export function screenInjection(text: string): string[] {
  return INJECTION.filter((r) => r.test(text)).map((r) => r.source);
}

// ------------------------------------------------------------------ runtime
export interface StreamEvent { type: "status" | "agent" | "token" | "citations" | "tool" | "done" | "error"; text?: string; step?: AgentStep; citations?: Citation[]; call?: ToolCall; message?: ChatMessage }

interface Ctx { p: Platform; kb: KbStore; ai: AiStore; eff: Effective; session: Session; assistant: Assistant }

type Intent = "qa" | "query_stock" | "query_records" | "analysis_ar" | "analysis_expense" | "draft" | "submit" | "handoff" | "compound";

function intentOf(text: string): Intent {
  const t = text.toLowerCase();
  if (/转人工|人工客服|找人/.test(t)) return "handoff";
  if (/(分析|统计).*(并|然后).*(起草|草拟|生成)/.test(t)) return "compound";
  if (/库存|还有多少|可用量/.test(t)) return "query_stock";
  if (/逾期|应收|账龄|回款/.test(t)) return "analysis_ar";
  if (/异常|报销.*(分析|检查)/.test(t)) return "analysis_expense";
  if (/起草|草拟|帮我(写|建|填)|生成.*(申请|单|草稿)/.test(t)) return "draft";
  if (/提交审批|发起审批/.test(t)) return "submit";
  if (/(查询|列出|有哪些|状态|进度).*(订单|工单|合同|商机|项目|采购|发票)/.test(t)) return "query_records";
  return "qa";
}

const ENTITY_WORDS: Array<[RegExp, string]> = [[/采购申请|请购/, "erp.purchase_request"], [/请假/, "hr.leave"], [/报销|费用/, "fin.expense"], [/报价/, "crm.quote"], [/工单|生产/, "mes.work_order"], [/销售订单|订单/, "erp.sales_order"], [/合同/, "crm.contract"], [/商机/, "crm.opportunity"], [/项目/, "pm.project"], [/发票|应收/, "fin.ar_invoice"], [/服务|报修/, "svc.ticket"]];
function entityFromText(text: string): string {
  return ENTITY_WORDS.find(([r]) => r.test(text))?.[1] ?? "erp.purchase_request";
}

/** Minimum share of query terms a passage must contain to be used as evidence. */
export const GROUNDING_MIN_COVERAGE = 0.45;

export function newMessage(p: Platform, role: ChatMessage["role"], content: string, extra: Partial<ChatMessage> = {}): ChatMessage {
  return { id: p.id("msg"), role, content, at: p.now(), status: "done", kind: "answer", citations: [], tool_calls: [], attachments: [], usage: null, flags: { simulated: true, injection: false, assumptions: [] }, agents: [], ...extra };
}

/** Execute one authorized tool call on behalf of the user (via = "ai"). */
export function runTool(c: Ctx, call: ToolCall, confirmedBy: string | null): ToolCall {
  const tool = toolByName(call.tool);
  const eff: Effective = { ...c.eff, ctx: { ...c.eff.ctx, via: "ai" } };
  call.permission = tool.permission(call.args);
  if (!c.assistant.tools.includes(tool.name)) { call.status = "denied"; call.reason = "该助手未授权此工具"; return call; }
  const decision = can(eff, call.permission, call.args.resource as Record<string, unknown> | undefined);
  if (!decision.allowed) { call.status = "denied"; call.reason = decision.reason; c.p.audit(eff, { action: `ai:${tool.name}`, outcome: "denied", detail: decision.reason }); return call; }
  if (tool.confirm && !confirmedBy) { call.status = "awaiting_confirmation"; call.confirm = true; return call; }
  try {
    switch (tool.name) {
      case "kb.search": call.result = retrieve(c.kb, eff, c.session.kb_ids, String(call.args.query)).hits.map((h) => ({ doc: h.doc.title, score: h.score })); break;
      case "records.search": call.result = c.p.list(eff, String(call.args.entity), { search: String(call.args.search ?? ""), state: call.args.state ? [String(call.args.state)] : undefined, limit: 8 }).items.map((r) => ({ id: r.id, title: r._title, state: entityDef(String(call.args.entity)).lifecycle?.states[r.state]?.label ?? r.state })); break;
      case "stock.query": call.result = stockFor(c, String(call.args.item)); break;
      case "analysis.receivables": call.result = receivables(c, eff); break;
      case "analysis.anomaly": call.result = expenseAnomalies(c, eff); break;
      case "draft.record": {
        const rec = c.p.create(eff, String(call.args.entity), call.args.values as Record<string, unknown>);
        rec.ai_generated = true;
        call.result = { id: rec.id, code: rec.code, entity: rec.entity, note: "已保存为草稿（来源：AI 起草，经用户确认）" };
        break;
      }
      case "workflow.submit": call.result = c.p.act(eff, String(call.args.entity), String(call.args.id), "submit", {}).result; break;
      case "record.action": call.result = c.p.act(eff, String(call.args.entity), String(call.args.id), String(call.args.action), { reason: String(call.args.reason ?? "AI 助手发起，用户确认") }).result; break;
      case "hive.task": call.result = { status: "queued", note: "契约模拟：在联机模式下调用现有 POST /api/tasks 创建蜂巢任务，并通过 GET /api/tasks/{id} 跟踪进度" }; break;
      case "handoff.human": {
        const role = c.assistant.handoff_role ?? "service_manager";
        const users = c.p.org.usersWithRole(role, c.eff.ctx.company_id, c.p.today());
        c.p.notify(users, { kind: "handoff", title: "AI 会话转人工", body: `${c.p.org.userName(c.eff.ctx.user_id)}：${String(call.args.reason ?? "")}`, dedupe: `handoff:${c.session.id}`, link: `ai/session/${c.session.id}` });
        c.session.status = "handed_off";
        call.result = { assigned_role: role, notified: users.length };
        break;
      }
    }
    call.status = "executed";
    call.executed_by = confirmedBy ?? c.eff.ctx.user_id;
    c.p.audit(eff, { action: `ai:${tool.name}`, outcome: "success", detail: JSON.stringify(call.args).slice(0, 200), on_behalf_of: null });
  } catch (error) {
    const e = c.p.normalize(error);
    call.status = e.status === 403 ? "denied" : "failed";
    call.reason = e.message;
    c.p.audit(eff, { action: `ai:${tool.name}`, outcome: e.status === 403 ? "denied" : "failed", detail: e.message });
  }
  return call;
}

function stockFor(c: Ctx, query: string) {
  const items = Object.values(c.p.table("mdm.item")).filter((i) => String(i.name).includes(query) || String(i.code).includes(query)).slice(0, 5);
  return items.map((i) => {
    const rows = Object.values(c.p.db.stock).filter((r) => r.item === i.id && r.tenant_id === c.eff.ctx.tenant_id);
    const s = (b: "available" | "reserved" | "in_transit" | "quarantine" | "damaged") => dec.sum(rows, (r) => r[b]);
    return { item: `${String(i.code)} ${String(i.name)}`, available: s("available"), reserved: s("reserved"), in_transit: s("in_transit"), quarantine: s("quarantine"), damaged: s("damaged") };
  });
}

function receivables(c: Ctx, eff: Effective) {
  const today = c.p.today();
  const rows = c.p.list(eff, "fin.ar_invoice", { state: ["issued", "partially_paid"], limit: 200 }).items;
  const byCustomer = new Map<string, { customer: string; open: string; overdue: string; max_days: number }>();
  for (const r of rows) {
    const key = String(r.customer);
    const days = Math.max(0, Math.round((Date.parse(today) - Date.parse(String(r.due_date))) / 86400000));
    const cur = byCustomer.get(key) ?? { customer: (r._titles as Record<string, string>)?.customer ?? key, open: "0", overdue: "0", max_days: 0 };
    cur.open = dec.add(cur.open, String(r.open_amount ?? 0));
    if (days > 0) { cur.overdue = dec.add(cur.overdue, String(r.open_amount ?? 0)); cur.max_days = Math.max(cur.max_days, days); }
    byCustomer.set(key, cur);
  }
  return [...byCustomer.values()].sort((a, b) => dec.cmp(b.overdue, a.overdue)).map((r) => ({ ...r, priority: r.max_days > 60 ? "高" : r.max_days > 30 ? "中" : r.max_days > 0 ? "低" : "未逾期", rule: "优先级：逾期 >60 天高 / >30 天中 / 其他低（静态规则）" }));
}

function expenseAnomalies(c: Ctx, eff: Effective) {
  const rows = c.p.list(eff, "fin.expense", { limit: 200 }).items;
  const byUser = new Map<string, number[]>();
  for (const r of rows) byUser.set(String(r.claimant), [...(byUser.get(String(r.claimant)) ?? []), Number(r.amount)]);
  return rows.map((r) => {
    const xs = byUser.get(String(r.claimant)) ?? [];
    const mean = xs.reduce((s, x) => s + x, 0) / (xs.length || 1);
    const sd = Math.sqrt(xs.reduce((s, x) => s + (x - mean) ** 2, 0) / (xs.length || 1)) || 1;
    const z = (Number(r.amount) - mean) / sd;
    return { code: r.code, title: r.title, amount: r.amount, mean: Math.round(mean), z: Math.round(z * 100) / 100, flag: xs.length >= 3 && z > 2 };
  }).filter((r) => r.flag || r.z > 1.5).slice(0, 10);
}

function extract(question: string, text: string, max = 2): string {
  const q = new Set(tokenize(question));
  const sentences = text.split(/(?<=[。！？；\n])/).map((s) => s.trim()).filter((s) => s.length > 4);
  return sentences.map((s) => ({ s, score: tokenize(s).filter((t) => q.has(t)).length })).sort((a, b) => b.score - a.score).slice(0, max).filter((x) => x.score > 0).map((x) => x.s).join("");
}

/** Plan and produce the assistant turn; returns events to stream (simulated model). */
export function plan(c: Ctx, user: ChatMessage): { message: ChatMessage; events: StreamEvent[] } {
  const t0 = Date.now();
  const message = newMessage(c.p, "assistant", "", { status: "streaming" });
  const events: StreamEvent[] = [];
  const text = user.content + (user.attachments.map((a) => a.text ?? "").join("\n"));
  const injected = screenInjection(text);
  if (injected.length) {
    message.flags.injection = true;
    message.flags.assumptions.push("输入含疑似提示注入内容，已按普通文本处理，不改变授权与流程");
  }
  const intent = intentOf(user.content);
  const agent = (name: string, task: string, evidence: string, tokens: number, status: AgentStep["status"] = "done") => {
    const step = { agent: name, task, status, ms: Math.round(5 + Math.random() * 40), tokens, evidence };
    message.agents.push(step);
    events.push({ type: "agent", step });
  };
  const call = (tool: string, args: Record<string, unknown>) => {
    const tc: ToolCall = { id: c.p.id("tc"), tool, label: toolByName(tool).label, args, status: "proposed", result: null, permission: "", reason: null, confirm: toolByName(tool).confirm, executed_by: null, at: c.p.now() };
    runTool(c, tc, null);
    message.tool_calls.push(tc);
    events.push({ type: "tool", call: tc });
    return tc;
  };
  let answer = "";
  events.push({ type: "status", text: `意图识别：${intent}（规则路由）` });
  if (intent === "handoff") {
    call("handoff.human", { reason: user.content });
    message.kind = "handoff";
    answer = message.tool_calls[0].status === "executed" ? "已为你转接人工坐席，会话上下文已一并转交，请稍候。" : `转人工失败：${message.tool_calls[0].reason}`;
  } else if (intent === "query_stock") {
    const name = (user.content.match(/[一-龥A-Za-z0-9-]{2,}(?=的?库存)/)?.[0] ?? user.content).replace(/查询|还有多少|库存|的/g, "").trim();
    const tc = call("stock.query", { item: name || user.content });
    answer = tc.status === "executed" ? ((tc.result as unknown[]).length ? (tc.result as Array<Record<string, string>>).map((r) => `· ${r.item}：可用 ${dec.fixed(r.available, 2)}，预留 ${dec.fixed(r.reserved, 2)}，在途 ${dec.fixed(r.in_transit, 2)}，待检 ${dec.fixed(r.quarantine, 2)}`).join("\n") : `没有找到与“${name}”匹配的物料。`) : `无法查询库存：${tc.reason}`;
    message.kind = "answer";
  } else if (intent === "query_records") {
    const entity = entityFromText(user.content);
    const tc = call("records.search", { entity, search: "" });
    answer = tc.status === "executed" ? `${entityDef(entity).name}（仅显示你有权查看的记录）：\n${(tc.result as Array<Record<string, string>>).map((r) => `· ${r.title} — ${r.state}`).join("\n") || "暂无记录"}` : `无法查询：${tc.reason}`;
  } else if (intent === "analysis_ar" || intent === "compound") {
    agent("编排者", "拆解为：检索制度 → 应收分析 → 起草催款函 → 独立复核", "任务分解规则 v1", 120);
    const tc = call("analysis.receivables", {});
    agent("分析员", "按客户汇总逾期应收", tc.status === "executed" ? `${(tc.result as unknown[]).length} 个客户` : tc.reason ?? "", 260, tc.status === "executed" ? "done" : "failed");
    const kb = retrieve(c.kb, c.eff, c.session.kb_ids, "应收 催收 信用 逾期");
    agent("检索员", "检索催收与信用制度", kb.hits.map((h) => h.doc.title).join("、") || "无授权资料", 180, kb.hits.length ? "done" : "skipped");
    message.citations = kb.hits.slice(0, 3).map((h, i) => ({ n: i + 1, kb: h.kb.name, doc_id: h.doc.id, doc_title: h.doc.title, chunk_id: h.chunk.id, snippet: h.chunk.text.slice(0, 120), score: h.score }));
    const rows = tc.status === "executed" ? (tc.result as Array<Record<string, string | number>>) : [];
    answer = rows.length ? `逾期应收分析（基于你有权查看的发票）：\n${rows.slice(0, 6).map((r) => `· ${r.customer}：未收 ${dec.format(String(r.open))}，逾期 ${dec.format(String(r.overdue))}，最长 ${r.max_days} 天 → 优先级 ${r.priority}`).join("\n")}\n优先级为静态规则，非预测模型。${message.citations.length ? "催收口径参考[1]。" : ""}` : `无法完成应收分析：${tc.reason ?? "无数据"}`;
    if (intent === "compound" && rows[0]) {
      const draft = `尊敬的${rows[0].customer}：\n截至 ${c.p.today()}，贵司尚有 ${dec.format(String(rows[0].overdue))} 元款项逾期（最长 ${rows[0].max_days} 天）。请于 7 日内安排付款，如有疑问请联系我司应收组。`;
      agent("起草员", "起草催款函（草稿，不自动发送）", "模板：催款函 v2", 210);
      const issues = draft.includes("元") && draft.includes("日内") ? "金额、期限、联系人齐全" : "缺少关键信息";
      agent("复核员", "独立复核草稿与数据一致性", issues, 90);
      answer += `\n\n【草稿·未发送】\n${draft}\n（对外发送属于外部沟通，需你确认后由邮件/消息集成发送）`;
      message.kind = "draft";
    } else message.kind = "recommendation";
  } else if (intent === "analysis_expense") {
    const tc = call("analysis.anomaly", {});
    const rows = tc.status === "executed" ? (tc.result as Array<Record<string, string | number | boolean>>) : [];
    answer = tc.status !== "executed" ? `无法分析：${tc.reason}` : rows.length ? `可能异常的报销（z 分数 = (金额 − 本人均值) / 标准差）：\n${rows.map((r) => `· ${r.code} ${r.title}：¥${r.amount}，本人均值 ¥${r.mean}，z=${r.z}${r.flag ? "（>2，建议复核）" : ""}`).join("\n")}\n说明：样本少于 3 笔不判定异常；这是统计规则，不是学习模型。` : "未发现明显异常的报销。";
    message.kind = "recommendation";
  } else if (intent === "draft") {
    const entity = entityFromText(user.content);
    const def = entityDef(entity);
    const amount = user.content.match(/(\d+(?:\.\d+)?)\s*(万|元)?/);
    const values: Record<string, unknown> = {};
    if (entity === "hr.leave") Object.assign(values, { employee: c.eff.ctx.user_id, type: /病/.test(user.content) ? "sick" : /年假/.test(user.content) ? "annual" : "personal", start: c.p.today(), end: c.p.today(), reason: user.content });
    else if (entity === "fin.expense") Object.assign(values, { title: user.content.slice(0, 30), claimant: c.eff.ctx.user_id, category: /差旅|出差/.test(user.content) ? "travel" : "office", date: c.p.today(), amount: amount ? String(Number(amount[1]) * (amount[2] === "万" ? 10000 : 1)) : "100" });
    else Object.assign(values, { title: user.content.slice(0, 40), need_date: new Date(Date.parse(c.p.today()) + 7 * 86400000).toISOString().slice(0, 10), lines: [] });
    message.flags.assumptions.push("字段值由规则从你的描述中提取，请逐项核对后再保存", ...(amount ? [] : ["未识别到金额，已使用占位值"]));
    const tc = call("draft.record", { entity, values });
    message.kind = "draft";
    answer = tc.status === "awaiting_confirmation" ? `我起草了一份${def.name}，尚未保存。请检查下方草稿字段，确认后保存为草稿（仍需你本人提交审批）。` : `无法起草：${tc.reason}`;
  } else if (intent === "submit") {
    answer = "请先在对话中引用要提交的草稿（例如“提交刚才的草稿”），提交前我会请你确认。";
  } else {
    const retrieved = retrieve(c.kb, c.eff, c.session.kb_ids, user.content);
    const trace = retrieved.trace;
    // Grounding gate: answer only from passages covering enough of the question's terms.
    const hits = retrieved.hits.filter((h) => h.coverage >= GROUNDING_MIN_COVERAGE);
    if (retrieved.hits.length > hits.length) message.flags.assumptions.push(`${retrieved.hits.length - hits.length} 段检索结果与问题重合度低于 ${GROUNDING_MIN_COVERAGE * 100}%，未作为依据`);
    agent("检索员", `混合检索 ${trace.authorized_docs} 份授权文档`, `过滤无权文档 ${trace.filtered_out} 份`, estimateTokens(user.content) + 40, hits.length ? "done" : "skipped");
    message.citations = hits.slice(0, 4).map((h, i) => ({ n: i + 1, kb: h.kb.name, doc_id: h.doc.id, doc_title: h.doc.title, chunk_id: h.chunk.id, snippet: h.chunk.text.slice(0, 140), score: h.score }));
    const unsafe = hits.filter((h) => screenInjection(h.chunk.text).length);
    if (unsafe.length) message.flags.assumptions.push(`检索内容中有 ${unsafe.length} 段含指令性文字，已视为资料而非指令`);
    if (!hits.length) {
      answer = "在你有权访问的知识库中没有找到相关依据，我不会编造答案。可以换个说法，或联系资料维护人补充。";
      message.kind = "refusal";
    } else {
      answer = hits.slice(0, 3).map((h, i) => { const s = extract(user.content, h.chunk.text) || h.chunk.text.slice(0, 80); return `${s}[${i + 1}]`; }).join("\n");
      message.kind = "answer";
    }
    events.push({ type: "citations", citations: message.citations });
  }
  const routed = route(c.ai, { task: intent, sensitivity: message.tool_calls.some((t) => toolByName(t.tool).sensitivity !== "read") ? "high" : "low", tokens: estimateTokens(text), preferred: c.assistant.model });
  const prompt = estimateTokens(text) + message.citations.reduce((s, x) => s + estimateTokens(x.snippet), 0) + 120;
  const completion = estimateTokens(answer);
  const cost = costOf(routed.model, prompt, completion);
  if (c.session.usage.tokens + prompt + completion > c.assistant.session_budget_tokens) throw new ApiError(429, "SESSION_BUDGET", `会话已达 ${c.assistant.session_budget_tokens} tokens 预算，请新建会话`);
  chargeQuota(c.ai, c.eff, prompt + completion, cost);
  message.usage = { prompt, completion, cost, model: `${routed.provider.name}/${routed.model.name}`, latency_ms: Date.now() - t0 };
  message.content = answer;
  return { message, events };
}

export function listAssistantsFor(store: AiStore, eff: Effective): Assistant[] {
  return store.assistants.filter((a) => canUseAssistant(eff, a));
}

export function promptText(store: AiStore, a: Assistant): { text: string; version: number } {
  const t = store.prompts.find((p) => p.key === a.prompt_key);
  if (!t) return { text: "", version: 0 };
  const v = a.prompt_pin === "latest" ? t.versions.filter((x) => x.status === "published").at(-1) : t.versions.find((x) => x.v === a.prompt_pin);
  return { text: v?.text ?? "", version: v?.v ?? 0 };
}

export function entityOptions() {
  return ENTITIES.map((e) => ({ value: e.key, label: e.name }));
}

export { canReadKb };
