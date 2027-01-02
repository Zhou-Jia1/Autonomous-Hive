// Controlled expression language for formulas, visibility/required rules,
// workflow conditions and access policies. It is parsed into an AST and
// interpreted against a plain data scope: no eval/Function, no prototype
// access, a fixed function whitelist, and hard limits on size and steps.
import { dec } from "./decimal.ts";

export class ExprError extends Error {
  constructor(message: string, public position = -1) {
    super(position >= 0 ? `${message}（位置 ${position + 1}）` : message);
  }
}

type Node =
  | { t: "lit"; v: unknown }
  | { t: "ref"; path: string[] }
  | { t: "arr"; items: Node[] }
  | { t: "un"; op: string; a: Node }
  | { t: "bin"; op: string; a: Node; b: Node }
  | { t: "cond"; c: Node; a: Node; b: Node }
  | { t: "call"; name: string; args: Node[] };

interface Token { k: "num" | "str" | "id" | "op" | "eof"; v: string; p: number }

export const LIMITS = { length: 4000, nodes: 600, steps: 20000, array: 5000 };
const FORBIDDEN = new Set(["__proto__", "prototype", "constructor"]);

function tokenize(src: string): Token[] {
  if (src.length > LIMITS.length) throw new ExprError(`表达式超过 ${LIMITS.length} 个字符`);
  const out: Token[] = [];
  let i = 0;
  while (i < src.length) {
    const c = src[i];
    if (/\s/.test(c)) { i++; continue; }
    if (/[0-9]/.test(c) || (c === "." && /[0-9]/.test(src[i + 1] || ""))) {
      const m = /^\d*\.?\d+(?:[eE][+-]?\d+)?/.exec(src.slice(i))!;
      out.push({ k: "num", v: m[0], p: i }); i += m[0].length; continue;
    }
    if (c === "'" || c === '"') {
      let j = i + 1; let s = "";
      while (j < src.length && src[j] !== c) { if (src[j] === "\\" && j + 1 < src.length) { s += src[j + 1]; j += 2; } else s += src[j++]; }
      if (j >= src.length) throw new ExprError("字符串缺少结束引号", i);
      out.push({ k: "str", v: s, p: i }); i = j + 1; continue;
    }
    const id = /^[A-Za-z_$一-龥][\w$一-龥]*/.exec(src.slice(i));
    if (id) { out.push({ k: "id", v: id[0], p: i }); i += id[0].length; continue; }
    const op = /^(==|!=|>=|<=|&&|\|\||[-+*/%<>!?:(),.[\]])/.exec(src.slice(i));
    if (op) { out.push({ k: "op", v: op[0], p: i }); i += op[0].length; continue; }
    throw new ExprError(`无法识别的字符“${c}”`, i);
  }
  out.push({ k: "eof", v: "", p: src.length });
  return out;
}

const BINARY: Record<string, number> = { "||": 1, "&&": 2, "==": 3, "!=": 3, in: 3, "<": 4, "<=": 4, ">": 4, ">=": 4, "+": 5, "-": 5, "*": 6, "/": 6, "%": 6 };

export interface Compiled { source: string; ast: Node; refs: string[]; calls: string[] }

