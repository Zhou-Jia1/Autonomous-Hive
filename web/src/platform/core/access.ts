// Access-control engine. The same evaluation runs in the contract mock for
// every request and in the UI for menus/buttons/fields; the backend must run
// an equivalent evaluation independently (UI hiding is never a control).
import { test } from "./expr.ts";
import type { Department, OrgData, Position, RoleBinding } from "./org.ts";
import { OrgIndex } from "./org.ts";
import type { FieldAccess, Policy, RoleDef } from "./roles.ts";
import { POLICIES, ROLES, SOD_RULES } from "./roles.ts";
import type { DataScope, EntityDef, FieldDef, Rec, Sensitivity, SystemKey } from "./types.ts";

export interface Ctx {
  tenant_id: string;
  user_id: string;
  company_id: string;
  dept_id: string;
  position_id: string;
  assignment_kind: string;
  device: "desktop" | "tablet" | "mobile";
  via: "user" | "ai" | "system" | "delegation" | "integration";
  now: string;
}

export interface GrantSource {
  kind: "position" | "direct" | "inherited" | "delegation";
  role_id?: string;
  label: string;
  until?: string | null;
  ref?: string;
}

export interface Effective {
  ctx: Ctx;
  dept?: Department;
  position?: Position;
  roles: Array<{ role: RoleDef; source: GrantSource }>;
  grants: Array<{ pattern: string; source: GrantSource }>;
  systems: Set<string>;
  fieldRules: FieldRule[];
  expired: RoleBinding[];
  org: OrgIndex;
}

export interface FieldRule { id: string; entity: string; field: string; role_id: string; access: FieldAccess }

export interface Decision {
  allowed: boolean;
  code: string;
  reason: string;
  sources: GrantSource[];
  /** Set when the permission only comes from a delegation (audit on_behalf_of). */
  on_behalf_of?: string | null;
  policy?: string;
}

const SCOPE_RANK: Record<DataScope, number> = { self: 0, custom: 1, department: 2, department_tree: 3, company: 4, tenant: 5 };
const SENSITIVE_DEFAULT: Record<Sensitivity, FieldAccess> = { pii: "mask", financial: "read", payroll: "none", confidential: "none", credential: "none" };
const ACCESS_RANK: Record<FieldAccess, number> = { none: 0, mask: 1, read: 2, write: 3 };

export function systemOf(entityKey: string): string {
  const prefix = entityKey.split(".")[0];
  return prefix === "lc" ? "lowcode" : prefix;
}

export function matches(pattern: string, code: string): boolean {
  const [pe, pa = "*"] = pattern.split(":");
  const [ce, ca = ""] = code.split(":");
  const entityOk = pe === "*" ? ce !== "menu" && ce !== "ai" : pe === ce || (pe.endsWith(".*") && ce.startsWith(pe.slice(0, -1)));
  if (!entityOk) return false;
  return pa === "*" || pa.split(",").includes(ca);
}

function active(from: string, to: string | null | undefined, revoked: string | null | undefined, today: string): boolean {
  return !revoked && from.slice(0, 10) <= today && (!to || to.slice(0, 10) >= today);
}

function expandRole(role: RoleDef, source: GrantSource, out: Array<{ role: RoleDef; source: GrantSource }>, seen: Set<string>) {
  if (seen.has(role.id)) return;
  seen.add(role.id);
  out.push({ role, source });
  for (const parent of role.inherits ?? []) {
    const def = ROLES.find((r) => r.id === parent);
    if (def) expandRole(def, { kind: "inherited", role_id: parent, label: `继承自 ${role.name}`, until: source.until, ref: role.id }, out, seen);
  }
}

