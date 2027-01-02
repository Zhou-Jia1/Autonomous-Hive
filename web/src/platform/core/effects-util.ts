// Shared helpers for domain effects: system-context creation of derived
// documents, audited state changes, voucher posting with period control.
import type { Effective } from "./access.ts";
import { dec } from "./decimal.ts";
import type { Dec } from "./decimal.ts";
import type { EffectArgs, Platform } from "./engine.ts";
import { ApiError } from "./engine.ts";
import { balanceCheck } from "./ledger.ts";
import type { DocLink, Rec } from "./types.ts";
import { entityDef } from "./registry.ts";

export type X = EffectArgs;

export function sys(x: { p: Platform; ctx: EffectArgs["ctx"] }, rec: { tenant_id: string; company_id: string; dept_id: string }): Effective {
  return x.p.effective(x.p.systemCtx(rec, x.ctx.user_id === "system" ? "system" : x.ctx.user_id));
}

export function source(rec: Rec): DocLink {
  return { entity: rec.entity, id: rec.id, code: String(rec.code ?? rec.id), relation: "source" };
}

export function derive(x: X, key: string, input: Record<string, unknown>, opts: { company_id?: string; dept_id?: string; owner?: string; state?: string; from?: Rec } = {}): Rec {
  const from = opts.from ?? x.rec;
  return x.p.create(sys(x, from), key, input, { internal: true, links: [source(from)], company_id: opts.company_id ?? from.company_id, dept_id: opts.dept_id ?? from.dept_id, owner: opts.owner ?? (x.ctx.user_id === "system" ? from.owner_id : x.ctx.user_id), state: opts.state });
}

/** Audited change to a record other than the one transitioning. */
export function touch(x: { p: Platform; ctx: EffectArgs["ctx"] }, rec: Rec, detail: string, changes: Record<string, unknown> = {}) {
  const diff: Record<string, { from: unknown; to: unknown }> = {};
  for (const [k, v] of Object.entries(changes)) {
    diff[k] = { from: rec[k], to: v };
    rec[k] = v;
  }
  rec.version += 1;
  rec.updated_at = x.p.now();
  rec.updated_by = x.ctx.user_id;
  const eff = sys(x, rec);
  x.p.audit(eff, { action: `${rec.entity}:system_update`, outcome: "success", entity: rec.entity, record_id: rec.id, changes: diff, detail });
  x.p.emit(rec.tenant_id, `${rec.entity}.updated`, rec.entity, rec.id, { version: rec.version, by: "effect" });
}

export function setState(x: { p: Platform; ctx: EffectArgs["ctx"] }, rec: Rec, state: string, detail: string) {
  if (rec.state === state) return;
  touch(x, rec, detail, { state });
}

export function get(x: { p: Platform }, key: string, id: unknown): Rec {
  const rec = x.p.db.tables[key]?.[String(id)];
  if (!rec) throw new ApiError(422, "REF_MISSING", `${entityDef(key).name} ${String(id)} 不存在`);
  return rec;
}

export function lines(rec: Rec): Array<Record<string, unknown>> {
  return (rec.lines ??= []);
}

export function deptByCode(x: { p: Platform }, code: string, tenant: string): string {
  const d = x.p.db.org.departments.find((x2) => x2.code === code && x2.tenant_id === tenant);
  if (!d) throw new ApiError(500, "ORG_MISSING", `部门 ${code} 未配置`);
  return d.id;
}

export function warehouseOf(x: { p: Platform }, company: string, type: string): Rec {
  const wh = Object.values(x.p.db.tables["mdm.warehouse"] ?? {}).find((w) => w.company_id === company && w.type === type && w.state === "active");
  if (!wh) throw new ApiError(422, "WAREHOUSE_MISSING", `公司未配置${type}类型的生效仓库`);
  return wh;
}

export function addDays(date: string, days: number): string {
  return new Date(Date.parse(date.slice(0, 10)) + days * 86400000).toISOString().slice(0, 10);
}

export const TERMS_DAYS: Record<string, number> = { prepaid: 0, net30: 30, net60: 60, net90: 90, milestone: 30 };

