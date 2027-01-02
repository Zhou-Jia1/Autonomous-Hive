// Platform service layer used by the contract mock. It is the executable
// reference for backend behaviour: identity context, permission + isolation
// checks on every call, validation, optimistic concurrency, lifecycle
// transitions, workflow hand-off, domain effects, audit and outbox events.
import type { Ctx, Effective } from "./access.ts";
import { can, dataScope, evaluatePolicies, fieldAccess, projectRecord, recordAccess, resolve } from "./access.ts";
import type { DB, Notification, OutboxEvent } from "./db.ts";
import { dec } from "./decimal.ts";
import { compileCached, evaluate, formulaOrder, test } from "./expr.ts";
import { allocate } from "./numbering.ts";
import { OrgIndex } from "./org.ts";
import { POLICIES, ROLES } from "./roles.ts";
import { entityDef, field as findField, maybeEntity, permissionFor, stateEditable, targetState, transitionsFrom } from "./registry.ts";
import type { AuditEvent, DocLink, EntityDef, FieldDef, Rec, ShareGrant, TransitionDef } from "./types.ts";
import type { WfHost, WfInstance } from "./workflow.ts";
import { WorkflowEngine, WorkflowError } from "./workflow.ts";
import { onHand, SHOP_FULFILLMENT, StockError } from "./inventory.ts";

export interface ExtField { key: string; label: string; type: "text" | "number" | "bool" | "date" | "enum"; options?: Array<{ value: string; label: string }>; required?: boolean; requiredIf?: string; showIf?: string; formula?: string; default?: unknown; min?: number; max?: number; pattern?: string; writeRoles?: string[]; readRoles?: string[] }

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public fields: Array<{ field: string; code: string; message: string }> = [],
    public details: Record<string, unknown> = {},
    public retryable = false,
  ) {
    super(message);
  }
}

export interface Session { user_id: string; assignment_id?: string; device?: Ctx["device"]; via?: Ctx["via"] }

export interface ListQuery {
  search?: string;
  state?: string[];
  filters?: Record<string, string[]>;
  sort?: string;
  order?: "asc" | "desc";
  offset?: number;
  limit?: number;
  mine?: boolean;
}

export interface EffectArgs {
  p: Platform;
  ctx: Ctx;
  eff: Effective;
  def: EntityDef;
  rec: Rec;
  transition: TransitionDef;
  reason: string;
  payload: Record<string, unknown>;
  result: Record<string, unknown>;
}
export type Effect = (args: EffectArgs) => void;

const EMPTY = (v: unknown) => v === null || v === undefined || v === "" || (Array.isArray(v) && v.length === 0);
const NUMERIC_TYPES = new Set(["money", "qty", "rate", "number", "percent", "int", "rating"]);

export class Platform {
  readonly wf: WorkflowEngine;
  effects: Record<string, Effect> = {};
  private effCache = new Map<string, Effective>();
  private orgVersion = 0;
  private inTx = 0;
  /** Seeding only: skip snapshot cloning (a failed seed is discarded anyway). */
  fastTx = false;
  onCommit: Array<() => void> = [];

  constructor(public db: DB, private save: (db: DB) => void = () => {}, private clock: () => number = () => Date.now()) {
    const self = this;
    const host: WfHost = {
      now: () => self.now(),
      id: (prefix) => self.id(prefix),
      get definitions() { return self.db.wf.definitions; },
      get instances() { return self.db.wf.instances; },
      get tasks() { return self.db.wf.tasks; },
      record: (entity, id) => self.db.tables[entity]?.[id],
      resolve: (spec, instance, record) => self.resolveAssignees(spec, instance, record),
      delegate: (userId, entity, companyId) => self.delegateFor(userId, entity, companyId),
      onEnd: (instance, outcome, actor, comment) => self.workflowEnded(instance, outcome, actor, comment),
      notify: (users, m) => self.notify(users, { kind: m.kind, title: m.title, body: m.body, dedupe: m.dedupe, link: m.link }),
      aiReview: (instance, node, record) => self.aiReview(instance, node.goal ?? "", record),
    };
    this.wf = new WorkflowEngine(host);
  }

  // ---------------------------------------------------------------- basics
  now(): string { return new Date(this.clock() + this.db.clockOffsetMs).toISOString(); }
  today(): string { return this.now().slice(0, 10); }
  persist() { this.save(this.db); }
  id(prefix: string): string { this.db.seq += 1; return `${prefix}-${this.db.seq.toString(36).padStart(5, "0")}`; }
  get org(): OrgIndex { return new OrgIndex(this.db.org); }
  orgChanged() { this.orgVersion++; this.effCache.clear(); }

  tx<T>(fn: () => T): T {
    if (this.inTx) return fn();
    const snapshot = this.fastTx ? null : structuredClone(this.db);
    this.inTx++;
    try {
      const result = fn();
      this.inTx--;
      if (!this.fastTx) this.save(this.db);
      const hooks = this.onCommit.splice(0);
      hooks.forEach((h) => h());
      return result;
    } catch (error) {
      this.inTx--;
      this.onCommit.length = 0;
      if (snapshot) for (const key of Object.keys(snapshot) as Array<keyof DB>) (this.db as unknown as Record<string, unknown>)[key] = snapshot[key];
      this.orgChanged();
      throw this.normalize(error);
    }
  }

  normalize(error: unknown): ApiError {
    if (error instanceof ApiError) return error;
    if (error instanceof StockError) return new ApiError(409, "STOCK_INSUFFICIENT", error.message, [], error.details);
    if (error instanceof WorkflowError) return new ApiError(error.code === "FORBIDDEN" ? 403 : error.code === "NOT_FOUND" ? 404 : 409, error.code, error.message);
    const message = error instanceof Error ? error.message : String(error);
    return new ApiError(422, "BUSINESS_RULE", message);
  }

  // ---------------------------------------------------------------- identity
  ctxFor(session: Session): Ctx {
    const user = this.org.user(session.user_id);
    if (!user) throw new ApiError(401, "UNAUTHENTICATED", "会话无效，请重新登录");
    if (user.status !== "active") throw new ApiError(401, "ACCOUNT_DISABLED", "账号已停用或已离职，访问已被回收");
    const assignments = this.org.activeAssignments(user.id, this.today());
    const assignment = assignments.find((a) => a.id === session.assignment_id) ?? assignments.find((a) => a.kind === "primary") ?? assignments[0];
    if (!assignment) throw new ApiError(403, "NO_ACTIVE_POSITION", "当前没有有效的任职岗位，无法进入业务系统");
    return { tenant_id: user.tenant_id, user_id: user.id, company_id: assignment.company_id, dept_id: assignment.dept_id, position_id: assignment.position_id, assignment_kind: assignment.kind, device: session.device ?? "desktop", via: session.via ?? "user", now: this.now() };
  }

  effective(ctx: Ctx): Effective {
    const key = `${this.orgVersion}|${ctx.user_id}|${ctx.company_id}|${ctx.dept_id}|${ctx.position_id}|${ctx.device}|${ctx.via}|${ctx.now.slice(0, 10)}`;
    let eff = this.effCache.get(key);
    if (!eff) {
      eff = resolve(this.db.org, ctx, { roles: [...ROLES, ...this.db.customRoles], fieldRules: this.db.fieldRules });
      this.effCache.set(key, eff);
    }
    // Keep the request context (via/device/time) exact even when cached.
    return { ...eff, ctx };
  }

  require(eff: Effective, code: string, resource?: Record<string, unknown>) {
    const decision = can(eff, code, resource);
    if (!decision.allowed) {
      this.audit(eff, { action: code, outcome: "denied", detail: decision.reason, entity: code.split(":")[0], record_id: resource?.id as string | undefined });
      throw new ApiError(403, decision.policy ? "POLICY_DENIED" : "FORBIDDEN", decision.reason, [], { permission: code, policy: decision.policy ?? null });
    }
    return decision;
  }

