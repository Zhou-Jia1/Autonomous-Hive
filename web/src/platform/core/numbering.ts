// Identifier/numbering rule engine. Rules are versioned designer artifacts;
// sequences are allocated atomically per (rule, scope, period) so concurrent
// creates never collide, and generated codes are re-checked for uniqueness.
import { evaluate, validateExpression } from "./expr.ts";

export type Segment =
  | { kind: "literal"; value: string }
  | { kind: "date"; format: "YYYY" | "YY" | "YYYYMM" | "YYMM" | "YYYYMMDD" | "YYMMDD" }
  | { kind: "sequence"; width: number; start?: number; step?: number; reset: "never" | "yearly" | "monthly" | "daily" }
  | { kind: "random"; length: number; charset: "digits" | "upper" | "alnum" }
  | { kind: "field"; field: string; transform?: "upper" | "first2" | "first3"; fallback?: string }
  | { kind: "company" }
  | { kind: "dept" }
  | { kind: "expr"; expression: string }
  | { kind: "checksum"; algorithm: "mod10" | "mod11" };

export interface NumberingRule {
  key: string;
  name: string;
  entity?: string;
  segments: Segment[];
  separator: string;
  /** Sequence counter scope. */
  scope: "tenant" | "company" | "dept";
  maxLength: number;
  version: number;
  status: "draft" | "published";
}

export interface NumberingContext {
  date: string; // ISO date
  companyCode: string;
  deptCode: string;
  record: Record<string, unknown>;
}

export class NumberingError extends Error {}

function period(rule: NumberingRule, date: string): string {
  const seq = rule.segments.find((s) => s.kind === "sequence") as Extract<Segment, { kind: "sequence" }> | undefined;
  if (!seq || seq.reset === "never") return "all";
  return seq.reset === "yearly" ? date.slice(0, 4) : seq.reset === "monthly" ? date.slice(0, 7) : date.slice(0, 10);
}

export function counterKey(rule: NumberingRule, ctx: NumberingContext): string {
  const scope = rule.scope === "tenant" ? "T" : rule.scope === "company" ? ctx.companyCode : `${ctx.companyCode}/${ctx.deptCode}`;
  return `${rule.key}|${scope}|${period(rule, ctx.date)}`;
}

const CHARSETS = { digits: "0123456789", upper: "ABCDEFGHJKLMNPQRSTUVWXYZ", alnum: "ABCDEFGHJKLMNPQRSTUVWXYZ23456789" };

function render(rule: NumberingRule, ctx: NumberingContext, sequence: number, rand: () => number): string {
  const parts: string[] = [];
  const d = ctx.date.replace(/-/g, "");
  for (const s of rule.segments) {
    switch (s.kind) {
      case "literal": parts.push(s.value); break;
      case "date": parts.push(({ YYYY: d.slice(0, 4), YY: d.slice(2, 4), YYYYMM: d.slice(0, 6), YYMM: d.slice(2, 6), YYYYMMDD: d.slice(0, 8), YYMMDD: d.slice(2, 8) } as const)[s.format]); break;
      case "sequence": {
        const text = String(sequence);
        if (text.length > s.width) throw new NumberingError(`流水号已超过 ${s.width} 位上限（当前 ${sequence}），请调整规则宽度或重置周期`);
        parts.push(text.padStart(s.width, "0"));
        break;
      }
      case "random": {
        const chars = CHARSETS[s.charset];
        let out = "";
        for (let i = 0; i < s.length; i++) out += chars[Math.floor(rand() * chars.length)];
        parts.push(out);
        break;
      }
      case "field": {
        const raw = ctx.record[s.field];
        let text = raw === null || raw === undefined || raw === "" ? (s.fallback ?? "") : String(raw);
        if (s.transform === "upper") text = text.toUpperCase();
        if (s.transform === "first2") text = text.slice(0, 2).toUpperCase();
        if (s.transform === "first3") text = text.slice(0, 3).toUpperCase();
        if (!text) throw new NumberingError(`编码依赖字段“${s.field}”为空`);
        parts.push(text);
        break;
      }
      case "company": parts.push(ctx.companyCode); break;
      case "dept": parts.push(ctx.deptCode); break;
      case "expr": parts.push(String(evaluate(s.expression, { ...ctx.record, $date: ctx.date }) ?? "")); break;
      case "checksum": {
        const digits = parts.join("").replace(/\D/g, "");
        parts.push(String(s.algorithm === "mod10" ? luhn(digits) : mod11(digits)));
        break;
      }
    }
  }
  const code = parts.filter((p) => p !== "").join(rule.separator);
  if (code.length > rule.maxLength) throw new NumberingError(`生成的编码长度 ${code.length} 超过上限 ${rule.maxLength}`);
  return code;
}

