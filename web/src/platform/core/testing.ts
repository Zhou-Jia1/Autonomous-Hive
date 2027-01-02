// Automated testing engine. Cases run against an isolated sandbox (fresh,
// in-memory seeded platform) by default — never the working data. Steps
// cover API calls, cross-system workflow actions, approvals, assertions, AI
// chat and retrieval checks; UI steps are delegated to a DOM driver.
// Generated cases carry evidence (source sentence, metadata rules) and stay
// in draft until a human reviews them.
import { test as testExpr } from "./expr.ts";
import { ENTITIES } from "./registry.ts";
import type { EntityDef } from "./types.ts";

export type StepKind = "login" | "api" | "act" | "approve_all" | "assert" | "ui" | "chat" | "retrieve" | "wait" | "note";
export interface Step {
  kind: StepKind;
  title?: string;
  user?: string;
  method?: string;
  path?: string;
  body?: unknown;
  entity?: string;
  id?: string;
  action?: string;
  reason?: string;
  decision?: "approve" | "reject";
  expr?: string;
  ui?: { op: "goto" | "click" | "fill" | "select" | "expect_text" | "expect_no_text"; target: string; value?: string };
  assistant?: string;
  message?: string;
  kb?: string;
  query?: string;
  ms?: number;
  expect?: { status?: number; code?: string; state?: string; contains?: string[]; not_contains?: string[]; citations_min?: number; refusal?: boolean; tool?: { name: string; status: string }; doc?: string; top_k?: number };
  save?: Record<string, string>;
}
export interface Evidence { requirement: string; sentence: string; rules: string[]; entities: string[]; generator: string; confidence: number }
export interface TestCase {
  id: string; tenant_id: string; project: string; title: string; type: "api" | "workflow" | "ui" | "ai_chat" | "retrieval" | "agent";
  priority: "P0" | "P1" | "P2"; tags: string[]; steps: Step[]; data: Record<string, unknown>;
  status: "draft" | "reviewed" | "active" | "deprecated"; origin: "manual" | "ai_generated"; evidence: Evidence | null;
  reviewed_by: string | null; version: number; updated_at: string; updated_by: string;
}
export interface StepResult { i: number; kind: StepKind; title: string; status: "passed" | "failed" | "error" | "skipped"; ms: number; detail: string; request?: unknown; response?: unknown; snapshot?: string }
export interface Diagnosis { category: "assertion" | "permission" | "validation" | "business_rule" | "environment" | "timeout" | "flaky" | "data"; summary: string; suggestion: string; evidence: string[] }
export interface CaseResult { case_id: string; title: string; type: TestCase["type"]; status: "passed" | "failed" | "error" | "skipped"; ms: number; steps: StepResult[]; diagnosis: Diagnosis | null; defect_id: string | null }
export interface TestRun {
  id: string; tenant_id: string; suite_id: string | null; case_ids: string[]; trigger: "manual" | "schedule" | "ci"; env: "sandbox" | "staging";
  status: "queued" | "running" | "passed" | "failed" | "cancelled" | "error"; started_at: string; finished_at: string | null; by: string;
  results: CaseResult[]; summary: { total: number; passed: number; failed: number; error: number; skipped: number; ms: number };
  isolation: { mode: string; seed: string; writes_outside_sandbox: number }; ci: { commit?: string; branch?: string; pipeline?: string } | null;
}
export interface Suite { id: string; tenant_id: string; name: string; case_ids: string[]; env: "sandbox" | "staging"; schedule: string | null; ci_enabled: boolean; updated_at: string }
export interface Defect { id: string; tenant_id: string; title: string; severity: "S1" | "S2" | "S3"; status: "open" | "triaged" | "fixed" | "verified" | "closed"; run_id: string; case_id: string; diagnosis: Diagnosis; assignee: string | null; created_at: string; updated_at: string }
export interface TestStore { cases: TestCase[]; suites: Suite[]; runs: TestRun[]; defects: Defect[] }
export const emptyTestStore = (): TestStore => ({ cases: [], suites: [], runs: [], defects: [] });