  // ---------------------------------------------------------------- audit / events / notifications
  audit(eff: Effective, event: Partial<AuditEvent> & { action: string; outcome: AuditEvent["outcome"] }) {
    this.db.audit.push({
      id: this.id("au"), at: this.now(), tenant_id: eff.ctx.tenant_id, company_id: eff.ctx.company_id, actor_id: eff.ctx.user_id,
      on_behalf_of: event.on_behalf_of ?? null, via: eff.ctx.via, role_ids: eff.roles.map((r) => r.role.id), dept_id: eff.ctx.dept_id, ...event,
    } as AuditEvent);
    if (this.db.audit.length > 6000) this.db.audit.splice(0, this.db.audit.length - 6000);
  }

  emit(tenant: string, type: string, entity: string, recordId: string, payload: Record<string, unknown>, dedupeKey?: string) {
    const key = dedupeKey ?? `${type}:${recordId}:${payload.version ?? ""}`;
    if (this.db.outbox.some((e) => e.dedupe_key === key)) return;
    const subscribers = ["search-index", "notification-router"];
    if (/^fin\.|payroll|ar_invoice|ap_invoice/.test(type)) subscribers.push("integration:accounting");
    if (/shop\.order|shop\.refund/.test(type)) subscribers.push("integration:logistics");
    if (/hr\.(onboarding|offboarding)/.test(type)) subscribers.push("integration:idp");
    const event: OutboxEvent = { id: this.id("ev"), tenant_id: tenant, type, entity, record_id: recordId, payload, dedupe_key: key, created_at: this.now(), deliveries: subscribers.map((s) => ({ subscriber: s, status: "pending", attempts: 0 })) };
    this.db.outbox.push(event);
    if (this.db.outbox.length > 3000) this.db.outbox.splice(0, this.db.outbox.length - 3000);
    this.onCommit.push(() => this.dispatch(event.id));
  }

  /** Deliver outbox events; external subscribers depend on configured integrations. */
  dispatch(eventId: string) {
    const event = this.db.outbox.find((e) => e.id === eventId);
    if (!event) return;
    for (const d of event.deliveries) {
      if (d.status === "delivered" || d.status === "dead" || d.status === "skipped") continue;
      d.attempts += 1;
      if (!d.subscriber.startsWith("integration:")) { d.status = "delivered"; continue; }
      const kind = d.subscriber.split(":")[1];
      const integration = Object.values(this.db.tables["ext.integration"] ?? {}).find((r) => r.kind === kind && r.state === "active" && r.tenant_id === event.tenant_id);
      if (!integration) { d.status = "skipped"; d.last_error = "未配置或未启用对应的外部集成"; continue; }
      // Simulated endpoint: the sandbox accepts accounting events, the logistics stub fails every third delivery.
      const fails = kind === "logistics" && d.attempts < 3 && event.record_id.charCodeAt(event.record_id.length - 1) % 3 === 0;
      if (fails) {
        d.status = d.attempts >= 5 ? "dead" : "failed";
        d.last_error = "模拟：对端返回 503";
        d.next_retry_at = new Date(Date.parse(this.now()) + 2 ** d.attempts * 60000).toISOString();
      } else {
        d.status = "delivered";
        d.last_error = null;
      }
    }
    if (!this.fastTx) this.save(this.db);
  }

  notify(userIds: string[], message: { kind: string; title: string; body: string; dedupe: string; link?: string; priority?: Notification["priority"]; source_event?: string }) {
    const now = this.now();
    for (const userId of new Set(userIds)) {
      const user = this.org.user(userId);
      if (!user || user.status !== "active") continue;
      const prefs = this.db.prefs[userId];
      if (prefs?.muted.includes(message.kind)) continue;
      // Same business event across modules → one message, counted.
      const existing = this.db.notifications.find((n) => n.user_id === userId && n.dedupe === message.dedupe && !n.read_at);
      if (existing) {
        existing.count += 1;
        existing.updated_at = now;
        existing.body = message.body;
        continue;
      }
      const channels: Notification["channels"] = { inapp: "delivered" };
      const messaging = Object.values(this.db.tables["ext.integration"] ?? {}).some((r) => r.kind === "messaging" && r.state === "active" && r.tenant_id === user.tenant_id);
      if (prefs?.channels?.email !== false) channels.email = messaging ? "queued" : "skipped";
      if (prefs?.channels?.push) channels.push = "queued";
      this.db.notifications.push({ id: this.id("nt"), tenant_id: user.tenant_id, user_id: userId, kind: message.kind, title: message.title, body: message.body, link: message.link, dedupe: message.dedupe, count: 1, created_at: now, updated_at: now, read_at: null, priority: message.priority ?? (message.kind === "approval" || message.kind === "overdue" ? "high" : "normal"), channels, source_event: message.source_event });
    }
    if (this.db.notifications.length > 4000) this.db.notifications.splice(0, this.db.notifications.length - 4000);
  }

  /** Cross-department hand-off: notify holders of a role in the target company. */
  handoff(rec: Rec, roleId: string, companyId: string, title: string, body: string) {
    const users = this.org.usersWithRole(roleId, companyId, this.today());
    this.notify(users, { kind: "handoff", title, body, dedupe: `handoff:${rec.entity}:${rec.id}:${roleId}:${rec.state}`, link: `${rec.entity}/${rec.id}` });
    rec.participants = [...new Set([...((rec.participants as string[]) ?? []), ...users])];
  }

  // ---------------------------------------------------------------- workflow host
  private resolveAssignees(spec: import("./workflow.ts").AssigneeSpec, instance: WfInstance, record: Record<string, unknown>): string[] {
    const today = this.today();
    const org = this.org;
    const company = String(record.company_id ?? instance.company_id);
    switch (spec.kind) {
      case "user": return spec.value ? [spec.value] : [];
      case "role": {
        const inCompany = org.usersWithRole(spec.value!, company, today);
        if (inCompany.length) return inCompany;
        // Group-level roles (e.g. shared finance centre) serve subsidiaries.
        const parent = org.company(company)?.parent_id;
        const inParent = parent ? org.usersWithRole(spec.value!, parent, today) : [];
        return inParent.length ? inParent : org.usersWithRole(spec.value!, null, today);
      }
      case "position": return this.db.org.assignments.filter((a) => a.position_id === spec.value && a.status !== "ended").map((a) => a.user_id);
      case "dept_head": { const head = org.deptHead(String(record.dept_id)); return head ? [head] : []; }
      case "initiator": return [instance.started_by];
      case "field": { const v = record[spec.value!]; return typeof v === "string" ? [v] : []; }
      case "manager": {
        const assignment = org.activeAssignments(instance.started_by, today).find((a) => a.company_id === company) ?? org.activeAssignments(instance.started_by, today)[0];
        if (!assignment) return [];
        let current = instance.started_by;
        let position = assignment.position_id;
        for (let level = 0; level < (spec.levels ?? 1); level++) {
          const manager = org.manager(current, position, today);
          if (!manager) return level === 0 ? [] : [current];
          current = manager;
          position = org.activeAssignments(manager, today)[0]?.position_id ?? position;
        }
        return [current];
      }
    }
  }

  private delegateFor(userId: string, entity: string, companyId: string): { to: string } | null {
    const today = this.today();
    const d = this.db.org.delegations.find((x) => x.from_user_id === userId && !x.revoked_at && x.start <= today && x.end >= today && (!x.company_id || x.company_id === companyId) && x.permissions.some((p) => p === `${entity}:approve` || p === "workflow:approve"));
    return d ? { to: d.to_user_id } : null;
  }