function luhn(digits: string): number {
  let sum = 0;
  for (let i = 0; i < digits.length; i++) {
    let n = Number(digits[digits.length - 1 - i]);
    if (i % 2 === 0) { n *= 2; if (n > 9) n -= 9; }
    sum += n;
  }
  return (10 - (sum % 10)) % 10;
}
function mod11(digits: string): number {
  let sum = 0;
  for (let i = 0; i < digits.length; i++) sum += Number(digits[digits.length - 1 - i]) * ((i % 6) + 2);
  return (11 - (sum % 11)) % 10;
}

export interface Allocator {
  next(key: string, start: number, step: number): number;
  exists(code: string): boolean;
}

/** Allocate the next code: atomic counter + uniqueness re-check with bounded retries. */
export function allocate(rule: NumberingRule, ctx: NumberingContext, allocator: Allocator, rand: () => number = Math.random): string {
  const seq = rule.segments.find((s) => s.kind === "sequence") as Extract<Segment, { kind: "sequence" }> | undefined;
  const key = counterKey(rule, ctx);
  for (let attempt = 0; attempt < 8; attempt++) {
    const n = seq ? allocator.next(key, seq.start ?? 1, seq.step ?? 1) : 0;
    const code = render(rule, ctx, n, rand);
    if (!allocator.exists(code)) return code;
  }
  throw new NumberingError("连续 8 次生成的编码均已存在，请检查规则是否缺少流水号或随机段");
}

/** Preview without consuming the sequence. */
export function preview(rule: NumberingRule, ctx: NumberingContext, current: number, count = 3, rand: () => number = Math.random): string[] {
  const seq = rule.segments.find((s) => s.kind === "sequence") as Extract<Segment, { kind: "sequence" }> | undefined;
  const out: string[] = [];
  for (let i = 0; i < count; i++) out.push(render(rule, ctx, (current || (seq?.start ?? 1) - (seq?.step ?? 1)) + (seq?.step ?? 1) * (i + 1), rand));
  return out;
}

export function validateRule(rule: NumberingRule, fields: string[] = []): string[] {
  const errors: string[] = [];
  if (!/^[A-Z][A-Z0-9_]{0,15}$/.test(rule.key)) errors.push("规则键需为大写字母开头，最多 16 位");
  if (!rule.segments.length) errors.push("至少需要一个编码段");
  const sequences = rule.segments.filter((s) => s.kind === "sequence");
  if (sequences.length > 1) errors.push("只能有一个流水号段");
  const hasUniqueness = sequences.length > 0 || rule.segments.some((s) => s.kind === "random" && s.length >= 6);
  if (!hasUniqueness) errors.push("缺少流水号或 ≥6 位随机段，无法保证唯一");
  for (const s of rule.segments) {
    if (s.kind === "sequence" && (s.width < 1 || s.width > 12)) errors.push("流水号宽度需在 1–12 之间");
    if (s.kind === "random" && (s.length < 1 || s.length > 16)) errors.push("随机码长度需在 1–16 之间");
    if (s.kind === "field" && fields.length && !fields.includes(s.field)) errors.push(`字段“${s.field}”不存在于业务对象`);
    if (s.kind === "expr") {
      const check = validateExpression(s.expression, fields.length ? fields : undefined);
      if (!check.ok) errors.push(`自定义函数：${check.error}`);
    }
    if (s.kind === "literal" && !/^[A-Za-z0-9\-_/〔〕一-龥]*$/.test(s.value)) errors.push(`固定前缀“${s.value}”只能包含字母、数字、汉字和 -_/〔〕`);
  }
  if (sequences.length && sequences[0].kind === "sequence" && sequences[0].reset !== "never" && !rule.segments.some((s) => s.kind === "date")) {
    errors.push("流水号按周期重置时必须包含日期段，否则跨周期会产生重复编码");
  }
  if (rule.maxLength < 4 || rule.maxLength > 64) errors.push("最大长度需在 4–64 之间");
  return errors;
}

/** Collision probability for random-only rules (birthday bound) at a given volume. */
export function collisionRisk(rule: NumberingRule, volume: number): number {
  const random = rule.segments.filter((s): s is Extract<Segment, { kind: "random" }> => s.kind === "random");
  if (!random.length || rule.segments.some((s) => s.kind === "sequence")) return 0;
  const space = random.reduce((acc, s) => acc * Math.pow(CHARSETS[s.charset].length, s.length), 1);
  return 1 - Math.exp((-volume * (volume - 1)) / (2 * space));
}

