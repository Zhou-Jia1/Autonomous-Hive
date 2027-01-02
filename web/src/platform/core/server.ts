// Contract mock server: implements /api/platform/v1 over the in-memory engine.
// Every request resolves the caller's context, enforces permissions and
// isolation, honours Idempotency-Key, and returns the standard envelope.
import type { Effective } from "./access.ts";
import { availableContexts, can, explain, fieldAccess, KIND_LABEL, SCOPE_LABEL, sodConflicts } from "./access.ts";
import type { Assistant, ChatMessage, Session as ChatSession, StreamEvent, ToolCall } from "./ai-chat.ts";
import { listAssistantsFor, newMessage, plan, promptText, runTool, TOOLS } from "./ai-chat.ts";
import type { KbDocument, KnowledgeBase } from "./ai-kb.ts";
import { canReadKb, deleteDoc, embed, evaluateSet, ingest, newJob, retrieve, sha, tokenize } from "./ai-kb.ts";
import type { Design } from "./db.ts";
import { BUCKETS } from "./db.ts";
import { dec } from "./decimal.ts";
import type { ListQuery, Platform, Session } from "./engine.ts";
import { ApiError } from "./engine.ts";
import { checkInvariants } from "./inventory.ts";
import { statements, trialBalance } from "./ledger.ts";
import type { NumberingRule } from "./numbering.ts";
import { collisionRisk, preview, validateRule } from "./numbering.ts";
import { activePersonas, OrgIndex } from "./org.ts";
import { POLICIES, ROLES, SOD_RULES } from "./roles.ts";
import { API_PREFIX, entityByPath, entityDef, ENTITIES } from "./registry.ts";
import type { TestCase, TestRun } from "./testing.ts";
import { generateCases, toJUnit } from "./testing.ts";
import { replayWebhook, receiveWebhook, simulateCallback } from "./webhooks.ts";
import type { WfDefinition } from "./workflow.ts";
import { validateDefinition } from "./workflow.ts";

export interface Req { method: string; path: string; query?: Record<string, string | string[] | undefined>; body?: unknown; session: Session; idempotencyKey?: string; requestId?: string }
export interface Res { status: number; body: unknown; headers?: Record<string, string> }

type Handler = (m: string[], req: Req, eff: Effective) => unknown;

const q1 = (req: Req, k: string): string | undefined => { const v = req.query?.[k]; return Array.isArray(v) ? v[0] : v; };
const qa = (req: Req, k: string): string[] => { const v = req.query?.[k]; return v === undefined ? [] : Array.isArray(v) ? v : String(v).split(",").filter(Boolean); };
const body = <T = Record<string, unknown>>(req: Req): T => (req.body ?? {}) as T;

export class ContractServer {
  routes: Array<[string, RegExp, Handler, number?]> = [];
  runTests: (run: TestRun) => void = () => {};

  constructor(public p: Platform) {
    this.register();
  }

  handle(req: Req): Res {
    const requestId = req.requestId ?? `req-${Math.random().toString(36).slice(2, 10)}`;
    const path = req.path.startsWith(API_PREFIX) ? req.path.slice(API_PREFIX.length) : req.path;
    try {
      // Demo-only public route (persona picker). Production uses SSO and has no unauthenticated routes here.
      if (req.method === "GET" && path === "/session/personas") return { status: 200, body: activePersonas(this.p.db.org), headers: { "X-Request-Id": requestId } };
      const ctx = this.p.ctxFor(req.session);
      const eff = this.p.effective(ctx);
      const idemKey = req.method !== "GET" && req.idempotencyKey ? `${ctx.user_id}|${req.idempotencyKey}` : null;
      const fp = idemKey ? `${req.method} ${path} ${JSON.stringify(req.body ?? null)}` : "";
      if (idemKey) {
        const hit = this.p.db.idem[idemKey];
        if (hit) {
          if (hit.fp !== fp) throw new ApiError(409, "IDEMPOTENCY_KEY_REUSED", "同一幂等键对应了不同的请求内容，请为新操作生成新键");
          return { status: hit.status, body: hit.body, headers: { "Idempotent-Replay": "true", "X-Request-Id": requestId } };
        }
      }
      for (const [method, re, handler, status] of this.routes) {
        if (method !== req.method) continue;
        const m = re.exec(path);
        if (!m) continue;
        const result = handler(m, req, eff);
        const res: Res = { status: status ?? (req.method === "POST" ? 201 : 200), body: result ?? { ok: true }, headers: { "X-Request-Id": requestId } };
        if (idemKey && res.status < 500) { this.p.db.idem[idemKey] = { fp, status: res.status, body: res.body, at: this.p.now() }; this.p.tx(() => undefined); }
        return res;
      }
      throw new ApiError(404, "ROUTE_NOT_FOUND", `接口不存在：${req.method} ${path}`);
    } catch (error) {
      const e = this.p.normalize(error);
      return { status: e.status, body: { error: { code: e.code, message: e.message, status: e.status, request_id: requestId, fields: e.fields, details: e.details, retryable: e.retryable } }, headers: { "X-Request-Id": requestId } };
    }
  }

  private on(method: string, pattern: string, handler: Handler, status?: number) {
    this.routes.push([method, new RegExp(`^${pattern}$`), handler, status]);
  }

  private listQuery(req: Req): ListQuery {
    const filters: Record<string, string[]> = {};
    for (const [k, v] of Object.entries(req.query ?? {})) if (k.startsWith("f.")) filters[k.slice(2)] = Array.isArray(v) ? v : String(v ?? "").split(",").filter(Boolean);
    return { search: q1(req, "search"), state: qa(req, "state"), filters, sort: q1(req, "sort"), order: q1(req, "order") as "asc" | "desc", offset: Number(q1(req, "offset") ?? 0), limit: Number(q1(req, "limit") ?? 20), mine: q1(req, "mine") === "1" };
  }