  private workflowEnded(instance: WfInstance, outcome: "approved" | "rejected", actor: string, comment: string) {
    const rec = this.db.tables[instance.entity]?.[instance.record_id];
    if (!rec) return;
    const def = entityDef(instance.entity);
    const action = outcome === "approved" ? "approve" : "reject";
    const transition = def.lifecycle?.transitions.find((t) => t.action === action && t.from.includes(rec.state));
    if (!transition) return;
    const actorCtx = this.systemCtx(rec, actor);
    this.applyTransition(this.effective(actorCtx), def, rec, transition, comment, {}, true);
    rec.workflow_instance_id = null;
    this.notify([rec.submitted_by ?? rec.owner_id], { kind: "workflow_result", title: `${def.name}${outcome === "approved" ? "已批准" : "被驳回"}`, body: `${rec.code ?? rec.id}${comment ? `：${comment}` : ""}`, dedupe: `wfres:${instance.id}`, link: `${def.key}/${rec.id}` });
  }

  systemCtx(rec: { tenant_id: string; company_id: string; dept_id: string }, actor = "system"): Ctx {
    const user = actor !== "system" ? this.org.user(actor) : undefined;
    const assignment = user ? this.org.activeAssignments(user.id, this.today())[0] : undefined;
    return { tenant_id: rec.tenant_id, user_id: user?.id ?? "system", company_id: assignment?.company_id ?? rec.company_id, dept_id: assignment?.dept_id ?? rec.dept_id, position_id: assignment?.position_id ?? "", assignment_kind: assignment?.kind ?? "primary", device: "desktop", via: "system", now: this.now() };
  }

  private aiReview(instance: WfInstance, goal: string, record: Record<string, unknown>) {
    const total = Number(record.total ?? record.amount ?? 0);
    const terms = String(record.payment_terms ?? "");
    const issues: string[] = [];
    if (total > 1000000) issues.push(`金额 ${dec.format(String(total))} 超过百万`);
    if (terms === "net90" || terms === "net60") issues.push(`账期 ${terms} 偏长`);
    if (String(record.special_terms ?? "").length > 0) issues.push("含特殊条款，需法务关注");
    const risk = issues.length >= 2 ? "high" : issues.length === 1 ? "medium" : "low";
    return { risk: risk as "low" | "medium" | "high", summary: issues.length ? issues.join("；") : "未发现规则库中的异常条款", sources: [`规则库 contract-risk v1（模拟 AI，基于规则，非模型输出）`, `${instance.entity}/${instance.record_id}`, goal.slice(0, 40)] };
  }

  // ---------------------------------------------------------------- reads
  table(key: string): Record<string, Rec> {
    return (this.db.tables[key] ??= {});
  }

  rec(key: string, id: string): Rec {
    const rec = this.table(key)[id];
    if (!rec || rec.deleted_at) throw new ApiError(404, "NOT_FOUND", "记录不存在或已删除");
    return rec;
  }

  /** Read with isolation: unknown and forbidden records both return 404 to avoid probing. */
  visible(eff: Effective, key: string, id: string, action = "read"): Rec {
    const rec = this.table(key)[id];
    if (!rec || rec.deleted_at || rec.tenant_id !== eff.ctx.tenant_id) throw new ApiError(404, "NOT_FOUND", "记录不存在或无权访问");
    const access = recordAccess(eff, rec, action);
    if (!access.ok) {
      if (action === "read") throw new ApiError(404, "NOT_FOUND", "记录不存在或无权访问");
      throw new ApiError(403, "OUT_OF_SCOPE", `无权修改：${access.via}`);
    }
    return rec;
  }

  list(eff: Effective, key: string, q: ListQuery = {}) {
    const def = entityDef(key);
    this.require(eff, `${key}:read`);
    let rows = Object.values(this.table(key)).filter((r) => !r.deleted_at && r.tenant_id === eff.ctx.tenant_id && recordAccess(eff, r, "read").ok);
    if (q.mine) rows = rows.filter((r) => r.owner_id === eff.ctx.user_id);
    if (q.state?.length) rows = rows.filter((r) => q.state!.includes(r.state));
    for (const [name, values] of Object.entries(q.filters ?? {})) {
      if (!values.length) continue;
      const [fieldKey, op] = name.split("__");
      const f = findField(def, fieldKey);
      if (f?.sensitive && fieldAccess(eff, def, f) === "none") throw new ApiError(403, "FIELD_FORBIDDEN", `无权按“${f.label}”筛选`);
      rows = rows.filter((r) => {
        const v = r[fieldKey];
        if (op === "gte") return String(v ?? "") >= values[0];
        if (op === "lte") return String(v ?? "") <= values[0];
        if (Array.isArray(v)) return v.some((x) => values.includes(String(x)));
        return values.includes(String(v ?? ""));
      });
    }
    if (q.search?.trim()) {
      const terms = q.search.trim().toLowerCase().split(/\s+/);
      const textFields = def.fields.filter((f) => ["text", "textarea", "code", "email", "phone"].includes(f.type) && !f.sensitive).map((f) => f.key);
      rows = rows.filter((r) => {
        const refs = def.fields.filter((f) => f.type === "ref" && r[f.key]).map((f) => this.titleOf(f.ref!, String(r[f.key])));
        const hay = [...textFields.map((k) => r[k]), ...refs, r.code].filter(Boolean).join(" ").toLowerCase();
        return terms.every((t) => hay.includes(t));
      });
    }
    const sort = q.sort ?? "updated_at";
    const f = findField(def, sort);
    const numeric = f && NUMERIC_TYPES.has(f.type);
    rows.sort((a, b) => {
      const x = a[sort];
      const y = b[sort];
      const c = numeric ? dec.cmp(String(x ?? 0), String(y ?? 0)) : String(x ?? "").localeCompare(String(y ?? ""), "zh-CN");
      return (q.order ?? "desc") === "asc" ? c : -c;
    });
    const total = rows.length;
    const offset = Math.max(0, q.offset ?? 0);
    const limit = Math.min(200, Math.max(1, q.limit ?? 20));
    const items = rows.slice(offset, offset + limit).map((r) => this.project(eff, def, r, false));
    const stateCounts: Record<string, number> = {};
    for (const r of Object.values(this.table(key))) if (!r.deleted_at && r.tenant_id === eff.ctx.tenant_id && recordAccess(eff, r, "read").ok) stateCounts[r.state] = (stateCounts[r.state] ?? 0) + 1;
    return { items, total, offset, limit, state_counts: stateCounts, data_scope: dataScope(eff, key) };
  }

  titleOf(key: string, id: string): string {
    const rec = this.db.tables[key]?.[id];
    if (!rec) return id;
    const def = maybeEntity(key);
    const title = def ? rec[def.titleField] : rec.name;
    return [rec.code && def?.titleField !== "code" ? rec.code : null, title].filter(Boolean).join(" ") || id;
  }

  /** Server-side checks for storefront orders: listing on sale, price equals list or member price, quantity within sellable stock. */
  checkStorefrontOrder(order: Rec) {
    for (const [i, l] of (order.lines ?? []).entries()) {
      const listing = this.db.tables["shop.listing"]?.[String(l.listing)];
      if (!listing || listing.tenant_id !== order.tenant_id || listing.state !== "on_sale") throw new ApiError(422, "LISTING_NOT_ON_SALE", `第 ${i + 1} 行商品未上架`, [{ field: `lines.${i}.listing`, code: "not_on_sale", message: "商品未上架" }]);
      if (!dec.eq(String(l.price), String(listing.price)) && !(listing.member_price && dec.eq(String(l.price), String(listing.member_price)))) throw new ApiError(422, "PRICE_MISMATCH", `第 ${i + 1} 行成交价与商品当前售价不一致，请刷新后重新下单`, [{ field: `lines.${i}.price`, code: "price_mismatch", message: `当前售价 ${String(listing.price)}` }]);
      const sellable = this.sellable(listing);
      if (dec.gt(String(l.qty), sellable)) throw new ApiError(409, "INSUFFICIENT_STOCK", `“${String(listing.title)}”可售 ${sellable}，不足 ${String(l.qty)}`);
    }
  }