export function resolve(orgData: OrgData, ctx: Ctx, extra: { roles?: RoleDef[]; fieldRules?: FieldRule[]; withDelegations?: boolean } = {}): Effective {
  const org = new OrgIndex(orgData);
  const catalogue = extra.roles ?? ROLES;
  const today = ctx.now.slice(0, 10);
  const roles: Array<{ role: RoleDef; source: GrantSource }> = [];
  const seen = new Set<string>();
  const dept = org.dept(ctx.dept_id);
  const position = org.position(ctx.position_id);
  const user = org.user(ctx.user_id);
  const expired: RoleBinding[] = [];
  const userActive = user && user.tenant_id === ctx.tenant_id && user.status === "active";
  const assignment = org.activeAssignments(ctx.user_id, today).find((a) => a.position_id === ctx.position_id && a.company_id === ctx.company_id);
  if (userActive && assignment && position) {
    for (const roleId of position.roles) {
      const role = catalogue.find((r) => r.id === roleId);
      if (role) expandRole(role, { kind: "position", role_id: role.id, label: `岗位：${position.name}${assignment.kind !== "primary" ? `（${KIND_LABEL[assignment.kind]}）` : ""}`, until: assignment.end, ref: assignment.id }, roles, seen);
    }
  }
  const tenantWide = new Set<string>();
  if (userActive) {
    for (const binding of orgData.bindings) {
      if (binding.user_id !== ctx.user_id || binding.tenant_id !== ctx.tenant_id) continue;
      if (binding.company_id && binding.company_id !== ctx.company_id) continue;
      if (!active(binding.valid_from, binding.valid_to, binding.revoked_at, today)) {
        if (!binding.revoked_at && binding.valid_to && binding.valid_to < today) expired.push(binding);
        continue;
      }
      const role = catalogue.find((r) => r.id === binding.role_id);
      if (!role) continue;
      if (!binding.company_id) tenantWide.add(role.id);
      expandRole(role, { kind: "direct", role_id: role.id, label: `直接授权：${role.name}${binding.reason ? `（${binding.reason}）` : ""}`, until: binding.valid_to, ref: binding.id }, roles, seen);
    }
  }
  const grants: Array<{ pattern: string; source: GrantSource }> = [];
  for (const { role, source } of roles) for (const pattern of role.perms) grants.push({ pattern, source: { ...source, role_id: role.id } });
  // Delegations: only permissions the delegator really holds in this company, never re-delegated.
  if (userActive && extra.withDelegations !== false) {
    for (const delegation of orgData.delegations) {
      if (delegation.to_user_id !== ctx.user_id || delegation.tenant_id !== ctx.tenant_id) continue;
      if (delegation.company_id && delegation.company_id !== ctx.company_id) continue;
      if (!active(delegation.start, delegation.end, delegation.revoked_at, today)) continue;
      const delegator = delegatorContext(orgData, delegation.from_user_id, ctx);
      if (!delegator) continue;
      const fromEff = resolve(orgData, delegator, { ...extra, withDelegations: false });
      for (const code of delegation.permissions) {
        const fromRoles = fromEff.roles.filter(({ role }) => role.delegable !== false && role.perms.some((p) => matches(p, code)));
        if (!fromRoles.length) continue;
        grants.push({ pattern: code, source: { kind: "delegation", label: `${org.userName(delegation.from_user_id)} 委托（${delegation.reason}）`, until: delegation.end, ref: delegation.id } });
      }
    }
  }
  // Department system access is a ceiling; tenant-wide direct roles extend it.
  const roleSystems = new Set<string>(roles.flatMap(({ role }) => role.systems));
  const systems = new Set<string>();
  for (const s of roleSystems) if (dept?.systems.includes(s as SystemKey)) systems.add(s);
  for (const { role } of roles) if (tenantWide.has(role.id)) role.systems.forEach((s) => systems.add(s));
  for (const g of grants) if (g.source.kind === "delegation") systems.add(systemOf(g.pattern.split(":")[0]));
  return { ctx, dept, position, roles, grants, systems, fieldRules: extra.fieldRules ?? [], expired, org };
}

const KIND_LABEL: Record<string, string> = { primary: "主岗", concurrent: "兼岗", temporary: "借调", acting: "代理" };
export { KIND_LABEL };

function delegatorContext(orgData: OrgData, userId: string, ctx: Ctx): Ctx | null {
  const org = new OrgIndex(orgData);
  const assignment = org.activeAssignments(userId, ctx.now.slice(0, 10)).find((a) => a.company_id === ctx.company_id) ?? org.activeAssignments(userId, ctx.now.slice(0, 10))[0];
  if (!assignment) return null;
  return { ...ctx, user_id: userId, company_id: assignment.company_id, dept_id: assignment.dept_id, position_id: assignment.position_id, assignment_kind: assignment.kind };
}

/** Permission check including system ceiling and contextual policies. */
export function can(eff: Effective, code: string, resource?: Record<string, unknown>): Decision {
  const [entityPart] = code.split(":");
  if (eff.ctx.tenant_id !== eff.org.user(eff.ctx.user_id)?.tenant_id) return deny(code, "当前身份不属于该租户");
  if (entityPart !== "menu" && entityPart !== "ai" && entityPart.includes(".")) {
    const system = systemOf(entityPart);
    if (!eff.systems.has(system)) return deny(code, `当前部门（${eff.dept?.name ?? "—"}）未开通“${system}”系统访问`);
  }
  if (entityPart === "menu") {
    const system = code.split(":")[1];
    if (!eff.systems.has(system)) return deny(code, `当前部门未开通该系统`);
  }
  const hits = eff.grants.filter((g) => matches(g.pattern, code));
  if (!hits.length) return deny(code, `缺少权限 ${code}`);
  const policy = evaluatePolicies(eff, code, resource);
  if (policy) return { allowed: false, code, reason: policy.message, sources: hits.map((h) => h.source), policy: policy.id };
  const direct = hits.filter((h) => h.source.kind !== "delegation");
  const delegated = hits.find((h) => h.source.kind === "delegation");
  const delegation = !direct.length && delegated ? eff.org.data.delegations.find((d) => d.id === delegated.source.ref) : undefined;
  return { allowed: true, code, reason: "已授权", sources: hits.map((h) => h.source), on_behalf_of: delegation?.from_user_id ?? null };
}

