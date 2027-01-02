// Runtime assembly: engine + effects + seed + contract server + test runner.
// Test runs execute in a brand-new in-memory sandbox runtime so they can never
// touch the working data; the run record proves it by fingerprinting the
// working tables before and after.
import type { Persistence } from "./db.ts";
import { memoryPersistence } from "./db.ts";
import { BACK_EFFECTS } from "./effects-back.ts";
import { TRADE_EFFECTS } from "./effects-trade.ts";
import { Platform } from "./engine.ts";
import { emptyDb, seed } from "./seed.ts";
import type { SeedLog } from "./seed.ts";
import { ContractServer } from "./server.ts";
import type { Res } from "./server.ts";
import type { SandboxApi, Step, TestRun } from "./testing.ts";
import { runCase } from "./testing.ts";
import { fingerprint } from "./workflow.ts";

export interface Runtime { p: Platform; server: ContractServer; seedLog: SeedLog | null; persistence: Persistence }

export type UiDriver = (step: NonNullable<Step["ui"]>, user: string) => Promise<{ ok: boolean; detail: string; snapshot?: string }>;

let uiDriverFactory: (() => UiDriver) | null = null;
export function registerUiDriver(factory: () => UiDriver) {
  uiDriverFactory = factory;
}

export function createRuntime(opts: { persistence?: Persistence; clock?: () => number } = {}): Runtime {
  const persistence = opts.persistence ?? memoryPersistence();
  const clock = opts.clock ?? (() => Date.now());
  let db = persistence.load();
  const fresh = !db;
  db ??= emptyDb(new Date(clock()).toISOString());
  const p = new Platform(db, (d) => persistence.save(d), clock);
  p.effects = { ...TRADE_EFFECTS, ...BACK_EFFECTS };
  const seedLog = fresh ? seed(p) : null;
  const server = new ContractServer(p);
  const runtime: Runtime = { p, server, seedLog, persistence };
  server.runTests = (run) => { void executeRun(runtime, run); };
  return runtime;
}

export function request(server: ContractServer, user: string, method: string, pathWithQuery: string, body?: unknown, extra: { assignment?: string; device?: "desktop" | "mobile"; idempotencyKey?: string; via?: "user" | "ai" } = {}): Res {
  const [path, qs = ""] = pathWithQuery.split("?");
  const query: Record<string, string> = {};
  for (const [k, v] of new URLSearchParams(qs)) query[k] = v;
  return server.handle({ method, path, query, body, session: { user_id: user, assignment_id: extra.assignment, device: extra.device, via: extra.via }, idempotencyKey: extra.idempotencyKey });
}

export function sandboxApi(rt: Runtime): SandboxApi {
  const unwrap = (res: Res) => ({ status: res.status, body: res.body });
  let ui: UiDriver | null = null;
  return {
    async call(user, method, path, body) {
      return unwrap(request(rt.server, user, method, path, body));
    },
    async tasksFor(entity, id) {
      return rt.p.db.wf.tasks.filter((t) => t.entity === entity && t.record_id === id && t.state === "open").map((t) => ({ id: t.id, assignee_id: t.assignee_id }));
    },
    async chat(user, assistant, message) {
      const s = request(rt.server, user, "POST", "/ai/sessions", { assistant_id: assistant });
      if (s.status >= 400) throw new Error(`创建会话失败：${JSON.stringify(s.body).slice(0, 120)}`);
      const r = request(rt.server, user, "POST", `/ai/sessions/${(s.body as { id: string }).id}/messages`, { content: message });
      if (r.status >= 400) throw new Error(`对话失败：${JSON.stringify(r.body).slice(0, 120)}`);
      const m = (r.body as { assistant: { content: string; kind: string; citations: unknown[]; tool_calls: Array<{ tool: string; status: string }> } }).assistant;
      return { content: m.content, kind: m.kind, citations: m.citations, tool_calls: m.tool_calls };
    },
    async retrieve(user, kb, query) {
      const r = request(rt.server, user, "POST", "/ai/retrieve", { kb_ids: [kb], query });
      if (r.status >= 400) return [];
      return (r.body as { hits: Array<{ doc_id: string; doc_title: string; score: number }> }).hits;
    },
    ui: uiDriverFactory ? async (step) => { ui ??= uiDriverFactory!(); return ui(step, "u-admin"); } : undefined,
  };
}

const workingFingerprint = (rt: Runtime) => fingerprint(Object.fromEntries(Object.entries(rt.p.db.tables).map(([k, t]) => [k, Object.values(t).map((r) => `${r.id}:${r.version}`)])));

export async function executeRun(rt: Runtime, run: TestRun): Promise<TestRun> {
  const live = rt.p.db.tests.runs.find((r) => r.id === run.id) ?? run;
  const before = workingFingerprint(rt);
  live.status = "running";
  rt.p.persist();
  const t0 = Date.now();
  try {
    const sandbox = createRuntime({ persistence: memoryPersistence() });
    const api = sandboxApi(sandbox);
    for (const id of live.case_ids) {
      const tc = rt.p.db.tests.cases.find((c) => c.id === id);
      if (!tc) continue;
      const result = await runCase(tc, api, { timeoutMs: 60000 });
      if (result.status !== "passed" && result.diagnosis) {
        const open = rt.p.db.tests.defects.find((d) => d.case_id === tc.id && d.status !== "closed" && d.status !== "verified");
        if (open) { open.updated_at = rt.p.now(); open.run_id = live.id; open.diagnosis = result.diagnosis; result.defect_id = open.id; }
        else {
          const defect = { id: rt.p.id("bug"), tenant_id: live.tenant_id, title: `[${tc.type}] ${tc.title}：${result.diagnosis.summary}`, severity: (tc.priority === "P0" ? "S1" : tc.priority === "P1" ? "S2" : "S3") as "S1", status: "open" as const, run_id: live.id, case_id: tc.id, diagnosis: result.diagnosis, assignee: null, created_at: rt.p.now(), updated_at: rt.p.now() };
          rt.p.db.tests.defects.push(defect);
          result.defect_id = defect.id;
        }
      } else if (result.status === "passed") {
        for (const d of rt.p.db.tests.defects.filter((x) => x.case_id === tc.id && x.status === "fixed")) { d.status = "verified"; d.updated_at = rt.p.now(); }
      }
      live.results.push(result);
      rt.p.persist();
    }
    const count = (s: string) => live.results.filter((r) => r.status === s).length;
    live.summary = { total: live.results.length, passed: count("passed"), failed: count("failed"), error: count("error"), skipped: count("skipped"), ms: Date.now() - t0 };
    live.status = live.summary.failed || live.summary.error ? "failed" : "passed";
  } catch (error) {
    live.status = "error";
    live.summary.ms = Date.now() - t0;
    live.results.push({ case_id: "-", title: "运行环境", type: "api", status: "error", ms: 0, steps: [{ i: 1, kind: "note", title: "创建沙箱", status: "error", ms: 0, detail: (error as Error).message }], diagnosis: { category: "environment", summary: "沙箱创建失败", suggestion: "查看错误详情", evidence: [(error as Error).message] }, defect_id: null });
  }
  live.finished_at = rt.p.now();
  live.isolation.writes_outside_sandbox = workingFingerprint(rt) === before ? 0 : 1;
  rt.p.persist();
  return live;
}