  /** Sellable = available stock in the fulfillment warehouse − quantities on unshipped storefront orders (pending payment or paid). */
  sellable(listing: Rec): string {
    const wh = Object.values(this.db.tables["mdm.warehouse"] ?? {}).find((w) => w.tenant_id === listing.tenant_id && w.company_id === SHOP_FULFILLMENT.company && w.type === SHOP_FULFILLMENT.warehouseType && w.state === "active");
    if (!wh) return "0";
    const available = onHand(this.db, listing.tenant_id, String(listing.item), wh.id).available;
    const committed = dec.sum(Object.values(this.db.tables["shop.order"] ?? {}).filter((o) => !o.deleted_at && o.tenant_id === listing.tenant_id && ["pending_payment", "paid"].includes(o.state)).flatMap((o) => (o.lines ?? []).filter((l) => l.listing === listing.id)), (l) => String(l.qty ?? "0"));
    const s = dec.sub(available, committed);
    return dec.lt(s, "0") ? "0" : s;
  }

  project(eff: Effective, def: EntityDef, rec: Rec, detail = true) {
    const out = projectRecord(eff, def, rec) as Rec & Record<string, unknown>;
    const access = recordAccess(eff, rec, "update");
    const refTitles: Record<string, string> = {};
    for (const f of def.fields) if ((f.type === "ref") && rec[f.key]) refTitles[f.key] = this.titleOf(f.ref!, String(rec[f.key]));
    if (def.lines && rec.lines) for (const f of def.lines.fields) if (f.type === "ref") for (const line of rec.lines) if (line[f.key]) refTitles[`${f.ref}:${line[f.key]}`] = this.titleOf(f.ref!, String(line[f.key]));
    out._titles = refTitles;
    const ext = this.extDesign(def.key);
    if (ext && rec.ext) {
      const roleIds = eff.roles.map((r) => r.role.id);
      out.ext = Object.fromEntries(Object.entries(rec.ext as Record<string, unknown>).filter(([k]) => { const f = ext.fields.find((x) => x.key === k); return !f?.readRoles?.length || f.readRoles.some((r) => roleIds.includes(r)); }));
    }
    if (def.key === "shop.listing") out.sellable = this.sellable(rec);
    out._title = this.titleOf(def.key, rec.id);
    out._via = recordAccess(eff, rec, "read").via;
    if (!detail) return out;
    const actions = transitionsFrom(def, rec.state).filter((t) => !t.internal).map((t) => {
      const decision = can(eff, permissionFor(def, t), this.policyResource(def, rec));
      let blocked = !decision.allowed ? decision.reason : !access.ok ? `仅可查看（${access.via}）` : "";
      if (!blocked && t.sod === "creator" && rec.created_by === eff.ctx.user_id) blocked = "职责分离：制单人不能执行此操作";
      if (!blocked && t.sod === "submitter" && rec.submitted_by === eff.ctx.user_id) blocked = "职责分离：提交人不能执行此操作";
      if (!blocked && t.guard && !test(t.guard, this.scopeOf(rec, eff))) blocked = t.guardMsg ?? "前置条件未满足";
      return { action: t.action, label: t.label, to: targetState(def, t, rec.state), reason: !!t.reason, sensitive: !!t.sensitive, confirm: t.confirm ?? null, tone: t.tone ?? "default", allowed: !blocked, blocked_reason: blocked || null };
    });
    const editable = access.ok && can(eff, `${def.key}:update`).allowed && stateEditable(def, rec.state)
      ? def.fields.filter((f) => !f.system && !f.formula && fieldAccess(eff, def, f) === "write").map((f) => f.key)
      : def.fields.filter((f) => f.editableIn?.includes(rec.state) && fieldAccess(eff, def, f) === "write").map((f) => f.key);
    const instance = rec.workflow_instance_id ? this.db.wf.instances.find((i) => i.id === rec.workflow_instance_id) : this.db.wf.instances.filter((i) => i.record_id === rec.id && !i.parent).at(-1);
    const tasks = instance ? this.db.wf.tasks.filter((t) => t.instance_id === instance.id || this.db.wf.instances.some((c) => c.parent?.instance_id === instance.id && c.id === t.instance_id)) : [];
    out._actions = actions;
    out._editable = editable;
    out._can = { update: editable.length > 0, delete: access.ok && can(eff, `${def.key}:delete`).allowed && rec.state === (def.lifecycle?.initial ?? rec.state) && !(rec.links ?? []).some((l) => l.relation === "derived"), share: access.ok && can(eff, `${def.key}:share`).allowed, export: can(eff, `${def.key}:export`).allowed, print: can(eff, `${def.key}:print`).allowed, attach: access.ok && def.attachments !== false };
    out._workflow = instance ? { ...instance, tasks } : null;
    out._attachments = this.db.attachments.filter((a) => a.entity === def.key && a.record_id === rec.id && !a.deleted_at).length;
    return out;
  }

  get(eff: Effective, key: string, id: string) {
    const def = entityDef(key);
    this.require(eff, `${key}:read`);
    const rec = this.visible(eff, key, id);
    return this.project(eff, def, rec, true);
  }

  // ---------------------------------------------------------------- writes
  scopeOf(rec: Record<string, unknown>, eff?: Effective): Record<string, unknown> {
    return { ...rec, $user: eff ? { id: eff.ctx.user_id, dept: eff.ctx.dept_id, company: eff.ctx.company_id } : {}, $now: this.now() };
  }

  policyResource(def: EntityDef, rec: Rec): Record<string, unknown> {
    const extra: Record<string, unknown> = {};
    if (def.key === "fin.voucher") {
      const period = Object.values(this.table("fin.period")).find((p) => p.company_id === rec.company_id && p.code === String(rec.date ?? "").slice(0, 7));
      extra.period_status = period?.state ?? "missing";
    }
    return { ...rec, ...extra };
  }

  private normalizeValue(f: FieldDef, v: unknown): unknown {
    if (EMPTY(v)) return f.type === "bool" ? false : null;
    switch (f.type) {
      case "money": return dec.round(String(v), 2);
      case "qty": return dec.round(String(v), 4);
      case "rate": return dec.round(String(v), 6);
      case "percent": return Number(dec.round(String(v), 2));
      case "int": return Math.round(Number(v));
      case "number": case "rating": return Number(v);
      case "bool": return v === true || v === "true";
      default: return v;
    }
  }

  computeFormulas(def: EntityDef, rec: Rec) {
    if (def.lines && Array.isArray(rec.lines)) {
      for (const line of rec.lines) for (const f of def.lines.fields) if (f.formula) line[f.key] = this.normalizeValue(f, safeEval(f.formula, { ...line, $parent: rec }));
    }
    const formulas = Object.fromEntries(def.fields.filter((f) => f.formula).map((f) => [f.key, f.formula!]));
    for (const key of formulaOrder(formulas)) {
      const f = def.fields.find((x) => x.key === key)!;
      rec[key] = this.normalizeValue(f, safeEval(f.formula!, this.scopeOf(rec)));
    }
  }