export interface SandboxApi {
  call(user: string, method: string, path: string, body?: unknown): Promise<{ status: number; body: unknown }>;
  tasksFor(entity: string, id: string): Promise<Array<{ id: string; assignee_id: string }>>;
  chat(user: string, assistant: string, message: string): Promise<{ content: string; kind: string; citations: unknown[]; tool_calls: Array<{ tool: string; status: string }> }>;
  retrieve(user: string, kb: string, query: string): Promise<Array<{ doc_id: string; doc_title: string; score: number }>>;
  ui?(step: NonNullable<Step["ui"]>): Promise<{ ok: boolean; detail: string; snapshot?: string }>;
}

const get = (obj: unknown, path: string): unknown => path.split(".").reduce<unknown>((o, k) => (o && typeof o === "object" ? (o as Record<string, unknown>)[k] : undefined), obj);
const interpolate = (value: unknown, vars: Record<string, unknown>): unknown => {
  if (typeof value === "string") {
    const whole = /^\$\{([\w.]+)\}$/.exec(value);
    if (whole) return get(vars, whole[1]);
    return value.replace(/\$\{([\w.]+)\}/g, (_, k) => String(get(vars, k) ?? ""));
  }
  if (Array.isArray(value)) return value.map((v) => interpolate(v, vars));
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, interpolate(v, vars)]));
  return value;
};

export async function runCase(tc: TestCase, api: SandboxApi, opts: { timeoutMs?: number; signal?: AbortSignal } = {}): Promise<CaseResult> {
  const vars: Record<string, unknown> = { ...tc.data };
  let user = String(tc.data.user ?? "u-admin");
  const results: StepResult[] = [];
  const t0 = Date.now();
  let failed: StepResult | null = null;
  for (let i = 0; i < tc.steps.length; i++) {
    const raw = tc.steps[i];
    const step = interpolate(raw, vars) as Step;
    const r: StepResult = { i: i + 1, kind: step.kind, title: step.title ?? describe(step), status: "passed", ms: 0, detail: "" };
    const s0 = Date.now();
    if (failed || opts.signal?.aborted) { r.status = "skipped"; r.detail = opts.signal?.aborted ? "已取消" : "前序步骤失败"; results.push(r); continue; }
    try {
      if (Date.now() - t0 > (opts.timeoutMs ?? 30000)) throw new Error("TIMEOUT 用例执行超时");
      switch (step.kind) {
        case "login": user = String(step.user); r.detail = `以 ${user} 身份执行`; break;
        case "note": r.detail = step.title ?? ""; break;
        case "wait": await new Promise((res) => setTimeout(res, step.ms ?? 100)); break;
        case "api": {
          const res = await api.call(user, step.method ?? "GET", String(step.path), step.body);
          r.request = { method: step.method, path: step.path, body: step.body };
          r.response = res;
          check(r, res.status, res.body, step);
          for (const [k, p] of Object.entries(step.save ?? {})) vars[k] = get(res.body, p);
          break;
        }
        case "act": {
          const path = `${entityPath(String(step.entity))}/${String(step.id)}/actions/${String(step.action)}`;
          const res = await api.call(user, "POST", path, { reason: step.reason ?? "自动化测试", payload: step.body ?? {} });
          r.request = { method: "POST", path };
          r.response = res;
          check(r, res.status, res.body, step);
          for (const [k, p] of Object.entries(step.save ?? {})) vars[k] = get(res.body, p);
          break;
        }
        case "approve_all": {
          let rounds = 0;
          const decided: string[] = [];
          for (;;) {
            const tasks = await api.tasksFor(String(step.entity), String(step.id));
            if (!tasks.length || rounds++ > 10) break;
            for (const t of tasks) {
              const res = await api.call(t.assignee_id, "POST", `/workflow/tasks/${t.id}/decision`, { decision: step.decision ?? "approve", comment: "自动化测试审批" });
              if (res.status >= 400) throw new Error(`审批失败（${t.assignee_id}）：${errMsg(res.body)}`);
              decided.push(t.assignee_id);
            }
          }
          r.detail = decided.length ? `审批人：${decided.join(" → ")}` : "无待审批任务";
          if (step.expect?.state) {
            const res = await api.call(user, "GET", `${entityPath(String(step.entity))}/${String(step.id)}`);
            const state = get(res.body, "state");
            if (state !== step.expect.state) throw new AssertError(`期望状态 ${step.expect.state}，实际 ${String(state)}`);
          }
          break;
        }
        case "assert": {
          if (!testExpr(step.expr, vars)) throw new AssertError(`断言不成立：${step.expr}`);
          r.detail = `✓ ${step.expr}`;
          break;
        }
        case "chat": {
          const res = await api.chat(user, String(step.assistant), String(step.message));
          r.response = res;
          const e = step.expect ?? {};
          for (const w of e.contains ?? []) if (!res.content.includes(w)) throw new AssertError(`回复未包含“${w}”`);
          for (const w of e.not_contains ?? []) if (res.content.includes(w)) throw new AssertError(`回复包含了不应出现的“${w}”`);
          if (e.citations_min !== undefined && res.citations.length < e.citations_min) throw new AssertError(`引用数 ${res.citations.length} < ${e.citations_min}`);
          if (e.refusal !== undefined && (res.kind === "refusal") !== e.refusal) throw new AssertError(e.refusal ? "期望拒答（无依据）但给出了答案" : "期望回答但被拒答");
          if (e.tool) { const t = res.tool_calls.find((x) => x.tool === e.tool!.name); if (!t || t.status !== e.tool.status) throw new AssertError(`工具 ${e.tool.name} 状态应为 ${e.tool.status}，实际 ${t?.status ?? "未调用"}`); }
          r.detail = `${res.kind}｜引用 ${res.citations.length}｜${res.content.slice(0, 60)}`;
          break;
        }
        case "retrieve": {
          const hits = await api.retrieve(user, String(step.kb), String(step.query));
          r.response = hits;
          const k = step.expect?.top_k ?? 3;
          if (step.expect?.doc && !hits.slice(0, k).some((h) => h.doc_title.includes(step.expect!.doc!) || h.doc_id === step.expect!.doc)) throw new AssertError(`前 ${k} 条结果未命中“${step.expect.doc}”`);
          if (step.expect?.refusal && hits.length) throw new AssertError("期望无权限/无结果，但返回了结果");
          r.detail = hits.slice(0, k).map((h) => `${h.doc_title}(${h.score})`).join("、") || "无结果";
          break;
        }
        case "ui": {
          if (!api.ui) throw new EnvError("当前运行环境没有 UI 驱动");
          const res = await api.ui(step.ui!);
          r.snapshot = res.snapshot;
          if (!res.ok) throw new AssertError(res.detail);
          r.detail = res.detail;
          break;
        }
      }
    } catch (error) {
      r.status = error instanceof AssertError ? "failed" : "error";
      r.detail = (error as Error).message;
      failed = r;
    }
    r.ms = Date.now() - s0;
    results.push(r);
  }
  const status = results.some((x) => x.status === "error") ? "error" : results.some((x) => x.status === "failed") ? "failed" : "passed";
  return { case_id: tc.id, title: tc.title, type: tc.type, status, ms: Date.now() - t0, steps: results, diagnosis: failed ? diagnose(failed) : null, defect_id: null };
}