  private register() {
    const p = this.p;
    // ---------------------------------------------------------------- session & identity
    this.on("GET", "/me", (_m, _r, eff) => {
      const user = p.org.user(eff.ctx.user_id)!;
      return {
        user: { id: user.id, name: user.name, email: user.email, title: user.title, color: user.color, employee_no: user.employee_no },
        context: { ...eff.ctx, company: p.org.company(eff.ctx.company_id), dept: eff.dept, position: eff.position, assignment_label: KIND_LABEL[eff.ctx.assignment_kind] },
        contexts: availableContexts(p.db.org, user.id, p.today()),
        roles: eff.roles.map((r) => ({ id: r.role.id, name: r.role.name, source: r.source })),
        systems: [...eff.systems],
        grants: eff.grants.map((g) => g.pattern),
        delegated_in: p.db.org.delegations.filter((d) => d.to_user_id === user.id && !d.revoked_at && d.end >= p.today()),
        expired_bindings: eff.expired,
        tenant: p.db.org.tenants.find((t) => t.id === user.tenant_id),
      };
    });
    this.on("GET", "/session/personas", () => activePersonas(p.db.org));

    // ---------------------------------------------------------------- inbox, notifications, search, audit
    this.on("GET", "/workflow/tasks", (_m, req, eff) => {
      const mine = p.db.wf.tasks.filter((t) => t.tenant_id === eff.ctx.tenant_id && (q1(req, "all") === "1" ? can(eff, "core.workflow:read").allowed : t.assignee_id === eff.ctx.user_id) && (q1(req, "state") ? t.state === q1(req, "state") : t.state === "open"));
      return mine.map((t) => ({ ...t, record_title: p.titleOf(t.entity, t.record_id), entity_name: entityDef(t.entity).name, instance: p.db.wf.instances.find((i) => i.id === t.instance_id)?.name, overdue: !!t.due_at && t.due_at < p.now(), on_behalf_of_name: t.on_behalf_of ? p.org.userName(t.on_behalf_of) : null }));
    });
    this.on("POST", "/workflow/tasks/([^/]+)/decision", (m, req, eff) => p.decide(eff, m[1], body<{ decision: "approve" | "reject" }>(req).decision, String(body(req).comment ?? "")), 200);
    this.on("POST", "/workflow/tasks/([^/]+)/reassign", (m, req, eff) => p.tx(() => {
      const b = body<{ to: string; reason: string }>(req);
      if (!b.reason) throw new ApiError(422, "REASON_REQUIRED", "转交需要说明原因");
      const task = p.db.wf.tasks.find((t) => t.id === m[1]);
      if (!task || task.tenant_id !== eff.ctx.tenant_id) throw new ApiError(404, "NOT_FOUND", "任务不存在");
      if (p.org.user(b.to)?.tenant_id !== eff.ctx.tenant_id) throw new ApiError(422, "VALIDATION_FAILED", "转交对象不属于本租户");
      const copy = p.wf.reassign(m[1], eff.ctx.user_id, b.to, b.reason, can(eff, "core.workflow:update").allowed);
      p.audit(eff, { action: "workflow:reassign", outcome: "success", entity: task.entity, record_id: task.record_id, detail: `${b.to}：${b.reason}` });
      return copy;
    }), 200);
    this.on("GET", "/workflow/instances/([^/]+)", (m, _r, eff) => {
      const inst = p.db.wf.instances.find((i) => i.id === m[1] && i.tenant_id === eff.ctx.tenant_id);
      if (!inst) throw new ApiError(404, "NOT_FOUND", "流程实例不存在");
      p.visible(eff, inst.entity, inst.record_id);
      return { ...inst, tasks: p.db.wf.tasks.filter((t) => t.instance_id === inst.id), definition: p.db.wf.definitions.find((d) => d.key === inst.key && d.version === inst.version) };
    });
    this.on("GET", "/workflow/instances", (_m, req, eff) => {
      p.require(eff, "core.workflow:read");
      return p.db.wf.instances.filter((i) => i.tenant_id === eff.ctx.tenant_id && (!q1(req, "key") || i.key === q1(req, "key")) && (!q1(req, "state") || i.state === q1(req, "state"))).slice(-200).reverse();
    });
    this.on("POST", "/workflow/instances/([^/]+)/migrate", (m, req, eff) => p.tx(() => { p.require(eff, "core.workflow:update"); const b = body<{ version: number; map?: Record<string, string> }>(req); p.wf.migrate(m[1], b.version, b.map ?? {}, eff.ctx.user_id); return p.db.wf.instances.find((i) => i.id === m[1]); }), 200);
    this.on("GET", "/workflow/definitions", () => p.db.wf.definitions);
    this.on("PUT", "/workflow/definitions/([^/]+)", (m, req, eff) => p.tx(() => {
      p.require(eff, "lc.workflow:update");
      const def = body<WfDefinition>(req);
      const existing = p.db.wf.definitions.find((d) => d.key === m[1] && d.status === "draft");
      const draft: WfDefinition = { ...def, key: m[1], status: "draft", version: 0, updated_at: p.now(), updated_by: eff.ctx.user_id };
      if (existing) Object.assign(existing, draft); else p.db.wf.definitions.push(draft);
      return { ...draft, validation: validateDefinition(draft, p.db.wf.definitions) };
    }), 200);
    this.on("POST", "/workflow/definitions/([^/]+)/validate", (m, req) => validateDefinition({ ...body<WfDefinition>(req), key: m[1] }, p.db.wf.definitions), 200);
    this.on("POST", "/workflow/definitions/([^/]+)/publish", (m, req, eff) => p.tx(() => { p.require(eff, "lc.workflow:publish"); const d = p.wf.publish(m[1], eff.ctx.user_id, String(body(req).changelog ?? "")); p.audit(eff, { action: "lc.workflow:publish", outcome: "success", detail: `${m[1]} v${d.version}` }); return d; }), 200);
    this.on("POST", "/workflow/definitions/([^/]+)/rollback", (m, req, eff) => p.tx(() => { p.require(eff, "lc.workflow:publish"); return p.wf.rollback(m[1], Number(body(req).version), eff.ctx.user_id); }), 200);
    this.on("POST", "/workflow/tick", (_m, _r, eff) => p.tx(() => { p.require(eff, "core.job:update"); return p.wf.tick(); }), 200);

    this.on("GET", "/inbox", (_m, _r, eff) => {
      const tasks = p.db.wf.tasks.filter((t) => t.tenant_id === eff.ctx.tenant_id && t.assignee_id === eff.ctx.user_id && t.state === "open");
      const handoffs = p.db.notifications.filter((n) => n.user_id === eff.ctx.user_id && n.kind === "handoff" && !n.read_at).slice(-50).reverse();
      const mineRejected = ENTITIES.flatMap((d) => Object.values(p.db.tables[d.key] ?? {}).filter((r) => r.owner_id === eff.ctx.user_id && (r.state === "rejected" || r.state === "failed") && !r.deleted_at).map((r) => ({ entity: d.key, id: r.id, title: p.titleOf(d.key, r.id), state: r.state, entity_name: d.name }))).slice(0, 30);
      return { tasks: tasks.map((t) => ({ ...t, record_title: p.titleOf(t.entity, t.record_id), entity_name: entityDef(t.entity).name, overdue: !!t.due_at && t.due_at < p.now() })), handoffs, returned: mineRejected };
    });
    this.on("GET", "/notifications", (_m, req, eff) => {
      const items = p.db.notifications.filter((n) => n.user_id === eff.ctx.user_id && (q1(req, "unread") !== "1" || !n.read_at)).slice().reverse().slice(0, 100);
      return { items, unread: p.db.notifications.filter((n) => n.user_id === eff.ctx.user_id && !n.read_at).length };
    });
    this.on("POST", "/notifications/([^/]+)/read", (m, _r, eff) => p.tx(() => { const n = p.db.notifications.find((x) => x.id === m[1] && x.user_id === eff.ctx.user_id); if (!n) throw new ApiError(404, "NOT_FOUND", "消息不存在"); n.read_at = n.read_at ?? p.now(); return n; }), 200);
    this.on("POST", "/notifications/read-all", (_m, _r, eff) => p.tx(() => { let n = 0; for (const x of p.db.notifications) if (x.user_id === eff.ctx.user_id && !x.read_at) { x.read_at = p.now(); n++; } return { read: n }; }), 200);
    this.on("GET", "/notifications/preferences", (_m, _r, eff) => p.db.prefs[eff.ctx.user_id] ?? { muted: [], channels: { inapp: true, email: true, push: false }, digest: false, quiet_hours: null });
    this.on("PUT", "/notifications/preferences", (_m, req, eff) => p.tx(() => (p.db.prefs[eff.ctx.user_id] = body(req) as never)), 200);

    this.on("GET", "/search", (_m, req, eff) => {
      const q = (q1(req, "q") ?? "").trim();
      if (!q) return { items: [], total: 0 };
      const tokens = tokenize(q);
      const only = qa(req, "entity");
      const out: Array<Record<string, unknown>> = [];
      for (const def of ENTITIES) {
        if (only.length && !only.includes(def.key)) continue;
        if (!can(eff, `${def.key}:read`).allowed) continue;
        const searchable = def.fields.filter((f) => ["text", "textarea", "code", "email"].includes(f.type) && fieldAccess(eff, def, f) !== "none" && fieldAccess(eff, def, f) !== "mask");
        for (const r of Object.values(p.db.tables[def.key] ?? {})) {
          if (r.deleted_at || r.tenant_id !== eff.ctx.tenant_id) continue;
          const hay = searchable.map((f) => String(r[f.key] ?? "")).join(" ") + " " + String(r.code ?? "");
          const ht = new Set(tokenize(hay));
          const score = tokens.filter((t) => ht.has(t)).length / (tokens.length || 1);
          if (score < 0.5 && !hay.toLowerCase().includes(q.toLowerCase())) continue;
          const access = p.visible.bind(p);
          try { access(eff, def.key, r.id); } catch { continue; }
          out.push({ entity: def.key, entity_name: def.name, system: def.system, id: r.id, title: p.titleOf(def.key, r.id), state: def.lifecycle?.states[r.state]?.label ?? r.state, score: Math.round(score * 100) / 100, snippet: hay.slice(0, 120), updated_at: r.updated_at });
        }
      }
      const kbHits = retrieve(p.db.kb, eff, p.db.kb.bases.map((b) => b.id), q, { top_k: 5 }).hits.map((h) => ({ entity: "ai.kb", entity_name: `知识库 · ${h.kb.name}`, system: "ai", id: h.doc.id, title: h.doc.title, state: "", score: h.score, snippet: h.chunk.text.slice(0, 120), kb_id: h.kb.id }));
      const items = [...out.sort((a, b) => Number(b.score) - Number(a.score)).slice(0, 40), ...kbHits];
      p.audit(eff, { action: "search", outcome: "success", detail: `“${q}” ${items.length} 条` });
      return { items, total: items.length, tokens };
    });
    this.on("GET", "/audit", (_m, req, eff) => {
      p.require(eff, "core.audit:read");
      const rows = p.db.audit.filter((a) => a.tenant_id === eff.ctx.tenant_id && (!q1(req, "entity") || a.entity === q1(req, "entity")) && (!q1(req, "actor") || a.actor_id === q1(req, "actor")) && (!q1(req, "outcome") || a.outcome === q1(req, "outcome")) && (!q1(req, "via") || a.via === q1(req, "via")));
      return { items: rows.slice().reverse().slice(Number(q1(req, "offset") ?? 0), Number(q1(req, "offset") ?? 0) + Number(q1(req, "limit") ?? 50)), total: rows.length };
    });
    this.on("GET", "/exports", (_m, _r, eff) => { p.require(eff, "core.audit:read"); return p.db.exports.filter((e) => e.tenant_id === eff.ctx.tenant_id).slice().reverse(); });

    // ---------------------------------------------------------------- inventory & finance views
    this.on("GET", "/inventory/stock", (_m, req, eff) => {
      p.require(eff, "erp.stock:read");
      const companies = can(eff, "erp.stock:read").allowed ? p.org.companyTree(eff.ctx.company_id) : [];
      const tenantWide = eff.roles.some((r) => r.role.scope === "tenant" && r.role.perms.some((x) => x.startsWith("*") || x.startsWith("erp")));
      const rows = Object.values(p.db.stock).filter((r) => r.tenant_id === eff.ctx.tenant_id && (tenantWide || companies.includes(r.company_id) || eff.roles.some((x) => x.role.scopes?.["mdm.*"] === "tenant")) && (!q1(req, "item") || r.item === q1(req, "item")) && (!q1(req, "warehouse") || r.warehouse === q1(req, "warehouse")) && BUCKETS.some((b) => !dec.isZero(r[b])));
      return rows.map((r) => ({ ...r, item_title: p.titleOf("mdm.item", r.item), warehouse_title: p.titleOf("mdm.warehouse", r.warehouse), safety_stock: p.db.tables["mdm.item"]?.[r.item]?.safety_stock ?? "0" }));
    });
    this.on("GET", "/inventory/moves", (_m, req, eff) => { p.require(eff, "erp.stock:read"); return p.db.moves.filter((m) => m.tenant_id === eff.ctx.tenant_id && (!q1(req, "item") || m.item === q1(req, "item")) && (!q1(req, "lot") || m.lot === q1(req, "lot")) && (!q1(req, "doc") || m.doc.id === q1(req, "doc"))).slice(-300).reverse().map((m) => ({ ...m, item_title: p.titleOf("mdm.item", m.item), warehouse_title: p.titleOf("mdm.warehouse", m.warehouse) })); });
    this.on("GET", "/inventory/invariants", (_m, _r, eff) => { p.require(eff, "core.monitor:read"); return { problems: checkInvariants(p.db), checked_rows: Object.keys(p.db.stock).length, moves: p.db.moves.length }; });
    this.on("GET", "/inventory/trace", (_m, req, eff) => {
      p.require(eff, "mes.lot:read");
      const lot = String(q1(req, "lot") ?? "");
      const moves = p.db.moves.filter((m) => m.lot === lot || (m.reason.includes("领料") && String(m.lot) === lot));
      const wo = Object.values(p.table("mes.work_order")).find((w) => w.lot_no === lot);
      const issues = wo ? Object.values(p.table("mes.issue")).filter((i) => i.work_order === wo.id && i.state === "posted") : [];
      const consumed = issues.flatMap((i) => (i.lines ?? []).map((l) => ({ item: p.titleOf("mdm.item", String(l.item)), lots: String(l.lot ?? ""), qty: l.qty, issue: i.code })));
      const shipped = p.db.moves.filter((m) => m.lot === lot && m.doc.entity === "erp.delivery").map((m) => ({ delivery: m.doc.code, qty: m.qty, at: m.at, customer: p.titleOf("mdm.customer", String(p.db.tables["erp.delivery"]?.[m.doc.id]?.customer ?? "")) }));
      const inspections = Object.values(p.table("mes.inspection")).filter((i) => i.lot === lot).map((i) => ({ code: i.code, type: i.type, result: i.result, accepted: i.accepted_qty, rejected: i.rejected_qty, state: i.state }));
      return { lot, work_order: wo ? { id: wo.id, code: wo.code, item: p.titleOf("mdm.item", String(wo.item)), bom: (wo.bom_snapshot as { version?: string })?.version } : null, consumed, inspections, shipped, moves: moves.map((m) => ({ at: m.at, from: m.from, to: m.to, qty: m.qty, doc: m.doc.code, reason: m.reason })) };
    });
    this.on("GET", "/finance/trial-balance", (_m, req, eff) => {
      p.require(eff, "fin.voucher:read");
      const company = q1(req, "company") ?? eff.ctx.company_id;
      if (!p.org.companyTree(eff.ctx.company_id).includes(company) && !eff.roles.some((r) => r.role.scope === "tenant")) throw new ApiError(403, "OUT_OF_SCOPE", "无权查看该公司账簿");
      const period = q1(req, "period");
      const rows = trialBalance(Object.values(p.table("fin.voucher")).filter((v) => v.company_id === company), Object.values(p.table("fin.account")).filter((a) => a.company_id === company), period);
      return { company, period, rows, statements: statements(rows) };
    });
    this.on("GET", "/finance/ledger", (_m, req, eff) => {
      p.require(eff, "fin.voucher:read");
      const account = String(q1(req, "account") ?? "");
      const lines = Object.values(p.table("fin.voucher")).filter((v) => ["posted", "reversed"].includes(v.state)).flatMap((v) => (v.lines ?? []).filter((l) => l.account === account).map((l) => ({ date: v.date, voucher: v.code, voucher_id: v.id, summary: l.summary, debit: l.debit, credit: l.credit, source: v.source })));
      return lines.sort((a, b) => String(a.date).localeCompare(String(b.date)));
    });

    // ---------------------------------------------------------------- organization & IAM
    this.on("GET", "/org", (_m, _r, eff) => {
      const t = eff.ctx.tenant_id;
      const org = p.db.org;
      return { tenant: org.tenants.find((x) => x.id === t), companies: org.companies.filter((c) => c.tenant_id === t), departments: org.departments.filter((d) => d.tenant_id === t), positions: org.positions.filter((x) => x.tenant_id === t), users: org.users.filter((u) => u.tenant_id === t).map((u) => ({ ...u, phone: fieldAccess(eff, entityDef("hr.employee"), entityDef("hr.employee").fields.find((f) => f.key === "phone")!) === "mask" ? `${u.phone.slice(0, 3)}****${u.phone.slice(-4)}` : u.phone })), assignments: org.assignments.filter((a) => a.tenant_id === t), teams: org.teams.filter((x) => x.tenant_id === t), bindings: org.bindings.filter((b) => b.tenant_id === t), delegations: org.delegations.filter((d) => d.tenant_id === t), history: p.db.orgHistory.slice(-100).reverse() };
    });
    this.on("POST", "/org/departments", (_m, req, eff) => p.tx(() => {
      p.require(eff, "iam.org:create");
      const b = body<{ name: string; code: string; company_id: string; parent_id?: string | null; systems?: string[] }>(req);
      if (!b.name || !b.code) throw new ApiError(422, "VALIDATION_FAILED", "请填写部门名称和编码");
      if (p.db.org.departments.some((d) => d.code === b.code && d.tenant_id === eff.ctx.tenant_id)) throw new ApiError(409, "DUPLICATE", "部门编码已存在");
      const d = { id: p.id("d"), tenant_id: eff.ctx.tenant_id, company_id: b.company_id, name: b.name, code: b.code, parent_id: b.parent_id ?? null, head_user_id: null, kind: (b.parent_id ? "subdepartment" : "department") as "department", systems: (b.systems ?? ["oa", "office", "mobile", "device"]) as never, active: true };
      p.db.org.departments.push(d);
      p.db.orgHistory.push({ at: p.now(), actor: eff.ctx.user_id, change: "department_created", detail: d });
      p.orgChanged();
      p.audit(eff, { action: "iam.org:create", outcome: "success", detail: `部门 ${d.name}` });
      return d;
    }));
    this.on("PATCH", "/org/departments/([^/]+)", (m, req, eff) => p.tx(() => {
      p.require(eff, "iam.org:update");
      const d = p.db.org.departments.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id);
      if (!d) throw new ApiError(404, "NOT_FOUND", "部门不存在");
      const b = body<Partial<typeof d>>(req);
      const before = { systems: d.systems, head_user_id: d.head_user_id, name: d.name };
      if (b.systems) d.systems = b.systems;
      if (b.head_user_id !== undefined) d.head_user_id = b.head_user_id;
      if (b.name) d.name = b.name;
      p.db.orgHistory.push({ at: p.now(), actor: eff.ctx.user_id, change: "department_updated", detail: { id: d.id, before, after: b } });
      p.orgChanged();
      p.audit(eff, { action: "iam.org:update", outcome: "success", detail: `部门 ${d.name} 系统访问/负责人变更` });
      return d;
    }), 200);
    this.on("POST", "/org/assignments", (_m, req, eff) => p.tx(() => {
      p.require(eff, "iam.org:update");
      const b = body<{ user_id: string; position_id: string; kind: "concurrent" | "temporary" | "acting"; start: string; end?: string | null; reason: string }>(req);
      const pos = p.org.position(b.position_id);
      if (!pos || pos.tenant_id !== eff.ctx.tenant_id) throw new ApiError(422, "VALIDATION_FAILED", "岗位不存在");
      if (!b.reason) throw new ApiError(422, "REASON_REQUIRED", "请说明任职原因");
      if ((b.kind === "temporary" || b.kind === "acting") && !b.end) throw new ApiError(422, "VALIDATION_FAILED", "借调/代理必须设置结束日期");
      const a = { id: p.id("as"), tenant_id: eff.ctx.tenant_id, user_id: b.user_id, position_id: pos.id, company_id: pos.company_id, dept_id: pos.dept_id, kind: b.kind, start: b.start, end: b.end ?? null, status: (b.start <= p.today() ? "active" : "scheduled") as "active", reason: b.reason };
      const conflicts = sodConflicts(ROLES.filter((r) => pos.roles.includes(r.id)).flatMap((r) => r.perms).concat(p.effective({ ...eff.ctx, user_id: b.user_id }).grants.map((g) => g.pattern)));
      const blocking = conflicts.filter((c) => c.severity === "block");
      if (blocking.length) throw new ApiError(409, "SOD_CONFLICT", `职责分离冲突：${blocking.map((c) => c.name).join("、")}`, [], { conflicts: blocking });
      p.db.org.assignments.push(a);
      p.db.orgHistory.push({ at: p.now(), actor: eff.ctx.user_id, change: `assignment_${b.kind}`, detail: a });
      p.orgChanged();
      p.audit(eff, { action: "iam.org:assign", outcome: "success", detail: `${b.user_id} → ${pos.name}（${KIND_LABEL[b.kind]}）` });
      return { assignment: a, warnings: conflicts.filter((c) => c.severity === "warn") };
    }));
    this.on("POST", "/org/assignments/([^/]+)/end", (m, req, eff) => p.tx(() => {
      p.require(eff, "iam.org:update");
      const a = p.db.org.assignments.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id);
      if (!a) throw new ApiError(404, "NOT_FOUND", "任职不存在");
      if (a.kind === "primary") throw new ApiError(409, "PRIMARY_ASSIGNMENT", "主岗变更请走调动或离职流程");
      a.status = "ended"; a.end = p.today();
      p.db.orgHistory.push({ at: p.now(), actor: eff.ctx.user_id, change: "assignment_ended", detail: { id: a.id, reason: body(req).reason } });
      p.orgChanged();
      return a;
    }), 200);
    this.on("GET", "/iam/roles", () => ({ roles: [...ROLES, ...p.db.customRoles], policies: [...POLICIES, ...p.db.policies], sod: SOD_RULES, scopes: SCOPE_LABEL }));
    this.on("POST", "/iam/roles", (_m, req, eff) => p.tx(() => {
      p.require(eff, "iam.role:create");
      const r = body<{ id: string; name: string; inherits?: string[]; perms: string[]; scope: string; systems: string[]; description?: string }>(req);
      if (!/^[a-z][a-z0-9_]{2,40}$/.test(r.id)) throw new ApiError(422, "VALIDATION_FAILED", "角色标识需为小写字母开头");
      if ([...ROLES, ...p.db.customRoles].some((x) => x.id === r.id)) throw new ApiError(409, "DUPLICATE", "角色已存在");
      const role = { ...r, description: r.description ?? "", scope: r.scope as never, systems: r.systems as never, builtin: false, delegable: true };
      const conflicts = sodConflicts(role.perms);
      p.db.customRoles.push(role);
      p.orgChanged();
      p.audit(eff, { action: "iam.role:create", outcome: "success", detail: `${r.id}${conflicts.length ? `（SoD 提示：${conflicts.map((c) => c.name).join("、")}）` : ""}` });
      return { role, sod: conflicts };
    }));
    this.on("GET", "/iam/effective", (_m, req, eff) => {
      const target = q1(req, "user") ?? eff.ctx.user_id;
      if (target !== eff.ctx.user_id) p.require(eff, "iam.binding:read");
      const ctx = p.ctxFor({ user_id: target, assignment_id: q1(req, "assignment"), device: (q1(req, "device") as "mobile") ?? "desktop" });
      const e2 = p.effective(ctx);
      const codes = qa(req, "codes").length ? qa(req, "codes") : ENTITIES.flatMap((d) => [`${d.key}:read`, `${d.key}:create`, `${d.key}:export`]);
      return {
        context: ctx, dept: e2.dept, position: e2.position, roles: e2.roles.map((r) => ({ id: r.role.id, name: r.role.name, source: r.source, scope: r.role.scope })), systems: [...e2.systems], expired: e2.expired,
        checks: explain(e2, codes), scopes: Object.fromEntries(ENTITIES.map((d) => [d.key, (() => { const s = e2.roles.filter((r) => r.role.perms.some((x) => x.split(":")[0] === "*" || x.startsWith(d.key.split(".")[0]))).map((r) => r.role.scope); return s[0] ?? null; })()])),
        sod: sodConflicts(e2.grants.map((g) => g.pattern)),
      };
    });
    this.on("POST", "/iam/bindings", (_m, req, eff) => p.tx(() => {
      p.require(eff, "iam.binding:create");
      const b = body<{ user_id: string; role_id: string; company_id?: string | null; valid_to?: string | null; reason: string }>(req);
      if (!b.reason) throw new ApiError(422, "REASON_REQUIRED", "授权需说明原因");
      if (b.user_id === eff.ctx.user_id) throw new ApiError(403, "SELF_GRANT", "不能给自己授权（职责分离）");
      const role = [...ROLES, ...p.db.customRoles].find((r) => r.id === b.role_id);
      if (!role) throw new ApiError(422, "VALIDATION_FAILED", "角色不存在");
      const target = p.effective(p.ctxFor({ user_id: b.user_id }));
      const conflicts = sodConflicts([...target.grants.map((g) => g.pattern), ...role.perms]).filter((c) => c.severity === "block");
      if (conflicts.length) throw new ApiError(409, "SOD_CONFLICT", `授予后将违反：${conflicts.map((c) => c.name).join("、")}`, [], { conflicts });
      const binding = { id: p.id("rb"), tenant_id: eff.ctx.tenant_id, user_id: b.user_id, role_id: b.role_id, company_id: b.company_id ?? null, dept_id: null, source: "direct" as const, source_id: null, valid_from: p.today(), valid_to: b.valid_to ?? null, revoked_at: null, granted_by: eff.ctx.user_id, reason: b.reason };
      p.db.org.bindings.push(binding);
      p.db.orgHistory.push({ at: p.now(), actor: eff.ctx.user_id, change: "role_granted", detail: binding });
      p.orgChanged();
      p.audit(eff, { action: "iam.binding:create", outcome: "success", detail: `${b.user_id} ← ${role.name}${b.valid_to ? ` 至 ${b.valid_to}` : ""}` });
      return binding;
    }));
    this.on("POST", "/iam/bindings/([^/]+)/revoke", (m, req, eff) => p.tx(() => { p.require(eff, "iam.binding:update"); const b = p.db.org.bindings.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id); if (!b) throw new ApiError(404, "NOT_FOUND", "授权不存在"); b.revoked_at = p.now(); p.db.orgHistory.push({ at: p.now(), actor: eff.ctx.user_id, change: "role_revoked", detail: { id: b.id, reason: body(req).reason } }); p.orgChanged(); p.audit(eff, { action: "iam.binding:revoke", outcome: "success", detail: b.id }); return b; }), 200);
    this.on("POST", "/iam/delegations", (_m, req, eff) => p.tx(() => {
      const b = body<{ to_user_id: string; permissions: string[]; start: string; end: string; reason: string }>(req);
      if (!b.reason || !b.permissions?.length) throw new ApiError(422, "VALIDATION_FAILED", "请选择委托权限并说明原因");
      if (b.to_user_id === eff.ctx.user_id) throw new ApiError(422, "VALIDATION_FAILED", "不能委托给自己");
      if (b.end < b.start) throw new ApiError(422, "VALIDATION_FAILED", "结束日期早于开始日期");
      if ((Date.parse(b.end) - Date.parse(b.start)) / 86400000 > 90) throw new ApiError(422, "VALIDATION_FAILED", "委托期限不能超过 90 天");
      const notHeld = b.permissions.filter((code) => !eff.roles.some(({ role }) => role.delegable !== false && role.perms.some((x) => x === code || x.split(":")[0] === code.split(":")[0] && (x.endsWith(":*") || x.split(":")[1].split(",").includes(code.split(":")[1])))));
      if (notHeld.length) throw new ApiError(403, "CANNOT_DELEGATE", `你不持有或不可委托：${notHeld.join("、")}`);
      const d = { id: p.id("dg"), tenant_id: eff.ctx.tenant_id, from_user_id: eff.ctx.user_id, to_user_id: b.to_user_id, permissions: b.permissions, company_id: eff.ctx.company_id, start: b.start, end: b.end, reason: b.reason, created_at: p.now(), revoked_at: null };
      p.db.org.delegations.push(d);
      p.db.orgHistory.push({ at: p.now(), actor: eff.ctx.user_id, change: "delegation_created", detail: d });
      p.orgChanged();
      p.notify([b.to_user_id], { kind: "delegation", title: `${p.org.userName(eff.ctx.user_id)} 向你委托了权限`, body: `${b.permissions.join("、")}（${b.start} ~ ${b.end}）`, dedupe: `dg:${d.id}` });
      p.audit(eff, { action: "iam.delegation:create", outcome: "success", detail: `${b.to_user_id}：${b.permissions.join(",")}` });
      return d;
    }));
    this.on("POST", "/iam/delegations/([^/]+)/revoke", (m, _r, eff) => p.tx(() => { const d = p.db.org.delegations.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id); if (!d) throw new ApiError(404, "NOT_FOUND", "委托不存在"); if (d.from_user_id !== eff.ctx.user_id) p.require(eff, "iam.delegation:update"); d.revoked_at = p.now(); d.revoked_by = eff.ctx.user_id; p.orgChanged(); p.audit(eff, { action: "iam.delegation:revoke", outcome: "success", detail: d.id }); return d; }), 200);
    this.on("GET", "/iam/field-rules", () => p.db.fieldRules);
    this.on("PUT", "/iam/field-rules", (_m, req, eff) => p.tx(() => { p.require(eff, "iam.role:update"); p.db.fieldRules = body<{ rules: typeof p.db.fieldRules }>(req).rules; p.orgChanged(); p.audit(eff, { action: "iam.field_rules:update", outcome: "success", detail: `${p.db.fieldRules.length} 条` }); return p.db.fieldRules; }), 200);
    this.on("PUT", "/iam/policies/([^/]+)", (m, req, eff) => p.tx(() => {
      p.require(eff, "iam.policy:update");
      const base = [...POLICIES, ...p.db.policies].find((x) => x.id === m[1]);
      const next = Object.assign({}, base ?? {}, body(req), { id: m[1], version: (base?.version ?? 0) + 1 }) as never;
      p.db.policies = [...p.db.policies.filter((x) => x.id !== m[1]), next];
      p.audit(eff, { action: "iam.policy:update", outcome: "success", detail: m[1] });
      return next;
    }), 200);

    // ---------------------------------------------------------------- low-code designs & numbering
    this.on("GET", "/designs", (_m, req, eff) => p.db.designs.filter((d) => d.tenant_id === eff.ctx.tenant_id && (!q1(req, "kind") || d.kind === q1(req, "kind"))));
    this.on("POST", "/designs", (_m, req, eff) => p.tx(() => {
      p.require(eff, "lc.design:create");
      const b = body<Pick<Design, "kind" | "key" | "name" | "entity" | "content">>(req);
      if (p.db.designs.some((d) => d.key === b.key && d.kind === b.kind && d.tenant_id === eff.ctx.tenant_id)) throw new ApiError(409, "DUPLICATE", "同类设计的标识已存在");
      const d: Design = { id: p.id("ds"), tenant_id: eff.ctx.tenant_id, kind: b.kind, key: b.key, name: b.name, entity: b.entity ?? null, version: 0, status: "draft", content: b.content ?? {}, updated_at: p.now(), updated_by: eff.ctx.user_id, published_at: null, history: [] };
      p.db.designs.push(d);
      return d;
    }));
    this.on("PUT", "/designs/([^/]+)", (m, req, eff) => p.tx(() => {
      p.require(eff, "lc.design:update");
      const d = p.db.designs.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id);
      if (!d) throw new ApiError(404, "NOT_FOUND", "设计不存在");
      const b = body<{ content: Record<string, unknown>; name?: string; base_updated_at?: string }>(req);
      if (b.base_updated_at && b.base_updated_at !== d.updated_at) throw new ApiError(409, "VERSION_CONFLICT", `该设计已被${p.org.userName(d.updated_by)}修改，请刷新后合并`);
      d.content = b.content; if (b.name) d.name = b.name; d.updated_at = p.now(); d.updated_by = eff.ctx.user_id; if (d.status === "published") d.status = "draft";
      return d;
    }), 200);
    this.on("POST", "/designs/([^/]+)/publish", (m, req, eff) => p.tx(() => {
      p.require(eff, "lc.design:publish");
      const d = p.db.designs.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id);
      if (!d) throw new ApiError(404, "NOT_FOUND", "设计不存在");
      const problems = validateDesign(d);
      if (problems.length) throw new ApiError(422, "DESIGN_INVALID", problems[0], problems.map((x) => ({ field: "content", code: "invalid", message: x })));
      d.version += 1; d.status = "published"; d.published_at = p.now();
      d.history.push({ version: d.version, at: p.now(), by: eff.ctx.user_id, note: String(body(req).note ?? ""), content: structuredClone(d.content) });
      p.audit(eff, { action: "lc.design:publish", outcome: "success", detail: `${d.kind}:${d.key} v${d.version}` });
      return d;
    }), 200);
    this.on("POST", "/designs/([^/]+)/rollback", (m, req, eff) => p.tx(() => {
      p.require(eff, "lc.design:publish");
      const d = p.db.designs.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id);
      const v = d?.history.find((h) => h.version === Number(body(req).version));
      if (!d || !v) throw new ApiError(404, "NOT_FOUND", "版本不存在");
      d.content = structuredClone(v.content); d.version += 1; d.status = "published"; d.published_at = p.now();
      d.history.push({ version: d.version, at: p.now(), by: eff.ctx.user_id, note: `回滚至 v${v.version}`, content: structuredClone(d.content) });
      return d;
    }), 200);
    this.on("GET", "/numbering/rules", () => p.db.numbering.map((r) => ({ ...r, counters: Object.entries(p.db.counters).filter(([k]) => k.startsWith(`${r.key}|`)).map(([k, v]) => ({ key: k, value: v })) })));
    this.on("PUT", "/numbering/rules/([^/]+)", (m, req, eff) => p.tx(() => {
      p.require(eff, "lc.design:publish");
      const rule = { ...body<NumberingRule>(req), key: m[1] };
      const errors = validateRule(rule);
      if (errors.length) throw new ApiError(422, "RULE_INVALID", errors[0], errors.map((e) => ({ field: "segments", code: "invalid", message: e })));
      const old = p.db.numbering.find((r) => r.key === m[1]);
      rule.version = (old?.version ?? 0) + 1; rule.status = "published";
      p.db.numbering = [...p.db.numbering.filter((r) => r.key !== m[1]), rule];
      p.audit(eff, { action: "lc.numbering:publish", outcome: "success", detail: `${m[1]} v${rule.version}（已生成编码不变）` });
      return rule;
    }), 200);
    this.on("POST", "/numbering/preview", (_m, req, eff) => {
      const b = body<{ rule: NumberingRule; count?: number; volume?: number }>(req);
      const errors = validateRule(b.rule);
      const company = p.org.company(eff.ctx.company_id);
      const current = Object.entries(p.db.counters).find(([k]) => k.startsWith(`${b.rule.key}|`))?.[1] ?? 0;
      return { errors, samples: errors.length ? [] : preview(b.rule, { date: p.today(), companyCode: company?.code ?? "X", deptCode: eff.dept?.code ?? "X", record: { name: "示例", category: "RAW" } }, current, Math.min(50, b.count ?? 5)), collision_risk: collisionRisk(b.rule, b.volume ?? 100000) };
    }, 200);

    // ---------------------------------------------------------------- integrations, outbox, jobs
    this.on("GET", "/integrations/deliveries", (_m, _r, eff) => { p.require(eff, "ext.webhook:read"); return p.db.webhooks.filter((w) => w.tenant_id === eff.ctx.tenant_id).slice().reverse().slice(0, 200); });
    this.on("POST", "/integrations/([a-z]+)/webhook", (m, req, eff) => receiveWebhook(p, eff.ctx.tenant_id, m[1], body<{ headers: never }>(req).headers, body<{ payload: Record<string, unknown> }>(req).payload), 200);
    this.on("POST", "/integrations/deliveries/([^/]+)/replay", (m, _r, eff) => { p.require(eff, "ext.webhook:update"); return replayWebhook(p, m[1]); }, 200);
    this.on("GET", "/outbox", (_m, _r, eff) => { p.require(eff, "ext.integration:read"); return p.db.outbox.filter((e) => e.tenant_id === eff.ctx.tenant_id).slice().reverse().slice(0, 200); });
    this.on("POST", "/outbox/([^/]+)/redeliver", (m, _r, eff) => { p.require(eff, "ext.integration:update"); const ev = p.db.outbox.find((x) => x.id === m[1]); if (!ev) throw new ApiError(404, "NOT_FOUND", "事件不存在"); for (const d of ev.deliveries) if (d.status === "failed" || d.status === "dead") d.status = "pending"; p.dispatch(ev.id); return ev; }, 200);
    this.on("GET", "/jobs/runs", (_m, _r, eff) => { p.require(eff, "core.job:read"); return p.db.jobs.filter((j) => j.tenant_id === eff.ctx.tenant_id).slice().reverse().slice(0, 100); });
    this.on("GET", "/monitor", (_m, _r, eff) => {
      p.require(eff, "core.monitor:read");
      const open = p.db.wf.tasks.filter((t) => t.state === "open" && t.tenant_id === eff.ctx.tenant_id);
      return {
        records: Object.fromEntries(Object.entries(p.db.tables).map(([k, t]) => [k, Object.keys(t).length])), audit_events: p.db.audit.length, moves: p.db.moves.length,
        workflow: { running: p.db.wf.instances.filter((i) => i.state === "running").length, errors: p.db.wf.instances.filter((i) => i.state === "error").length, open_tasks: open.length, overdue: open.filter((t) => t.due_at && t.due_at < p.now()).length },
        outbox: { pending: p.db.outbox.flatMap((e) => e.deliveries).filter((d) => d.status === "pending").length, failed: p.db.outbox.flatMap((e) => e.deliveries).filter((d) => d.status === "failed").length, dead: p.db.outbox.flatMap((e) => e.deliveries).filter((d) => d.status === "dead").length, skipped: p.db.outbox.flatMap((e) => e.deliveries).filter((d) => d.status === "skipped").length },
        webhooks: { processed: p.db.webhooks.filter((w) => w.status === "processed").length, duplicate: p.db.webhooks.filter((w) => w.status === "duplicate").length, failed: p.db.webhooks.filter((w) => ["failed", "dead", "rejected"].includes(w.status)).length },
        inventory_invariants: checkInvariants(p.db).length, storage_bytes: JSON.stringify(p.db).length, seeded_at: p.db.seededAt, clock: p.now(),
      };
    });

    // ---------------------------------------------------------------- AI: knowledge base
    const kbFor = (eff: Effective, id: string, write = false): KnowledgeBase => {
      const kb = p.db.kb.bases.find((b) => b.id === id && b.tenant_id === eff.ctx.tenant_id);
      if (!kb || !canReadKb(eff, kb)) throw new ApiError(404, "NOT_FOUND", "知识库不存在或无权访问");
      if (write && kb.owner_id !== eff.ctx.user_id && !can(eff, "core.kb:update").allowed) throw new ApiError(403, "FORBIDDEN", "只有知识库负责人或知识管理员可以维护");
      return kb;
    };
    this.on("GET", "/ai/kbs", (_m, _r, eff) => p.db.kb.bases.filter((b) => canReadKb(eff, b)).map((b) => ({ ...b, docs: p.db.kb.docs.filter((d) => d.kb_id === b.id && !d.deleted_at).length, chunks: p.db.kb.chunks.filter((c) => c.kb_id === b.id).length, failed: p.db.kb.docs.filter((d) => d.kb_id === b.id && d.status === "failed").length, can_edit: b.owner_id === eff.ctx.user_id || can(eff, "core.kb:update").allowed })));
    this.on("POST", "/ai/kbs", (_m, req, eff) => p.tx(() => {
      p.require(eff, "ai:assistant");
      const b = body<Partial<KnowledgeBase>>(req);
      if (!b.name) throw new ApiError(422, "VALIDATION_FAILED", "请填写知识库名称");
      const kb: KnowledgeBase = { id: p.id("kb"), tenant_id: eff.ctx.tenant_id, name: b.name, description: b.description ?? "", owner_id: eff.ctx.user_id, company_id: eff.ctx.company_id, acl: b.acl ?? { companies: [], depts: [eff.ctx.dept_id], roles: [], users: [], tenant_wide: false }, embedding_model: "sandbox/hash-128", chunking: b.chunking ?? { strategy: "paragraph", size: 400, overlap: 40 }, retrieval: b.retrieval ?? { mode: "hybrid", top_k: 5, rerank: true, min_score: 0.05 }, created_at: p.now(), updated_at: p.now(), version: 1, status: "active" };
      p.db.kb.bases.push(kb);
      p.audit(eff, { action: "ai.kb:create", outcome: "success", detail: kb.name });
      return kb;
    }));
    this.on("PATCH", "/ai/kbs/([^/]+)", (m, req, eff) => p.tx(() => {
      const kb = kbFor(eff, m[1], true);
      const b = body<Partial<KnowledgeBase>>(req);
      const reindex = b.chunking && JSON.stringify(b.chunking) !== JSON.stringify(kb.chunking);
      Object.assign(kb, { ...b, id: kb.id, tenant_id: kb.tenant_id, owner_id: kb.owner_id }, { updated_at: p.now(), version: kb.version + 1 });
      if (reindex) for (const d of p.db.kb.docs.filter((x) => x.kb_id === kb.id && !x.deleted_at)) { const job = newJob(kb, d, "reindex", p.now(), p.id("ij")); p.db.kb.jobs.push(job); ingest(p.db.kb, kb, d, job, () => p.now(), (x) => p.id(x)); }
      p.audit(eff, { action: "ai.kb:update", outcome: "success", detail: `${kb.name}${b.acl ? "（访问范围变更）" : ""}` });
      return kb;
    }), 200);
    this.on("GET", "/ai/kbs/([^/]+)/docs", (m, _r, eff) => { const kb = kbFor(eff, m[1]); return p.db.kb.docs.filter((d) => d.kb_id === kb.id && !d.deleted_at && (!d.confidential_users || d.confidential_users.includes(eff.ctx.user_id) || kb.owner_id === eff.ctx.user_id)).map(({ text, ...d }) => ({ ...d, chars: text.length, chunks: p.db.kb.chunks.filter((c) => c.doc_id === d.id).length })); });
    this.on("POST", "/ai/kbs/([^/]+)/docs", (m, req, eff) => p.tx(() => {
      const kb = kbFor(eff, m[1], true);
      const b = body<{ title: string; text: string; mime: string; size?: number; needs_ocr?: boolean; tags?: string[]; confidential_users?: string[] | null }>(req);
      if (!b.title) throw new ApiError(422, "VALIDATION_FAILED", "缺少文档标题");
      if ((b.size ?? b.text?.length ?? 0) > 20 * 1024 * 1024) throw new ApiError(413, "FILE_TOO_LARGE", "单个文件不能超过 20 MB");
      const doc: KbDocument = { id: p.id("doc"), kb_id: kb.id, tenant_id: kb.tenant_id, title: b.title, source: "upload", connector: null, mime: b.mime || "text/plain", size: b.size ?? b.text.length, version: 1, versions: [{ v: 1, at: p.now(), by: eff.ctx.user_id, size: b.size ?? b.text.length, sha: sha(b.text ?? ""), note: "首次上传", chars: (b.text ?? "").length }], status: "queued", error: null, needs_ocr: !!b.needs_ocr, confidential_users: b.confidential_users ?? null, tags: b.tags ?? [], text: b.text ?? "", updated_at: p.now(), deleted_at: null, created_by: eff.ctx.user_id };
      p.db.kb.docs.push(doc);
      const job = newJob(kb, doc, "ingest", p.now(), p.id("ij"));
      p.db.kb.jobs.push(job);
      ingest(p.db.kb, kb, doc, job, () => p.now(), (x) => p.id(x));
      p.audit(eff, { action: "ai.kb:upload", outcome: doc.status === "indexed" ? "success" : "failed", detail: `${kb.name}/${doc.title}` });
      return { doc: { ...doc, text: undefined }, job };
    }));
    this.on("POST", "/ai/docs/([^/]+)/versions", (m, req, eff) => p.tx(() => {
      const doc = p.db.kb.docs.find((d) => d.id === m[1] && !d.deleted_at);
      if (!doc) throw new ApiError(404, "NOT_FOUND", "文档不存在");
      const kb = kbFor(eff, doc.kb_id, true);
      const b = body<{ text: string; note: string }>(req);
      const digest = sha(b.text);
      if (digest === doc.versions.at(-1)?.sha) return { doc: { ...doc, text: undefined }, unchanged: true };
      doc.version += 1; doc.text = b.text; doc.updated_at = p.now();
      doc.versions.push({ v: doc.version, at: p.now(), by: eff.ctx.user_id, size: b.text.length, sha: digest, note: b.note || "更新内容", chars: b.text.length });
      const job = newJob(kb, doc, "reindex", p.now(), p.id("ij"));
      p.db.kb.jobs.push(job);
      ingest(p.db.kb, kb, doc, job, () => p.now(), (x) => p.id(x));
      return { doc: { ...doc, text: undefined }, job };
    }));
    this.on("DELETE", "/ai/docs/([^/]+)", (m, _r, eff) => p.tx(() => {
      const doc = p.db.kb.docs.find((d) => d.id === m[1] && !d.deleted_at);
      if (!doc) throw new ApiError(404, "NOT_FOUND", "文档不存在");
      const kb = kbFor(eff, doc.kb_id, true);
      const job = newJob(kb, doc, "delete", p.now(), p.id("ij"));
      p.db.kb.jobs.push(job);
      deleteDoc(p.db.kb, doc, job, p.now());
      p.audit(eff, { action: "ai.kb:delete_doc", outcome: "success", detail: `${kb.name}/${doc.title}（分块与向量已同步删除）` });
      return job;
    }), 200);
    this.on("GET", "/ai/docs/([^/]+)", (m, _r, eff) => { const doc = p.db.kb.docs.find((d) => d.id === m[1] && !d.deleted_at); if (!doc) throw new ApiError(404, "NOT_FOUND", "文档不存在"); const kb = kbFor(eff, doc.kb_id); if (doc.confidential_users && !doc.confidential_users.includes(eff.ctx.user_id) && kb.owner_id !== eff.ctx.user_id) throw new ApiError(404, "NOT_FOUND", "文档不存在或无权访问"); return { ...doc, chunks: p.db.kb.chunks.filter((c) => c.doc_id === doc.id).sort((a, b) => a.ordinal - b.ordinal).map(({ vector, tokens, ...c }) => ({ ...c, token_count: tokens.length, vector_preview: vector.slice(0, 8) })), jobs: p.db.kb.jobs.filter((j) => j.doc_id === doc.id).slice().reverse() }; });
    this.on("PATCH", "/ai/chunks/([^/]+)", (m, req, eff) => p.tx(() => {
      const chunk = p.db.kb.chunks.find((c) => c.id === m[1]);
      if (!chunk) throw new ApiError(404, "NOT_FOUND", "分块不存在");
      kbFor(eff, chunk.kb_id, true);
      const text = String(body(req).text ?? "").trim();
      if (text.length < 5) throw new ApiError(422, "VALIDATION_FAILED", "分块内容过短");
      chunk.text = text; chunk.tokens = tokenize(`${chunk.heading ?? ""} ${text}`); chunk.vector = embed(`${chunk.heading ?? ""} ${text}`); chunk.edited_by = eff.ctx.user_id;
      p.audit(eff, { action: "ai.kb:edit_chunk", outcome: "success", detail: chunk.id });
      return { ...chunk, vector: undefined, tokens: undefined };
    }), 200);
    this.on("POST", "/ai/docs/([^/]+)/reindex", (m, _r, eff) => p.tx(() => { const doc = p.db.kb.docs.find((d) => d.id === m[1] && !d.deleted_at); if (!doc) throw new ApiError(404, "NOT_FOUND", "文档不存在"); const kb = kbFor(eff, doc.kb_id, true); const job = newJob(kb, doc, "reindex", p.now(), p.id("ij")); p.db.kb.jobs.push(job); ingest(p.db.kb, kb, doc, job, () => p.now(), (x) => p.id(x)); return job; }));
    this.on("POST", "/ai/kbs/([^/]+)/connectors/records", (m, req, eff) => p.tx(() => {
      const kb = kbFor(eff, m[1], true);
      const entity = String(body(req).entity ?? "svc.kb");
      const def = entityDef(entity);
      const rows = p.list(eff, entity, { state: ["approved"], limit: 200 }).items;
      let added = 0, updated = 0, removed = 0;
      for (const r of rows) {
        const text = def.fields.filter((f) => ["text", "textarea"].includes(f.type)).map((f) => `${f.label}：${String(r[f.key] ?? "")}`).join("\n\n");
        const existing = p.db.kb.docs.find((d) => d.kb_id === kb.id && d.connector === `${entity}:${r.id}` && !d.deleted_at);
        if (existing && existing.versions.at(-1)?.sha === sha(text)) continue;
        if (existing) { existing.version += 1; existing.text = text; existing.versions.push({ v: existing.version, at: p.now(), by: "connector", size: text.length, sha: sha(text), note: "同步更新", chars: text.length }); const job = newJob(kb, existing, "reindex", p.now(), p.id("ij")); p.db.kb.jobs.push(job); ingest(p.db.kb, kb, existing, job, () => p.now(), (x) => p.id(x)); updated++; continue; }
        const doc: KbDocument = { id: p.id("doc"), kb_id: kb.id, tenant_id: kb.tenant_id, title: String(r._title), source: "connector", connector: `${entity}:${r.id}`, mime: "text/markdown", size: text.length, version: 1, versions: [{ v: 1, at: p.now(), by: "connector", size: text.length, sha: sha(text), note: "同步新增", chars: text.length }], status: "queued", error: null, needs_ocr: false, confidential_users: null, tags: [def.name], text, updated_at: p.now(), deleted_at: null, created_by: eff.ctx.user_id };
        p.db.kb.docs.push(doc); const job = newJob(kb, doc, "ingest", p.now(), p.id("ij")); p.db.kb.jobs.push(job); ingest(p.db.kb, kb, doc, job, () => p.now(), (x) => p.id(x)); added++;
      }
      for (const d of p.db.kb.docs.filter((x) => x.kb_id === kb.id && x.connector?.startsWith(`${entity}:`) && !x.deleted_at)) {
        if (!rows.some((r) => `${entity}:${r.id}` === d.connector)) { const job = newJob(kb, d, "delete", p.now(), p.id("ij")); p.db.kb.jobs.push(job); deleteDoc(p.db.kb, d, job, p.now()); removed++; }
      }
      return { entity, added, updated, removed, source_rows: rows.length };
    }));
    this.on("GET", "/ai/jobs", (_m, req, eff) => p.db.kb.jobs.filter((j) => j.tenant_id === eff.ctx.tenant_id && (!q1(req, "kb") || j.kb_id === q1(req, "kb"))).slice().reverse().slice(0, 200).map((j) => ({ ...j, doc_title: p.db.kb.docs.find((d) => d.id === j.doc_id)?.title })));
    this.on("POST", "/ai/retrieve", (_m, req, eff) => {
      p.require(eff, "ai:search");
      const b = body<{ kb_ids: string[]; query: string; options?: Partial<KnowledgeBase["retrieval"]> }>(req);
      const allowed = (b.kb_ids ?? []).filter((id) => { const kb = p.db.kb.bases.find((x) => x.id === id); return kb && canReadKb(eff, kb); });
      const { hits, trace } = retrieve(p.db.kb, eff, allowed, String(b.query ?? ""), b.options);
      p.audit(eff, { action: "ai:retrieve", outcome: "success", detail: `“${b.query}” → ${hits.length}` });
      return { hits: hits.map((h) => ({ chunk_id: h.chunk.id, doc_id: h.doc.id, doc_title: h.doc.title, kb: h.kb.name, kb_id: h.kb.id, ordinal: h.chunk.ordinal, heading: h.chunk.heading, text: h.chunk.text, bm25: h.bm25, vector: h.vector, fused: h.fused, rerank: h.rerank, score: h.score, rank_bm25: h.rank_bm25, rank_vector: h.rank_vector })), trace, denied_kbs: (b.kb_ids ?? []).length - allowed.length };
    }, 200);
    this.on("GET", "/ai/evals", (_m, _r, eff) => ({ sets: p.db.kb.evalSets.filter((s) => s.tenant_id === eff.ctx.tenant_id), runs: p.db.kb.evalRuns.slice().reverse().slice(0, 50) }));
    this.on("POST", "/ai/evals/([^/]+)/run", (m, _r, eff) => p.tx(() => {
      const set = p.db.kb.evalSets.find((s) => s.id === m[1] && s.tenant_id === eff.ctx.tenant_id);
      if (!set) throw new ApiError(404, "NOT_FOUND", "评测集不存在");
      const kb = kbFor(eff, set.kb_id);
      const run = { id: p.id("ev"), at: p.now(), by: eff.ctx.user_id, ...evaluateSet(p.db.kb, eff, set, kb) };
      p.db.kb.evalRuns.push(run);
      return run;
    }));
    this.on("PUT", "/ai/evals/([^/]+)", (m, req, eff) => p.tx(() => { const set = p.db.kb.evalSets.find((s) => s.id === m[1] && s.tenant_id === eff.ctx.tenant_id); if (!set) throw new ApiError(404, "NOT_FOUND", "评测集不存在"); set.items = body<{ items: typeof set.items }>(req).items; set.updated_at = p.now(); return set; }), 200);

    // ---------------------------------------------------------------- AI: gateway, prompts, assistants, conversations
    this.on("GET", "/ai/gateway", (_m, _r, eff) => ({ providers: p.db.aiStore.providers.filter((x) => x.tenant_id === eff.ctx.tenant_id), rules: p.db.aiStore.rules, quotas: p.db.aiStore.quotas, tools: TOOLS.map(({ permission, ...t }) => ({ ...t, permission_example: permission({ entity: "erp.purchase_request", action: "submit" }) })), runs: p.db.ai.filter((r) => r.tenant_id === eff.ctx.tenant_id).slice().reverse().slice(0, 100), usage: usageSummary(p, eff.ctx.tenant_id) }));
    this.on("PATCH", "/ai/providers/([^/]+)", (m, req, eff) => p.tx(() => { p.require(eff, "ext.integration:update"); const pr = p.db.aiStore.providers.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id); if (!pr) throw new ApiError(404, "NOT_FOUND", "模型连接不存在"); const b = body<{ status?: "active" | "disabled"; priority?: number; credential_ref?: string }>(req); if (b.credential_ref && !/^vault:\/\//.test(b.credential_ref)) throw new ApiError(422, "VALIDATION_FAILED", "凭据只能填写密钥库引用 vault://…，不能填写明文密钥"); Object.assign(pr, b); p.audit(eff, { action: "ai.provider:update", outcome: "success", detail: pr.name }); return pr; }), 200);
    this.on("PUT", "/ai/quotas/([^/]+)", (m, req, eff) => p.tx(() => { p.require(eff, "ext.integration:update"); const q = p.db.aiStore.quotas.find((x) => x.id === m[1]); if (!q) throw new ApiError(404, "NOT_FOUND", "配额不存在"); Object.assign(q, body(req)); return q; }), 200);
    this.on("GET", "/ai/prompts", () => p.db.aiStore.prompts);
    this.on("POST", "/ai/prompts/([^/]+)/versions", (m, req, eff) => p.tx(() => {
      p.require(eff, "lc.design:update");
      const t = p.db.aiStore.prompts.find((x) => x.key === m[1]);
      if (!t) throw new ApiError(404, "NOT_FOUND", "提示词模板不存在");
      const b = body<{ text: string; note: string; publish?: boolean }>(req);
      if (!b.text || b.text.length < 10) throw new ApiError(422, "VALIDATION_FAILED", "提示词内容过短");
      const unknown = [...b.text.matchAll(/\{\{(\w+)\}\}/g)].map((x) => x[1]).filter((v) => !["user_name", "company", "dept", "today", "kb_names", "tools"].includes(v));
      if (unknown.length) throw new ApiError(422, "VALIDATION_FAILED", `未定义的变量：${unknown.join("、")}`);
      const v = { v: Math.max(0, ...t.versions.map((x) => x.v)) + 1, text: b.text, at: p.now(), by: eff.ctx.user_id, note: b.note ?? "", status: (b.publish ? "published" : "draft") as "draft" };
      t.versions.push(v);
      if (b.publish) t.current = v.v;
      return t;
    }));
    this.on("GET", "/ai/assistants", (_m, req, eff) => (q1(req, "manage") === "1" ? p.db.aiStore.assistants.filter((a) => a.tenant_id === eff.ctx.tenant_id) : listAssistantsFor(p.db.aiStore, eff)).map((a) => ({ ...a, prompt: promptText(p.db.aiStore, a) })));
    this.on("PUT", "/ai/assistants/([^/]+)", (m, req, eff) => p.tx(() => {
      p.require(eff, "lc.design:update");
      const b = body<Assistant>(req);
      const existing = p.db.aiStore.assistants.find((a) => a.id === m[1] && a.tenant_id === eff.ctx.tenant_id);
      const unknownTools = (b.tools ?? []).filter((t) => !TOOLS.some((x) => x.name === t));
      if (unknownTools.length) throw new ApiError(422, "VALIDATION_FAILED", `未注册的工具：${unknownTools.join("、")}`);
      if (b.mode === "low_code" && b.hook && /\b(fetch|XMLHttpRequest|import|eval|Function|localStorage|document|window)\b/.test(b.hook)) throw new ApiError(422, "SCRIPT_REJECTED", "扩展脚本不能访问网络、DOM、存储或动态执行代码");
      const next = { ...(existing ?? {}), ...b, id: m[1], tenant_id: eff.ctx.tenant_id, status: "draft" as const, updated_at: p.now(), updated_by: eff.ctx.user_id, version: existing?.version ?? 0 };
      p.db.aiStore.assistants = [...p.db.aiStore.assistants.filter((a) => a.id !== m[1]), next as Assistant];
      return next;
    }), 200);
    this.on("POST", "/ai/assistants/([^/]+)/publish", (m, _r, eff) => p.tx(() => {
      p.require(eff, "lc.design:publish");
      const a = p.db.aiStore.assistants.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id);
      if (!a) throw new ApiError(404, "NOT_FOUND", "助手不存在");
      if (!a.kb_ids.length && !a.tools.length) throw new ApiError(422, "VALIDATION_FAILED", "助手至少需要一个知识库或一个工具");
      if (!promptText(p.db.aiStore, a).text) throw new ApiError(422, "VALIDATION_FAILED", "提示词模板没有已发布版本");
      a.status = "published"; a.version += 1;
      p.audit(eff, { action: "ai.assistant:publish", outcome: "success", detail: `${a.name} v${a.version} → ${[...a.publish.companies, ...a.publish.depts, ...a.publish.roles].join(",") || "全员"}` });
      return a;
    }), 200);
    const sessionFor = (eff: Effective, id: string) => {
      const s = p.db.aiStore.sessions.find((x) => x.id === id && x.tenant_id === eff.ctx.tenant_id);
      if (!s || s.user_id !== eff.ctx.user_id) throw new ApiError(404, "NOT_FOUND", "会话不存在");
      return s;
    };
    const assistantFor = (eff: Effective, id: string) => {
      const a = p.db.aiStore.assistants.find((x) => x.id === id);
      if (!a || !listAssistantsFor(p.db.aiStore, eff).includes(a)) throw new ApiError(403, "ASSISTANT_NOT_PUBLISHED_TO_YOU", "该助手未发布到你的公司/部门/角色");
      return a;
    };
    this.on("GET", "/ai/sessions", (_m, _r, eff) => p.db.aiStore.sessions.filter((s) => s.user_id === eff.ctx.user_id && s.tenant_id === eff.ctx.tenant_id).map(({ messages, ...s }) => ({ ...s, messages: messages.length, last: messages.at(-1)?.content.slice(0, 60) })).reverse());
    this.on("POST", "/ai/sessions", (_m, req, eff) => p.tx(() => {
      p.require(eff, "ai:assistant");
      const b = body<{ assistant_id: string; kb_ids?: string[]; title?: string }>(req);
      const a = assistantFor(eff, b.assistant_id);
      const kbIds = (b.kb_ids ?? a.kb_ids).filter((id) => { const kb = p.db.kb.bases.find((x) => x.id === id); return kb && canReadKb(eff, kb); });
      const s: ChatSession = { id: p.id("ses"), tenant_id: eff.ctx.tenant_id, user_id: eff.ctx.user_id, assistant_id: a.id, title: b.title ?? "新对话", created_at: p.now(), updated_at: p.now(), messages: [], kb_ids: kbIds, model: a.model, status: "active", usage: { tokens: 0, cost: "0" } };
      p.db.aiStore.sessions.push(s);
      return s;
    }));
    this.on("GET", "/ai/sessions/([^/]+)", (m, _r, eff) => sessionFor(eff, m[1]));
    this.on("PATCH", "/ai/sessions/([^/]+)", (m, req, eff) => p.tx(() => { const s = sessionFor(eff, m[1]); const b = body<{ kb_ids?: string[]; title?: string }>(req); if (b.title) s.title = b.title; if (b.kb_ids) s.kb_ids = b.kb_ids.filter((id) => { const kb = p.db.kb.bases.find((x) => x.id === id); return kb && canReadKb(eff, kb); }); return s; }), 200);
    this.on("DELETE", "/ai/sessions/([^/]+)", (m, _r, eff) => p.tx(() => { const s = sessionFor(eff, m[1]); p.db.aiStore.sessions = p.db.aiStore.sessions.filter((x) => x !== s); return { deleted: true }; }), 200);
    this.on("POST", "/ai/sessions/([^/]+)/messages", (m, req, eff) => this.converse(eff, sessionFor(eff, m[1]), body<{ content: string; attachments?: ChatMessage["attachments"] }>(req)));
    this.on("POST", "/ai/sessions/([^/]+)/retry", (m, _r, eff) => {
      const s = sessionFor(eff, m[1]);
      const lastUser = [...s.messages].reverse().find((x) => x.role === "user");
      if (!lastUser) throw new ApiError(409, "NOTHING_TO_RETRY", "没有可重试的问题");
      p.tx(() => { const last = s.messages.at(-1); if (last?.role === "assistant") s.messages.pop(); s.messages = s.messages.filter((x) => x !== lastUser); });
      return this.converse(eff, s, { content: lastUser.content, attachments: lastUser.attachments });
    });
    this.on("POST", "/ai/sessions/([^/]+)/messages/([^/]+)/stop", (m, req, eff) => p.tx(() => { const s = sessionFor(eff, m[1]); const msg = s.messages.find((x) => x.id === m[2]); if (!msg) throw new ApiError(404, "NOT_FOUND", "消息不存在"); msg.status = "stopped"; msg.content = String(body(req).partial ?? msg.content); return msg; }), 200);
    this.on("POST", "/ai/sessions/([^/]+)/messages/([^/]+)/tool-calls/([^/]+)/(confirm|cancel)", (m, req, eff) => p.tx(() => {
      const s = sessionFor(eff, m[1]);
      const msg = s.messages.find((x) => x.id === m[2]);
      const call = msg?.tool_calls.find((t) => t.id === m[3]);
      if (!msg || !call) throw new ApiError(404, "NOT_FOUND", "工具调用不存在");
      if (call.status !== "awaiting_confirmation") throw new ApiError(409, "NOT_PENDING", "该操作已处理");
      if (m[4] === "cancel") { call.status = "cancelled"; call.reason = "用户取消"; return call; }
      const edited = body<{ args?: Record<string, unknown> }>(req).args;
      if (edited) call.args = { ...call.args, ...edited };
      const a = assistantFor(eff, s.assistant_id);
      runTool({ p, kb: p.db.kb, ai: p.db.aiStore, eff, session: s, assistant: a }, call, eff.ctx.user_id);
      const status = call.status as ToolCall["status"];
      msg.kind = status === "executed" ? "action_result" : msg.kind;
      p.db.ai.push({ id: p.id("air"), tenant_id: eff.ctx.tenant_id, user_id: eff.ctx.user_id, at: p.now(), question: `确认工具 ${call.tool}`, intent: "confirm", mode: "simulated", steps: [{ agent: "执行器", tool: call.tool, status: status === "executed" ? "ok" : status === "denied" ? "denied" : "failed", detail: call.reason ?? "已执行", ms: 0, tokens: 0 }], outcome: status === "executed" ? "executed" : "refused", tokens: 0, latency_ms: 0, flagged_injection: false, confirmed_by: eff.ctx.user_id });
      return call;
    }), 200);

    // ---------------------------------------------------------------- testing platform
    const tests = () => p.db.tests;
    this.on("GET", "/testing/cases", (_m, _r, eff) => tests().cases.filter((c) => c.tenant_id === eff.ctx.tenant_id));
    this.on("PUT", "/testing/cases/([^/]+)", (m, req, eff) => p.tx(() => {
      p.require(eff, "lc.test:update");
      const b = body<TestCase>(req);
      const existing = tests().cases.find((c) => c.id === m[1]);
      if (existing && b.version !== undefined && existing.version !== b.version) throw new ApiError(409, "VERSION_CONFLICT", "用例已被他人修改");
      if (!b.title || !b.steps?.length) throw new ApiError(422, "VALIDATION_FAILED", "用例需要标题和至少一个步骤");
      const next: TestCase = { ...(existing ?? {}), ...b, id: m[1], tenant_id: eff.ctx.tenant_id, version: (existing?.version ?? 0) + 1, updated_at: p.now(), updated_by: eff.ctx.user_id, status: existing?.status === "active" && b.status !== "deprecated" ? "reviewed" : b.status ?? "draft" } as TestCase;
      tests().cases = [...tests().cases.filter((c) => c.id !== m[1]), next];
      return next;
    }), 200);
    this.on("POST", "/testing/cases/generate", (_m, req, eff) => {
      p.require(eff, "lc.test:create");
      const text = String(body(req).requirement ?? "");
      if (text.length < 10) throw new ApiError(422, "VALIDATION_FAILED", "请提供至少一句完整的业务需求");
      const personas: Record<string, string> = { 销售代表: "u-rep", 采购员: "u-buyer", 财务: "u-ap", 仓库: "u-wms", 人事: "u-hrbp", 员工: "u-op1", employee: "u-op1", outsider: "u-op1", crm: "u-rep", erp: "u-buyer", fin: "u-ap", hr: "u-hrbp", oa: "u-op1", mes: "u-plan", pm: "u-pm", svc: "u-svc", default: "u-admin" };
      const cases = generateCases(text, { tenant: eff.ctx.tenant_id, by: eff.ctx.user_id, now: p.now(), id: () => p.id("tc"), personas });
      p.audit(eff, { action: "ai:test_generate", outcome: "success", detail: `${cases.length} 个草稿用例` });
      return { cases, note: "生成结果为草稿：请逐条核对证据、补全测试数据后再评审启用；默认仅在隔离沙箱运行。" };
    }, 200);
    this.on("POST", "/testing/cases/([^/]+)/review", (m, req, eff) => p.tx(() => {
      p.require(eff, "lc.test:review");
      const c = tests().cases.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id);
      if (!c) throw new ApiError(404, "NOT_FOUND", "用例不存在");
      if (c.updated_by === eff.ctx.user_id && c.origin === "ai_generated") throw new ApiError(403, "SOD_VIOLATION", "AI 生成用例需由编辑人以外的人员评审");
      if (JSON.stringify(c.data).includes("<<")) throw new ApiError(422, "DATA_INCOMPLETE", "测试数据中仍有占位符，请补全后再评审");
      c.status = body(req).approve === false ? "draft" : "active"; c.reviewed_by = eff.ctx.user_id;
      return c;
    }), 200);
    this.on("GET", "/testing/suites", (_m, _r, eff) => tests().suites.filter((s) => s.tenant_id === eff.ctx.tenant_id));
    this.on("PUT", "/testing/suites/([^/]+)", (m, req, eff) => p.tx(() => { p.require(eff, "lc.test:update"); const b = body<import("./testing.ts").Suite>(req); if (b.env === "staging" && !can(eff, "lc.test:publish").allowed) throw new ApiError(403, "STAGING_REQUIRES_APPROVAL", "在预发环境运行需要测试负责人授权"); const next = { ...b, id: m[1], tenant_id: eff.ctx.tenant_id, updated_at: p.now() }; tests().suites = [...tests().suites.filter((s) => s.id !== m[1]), next]; return next; }), 200);
    this.on("GET", "/testing/runs", (_m, _r, eff) => tests().runs.filter((r) => r.tenant_id === eff.ctx.tenant_id).slice().reverse().slice(0, 100).map((r) => ({ ...r, results: r.results.map((x) => ({ case_id: x.case_id, title: x.title, status: x.status, ms: x.ms, type: x.type })) })));
    this.on("GET", "/testing/runs/([^/]+)", (m, _r, eff) => { const r = tests().runs.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id); if (!r) throw new ApiError(404, "NOT_FOUND", "运行记录不存在"); return r; });
    this.on("GET", "/testing/runs/([^/]+)/junit", (m, _r, eff) => { const r = tests().runs.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id); if (!r) throw new ApiError(404, "NOT_FOUND", "运行记录不存在"); return { filename: `junit-${r.id}.xml`, content: toJUnit(r) }; });
    this.on("POST", "/testing/runs", (_m, req, eff) => p.tx(() => {
      p.require(eff, "lc.test:run");
      const b = body<{ suite_id?: string; case_ids?: string[]; trigger?: TestRun["trigger"]; ci?: TestRun["ci"]; env?: "sandbox" }>(req);
      const suite = b.suite_id ? tests().suites.find((s) => s.id === b.suite_id) : null;
      const ids = suite?.case_ids ?? b.case_ids ?? [];
      const cases = tests().cases.filter((c) => ids.includes(c.id));
      if (!cases.length) throw new ApiError(422, "VALIDATION_FAILED", "没有可运行的用例");
      const draft = cases.filter((c) => c.status === "draft" && c.origin === "ai_generated");
      if (draft.length && b.trigger !== "manual") throw new ApiError(409, "UNREVIEWED_CASES", `${draft.length} 个 AI 生成用例未评审，不能进入定时/CI 回归`);
      const run: TestRun = { id: p.id("run"), tenant_id: eff.ctx.tenant_id, suite_id: suite?.id ?? null, case_ids: cases.map((c) => c.id), trigger: b.trigger ?? "manual", env: "sandbox", status: "queued", started_at: p.now(), finished_at: null, by: eff.ctx.user_id, results: [], summary: { total: cases.length, passed: 0, failed: 0, error: 0, skipped: 0, ms: 0 }, isolation: { mode: "每次运行创建全新内存沙箱（独立种子数据，不读写工作数据）", seed: "contract-seed v3", writes_outside_sandbox: 0 }, ci: b.ci ?? null };
      tests().runs.push(run);
      p.onCommit.push(() => this.runTests(run));
      return run;
    }));
    this.on("GET", "/testing/defects", (_m, _r, eff) => tests().defects.filter((d) => d.tenant_id === eff.ctx.tenant_id).slice().reverse());
    this.on("PATCH", "/testing/defects/([^/]+)", (m, req, eff) => p.tx(() => { const d = tests().defects.find((x) => x.id === m[1] && x.tenant_id === eff.ctx.tenant_id); if (!d) throw new ApiError(404, "NOT_FOUND", "缺陷不存在"); Object.assign(d, body(req), { updated_at: p.now() }); return d; }), 200);

    // ---------------------------------------------------------------- IM, storefront payment, backup
    this.on("GET", "/im/messages", (_m, req, eff) => {
      p.require(eff, "ext.channel:read");
      const channel = String(q1(req, "channel") ?? "general");
      if (channel.startsWith("dept:") && channel !== `dept:${eff.ctx.dept_id}`) throw new ApiError(403, "FORBIDDEN", "只能进入本部门频道");
      return p.db.messages.filter((x) => x.tenant_id === eff.ctx.tenant_id && x.channel === channel).slice(-200);
    });
    this.on("POST", "/im/messages", (_m, req, eff) => p.tx(() => {
      p.require(eff, "ext.channel:create");
      const b = body<{ channel: string; body: string }>(req);
      if (!b.body?.trim() || b.body.length > 4000) throw new ApiError(422, "VALIDATION_FAILED", "消息不能为空且不超过 4000 字");
      if (b.channel.startsWith("dept:") && b.channel !== `dept:${eff.ctx.dept_id}`) throw new ApiError(403, "FORBIDDEN", "只能在本部门频道发言");
      const mentions = [...b.body.matchAll(/@([一-龥]{2,4})/g)].map((x) => p.db.org.users.find((u) => u.name === x[1] && u.tenant_id === eff.ctx.tenant_id)?.id).filter(Boolean) as string[];
      const msg = { id: p.id("im"), tenant_id: eff.ctx.tenant_id, channel: b.channel, author: eff.ctx.user_id, body: b.body.trim(), at: p.now(), mentions, via: "user" as const };
      p.db.messages.push(msg);
      if (mentions.length) p.notify(mentions, { kind: "mention", title: `${p.org.userName(eff.ctx.user_id)} 提到了你`, body: b.body.slice(0, 80), dedupe: `im:${msg.id}` });
      return msg;
    }));
    this.on("POST", "/shop/orders/([^/]+)/pay", (m, _r, eff) => p.tx(() => {
      p.require(eff, "shop.order:read");
      const order = p.visible(eff, "shop.order", m[1]);
      if (order.state !== "pending_payment") throw new ApiError(409, "ORDER_NOT_PAYABLE", "订单不是待支付状态");
      const payload = { event: "payment.succeeded", order_id: order.id, txn_id: `SBX-${order.id}-${order.version}`, amount: order.total, provider: "sandbox" };
      p.onCommit.push(() => simulateCallback(p, order.tenant_id, "payment", payload, 1200, true));
      return { status: "pending", message: "已向沙箱支付发起扣款，等待签名回调（含一次重复通知以验证去重）", txn_id: payload.txn_id };
    }));
    this.on("GET", "/backup/snapshot", (_m, _r, eff) => {
      p.require(eff, "core.backup:read");
      const json = JSON.stringify(p.db);
      p.audit(eff, { action: "core.backup:export", outcome: "success", detail: `${json.length} bytes` });
      return { taken_at: p.now(), bytes: json.length, tables: Object.fromEntries(Object.entries(p.db.tables).map(([k, t]) => [k, Object.keys(t).length])), checksum: sha(json), note: "契约模拟数据快照（浏览器）；生产备份由数据库物理/逻辑备份完成" };
    });

    // ---------------------------------------------------------------- generic entity endpoints (registered last)
    this.on("GET", "(/[a-z]+/[a-z-]+)/export", (m, req, eff) => p.exportRows(eff, this.def(m[1]).key, this.listQuery(req), q1(req, "format") ?? "csv"));
    this.on("POST", "(/[a-z]+/[a-z-]+)/import", (m, req, eff) => p.importRows(eff, this.def(m[1]).key, body<{ rows: Array<Record<string, unknown>> }>(req).rows ?? [], body<{ mode: "preview" | "commit" }>(req).mode ?? "preview", body<{ on_duplicate: "skip" | "error" }>(req).on_duplicate ?? "skip"), 200);
    this.on("GET", "(/[a-z]+/[a-z-]+)", (m, req, eff) => p.list(eff, this.def(m[1]).key, this.listQuery(req)));
    this.on("POST", "(/[a-z]+/[a-z-]+)", (m, req, eff) => { const def = this.def(m[1]); const rec = p.create(eff, def.key, body(req)); return p.project(eff, def, rec); });
    this.on("GET", "(/[a-z]+/[a-z-]+)/([a-z0-9-]+)", (m, _r, eff) => p.get(eff, this.def(m[1]).key, m[2]));
    this.on("PATCH", "(/[a-z]+/[a-z-]+)/([a-z0-9-]+)", (m, req, eff) => { const b = body<{ version: number; values: Record<string, unknown> }>(req); if (b.version === undefined) throw new ApiError(428, "VERSION_REQUIRED", "更新需提供 version（乐观锁）"); return p.update(eff, this.def(m[1]).key, m[2], b.values ?? {}, b.version); }, 200);
    this.on("DELETE", "(/[a-z]+/[a-z-]+)/([a-z0-9-]+)", (m, req, eff) => p.remove(eff, this.def(m[1]).key, m[2], Number(q1(req, "version") ?? body(req).version)), 200);
    this.on("POST", "(/[a-z]+/[a-z-]+)/([a-z0-9-]+)/actions/([a-z_]+)", (m, req, eff) => p.act(eff, this.def(m[1]).key, m[2], m[3], body(req)), 200);
    this.on("GET", "(/[a-z]+/[a-z-]+)/([a-z0-9-]+)/history", (m, _r, eff) => p.history(eff, this.def(m[1]).key, m[2]));
    this.on("POST", "(/[a-z]+/[a-z-]+)/([a-z0-9-]+)/shares", (m, req, eff) => p.share(eff, this.def(m[1]).key, m[2], body(req) as never));
    this.on("DELETE", "(/[a-z]+/[a-z-]+)/([a-z0-9-]+)/shares/([^/]+)", (m, _r, eff) => p.revokeShare(eff, this.def(m[1]).key, m[2], m[3]), 200);
    this.on("GET", "(/[a-z]+/[a-z-]+)/([a-z0-9-]+)/attachments", (m, _r, eff) => { const def = this.def(m[1]); p.visible(eff, def.key, m[2]); return p.db.attachments.filter((a) => a.entity === def.key && a.record_id === m[2] && !a.deleted_at && (a.classification !== "confidential" || a.created_by === eff.ctx.user_id || can(eff, `${def.key}:update`).allowed)).map(({ content, ...a }) => a); });
    this.on("POST", "(/[a-z]+/[a-z-]+)/([a-z0-9-]+)/attachments", (m, req, eff) => p.tx(() => {
      const def = this.def(m[1]);
      const rec = p.visible(eff, def.key, m[2], "update");
      const b = body<{ name: string; size: number; mime: string; content?: string; classification?: "internal" | "confidential"; replaces?: string; note?: string }>(req);
      const ALLOWED = /^(image\/(png|jpeg|webp)|application\/pdf|text\/(plain|csv|markdown)|application\/(vnd\.openxmlformats|msword|vnd\.ms-excel|json))/;
      if (!ALLOWED.test(b.mime ?? "")) throw new ApiError(415, "FILE_TYPE_REJECTED", `不允许的文件类型：${b.mime}`);
      if ((b.size ?? 0) > 50 * 1024 * 1024) throw new ApiError(413, "FILE_TOO_LARGE", "单个附件不能超过 50 MB");
      if (/\.(exe|bat|cmd|js|vbs|ps1|sh)$/i.test(b.name)) throw new ApiError(415, "FILE_TYPE_REJECTED", "可执行文件不允许上传");
      const version = { v: 1, name: b.name, size: b.size, mime: b.mime, sha: (b.content ?? b.name).length.toString(16), uploaded_by: eff.ctx.user_id, at: p.now(), note: b.note };
      if (b.replaces) {
        const a = p.db.attachments.find((x) => x.id === b.replaces && x.record_id === rec.id);
        if (!a) throw new ApiError(404, "NOT_FOUND", "原附件不存在");
        version.v = a.versions.length + 1; a.versions.push(version); a.name = b.name; a.content = b.content;
        p.audit(eff, { action: `${def.key}:attachment_version`, outcome: "success", entity: def.key, record_id: rec.id, detail: `${b.name} v${version.v}` });
        return a;
      }
      const a = { id: p.id("att"), tenant_id: rec.tenant_id, company_id: rec.company_id, entity: def.key, record_id: rec.id, name: b.name, classification: b.classification ?? "internal", versions: [version], scan: "clean" as const, retention_until: new Date(Date.parse(p.now()) + 3650 * 86400000).toISOString().slice(0, 10), deleted_at: null, created_by: eff.ctx.user_id, content: b.content };
      p.db.attachments.push(a);
      p.audit(eff, { action: `${def.key}:attachment_add`, outcome: "success", entity: def.key, record_id: rec.id, detail: b.name });
      return a;
    }));
  }

  private def(path: string) {
    const def = entityByPath(path);
    if (!def) throw new ApiError(404, "ROUTE_NOT_FOUND", `业务对象路径不存在：${path}`);
    return def;
  }

  /** One conversational turn: plans with the sandbox model and records execution. */
  converse(eff: Effective, s: ChatSession, input: { content: string; attachments?: ChatMessage["attachments"] }): { user: ChatMessage; assistant: ChatMessage; events: StreamEvent[] } {
    const p = this.p;
    return p.tx(() => {
      if (s.status === "handed_off") throw new ApiError(409, "HANDED_OFF", "会话已转人工，请等待人工回复");
      if (!input.content?.trim()) throw new ApiError(422, "VALIDATION_FAILED", "请输入问题");
      const a = p.db.aiStore.assistants.find((x) => x.id === s.assistant_id);
      if (!a || !listAssistantsFor(p.db.aiStore, eff).includes(a)) throw new ApiError(403, "ASSISTANT_NOT_PUBLISHED_TO_YOU", "该助手已下线或未发布给你");
      for (const att of input.attachments ?? []) if ((att.size ?? 0) > 10 * 1024 * 1024) throw new ApiError(413, "FILE_TOO_LARGE", "对话附件不能超过 10 MB");
      const user = newMessage(p, "user", input.content.trim(), { attachments: input.attachments ?? [], flags: { simulated: false, injection: false, assumptions: [] } });
      s.messages.push(user);
      const { message, events } = plan({ p, kb: p.db.kb, ai: p.db.aiStore, eff, session: s, assistant: a }, user);
      message.status = "done";
      s.messages.push(message);
      if (s.title === "新对话") s.title = input.content.slice(0, 24);
      s.updated_at = p.now();
      s.usage.tokens += (message.usage?.prompt ?? 0) + (message.usage?.completion ?? 0);
      s.usage.cost = dec.add(s.usage.cost, message.usage?.cost ?? "0");
      p.db.ai.push({ id: p.id("air"), tenant_id: eff.ctx.tenant_id, user_id: eff.ctx.user_id, at: p.now(), question: input.content.slice(0, 200), intent: events.find((e) => e.type === "status")?.text ?? "", mode: "simulated", steps: [...message.agents.map((x) => ({ agent: x.agent, tool: x.task, status: (x.status === "done" ? "ok" : x.status === "failed" ? "failed" : "skipped") as "ok", detail: x.evidence, ms: x.ms, tokens: x.tokens })), ...message.tool_calls.map((t: ToolCall) => ({ agent: "工具", tool: t.tool, status: (t.status === "executed" ? "ok" : t.status === "denied" ? "denied" : t.status === "awaiting_confirmation" ? "skipped" : "failed") as "ok", detail: t.reason ?? t.status, ms: 0, tokens: 0 }))], outcome: message.kind === "refusal" ? "refused" : message.tool_calls.some((t) => t.status === "awaiting_confirmation") ? "awaiting_confirmation" : message.kind === "draft" ? "drafted" : "answered", tokens: (message.usage?.prompt ?? 0) + (message.usage?.completion ?? 0), latency_ms: message.usage?.latency_ms ?? 0, flagged_injection: message.flags.injection, confirmed_by: null });
      if (p.db.ai.length > 2000) p.db.ai.splice(0, p.db.ai.length - 2000);
      return { user, assistant: message, events };
    });
  }
}