function deny(code: string, reason: string): Decision {
  return { allowed: false, code, reason, sources: [] };
}

export function evaluatePolicies(eff: Effective, code: string, resource?: Record<string, unknown>, policies: Policy[] = POLICIES): Policy | null {
  const subject = { id: eff.ctx.user_id, dept_code: eff.dept?.code ?? "", company_id: eff.ctx.company_id, position_id: eff.ctx.position_id, assignment_kind: eff.ctx.assignment_kind, roles: eff.roles.map((r) => r.role.id) };
  const env = { device: eff.ctx.device, via: eff.ctx.via, now: eff.ctx.now };
  for (const policy of policies) {
    if (!policy.enabled || !policy.applies.some((p) => matches(p, code))) continue;
    // Policy conditions fail closed: an unparseable condition counts as matched.
    let failed = false;
    const matched = test(policy.when, { subject, resource: resource ?? {}, env }, () => { failed = true; });
    if (!matched && !failed) continue;
    if (policy.effect === "deny") return policy;
    if (policy.effect === "require" && policy.require && !eff.grants.some((g) => matches(g.pattern, policy.require!))) return policy;
  }
  return null;
}

/** Widest data scope granted for an action on an entity. */
export function dataScope(eff: Effective, entityKey: string, action = "read"): DataScope | null {
  let best: DataScope | null = null;
  for (const { role } of eff.roles) {
    if (!role.perms.some((p) => matches(p, `${entityKey}:${action}`))) continue;
    let scope = role.scope;
    for (const [pattern, override] of Object.entries(role.scopes ?? {})) if (pattern === entityKey || (pattern.endsWith(".*") && entityKey.startsWith(pattern.slice(0, -1)))) scope = override;
    if (!best || SCOPE_RANK[scope] > SCOPE_RANK[best]) best = scope;
  }
  // Delegated permissions act within the delegate's own department reach.
  if (!best && eff.grants.some((g) => g.source.kind === "delegation" && matches(g.pattern, `${entityKey}:${action}`))) best = "company";
  return best;
}

export interface Visibility { ok: boolean; via: string; access: "read" | "comment" | "edit" | "none" }

/** Record-level isolation: tenant hard wall, then owner, scope reach, shares, participants and teams. */
export function recordAccess(eff: Effective, rec: Rec, action = "read"): Visibility {
  const ctx = eff.ctx;
  if (rec.tenant_id !== ctx.tenant_id) return { ok: false, via: "租户隔离", access: "none" };
  const today = ctx.now.slice(0, 10);
  const write = action !== "read";
  if (rec.owner_id === ctx.user_id) return { ok: true, via: "本人负责", access: "edit" };
  const share = (rec.shares ?? []).find((s) => !s.revoked_at && (!s.expires_at || s.expires_at.slice(0, 10) >= today) && shareTargets(eff, s.to));
  const scope = dataScope(eff, rec.entity, write ? "update" : "read") ?? dataScope(eff, rec.entity, action);
  if (scope && rec.scope !== "private" && inReach(eff, rec, scope)) return { ok: true, via: `数据范围：${SCOPE_LABEL[scope]}`, access: "edit" };
  if (rec.scope === "company" && eff.org.companyTree(ctx.company_id).includes(rec.company_id) && scope) return { ok: true, via: "公司公开", access: "read" };
  if (rec.scope === "tenant" && scope) return { ok: true, via: "集团公开", access: "read" };
  if (share) return { ok: !write || share.access === "edit", via: `显式共享：${share.reason}`, access: share.access };
  const participants = (rec.participants as string[] | undefined) ?? [];
  if (participants.includes(ctx.user_id)) return { ok: !write, via: "流程参与人", access: "comment" };
  const team = eff.org.teamsOf(ctx.user_id).find((t) => t.project_code && (rec.project_code === t.project_code || rec.code === t.project_code));
  if (team) return { ok: !write, via: `项目团队：${team.name}`, access: "read" };
  return { ok: false, via: scope ? `超出数据范围（${SCOPE_LABEL[scope]}）` : "无该类数据权限", access: "none" };
}