  validate(eff: Effective, def: EntityDef, rec: Rec, changed: Set<string> | null, lenient = false) {
    const issues: Array<{ field: string; code: string; message: string }> = [];
    const scope = this.scopeOf(rec, eff);
    const check = (f: FieldDef, value: unknown, path: string, holder: Record<string, unknown>) => {
      if (f.showIf && !test(f.showIf, { ...scope, ...holder })) { delete holder[f.key]; return; }
      // System-maintained values are derived by effects/formulas, not user input.
      if (f.system) return;
      const required = (f.required || (f.requiredIf && test(f.requiredIf, { ...scope, ...holder }))) && !f.system && !f.formula;
      if (EMPTY(value)) { if (required && !lenient) issues.push({ field: path, code: "required", message: `请填写“${f.label}”` }); return; }
      const fail = (code: string, message: string) => issues.push({ field: path, code, message: `“${f.label}”${message}` });
      if (["money", "qty", "rate"].includes(f.type) && !dec.valid(value)) return fail("type", "需要有效数值");
      if (["int", "number", "percent", "rating"].includes(f.type) && !Number.isFinite(Number(value))) return fail("type", "需要数字");
      if (f.type === "int" && !Number.isInteger(Number(value))) return fail("type", "需要整数");
      if (f.min !== undefined && NUMERIC_TYPES.has(f.type) && dec.lt(String(value), String(f.min))) return fail("min", `不能小于 ${f.min}`);
      if (f.max !== undefined && NUMERIC_TYPES.has(f.type) && dec.gt(String(value), String(f.max))) return fail("max", `不能大于 ${f.max}`);
      if (f.type === "date" && (!/^\d{4}-\d{2}-\d{2}$/.test(String(value)) || Number.isNaN(Date.parse(String(value))))) return fail("type", "日期格式应为 YYYY-MM-DD");
      if (f.type === "datetime" && Number.isNaN(Date.parse(String(value)))) return fail("type", "时间格式不正确");
      if (f.type === "time" && !/^\d{2}:\d{2}$/.test(String(value))) return fail("type", "时间格式应为 HH:MM");
      if (f.type === "enum" && f.options && !f.options.some((o) => o.value === value)) return fail("option", "不是有效选项");
      if (f.type === "multi" && (!Array.isArray(value) || value.some((x) => !f.options?.some((o) => o.value === x)))) return fail("option", "包含无效选项");
      if (typeof value === "string" && value.length > (f.maxLength ?? (f.type === "textarea" ? 20000 : 500))) return fail("length", `不能超过 ${f.maxLength ?? 500} 个字符`);
      if (f.pattern && typeof value === "string" && !new RegExp(f.pattern).test(value)) return fail("pattern", f.patternMsg ?? "格式不正确");
      if (f.type === "ref" && (changed === null || changed.has(f.key) || path.startsWith("lines"))) {
        const target = this.db.tables[f.ref!]?.[String(value)];
        if (!target || target.deleted_at || target.tenant_id !== eff.ctx.tenant_id) return fail("ref", "引用的记录不存在");
        const targetDef = entityDef(f.ref!);
        if (targetDef.master && targetDef.lifecycle?.states.active && target.state !== "active") return fail("ref_inactive", `引用的${targetDef.name}“${this.titleOf(f.ref!, target.id)}”不是生效状态（${targetDef.lifecycle.states[target.state]?.label ?? target.state}）`);
        if (eff.ctx.via !== "system" && !recordAccess(eff, target, "read").ok) return fail("ref_forbidden", "引用的记录超出你的数据范围");
      }
      if (f.type === "user" && !this.org.user(String(value))) return fail("ref", "人员不存在");
      if (f.type === "user" && this.org.user(String(value))?.tenant_id !== eff.ctx.tenant_id) return fail("ref", "人员不属于本租户");
      if (f.type === "dept" && this.org.dept(String(value))?.tenant_id !== eff.ctx.tenant_id) return fail("ref", "部门不存在");
    };
    for (const f of def.fields) check(f, rec[f.key], f.key, rec);
    if (def.lines) {
      const lines = Array.isArray(rec.lines) ? rec.lines : [];
      if (!lenient && lines.length < (def.lines.min ?? 0)) issues.push({ field: "lines", code: "min_lines", message: `${def.lines.label}至少需要 ${def.lines.min} 行` });
      lines.forEach((line, i) => def.lines!.fields.forEach((f) => check(f, line[f.key], `lines[${i}].${f.key}`, line)));
    }
    for (const f of def.fields.filter((x) => x.unique && !EMPTY(rec[x.key]))) {
      const norm = normalizeText(rec[f.key]);
      const clash = Object.values(this.table(def.key)).find((r) => r.id !== rec.id && !r.deleted_at && r.tenant_id === rec.tenant_id && (def.scope === "tenant" || r.company_id === rec.company_id) && normalizeText(r[f.key]) === norm);
      if (clash) issues.push({ field: f.key, code: "unique", message: `“${f.label}”已被 ${this.titleOf(def.key, clash.id)} 使用` });
    }
    if (issues.length) throw new ApiError(422, "VALIDATION_FAILED", issues[0].message, issues);
    for (const group of def.dedupe ?? []) {
      if (group.some((k) => EMPTY(rec[k]))) continue;
      const dup = Object.values(this.table(def.key)).find((r) => r.id !== rec.id && !r.deleted_at && r.tenant_id === rec.tenant_id && group.every((k) => normalizeText(r[k]) === normalizeText(rec[k])));
      if (dup) throw new ApiError(409, "DUPLICATE", `疑似重复：与 ${this.titleOf(def.key, dup.id)} 的${group.map((k) => findField(def, k)?.label ?? k).join("+")}相同`, [], { duplicate_of: dup.id, fields: group });
    }
  }

  private writable(eff: Effective, def: EntityDef, input: Record<string, unknown>, rec: Rec, create: boolean): Set<string> {
    const changed = new Set<string>();
    for (const f of def.fields) {
      if (!(f.key in input) || f.system || f.formula) continue;
      const access = fieldAccess(eff, def, f);
      if (access !== "write") {
        if (eff.ctx.via === "system") { /* internal writes bypass field access */ } else throw new ApiError(403, "FIELD_FORBIDDEN", `无权写入字段“${f.label}”`, [{ field: f.key, code: "forbidden", message: "无写入权限" }]);
      }
      if (!create && !stateEditable(def, rec.state) && !f.editableIn?.includes(rec.state)) throw new ApiError(409, "RECORD_LOCKED", `当前状态“${def.lifecycle?.states[rec.state]?.label ?? rec.state}”下不能修改“${f.label}”，请走变更或冲销流程`);
      const value = this.normalizeValue(f, input[f.key]);
      if (JSON.stringify(rec[f.key] ?? null) !== JSON.stringify(value)) changed.add(f.key);
      rec[f.key] = value;
    }
    if (def.lines && "lines" in input) {
      if (!create && !stateEditable(def, rec.state)) throw new ApiError(409, "RECORD_LOCKED", "当前状态不能修改明细");
      const incoming = Array.isArray(input.lines) ? (input.lines as Array<Record<string, unknown>>) : [];
      const old = rec.lines ?? [];
      rec.lines = incoming.map((line, i) => {
        const out: Record<string, unknown> = {};
        for (const f of def.lines!.fields) {
          if (f.system) out[f.key] = eff.ctx.via === "system" && line[f.key] !== undefined ? this.normalizeValue(f, line[f.key]) : old[i]?.[f.key] ?? (NUMERIC_TYPES.has(f.type) ? "0" : null);
          else if (!f.formula) out[f.key] = this.normalizeValue(f, line[f.key] ?? f.default);
        }
        // Internal linkage keys (e.g. _so_line) survive edits by position.
        for (const [k, v] of Object.entries(eff.ctx.via === "system" ? line : (old[i] ?? {}))) if (k.startsWith("_")) out[k] = v;
        return out;
      });
      changed.add("lines");
    }
    return changed;
  }