export function compile(source: string): Compiled {
  const tokens = tokenize(source);
  let pos = 0;
  let count = 0;
  const refs = new Set<string>();
  const calls = new Set<string>();
  const peek = () => tokens[pos];
  const next = () => tokens[pos++];
  const node = <T extends Node>(n: T): T => { if (++count > LIMITS.nodes) throw new ExprError("表达式过于复杂"); return n; };
  const expect = (v: string) => { const t = next(); if (t.v !== v) throw new ExprError(`此处应为“${v}”`, t.p); };

  function primary(): Node {
    const t = next();
    if (t.k === "num") return node({ t: "lit", v: Number(t.v) });
    if (t.k === "str") return node({ t: "lit", v: t.v });
    if (t.k === "op" && t.v === "(") { const e = expression(); expect(")"); return e; }
    if (t.k === "op" && t.v === "[") {
      const items: Node[] = [];
      if (peek().v !== "]") do items.push(expression()); while (peek().v === "," && next());
      expect("]");
      return node({ t: "arr", items });
    }
    if (t.k === "op" && (t.v === "!" || t.v === "-" || t.v === "+")) return node({ t: "un", op: t.v, a: unary() });
    if (t.k === "id") {
      if (t.v === "true" || t.v === "false") return node({ t: "lit", v: t.v === "true" });
      if (t.v === "null") return node({ t: "lit", v: null });
      if (peek().v === "(") {
        next();
        const name = t.v.toUpperCase();
        if (!FUNCTIONS[name]) throw new ExprError(`不允许的函数 ${t.v}`, t.p);
        calls.add(name);
        const args: Node[] = [];
        if (peek().v !== ")") do args.push(expression()); while (peek().v === "," && next());
        expect(")");
        return node({ t: "call", name, args });
      }
      const path = [t.v];
      while (peek().v === ".") { next(); const p = next(); if (p.k !== "id") throw new ExprError("属性名不正确", p.p); path.push(p.v); }
      for (const part of path) if (FORBIDDEN.has(part)) throw new ExprError(`不允许访问 ${part}`, t.p);
      refs.add(path.join("."));
      return node({ t: "ref", path });
    }
    throw new ExprError(t.k === "eof" ? "表达式不完整" : `此处不应出现“${t.v}”`, t.p);
  }
  function unary(): Node { return primary(); }
  function binary(min: number): Node {
    let left = unary();
    for (;;) {
      const t = peek();
      const op = t.k === "id" && t.v === "in" ? "in" : t.k === "op" ? t.v : "";
      const prec = BINARY[op];
      if (!prec || prec < min) return left;
      next();
      left = node({ t: "bin", op, a: left, b: binary(prec + 1) });
    }
  }
  function expression(): Node {
    const c = binary(1);
    if (peek().v === "?") { next(); const a = expression(); expect(":"); const b = expression(); return node({ t: "cond", c, a, b }); }
    return c;
  }
  const ast = expression();
  if (peek().k !== "eof") throw new ExprError(`多余的内容“${peek().v}”`, peek().p);
  return { source, ast, refs: [...refs], calls: [...calls] };
}

type Scope = Record<string, unknown>;

function resolve(scope: Scope, path: string[]): unknown {
  let value: unknown = scope;
  for (const part of path) {
    if (value === null || value === undefined) return null;
    if (Array.isArray(value)) value = value.slice(0, LIMITS.array).map((item) => (item && typeof item === "object" ? (item as Scope)[part] : null));
    else if (typeof value === "object") value = Object.prototype.hasOwnProperty.call(value, part) ? (value as Scope)[part] : null;
    else return null;
  }
  return value === undefined ? null : value;
}

const isNumeric = (v: unknown) => typeof v === "number" || (typeof v === "string" && v.trim() !== "" && dec.valid(v));
const num = (v: unknown): number => {
  if (v === null || v === undefined || v === "") return 0;
  if (typeof v === "boolean") return v ? 1 : 0;
  if (isNumeric(v)) return Number(dec.parse(v as string));
  throw new ExprError(`“${String(v)}”不是数值`);
};
const flat = (args: unknown[]): unknown[] => args.flatMap((a) => (Array.isArray(a) ? a : [a]));
const toDate = (v: unknown): Date | null => {
  if (v instanceof Date) return v;
  if (typeof v !== "string" && typeof v !== "number") return null;
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? null : d;
};
const iso = (d: Date) => d.toISOString().slice(0, 10);
const truthy = (v: unknown) => !(v === null || v === undefined || v === false || v === 0 || v === "" || (Array.isArray(v) && v.length === 0));