export function ensureOpen(x: { p: Platform }, company: string, date: string) {
  const code = date.slice(0, 7);
  const period = Object.values(x.p.db.tables["fin.period"] ?? {}).find((p) => p.company_id === company && p.code === code);
  if (!period) throw new ApiError(409, "PERIOD_MISSING", `会计期间 ${code} 尚未建立，无法记账`);
  if (period.state !== "open") throw new ApiError(409, "PERIOD_CLOSED", `会计期间 ${code} 已${period.state === "closed" ? "关闭" : "进入关账"}，不能记账；请重新开放期间或改用当前期间日期`);
}

export function account(x: { p: Platform }, company: string, code: string): string {
  const acc = Object.values(x.p.db.tables["fin.account"] ?? {}).find((a) => a.company_id === company && a.code === code);
  if (!acc) throw new ApiError(500, "COA_MISSING", `公司未配置科目 ${code}`);
  return acc.id;
}

export interface VLine { code: string; summary: string; debit?: Dec; credit?: Dec; customer?: string | null; supplier?: string | null; project?: string | null }

/** Post a balanced, system-generated voucher from a sub-ledger document. */
export function voucher(x: X | { p: Platform; ctx: EffectArgs["ctx"]; rec: Rec }, company: string, kind: string, ref: Rec, entries: VLine[], date?: string): Rec | null {
  const day = date ?? x.p.today();
  const usable = entries.filter((e) => !dec.isZero(e.debit ?? 0) || !dec.isZero(e.credit ?? 0));
  if (!usable.length) return null;
  ensureOpen(x, company, day);
  const vlines = usable.map((e) => ({ summary: e.summary, account: account(x, company, e.code), debit: dec.round(e.debit ?? 0, 2), credit: dec.round(e.credit ?? 0, 2), currency: "CNY", fx_rate: "1", aux_customer: e.customer ?? null, aux_supplier: e.supplier ?? null, aux_project: e.project ?? null }));
  const check = balanceCheck(vlines);
  if (!check.balanced) throw new ApiError(500, "VOUCHER_UNBALANCED", `系统凭证不平衡：${check.problems.join("；")}`);
  const fin = deptByCode(x, "FIN-GL", ref.tenant_id);
  const v = x.p.create(sys(x, ref), "fin.voucher", { date: day, type: "transfer", lines: vlines, source: kind, source_ref: String(ref.code ?? ref.id), period: day.slice(0, 7) }, { internal: true, state: "posted", company_id: company, dept_id: fin, owner: x.ctx.user_id === "system" ? ref.owner_id : x.ctx.user_id, links: [source(ref)] });
  return v;
}

/** Reverse every voucher generated from a document (red-letter, in the current open period). */
export function reverseVouchers(x: X, ref: Rec, reason: string) {
  const vouchers = Object.values(x.p.db.tables["fin.voucher"] ?? {}).filter((v) => v.state === "posted" && (v.links ?? []).some((l) => l.id === ref.id && l.relation === "source"));
  for (const v of vouchers) {
    const day = x.p.today();
    ensureOpen(x, v.company_id, day);
    const vlines = (v.lines ?? []).map((l) => ({ ...l, debit: l.credit, credit: l.debit, summary: `冲销：${String(l.summary)}` }));
    const fin = deptByCode(x, "FIN-GL", ref.tenant_id);
    const r = x.p.create(sys(x, ref), "fin.voucher", { date: day, type: "transfer", lines: vlines, source: "reversal", source_ref: String(v.code), period: day.slice(0, 7), reversal_of: v.id }, { internal: true, state: "posted", company_id: v.company_id, dept_id: fin, links: [source(ref), { entity: "fin.voucher", id: v.id, code: String(v.code), relation: "related" }] });
    touch(x, v, `被 ${String(r.code)} 冲销：${reason}`, { state: "reversed" });
  }
}

export function itemCost(x: { p: Platform }, itemId: unknown): Dec {
  return String(x.p.db.tables["mdm.item"]?.[String(itemId)]?.cost ?? "0");
}

export function lotNo(x: { p: Platform }, prefix: string): string {
  const day = x.p.today().replace(/-/g, "").slice(2);
  const key = `LOT|${prefix}|${day}`;
  x.p.db.counters[key] = (x.p.db.counters[key] ?? 0) + 1;
  return `${prefix}${day}${String(x.p.db.counters[key]).padStart(3, "0")}`;
}

export function fail(code: string, message: string, details: Record<string, unknown> = {}): never {
  throw new ApiError(409, code, message, [], details);
}