  create(eff: Effective, key: string, input: Record<string, unknown>, opts: { internal?: boolean; links?: DocLink[]; owner?: string; company_id?: string; dept_id?: string; state?: string } = {}): Rec {
    return this.tx(() => {
      const def = entityDef(key);
      if (!opts.internal) this.require(eff, `${key}:create`);
      const now = this.now();
      // Shared-service users (e.g. group finance) may book for a subsidiary inside their company tree.
      const legal = typeof input.company_id === "string" && this.org.companyTree(eff.ctx.company_id).includes(input.company_id) ? input.company_id : undefined;
      const rec: Rec = {
        id: this.id(def.key.split(".")[1].slice(0, 3)), entity: def.key, tenant_id: eff.ctx.tenant_id,
        company_id: opts.company_id ?? legal ?? eff.ctx.company_id, dept_id: opts.dept_id ?? eff.ctx.dept_id, owner_id: opts.owner ?? eff.ctx.user_id,
        scope: (input.scope as Rec["scope"]) && ["private", "department", "company"].includes(String(input.scope)) ? (input.scope as Rec["scope"]) : def.scope,
        state: opts.state ?? def.lifecycle?.initial ?? "active", version: 1, created_at: now, created_by: eff.ctx.user_id, updated_at: now, updated_by: eff.ctx.user_id, links: opts.links ?? [], shares: [],
      };
      for (const f of def.fields) {
        if (f.default !== undefined) rec[f.key] = this.normalizeValue(f, f.default);
        if (f.defaultExpr) rec[f.key] = this.normalizeValue(f, safeEval(f.defaultExpr, this.scopeOf(rec, eff)));
        if (NUMERIC_TYPES.has(f.type) && f.system && rec[f.key] === undefined) rec[f.key] = f.type === "int" ? 0 : "0";
      }
      const changed = this.writable(eff, def, input, rec, true);
      this.applyExt(eff, def, rec, input, true);
      if (opts.internal) for (const f of def.fields) if (f.system && f.key in input) rec[f.key] = this.normalizeValue(f, input[f.key]);
      this.computeFormulas(def, rec);
      // System-derived drafts may be incomplete; full validation runs again on submit.
      this.validate(eff, def, rec, null, !!opts.internal);
      if (def.key === "shop.order" && !opts.internal) this.checkStorefrontOrder(rec);
      if (def.codeField && def.numbering && EMPTY(rec[def.codeField])) rec[def.codeField] = this.allocateCode(def, rec);
      this.table(key)[rec.id] = rec;
      for (const link of opts.links ?? []) this.link(link.entity, link.id, { entity: key, id: rec.id, code: String(rec.code ?? rec.id), relation: link.relation === "source" ? "derived" : "related" });
      this.audit(eff, { action: `${key}:create`, outcome: "success", entity: key, record_id: rec.id, changes: Object.fromEntries([...changed].map((k) => [k, { from: null, to: rec[k] }])) });
      this.emit(rec.tenant_id, `${key}.created`, key, rec.id, { version: 1 });
      return rec;
    });
  }

  /** Published no-code attribute set for an entity (latest published version). */
  extDesign(entity: string): { version: number; fields: ExtField[] } | null {
    const d = this.db.designs.find((x) => x.kind === "form" && x.entity === entity && x.history.length);
    if (!d) return null;
    const last = d.history.at(-1)!;
    return { version: last.version, fields: (last.content.fields as ExtField[]) ?? [] };
  }

  /** Validate and store dynamic attributes (rec.ext) against the published design. */
  applyExt(eff: Effective, def: EntityDef, rec: Rec, input: Record<string, unknown>, create: boolean): boolean {
    const design = this.extDesign(def.key);
    if (!design || (!create && !("ext" in input))) return false;
    if (!create && !stateEditable(def, rec.state)) throw new ApiError(409, "RECORD_LOCKED", "当前状态不能修改扩展属性");
    const incoming = (input.ext ?? {}) as Record<string, unknown>;
    const ext: Record<string, unknown> = { ...((rec.ext as Record<string, unknown>) ?? {}) };
    const roleIds = eff.roles.map((r) => r.role.id);
    for (const f of design.fields) {
      if (f.formula || !(f.key in incoming)) { if (create && ext[f.key] === undefined && f.default !== undefined) ext[f.key] = f.default; continue; }
      if (f.writeRoles?.length && eff.ctx.via !== "system" && !f.writeRoles.some((r) => roleIds.includes(r))) throw new ApiError(403, "FIELD_FORBIDDEN", `无权写入扩展字段“${f.label}”`);
      ext[f.key] = incoming[f.key] === "" ? null : incoming[f.key];
    }
    const scope = { ...this.scopeOf(rec, eff), ...ext };
    const formulas = Object.fromEntries(design.fields.filter((f) => f.formula).map((f) => [f.key, f.formula!]));
    for (const key of formulaOrder(formulas)) { ext[key] = safeEval(formulas[key], { ...scope, ...ext }); }
    const issues: Array<{ field: string; code: string; message: string }> = [];
    for (const f of design.fields) {
      const s = { ...scope, ...ext };
      if (f.showIf && !test(f.showIf, s)) { delete ext[f.key]; continue; }
      const v = ext[f.key];
      const required = f.required || (f.requiredIf && test(f.requiredIf, s));
      if (EMPTY(v)) { if (required && !f.formula) issues.push({ field: `ext.${f.key}`, code: "required", message: `请填写“${f.label}”` }); continue; }
      if (f.type === "number" && !Number.isFinite(Number(v))) issues.push({ field: `ext.${f.key}`, code: "type", message: `“${f.label}”需要数字` });
      if (f.type === "number" && f.min !== undefined && Number(v) < Number(f.min)) issues.push({ field: `ext.${f.key}`, code: "min", message: `“${f.label}”不能小于 ${f.min}` });
      if (f.type === "number" && f.max !== undefined && Number(v) > Number(f.max)) issues.push({ field: `ext.${f.key}`, code: "max", message: `“${f.label}”不能大于 ${f.max}` });
      if (f.type === "enum" && f.options && !f.options.some((o) => o.value === v)) issues.push({ field: `ext.${f.key}`, code: "option", message: `“${f.label}”不是有效选项` });
      if (f.pattern && typeof v === "string" && !new RegExp(f.pattern).test(v)) issues.push({ field: `ext.${f.key}`, code: "pattern", message: `“${f.label}”格式不正确` });
    }
    if (issues.length) throw new ApiError(422, "VALIDATION_FAILED", issues[0].message, issues);
    const changed = JSON.stringify(rec.ext ?? {}) !== JSON.stringify(ext);
    rec.ext = ext;
    rec.ext_version = design.version;
    return changed;
  }

  allocateCode(def: EntityDef, rec: Rec): string {
    const rule = this.db.numbering.find((r) => r.key === def.numbering && r.status === "published");
    if (!rule) throw new ApiError(500, "NUMBERING_MISSING", `编码规则 ${def.numbering} 未发布`);
    const company = this.org.company(rec.company_id);
    const dept = this.org.dept(rec.dept_id);
    const codes = new Set(Object.values(this.table(def.key)).map((r) => String(r[def.codeField!] ?? "")));
    return allocate(rule, { date: this.today(), companyCode: company?.code ?? "X", deptCode: dept?.code ?? "X", record: rec }, {
      next: (key, start, step) => (this.db.counters[key] = (this.db.counters[key] ?? start - step) + step),
      exists: (code) => codes.has(code),
    });
  }

  link(entity: string, id: string, link: DocLink) {
    const rec = this.db.tables[entity]?.[id];
    if (!rec) return;
    rec.links = [...(rec.links ?? []).filter((l) => !(l.entity === link.entity && l.id === link.id)), link];
  }