function validateDesign(d: Design): string[] {
  const c = d.content as Record<string, unknown>;
  const problems: string[] = [];
  if (d.kind === "form") {
    const fields = (c.fields as Array<{ key: string; label: string; formula?: string; showIf?: string }>) ?? [];
    const keys = new Set<string>();
    for (const f of fields) {
      if (!/^[a-z][a-z0-9_]*$/.test(f.key ?? "")) problems.push(`字段标识“${f.key}”不合法`);
      if (keys.has(f.key)) problems.push(`字段标识“${f.key}”重复`);
      keys.add(f.key);
      if (!f.label) problems.push(`字段 ${f.key} 缺少名称`);
    }
  }
  if (d.kind === "print" && !((c.elements as unknown[]) ?? []).length) problems.push("打印模板没有任何元素");
  if (d.kind === "layout" && !((c.blocks as unknown[]) ?? []).length) problems.push("页面没有任何组件");
  return problems;
}

function usageSummary(p: Platform, tenant: string) {
  const sessions = p.db.aiStore.sessions.filter((s) => s.tenant_id === tenant);
  const byUser = new Map<string, { tokens: number; cost: string; sessions: number }>();
  for (const s of sessions) { const u = byUser.get(s.user_id) ?? { tokens: 0, cost: "0", sessions: 0 }; u.tokens += s.usage.tokens; u.cost = dec.add(u.cost, s.usage.cost); u.sessions++; byUser.set(s.user_id, u); }
  return { sessions: sessions.length, tokens: sessions.reduce((s, x) => s + x.usage.tokens, 0), cost: dec.sum(sessions, (s) => s.usage.cost), by_user: [...byUser].map(([user, v]) => ({ user, name: p.org.userName(user), ...v })) };
}

export { OrgIndex };