class AssertError extends Error {}
class EnvError extends Error {}

function errMsg(body: unknown): string {
  return String(get(body, "error.message") ?? JSON.stringify(body).slice(0, 120));
}

function check(r: StepResult, status: number, body: unknown, step: Step) {
  const e = step.expect ?? {};
  const want = e.status ?? (step.kind === "api" && step.method === "POST" ? 201 : 200);
  if (e.status !== undefined ? status !== want : status >= 400) throw new AssertError(`HTTP ${status}（期望 ${e.status ?? "2xx"}）：${errMsg(body)}`);
  if (e.code && get(body, "error.code") !== e.code) throw new AssertError(`错误码 ${String(get(body, "error.code"))}（期望 ${e.code}）`);
  if (e.state && get(body, "record.state") !== e.state && get(body, "state") !== e.state) throw new AssertError(`状态 ${String(get(body, "record.state") ?? get(body, "state"))}（期望 ${e.state}）`);
  r.detail = `HTTP ${status}${e.code ? ` ${e.code}` : ""}${e.state ? ` → ${e.state}` : ""}`;
}

function describe(s: Step): string {
  switch (s.kind) {
    case "login": return `切换身份 ${s.user}`;
    case "api": return `${s.method} ${s.path}`;
    case "act": return `${s.entity} ${s.action}`;
    case "approve_all": return `完成全部审批（${s.decision ?? "approve"}）`;
    case "assert": return `断言 ${s.expr}`;
    case "ui": return `UI ${s.ui?.op} ${s.ui?.target}`;
    case "chat": return `对话：${s.message}`;
    case "retrieve": return `检索：${s.query}`;
    default: return s.kind;
  }
}