export const DEFAULT_RULES: NumberingRule[] = (
  [
    ["ITM", "物料编码", "mdm.item", "ITM", "never", 6, ""], ["CUS", "客户编码", "mdm.customer", "C", "never", 5, ""], ["SUP", "供应商编码", "mdm.supplier", "S", "never", 4, ""],
    ["EQ", "设备编号", "mdm.equipment", "EQ", "never", 4, ""], ["OPP", "商机编号", "crm.opportunity", "OPP", "yearly", 4, "YYYY"], ["QUO", "报价单号", "crm.quote", "QT", "monthly", 4, "YYMM"],
    ["CON", "合同编号", "crm.contract", "HT", "yearly", 4, "YYYY"], ["SO", "销售订单", "erp.sales_order", "SO", "monthly", 4, "YYMM"], ["DN", "发货单", "erp.delivery", "DN", "daily", 3, "YYMMDD"],
    ["SR", "销售退货", "erp.sales_return", "SR", "monthly", 3, "YYMM"], ["PR", "采购申请", "erp.purchase_request", "PR", "monthly", 4, "YYMM"], ["PO", "采购订单", "erp.purchase_order", "PO", "monthly", 4, "YYMM"],
    ["GR", "收货单", "erp.receipt", "GR", "daily", 3, "YYMMDD"], ["RT", "采购退货", "erp.purchase_return", "RT", "monthly", 3, "YYMM"], ["TR", "调拨单", "erp.transfer", "TR", "monthly", 3, "YYMM"],
    ["ST", "盘点单", "erp.stocktake", "ST", "monthly", 3, "YYMM"], ["BOM", "BOM", "erp.bom", "BOM", "never", 4, ""], ["RTG", "工艺路线", "erp.routing", "RTG", "never", 4, ""],
    ["SC", "委外单", "erp.subcontract", "SC", "monthly", 3, "YYMM"], ["MPS", "生产计划", "mes.plan", "MPS", "monthly", 3, "YYMM"], ["WO", "生产工单", "mes.work_order", "WO", "daily", 3, "YYMMDD"],
    ["MI", "领料单", "mes.issue", "MI", "daily", 3, "YYMMDD"], ["RPT", "报工单", "mes.report", "RP", "daily", 4, "YYMMDD"], ["QC", "检验单", "mes.inspection", "QC", "daily", 3, "YYMMDD"],
    ["NCR", "不合格单", "mes.ncr", "NCR", "yearly", 4, "YYYY"], ["EMO", "维保单", "mes.equipment_order", "EM", "monthly", 3, "YYMM"], ["V", "凭证号", "fin.voucher", "记", "monthly", 4, "YYYYMM"],
    ["ARI", "应收发票", "fin.ar_invoice", "AR", "monthly", 4, "YYMM"], ["RCV", "收款单", "fin.receipt", "RC", "monthly", 4, "YYMM"], ["API", "应付发票", "fin.ap_invoice", "AP", "monthly", 4, "YYMM"],
    ["PAY", "付款单", "fin.payment", "PY", "monthly", 4, "YYMM"], ["EXP", "报销单", "fin.expense", "BX", "monthly", 4, "YYMM"], ["FA", "资产编号", "fin.asset", "FA", "never", 5, ""],
    ["EMP", "工号", "hr.employee", "HY", "never", 4, ""], ["ONB", "入职单", "hr.onboarding", "RZ", "yearly", 3, "YYYY"], ["TRF", "调动单", "hr.transfer", "DD", "yearly", 3, "YYYY"],
    ["OFB", "离职单", "hr.offboarding", "LZ", "yearly", 3, "YYYY"], ["LV", "请假单", "hr.leave", "QJ", "monthly", 4, "YYMM"], ["PAYR", "薪资批次", "hr.payroll_run", "XZ", "yearly", 2, "YYYY"],
    ["SW", "换班单", "sched.swap", "HB", "monthly", 3, "YYMM"], ["PRJ", "项目编号", "pm.project", "PRJ", "yearly", 4, "YYYY"], ["SVC", "服务工单", "svc.ticket", "SV", "daily", 3, "YYMMDD"],
    ["REP", "维修单", "svc.repair", "WX", "monthly", 4, "YYMM"], ["MEM", "会员号", "shop.member", "M", "never", 7, ""], ["SHO", "商城订单", "shop.order", "E", "daily", 5, "YYMMDD"],
    ["RF", "退款单", "shop.refund", "RF", "monthly", 4, "YYMM"], ["DOC", "公文文号", "oa.document", "衡远发", "yearly", 3, "YYYY"], ["SEAL", "用印申请", "oa.seal_request", "YY", "monthly", 3, "YYMM"],
    ["ARC", "档号", "oa.archive", "DA", "yearly", 4, "YYYY"],
  ] as Array<[string, string, string, string, "never" | "yearly" | "monthly" | "daily", number, string]>
).map(([key, name, entity, prefix, reset, width, date]) => ({
  key, name, entity, separator: key === "DOC" ? "" : "-", scope: ["V", "EMP", "DOC"].includes(key) || reset === "never" ? (key === "V" ? "company" : "tenant") : "company",
  maxLength: 32, version: 1, status: "published",
  segments: [
    { kind: "literal", value: prefix } as Segment,
    ...(key === "DOC" ? [{ kind: "literal", value: "〔" } as Segment] : []),
    ...(date ? [{ kind: "date", format: date } as Segment] : []),
    ...(key === "DOC" ? [{ kind: "literal", value: "〕" } as Segment] : []),
    { kind: "sequence", width, start: 1, step: 1, reset } as Segment,
  ],
}));