  update(eff: Effective, key: string, id: string, input: Record<string, unknown>, version: number) {
    return this.tx(() => {
      const def = entityDef(key);
      this.require(eff, `${key}:update`);
      const rec = this.visible(eff, key, id, "update");
      if (rec.version !== version) throw new ApiError(409, "VERSION_CONFLICT", `记录已被${this.org.userName(rec.updated_by)}在 ${new Date(rec.updated_at).toLocaleString("zh-CN")} 修改，请刷新后合并你的修改`, [], { current_version: rec.version, updated_by: rec.updated_by, updated_at: rec.updated_at }, false);
      const before = structuredClone(rec);
      const changed = this.writable(eff, def, input, rec, false);
      if (this.applyExt(eff, def, rec, input, false)) changed.add("ext");
      if (!changed.size) return this.project(eff, def, rec);
      this.computeFormulas(def, rec);
      this.validate(eff, def, rec, changed);
      rec.version += 1;
      rec.updated_at = this.now();
      rec.updated_by = eff.ctx.user_id;
      this.audit(eff, { action: `${key}:update`, outcome: "success", entity: key, record_id: id, changes: Object.fromEntries([...changed].map((k) => [k, { from: before[k], to: rec[k] }])) });
      this.emit(rec.tenant_id, `${key}.updated`, key, id, { version: rec.version, fields: [...changed] });
      return this.project(eff, def, rec);
    });
  }

  remove(eff: Effective, key: string, id: string, version: number) {
    return this.tx(() => {
      const def = entityDef(key);
      this.require(eff, `${key}:delete`);
      const rec = this.visible(eff, key, id, "update");
      if (rec.version !== version) throw new ApiError(409, "VERSION_CONFLICT", "记录已被他人修改，请刷新后重试", [], { current_version: rec.version });
      if (def.lifecycle && rec.state !== def.lifecycle.initial) throw new ApiError(409, "DELETE_NOT_ALLOWED", "只有草稿可以删除；已提交或已生效的单据请使用作废，以保留审计轨迹");
      if ((rec.links ?? []).some((l) => l.relation === "derived")) throw new ApiError(409, "HAS_DOWNSTREAM", "已有下游单据引用，不能删除");
      const referenced = this.referencedBy(key, id);
      if (referenced) throw new ApiError(409, "REFERENCED", `已被 ${referenced} 引用，不能删除；主数据请改为停用`);
      rec.deleted_at = this.now();
      rec.version += 1;
      this.audit(eff, { action: `${key}:delete`, outcome: "success", entity: key, record_id: id });
      this.emit(rec.tenant_id, `${key}.deleted`, key, id, { version: rec.version });
      return { id, deleted: true };
    });
  }

  referencedBy(key: string, id: string): string | null {
    for (const def of ENTITY_LIST()) {
      const refs = def.fields.filter((f) => f.type === "ref" && f.ref === key).map((f) => f.key);
      const lineRefs = def.lines?.fields.filter((f) => f.type === "ref" && f.ref === key).map((f) => f.key) ?? [];
      if (!refs.length && !lineRefs.length) continue;
      for (const r of Object.values(this.db.tables[def.key] ?? {})) {
        if (r.deleted_at) continue;
        if (refs.some((k) => r[k] === id) || (r.lines ?? []).some((l) => lineRefs.some((k) => l[k] === id))) return `${def.name} ${this.titleOf(def.key, r.id)}`;
      }
    }
    return null;
  }

  act(eff: Effective, key: string, id: string, action: string, body: { version?: number; reason?: string; payload?: Record<string, unknown> }) {
    return this.tx(() => {
      const def = entityDef(key);
      if (!def.lifecycle) throw new ApiError(400, "NO_LIFECYCLE", `${def.name}没有生命周期动作`);
      const rec = this.visible(eff, key, id, "read");
      const transition = def.lifecycle.transitions.find((t) => t.action === action && t.from.includes(rec.state));
      if (!transition) {
        const allowed = transitionsFrom(def, rec.state).filter((t) => !t.internal).map((t) => t.label);
        throw new ApiError(409, "INVALID_TRANSITION", `“${def.lifecycle.states[rec.state]?.label ?? rec.state}”状态下不能执行“${action}”${allowed.length ? `，可执行：${allowed.join("、")}` : ""}`, [], { state: rec.state, allowed });
      }
      if (transition.internal) throw new ApiError(409, "USE_WORKFLOW_TASK", "审批结果只能通过审批任务提交");
      // Hand-off commands carry their own permission (e.g. erp.delivery:create on a sales order) and
      // may be run by downstream participants; every other transition needs write access to the record.
      if (!transition.permission) this.visible(eff, key, id, "update");
      if (body.version !== undefined && rec.version !== body.version) throw new ApiError(409, "VERSION_CONFLICT", "单据已被他人更新，请刷新后再操作", [], { current_version: rec.version });
      const decision = this.require(eff, permissionFor(def, transition), this.policyResource(def, rec));
      return this.applyTransition(eff, def, rec, transition, body.reason ?? "", body.payload ?? {}, false, decision.on_behalf_of ?? null);
    });
  }

  applyTransition(eff: Effective, def: EntityDef, rec: Rec, transition: TransitionDef, reason: string, payload: Record<string, unknown>, internal: boolean, onBehalfOf: string | null = null) {
    if (transition.reason && !reason.trim()) throw new ApiError(422, "REASON_REQUIRED", `“${transition.label}”需要填写原因`, [{ field: "reason", code: "required", message: "请填写原因" }]);
    if (!internal && transition.sod === "creator" && rec.created_by === eff.ctx.user_id) throw new ApiError(403, "SOD_VIOLATION", "职责分离：制单人不能执行此操作");
    if (transition.sod === "submitter" && rec.submitted_by === eff.ctx.user_id) throw new ApiError(403, "SOD_VIOLATION", "职责分离：提交人不能审批本人提交的单据");
    if (transition.guard && !test(transition.guard, this.scopeOf(rec, eff))) throw new ApiError(409, "GUARD_FAILED", transition.guardMsg ?? "前置条件未满足");
    const from = rec.state;
    const to = targetState(def, transition, from);
    const result: Record<string, unknown> = {};
    if (transition.action === "submit") this.validate(eff, def, rec, null);
    if (transition.action === "withdraw" && rec.workflow_instance_id) {
      this.wf.cancel(String(rec.workflow_instance_id), eff.ctx.user_id, reason || "发起人撤回");
      rec.workflow_instance_id = null;
    }
    if (transition.effect) {
      const effect = this.effects[transition.effect];
      if (!effect) throw new ApiError(501, "EFFECT_NOT_IMPLEMENTED", `业务动作 ${transition.effect} 尚未实现`);
      effect({ p: this, ctx: eff.ctx, eff, def, rec, transition, reason, payload, result });
    }
    // Commands (to === "") keep whatever state their effect derived (e.g. fully ordered → completed).
    if (transition.to !== "") rec.state = to;
    rec.version += 1;
    rec.updated_at = this.now();
    rec.updated_by = eff.ctx.user_id;
    if (transition.workflow) {
      rec.submitted_by = eff.ctx.user_id;
      const instance = this.wf.start(transition.workflow, def.key, rec, eff.ctx.user_id);
      rec.workflow_instance_id = instance.state === "running" ? instance.id : null;
      result.workflow_instance_id = instance.id;
      if (instance.state === "error") throw new ApiError(409, "WORKFLOW_ERROR", instance.error ?? "流程启动失败");
    }
    this.computeFormulas(def, rec);
    this.audit(eff, { action: `${def.key}:${transition.action}`, outcome: "success", entity: def.key, record_id: rec.id, on_behalf_of: onBehalfOf, changes: { state: { from, to: rec.state } }, detail: reason || transition.label });
    this.emit(rec.tenant_id, `${def.key}.${transition.action}`, def.key, rec.id, { version: rec.version, from, to: rec.state });
    return { record: this.project(eff, def, rec), result };
  }