export const SCOPE_LABEL: Record<DataScope, string> = { self: "本人", department: "本部门", department_tree: "本部门及下级", company: "本公司及下属", tenant: "全集团", custom: "自定义" };

function inReach(eff: Effective, rec: Rec, scope: DataScope): boolean {
  const ctx = eff.ctx;
  switch (scope) {
    case "self": return rec.owner_id === ctx.user_id;
    case "department": return rec.dept_id === ctx.dept_id;
    case "department_tree": return eff.org.deptTree(ctx.dept_id).includes(rec.dept_id);
    case "company": return eff.org.companyTree(ctx.company_id).includes(rec.company_id);
    case "tenant": return true;
    default: return false;
  }
}

function shareTargets(eff: Effective, to: { type: string; id: string }): boolean {
  switch (to.type) {
    case "user": return to.id === eff.ctx.user_id;
    case "department": return eff.org.deptTree(to.id).includes(eff.ctx.dept_id);
    case "company": return to.id === eff.ctx.company_id;
    case "role": return eff.roles.some((r) => r.role.id === to.id);
    default: return false;
  }
}

/** Field-level access: sensitivity defaults, role grants and explicit field rules. */
export function fieldAccess(eff: Effective, entity: EntityDef, field: FieldDef): FieldAccess {
  const rules = eff.fieldRules.filter((r) => r.entity === entity.key && r.field === field.key && eff.roles.some((x) => x.role.id === r.role_id));
  if (rules.length) return rules.reduce<FieldAccess>((best, r) => (ACCESS_RANK[r.access] > ACCESS_RANK[best] ? r.access : best), "none");
  if (!field.sensitive) return "write";
  let best: FieldAccess = SENSITIVE_DEFAULT[field.sensitive];
  for (const { role } of eff.roles) {
    const access = role.fields?.[field.sensitive];
    if (access && ACCESS_RANK[access] > ACCESS_RANK[best]) best = access;
  }
  return best;
}

export function maskValue(value: unknown, field: FieldDef): unknown {
  if (value === null || value === undefined || value === "") return value;
  const text = String(value);
  if (field.type === "phone") return text.length > 7 ? `${text.slice(0, 3)}****${text.slice(-4)}` : "****";
  if (field.type === "email") { const [name, domain] = text.split("@"); return `${name.slice(0, 1)}***@${domain ?? ""}`; }
  if (field.type === "money" || field.type === "number") return "***";
  return text.length > 4 ? `${text.slice(0, 2)}${"*".repeat(Math.min(6, text.length - 4))}${text.slice(-2)}` : "****";
}

/** Apply field access to an outgoing record: hidden fields removed, masked fields masked. */
export function projectRecord(eff: Effective, entity: EntityDef, rec: Rec): Rec & { _access: Record<string, FieldAccess> } {
  const out: Rec & { _access: Record<string, FieldAccess> } = { ...rec, _access: {} };
  for (const field of entity.fields) {
    const access = fieldAccess(eff, entity, field);
    out._access[field.key] = access;
    if (access === "none") delete out[field.key];
    else if (access === "mask") out[field.key] = maskValue(rec[field.key], field);
  }
  if (entity.lines && rec.lines) {
    out.lines = rec.lines.map((line) => {
      const copy = { ...line };
      for (const field of entity.lines!.fields) {
        const access = fieldAccess(eff, entity, field);
        if (access === "none") delete copy[field.key];
        else if (access === "mask") copy[field.key] = maskValue(line[field.key], field);
      }
      return copy;
    });
  }
  return out;
}

/** Separation-of-duties check over a set of permission codes (role assignment time). */
export function sodConflicts(patterns: string[]) {
  return SOD_RULES.filter((rule) => patterns.some((p) => matches(p, rule.a)) && patterns.some((p) => matches(p, rule.b)));
}

/** Effective permission preview with provenance, for the access-control UI and audits. */
export function explain(eff: Effective, codes: string[]) {
  return codes.map((code) => {
    const decision = can(eff, code);
    return { code, allowed: decision.allowed, reason: decision.reason, sources: decision.sources, policy: decision.policy ?? null };
  });
}

/** Contexts (company/department/position) the user may switch into today. */
export function availableContexts(orgData: OrgData, userId: string, today: string) {
  const org = new OrgIndex(orgData);
  return org.activeAssignments(userId, today).map((a) => ({
    assignment_id: a.id,
    kind: a.kind,
    company_id: a.company_id,
    dept_id: a.dept_id,
    position_id: a.position_id,
    label: `${org.companyName(a.company_id)} · ${org.deptName(a.dept_id)} · ${org.position(a.position_id)?.name ?? ""}`,
    until: a.end,
  }));
}