const FUNCTIONS: Record<string, (args: unknown[], scope: Scope) => unknown> = {
  IF: ([c, a, b]) => (truthy(c) ? a : b ?? null),
  AND: (args) => args.every(truthy),
  OR: (args) => args.some(truthy),
  NOT: ([a]) => !truthy(a),
  SUM: (args) => Number(dec.add(...flat(args).filter((v) => v !== null && v !== "").map((v) => String(num(v))))),
  SUMPRODUCT: ([a, b]) => {
    const xs = Array.isArray(a) ? a : [a];
    const ys = Array.isArray(b) ? b : [b];
    return Number(dec.add(...xs.map((x, i) => dec.mul(String(num(x)), String(num(ys[i]))))));
  },
  COUNT: (args) => flat(args).filter((v) => v !== null && v !== "").length,
  AVG: (args) => { const xs = flat(args).filter((v) => v !== null && v !== ""); return xs.length ? Number(dec.div(dec.add(...xs.map((x) => String(num(x)))), xs.length)) : 0; },
  MIN: (args) => { const xs = flat(args).filter((v) => v !== null && v !== "").map(num); return xs.length ? Math.min(...xs) : null; },
  MAX: (args) => { const xs = flat(args).filter((v) => v !== null && v !== "").map(num); return xs.length ? Math.max(...xs) : null; },
  ROUND: ([v, p]) => Number(dec.round(String(num(v)), p === undefined ? 0 : num(p))),
  ABS: ([v]) => Math.abs(num(v)),
  CEIL: ([v]) => Math.ceil(num(v)),
  FLOOR: ([v]) => Math.floor(num(v)),
  LEN: ([v]) => (Array.isArray(v) ? v.length : v === null || v === undefined ? 0 : String(v).length),
  UPPER: ([v]) => String(v ?? "").toUpperCase(),
  LOWER: ([v]) => String(v ?? "").toLowerCase(),
  TRIM: ([v]) => String(v ?? "").trim(),
  LEFT: ([v, n]) => String(v ?? "").slice(0, num(n)),
  RIGHT: ([v, n]) => { const s = String(v ?? ""); return s.slice(Math.max(0, s.length - num(n))); },
  CONCAT: (args) => flat(args).map((v) => (v === null || v === undefined ? "" : String(v))).join(""),
  CONTAINS: ([a, b]) => (Array.isArray(a) ? a.includes(b) : String(a ?? "").includes(String(b ?? ""))),
  STARTSWITH: ([a, b]) => String(a ?? "").startsWith(String(b ?? "")),
  IN: ([v, ...rest]) => flat(rest).includes(v),
  COALESCE: (args) => args.find((v) => v !== null && v !== undefined && v !== "") ?? null,
  ISBLANK: ([v]) => v === null || v === undefined || v === "" || (Array.isArray(v) && v.length === 0),
  TEXT: ([v]) => (v === null || v === undefined ? "" : String(v)),
  NUMBER: ([v]) => num(v),
  TODAY: (_args, scope) => iso(toDate((scope.$now as string) ?? null) ?? new Date()),
  NOW: (_args, scope) => (scope.$now as string) ?? new Date().toISOString(),
  DATEDIFF: ([a, b]) => { const x = toDate(a); const y = toDate(b); return x && y ? Math.round((x.getTime() - y.getTime()) / 86400000) : null; },
  ADDDAYS: ([a, n]) => { const d = toDate(a); if (!d) return null; return iso(new Date(d.getTime() + num(n) * 86400000)); },
  YEAR: ([a]) => toDate(a)?.getUTCFullYear() ?? null,
  MONTH: ([a]) => { const d = toDate(a); return d ? d.getUTCMonth() + 1 : null; },
  WEEKDAY: ([a]) => { const d = toDate(a); return d ? ((d.getUTCDay() + 6) % 7) + 1 : null; },
};

export const FUNCTION_NAMES = Object.keys(FUNCTIONS);