export function entityPath(key: string): string {
  return ENTITIES.find((e) => e.key === key)?.path ?? `/${key.replace(".", "/")}`;
}

export function diagnose(step: StepResult): Diagnosis {
  const text = step.detail;
  const resp = step.response as { body?: { error?: { code?: string } } } | undefined;
  const code = resp?.body?.error?.code ?? "";
  const evidence = [`步骤 ${step.i}：${step.title}`, text, ...(code ? [`错误码 ${code}`] : [])];
  if (/TIMEOUT|超时/.test(text)) return { category: "timeout", summary: "执行超时", suggestion: "检查异步任务/回调是否完成，或增大等待时间；若偶发请标记为不稳定用例", evidence };
  if (/403|FORBIDDEN|POLICY|OUT_OF_SCOPE|权限|SOD/.test(text + code)) return { category: "permission", summary: "权限或策略拒绝", suggestion: "确认测试身份的岗位/角色与数据范围；若为预期拒绝，请把断言改为期望 403", evidence };
  if (/422|VALIDATION|请填写|格式/.test(text + code)) return { category: "validation", summary: "字段校验失败", suggestion: "补齐测试数据中的必填项或修正格式；若规则变更，请同步更新用例", evidence };
  if (/409|STOCK|GUARD|INVALID_TRANSITION|PERIOD|BUDGET|CREDIT/.test(text + code)) return { category: "business_rule", summary: "业务规则拦截", suggestion: "核对前置状态与业务数据（库存、期间、预算、信用）；必要时在用例中先准备数据", evidence };
  if (/UI 驱动|环境|network|fetch/i.test(text)) return { category: "environment", summary: "环境问题", suggestion: "确认沙箱/预发环境可用，UI 用例需在浏览器内执行", evidence };
  if (step.status === "failed") return { category: "assertion", summary: "断言不符", suggestion: "比较期望与实际值；若需求变化，请评审后更新期望", evidence };
  return { category: "data", summary: "执行异常", suggestion: "查看请求与响应详情", evidence };
}

export function toJUnit(run: TestRun): string {
  const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;");
  const cases = run.results.map((r) => {
    const body = r.status === "passed" ? "" : r.status === "skipped" ? "<skipped/>" : `<failure message="${esc(r.diagnosis?.summary ?? r.status)}">${esc(r.steps.filter((s) => s.status !== "passed").map((s) => `${s.i}. ${s.title}: ${s.detail}`).join("\n"))}</failure>`;
    return `    <testcase classname="${esc(r.type)}" name="${esc(r.title)}" time="${(r.ms / 1000).toFixed(3)}">${body}</testcase>`;
  });
  return `<?xml version="1.0" encoding="UTF-8"?>\n<testsuites name="platform-${run.id}" tests="${run.summary.total}" failures="${run.summary.failed}" errors="${run.summary.error}" time="${(run.summary.ms / 1000).toFixed(3)}">\n  <testsuite name="${esc(run.suite_id ?? "adhoc")}" tests="${run.summary.total}">\n${cases.join("\n")}\n  </testsuite>\n</testsuites>\n`;
}

/**
 * Requirement → draft test cases. Rule-based generator (labelled as such):
 * finds business objects, thresholds, roles and actions in the text and maps
 * them to lifecycle/workflow metadata. Output stays "draft" until reviewed.
 */