  /** Approve/reject a workflow task as the assignee (or delegate). */
  decide(eff: Effective, taskId: string, decision: "approve" | "reject", comment: string) {
    return this.tx(() => {
      const task = this.db.wf.tasks.find((t) => t.id === taskId);
      if (!task || task.tenant_id !== eff.ctx.tenant_id) throw new ApiError(404, "NOT_FOUND", "审批任务不存在");
      if (task.assignee_id !== eff.ctx.user_id) throw new ApiError(403, "NOT_ASSIGNEE", "该任务不是分配给你的");
      const rec = this.rec(task.entity, task.record_id);
      const def = entityDef(task.entity);
      if (decision === "approve") {
        const policy = evaluatePolicies(eff, `${def.key}:approve`, this.policyResource(def, rec), [...POLICIES, ...this.db.policies]);
        if (policy) throw new ApiError(403, "POLICY_DENIED", policy.message, [], { policy: policy.id });
      }
      this.wf.decide(taskId, eff.ctx.user_id, decision, comment);
      this.audit(eff, { action: `${def.key}:workflow_${decision}`, outcome: "success", entity: def.key, record_id: rec.id, on_behalf_of: task.on_behalf_of, detail: comment });
      return { task: this.db.wf.tasks.find((t) => t.id === taskId), record: this.project(eff, def, rec) };
    });
  }

  share(eff: Effective, key: string, id: string, grant: Pick<ShareGrant, "to" | "access" | "reason" | "expires_at">) {
    return this.tx(() => {
      this.require(eff, `${key}:share`);
      const rec = this.visible(eff, key, id, "update");
      if (!grant.reason?.trim()) throw new ApiError(422, "REASON_REQUIRED", "共享需要填写业务原因");
      if (grant.to.type === "company" && !this.org.company(grant.to.id)) throw new ApiError(422, "VALIDATION_FAILED", "目标公司不存在");
      const share: ShareGrant = { id: this.id("sh"), to: grant.to, access: grant.access, reason: grant.reason, granted_by: eff.ctx.user_id, granted_at: this.now(), expires_at: grant.expires_at ?? null, revoked_at: null };
      rec.shares = [...(rec.shares ?? []), share];
      rec.version += 1;
      this.audit(eff, { action: `${key}:share`, outcome: "success", entity: key, record_id: id, detail: `共享给 ${grant.to.type}:${grant.to.id}（${grant.access}）：${grant.reason}` });
      return share;
    });
  }

  revokeShare(eff: Effective, key: string, id: string, shareId: string) {
    return this.tx(() => {
      const rec = this.visible(eff, key, id, "update");
      const share = (rec.shares ?? []).find((s) => s.id === shareId);
      if (!share) throw new ApiError(404, "NOT_FOUND", "共享记录不存在");
      share.revoked_at = this.now();
      rec.version += 1;
      this.audit(eff, { action: `${key}:share_revoke`, outcome: "success", entity: key, record_id: id, detail: shareId });
      return share;
    });
  }

  history(eff: Effective, key: string, id: string) {
    this.visible(eff, key, id);
    return this.db.audit.filter((a) => a.entity === key && a.record_id === id).slice().reverse();
  }

  /** Permission-aware export: masked fields stay masked, hidden fields are omitted, export is logged. */
  exportRows(eff: Effective, key: string, q: ListQuery, format = "csv") {
    const def = entityDef(key);
    this.require(eff, `${key}:export`);
    const page = this.list(eff, key, { ...q, offset: 0, limit: 200 });
    const fields = def.fields.filter((f) => fieldAccess(eff, def, f) !== "none");
    const masked = fields.filter((f) => fieldAccess(eff, def, f) === "mask").map((f) => f.key);
    const header = ["编号/标题", "状态", ...fields.map((f) => f.label)];
    const rows = page.items.map((r) => [String(r._title ?? r.id), def.lifecycle?.states[r.state]?.label ?? r.state, ...fields.map((f) => cell(f, r[f.key], (r._titles as Record<string, string>)?.[f.key]))]);
    this.tx(() => {
      this.db.exports.push({ id: this.id("ex"), tenant_id: eff.ctx.tenant_id, user_id: eff.ctx.user_id, entity: key, rows: rows.length, fields: fields.map((f) => f.key), masked, at: this.now(), format, filters: JSON.stringify(q), via: eff.ctx.via });
      this.audit(eff, { action: `${key}:export`, outcome: "success", entity: key, detail: `${rows.length} 行，脱敏字段 ${masked.join(",") || "无"}` });
    });
    const csv = [header, ...rows].map((r) => r.map((c) => `"${String(c).replace(/"/g, '""')}"`).join(",")).join("\r\n");
    return { filename: `${def.name}-${this.today()}.csv`, content: `﻿${csv}`, rows: rows.length, masked, truncated: page.total > rows.length };
  }

  /** Import: validate every row first (preview), then commit valid rows atomically. */
  importRows(eff: Effective, key: string, rows: Array<Record<string, unknown>>, mode: "preview" | "commit", onDuplicate: "skip" | "error" = "skip") {
    const def = entityDef(key);
    this.require(eff, `${key}:import`);
    this.require(eff, `${key}:create`);
    const results: Array<{ row: number; status: "ok" | "error" | "duplicate"; message?: string; id?: string }> = [];
    const attempt = () => {
      rows.forEach((row, i) => {
        try {
          const created = this.create(eff, key, row);
          results.push({ row: i + 1, status: "ok", id: created.id });
        } catch (error) {
          const e = this.normalize(error);
          results.push({ row: i + 1, status: e.code === "DUPLICATE" || e.fields.some((f) => f.code === "unique") ? "duplicate" : "error", message: e.message });
        }
      });
      const blocking = results.filter((r) => r.status === "error" || (r.status === "duplicate" && onDuplicate === "error"));
      if (mode === "preview" || blocking.length) throw new ImportAbort();
    };
    try {
      this.tx(() => {
        // Inner creates join this transaction; rows that fail roll back with the whole import.
        attempt();
      });
    } catch (error) {
      if (!(error instanceof ImportAbort) && !(error instanceof ApiError && error.code === "BUSINESS_RULE" && error.message === "import-abort")) throw error;
    }
    const summary = { total: rows.length, ok: results.filter((r) => r.status === "ok").length, errors: results.filter((r) => r.status === "error").length, duplicates: results.filter((r) => r.status === "duplicate").length };
    return { mode: mode === "commit" && !summary.errors && !(onDuplicate === "error" && summary.duplicates) ? "committed" : mode === "preview" ? "preview" : "rejected", def: def.key, summary, results };
  }
}

class ImportAbort extends Error {
  constructor() { super("import-abort"); }
}

function cell(f: FieldDef, v: unknown, title?: string): string {
  if (v === null || v === undefined) return "";
  if (title) return title;
  if (f.type === "enum") return f.options?.find((o) => o.value === v)?.label ?? String(v);
  if (Array.isArray(v)) return v.join("、");
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

export function normalizeText(v: unknown): string {
  return String(v ?? "").normalize("NFKC").toLowerCase().replace(/[\s\-_.,，。()（）]/g, "").replace(/(有限责任公司|股份有限公司|有限公司)$/, "");
}

function safeEval(source: string, scope: Record<string, unknown>): unknown {
  try {
    compileCached(source);
    return evaluate(source, scope);
  } catch {
    return null;
  }
}

let ENTITY_LIST_CACHE: EntityDef[] | null = null;
import { ENTITIES } from "./registry.ts";
function ENTITY_LIST(): EntityDef[] {
  return (ENTITY_LIST_CACHE ??= ENTITIES);
}

export function canDo(p: Platform, eff: Effective, code: string, resource?: Record<string, unknown>) {
  return can(eff, code, resource);
}