export function evaluate(compiled: Compiled | string, scope: Scope): unknown {
  const program = typeof compiled === "string" ? compileCached(compiled) : compiled;
  let steps = 0;
  const run = (n: Node): unknown => {
    if (++steps > LIMITS.steps) throw new ExprError("表达式执行超出步数限制");
    switch (n.t) {
      case "lit": return n.v;
      case "ref": return resolve(scope, n.path);
      case "arr": return n.items.map(run);
      case "un": {
        const a = run(n.a);
        if (n.op === "!") return !truthy(a);
        return n.op === "-" ? -num(a) : num(a);
      }
      case "cond": return truthy(run(n.c)) ? run(n.a) : run(n.b);
      case "call": return FUNCTIONS[n.name](n.name === "IF" ? lazyIf(n, run) : n.args.map(run), scope);
      case "bin": {
        if (n.op === "&&") return truthy(run(n.a)) && truthy(run(n.b));
        if (n.op === "||") return truthy(run(n.a)) || truthy(run(n.b));
        const a = run(n.a);
        const b = run(n.b);
        switch (n.op) {
          case "==": return looseEq(a, b);
          case "!=": return !looseEq(a, b);
          case "in": return Array.isArray(b) ? b.some((x) => looseEq(a, x)) : String(b ?? "").includes(String(a ?? ""));
          case "<": return compare(a, b) < 0;
          case "<=": return compare(a, b) <= 0;
          case ">": return compare(a, b) > 0;
          case ">=": return compare(a, b) >= 0;
          case "+":
            if ((typeof a === "string" && !isNumeric(a)) || (typeof b === "string" && !isNumeric(b))) return `${a ?? ""}${b ?? ""}`;
            return Number(dec.add(String(num(a)), String(num(b))));
          case "-": return Number(dec.sub(String(num(a)), String(num(b))));
          case "*": return Number(dec.mul(String(num(a)), String(num(b))));
          case "/": { const d = num(b); if (d === 0) throw new ExprError("除数不能为零"); return Number(dec.div(String(num(a)), String(d))); }
          case "%": { const d = num(b); if (d === 0) throw new ExprError("除数不能为零"); return num(a) % d; }
        }
      }
    }
    throw new ExprError("不支持的表达式");
  };
  return run(program.ast);
}

function lazyIf(n: Extract<Node, { t: "call" }>, run: (n: Node) => unknown): unknown[] {
  const c = run(n.args[0]);
  return [c, truthy(c) ? run(n.args[1]) : null, truthy(c) ? null : n.args[2] ? run(n.args[2]) : null];
}

function looseEq(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if ((a === null || a === undefined || a === "") && (b === null || b === undefined || b === "")) return true;
  if (isNumeric(a) && isNumeric(b)) return dec.eq(a as string, b as string);
  return String(a) === String(b);
}
function compare(a: unknown, b: unknown): number {
  if (isNumeric(a) && isNumeric(b)) return dec.cmp(a as string, b as string);
  return String(a ?? "").localeCompare(String(b ?? ""));
}

const cache = new Map<string, Compiled>();
export function compileCached(source: string): Compiled {
  let hit = cache.get(source);
  if (!hit) {
    hit = compile(source);
    if (cache.size > 500) cache.clear();
    cache.set(source, hit);
  }
  return hit;
}

/** Evaluate as a boolean rule; malformed rules fail closed (false) and report. */
export function test(source: string | undefined, scope: Scope, onError?: (e: Error) => void): boolean {
  if (!source) return true;
  try {
    return truthy(evaluate(source, scope));
  } catch (error) {
    onError?.(error as Error);
    return false;
  }
}

export function validateExpression(source: string, allowedRefs?: string[]): { ok: true; refs: string[] } | { ok: false; error: string } {
  try {
    const c = compile(source);
    if (allowedRefs) {
      const unknown = c.refs.filter((r) => !allowedRefs.some((a) => r === a || r.startsWith(`${a}.`)) && !r.startsWith("$"));
      if (unknown.length) return { ok: false, error: `引用了未定义的字段：${unknown.join("、")}` };
    }
    return { ok: true, refs: c.refs };
  } catch (error) {
    return { ok: false, error: (error as Error).message };
  }
}

/** Order formula fields so dependencies compute first; throws on cycles. */
export function formulaOrder(formulas: Record<string, string>): string[] {
  const deps = new Map<string, string[]>();
  for (const [key, source] of Object.entries(formulas)) deps.set(key, compileCached(source).refs.map((r) => r.split(".")[0]).filter((r) => r in formulas));
  const order: string[] = [];
  const state = new Map<string, 1 | 2>();
  const visit = (key: string, trail: string[]) => {
    if (state.get(key) === 2) return;
    if (state.get(key) === 1) throw new ExprError(`计算公式存在循环引用：${[...trail, key].join(" → ")}`);
    state.set(key, 1);
    for (const d of deps.get(key) || []) visit(d, [...trail, key]);
    state.set(key, 2);
    order.push(key);
  };
  for (const key of deps.keys()) visit(key, []);
  return order;
}