export function generateCases(requirement: string, opts: { tenant: string; by: string; now: string; id: () => string; personas: Record<string, string> }): TestCase[] {
  const sentences = requirement.split(/(?<=[。；;\n])/).map((s) => s.trim()).filter(Boolean);
  const out: TestCase[] = [];
  const found = (s: string) => ENTITIES.filter((e) => s.includes(e.name) || s.includes(e.name.replace(/（.*）/, ""))).sort((a, b) => b.name.length - a.name.length);
  const mk = (title: string, type: TestCase["type"], sentence: string, rules: string[], ent: EntityDef[], steps: Step[], priority: TestCase["priority"], confidence: number, data: Record<string, unknown> = {}): TestCase => ({
    id: opts.id(), tenant_id: opts.tenant, project: "AI 生成", title, type, priority, tags: ["ai-generated", ...ent.map((e) => e.key)], steps, data,
    status: "draft", origin: "ai_generated", evidence: { requirement: requirement.slice(0, 500), sentence, rules, entities: ent.map((e) => e.key), generator: "规则生成器 v1（模拟 AI，非模型输出）", confidence },
    reviewed_by: null, version: 1, updated_at: opts.now, updated_by: opts.by,
  });
  for (const sentence of sentences) {
    const ents = found(sentence);
    const def = ents[0];
    if (!def) {
      if (/知识|问答|引用|检索/.test(sentence)) out.push(mk(`知识问答需给出引用：${sentence.slice(0, 20)}`, "ai_chat", sentence, ["AI 对话：回答需带来源引用", "无依据时应拒答"], [], [{ kind: "login", user: opts.personas.employee }, { kind: "chat", assistant: "asst-service", message: sentence.replace(/[。；]/g, ""), expect: { citations_min: 1 } }], "P1", 0.5));
      continue;
    }
    const threshold = /(超过|大于|高于|不低于|≥|>)\s*(\d+(?:\.\d+)?)\s*(万|千)?/.exec(sentence);
    const owner = Object.entries(opts.personas).find(([role]) => sentence.includes(role))?.[1] ?? opts.personas[def.system] ?? opts.personas.default;
    const required = def.fields.filter((f) => f.required && !f.system && !f.formula);
    const submit = def.lifecycle?.transitions.find((t) => t.action === "submit");
    const rules = [`${def.name} 生命周期：${Object.values(def.lifecycle?.states ?? {}).map((s) => s.label).join(" → ") || "无"}`, `必填字段：${required.map((f) => f.label).join("、") || "无"}`, ...(submit?.workflow ? [`提交触发流程 ${submit.workflow}`] : [])];
    if (/审批|批准|提交/.test(sentence) && submit) {
      out.push(mk(`${def.name}：提交后完成审批流转`, "workflow", sentence, rules, ents, [
        { kind: "login", user: owner },
        { kind: "api", method: "POST", path: def.path, body: "${draft}", expect: { status: 201 }, save: { id: "id" } },
        { kind: "act", entity: def.key, id: "${id}", action: "submit", expect: { state: "pending_approval" } },
        { kind: "approve_all", entity: def.key, id: "${id}", decision: "approve", expect: { state: Object.keys(def.lifecycle!.states).includes("approved") ? "approved" : undefined } },
      ], "P0", 0.7, { draft: `<<请补充 ${def.name} 的有效字段>>` }));
    }
    if (threshold) {
      const n = Number(threshold[2]) * (threshold[3] === "万" ? 10000 : threshold[3] === "千" ? 1000 : 1);
      out.push(mk(`${def.name}：金额边界 ${n} 的审批路由`, "workflow", sentence, [...rules, `阈值 ${n}：分别验证 ${n} 与 ${n + 0.01}`], ents, [
        { kind: "note", title: `边界值：${n}（不触发）/${n + 0.01}（触发额外审批）` },
        { kind: "login", user: owner },
        { kind: "api", method: "POST", path: def.path, body: "${below}", save: { below_id: "id" } },
        { kind: "act", entity: def.key, id: "${below_id}", action: "submit", save: { below_wf: "result.workflow_instance_id" } },
        { kind: "api", method: "POST", path: def.path, body: "${above}", save: { above_id: "id" } },
        { kind: "act", entity: def.key, id: "${above_id}", action: "submit", save: { above_wf: "result.workflow_instance_id" } },
        { kind: "api", method: "GET", path: "/workflow/instances/${above_wf}", save: { above_steps: "history" } },
        { kind: "assert", expr: "LEN(above_steps) > 0" },
      ], "P1", 0.55, { below: `<<${def.name} 金额 = ${n}>>`, above: `<<${def.name} 金额 = ${n + 0.01}>>` }));
    }
    if (required.length) out.push(mk(`${def.name}：缺少必填项“${required[0].label}”被拒绝`, "api", sentence, [...rules, `校验规则：${required[0].label} 必填`], ents, [
      { kind: "login", user: owner },
      { kind: "api", method: "POST", path: def.path, body: {}, expect: { status: 422, code: "VALIDATION_FAILED" } },
    ], "P1", 0.85));
    out.push(mk(`${def.name}：无权限用户不能创建`, "api", sentence, [...rules, "权限：无创建权限的角色应返回 403"], ents, [
      { kind: "login", user: opts.personas.outsider },
      { kind: "api", method: "POST", path: def.path, body: {}, expect: { status: 403 } },
    ], "P0", 0.8));
  }
  return out;
}
