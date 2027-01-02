import { StrictMode, useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { api, ApiRequestError } from "./api";
import type { Entity } from "./api";
import { Login } from "./pages/Login";
import "./style.css";
import "./coding.css";

const labels: Record<string, string> = {
  queued: "等待执行", starting: "准备工作区", running: "执行中", cancel_requested: "正在停止",
  passed: "验收通过", planned: "计划已生成", partial: "部分交付", failed: "执行失败",
  cancelled: "已停止", interrupted: "等待恢复",
};
const active = new Set(["queued", "starting", "running", "cancel_requested"]);

function CodingWorkbench() {
  const [user, setUser] = useState<Entity | null>(null);
  const [initializing, setInitializing] = useState(true);
  const [health, setHealth] = useState<Entity>({});
  const [sources, setSources] = useState<Entity[]>([]);
  const [runs, setRuns] = useState<Entity[]>([]);
  const [grants, setGrants] = useState<Entity[]>([]);
  const [providers, setProviders] = useState<Entity[]>([]);
  const [repositoryId, setRepositoryId] = useState("");
  const [grantId, setGrantId] = useState("");
  const [providerId, setProviderId] = useState("");
  const [goal, setGoal] = useState("");
  const [setup, setSetup] = useState("");
  const [selected, setSelected] = useState<Entity | null>(null);
  const [events, setEvents] = useState<Entity[]>([]);
  const [cursor, setCursor] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const clearSession = useCallback(() => {
    setUser(null); setHealth({}); setSources([]); setRuns([]); setGrants([]); setProviders([]);
    setSelected(null); setEvents([]); setCursor(0); setRepositoryId(""); setGrantId(""); setProviderId("");
    setGoal(""); setSetup(""); setBusy(false);
  }, []);

  const failure = useCallback((fault: unknown) => {
    if (fault instanceof ApiRequestError && fault.status === 401) clearSession();
    setError((fault as Error).message);
  }, [clearSession]);

  useEffect(() => {
    void api("/auth/me").then(setUser).catch(() => {}).finally(() => setInitializing(false));
  }, []);

  const refresh = useCallback(async () => {
    const [status, repositories, jobs, authorizations, models] = await Promise.all([
      api("/coding/status"), api("/coding/repositories"), api("/coding/runs"),
      api<Entity[]>("/grants"), api<Entity[]>("/providers"),
    ]);
    setHealth(status);
    setSources(repositories.items);
    setRuns(jobs.items);
    setGrants(authorizations.filter(item => !item.revoked && (!item.expires_at || item.expires_at * 1000 > Date.now()) &&
      item.tools?.some((tool: string) => ["coding.run", "coding.*", "*"].includes(tool))));
    setProviders(models.filter(item => item.enabled));
  }, []);

  useEffect(() => {
    if (!user) return;
    let disposed = false;
    const update = () => { void refresh().catch(fault => { if (!disposed) failure(fault); }); };
    update();
    const timer = setInterval(update, 5000);
    return () => { disposed = true; clearInterval(timer); };
  }, [user, refresh, failure]);

  useEffect(() => {
    if (!selected) return;
    let disposed = false;
    const update = async () => {
      try {
        const [job, history] = await Promise.all([
          api(`/coding/runs/${selected.id}`), api(`/coding/runs/${selected.id}/events?after=${cursor}&limit=200`),
        ]);
        if (disposed) return;
        setSelected(job);
        setEvents(previous => [...previous, ...history.items].slice(-1000));
        if (history.next_cursor !== cursor) setCursor(history.next_cursor);
      } catch (fault) {
        if (!disposed) failure(fault);
      }
    };
    void update();
    const timer = setInterval(() => { void update(); }, 2000);
    return () => { disposed = true; clearInterval(timer); };
  }, [selected?.id, cursor, failure]);

  function choose(row: Entity) {
    setSelected(row);
    setEvents([]);
    setCursor(0);
  }

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true); setError("");
    const body = new FormData(event.currentTarget);
    body.set("grant_id", grantId);
    try {
      const source = await api("/coding/repositories", { method: "POST", body });
      setRepositoryId(source.id);
      await refresh();
    } catch (fault) { failure(fault); }
    finally { setBusy(false); }
  }

  async function start(phase: "plan" | "run", plan?: Entity) {
    setBusy(true); setError("");
    try {
      const job = await api("/coding/runs", { method: "POST",
        headers: { "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({ repository_id: plan ? selected?.repository_id : repositoryId,
          goal: plan ? selected?.goal : goal, grant_id: plan ? selected?.grant_id : grantId,
          provider_id: plan ? selected?.provider_id : providerId, phase, plan: plan ?? null,
          setup_commands: setup.split("\n").map(value => value.trim()).filter(Boolean) }),
      });
      choose(job); await refresh();
    } catch (fault) { failure(fault); }
    finally { setBusy(false); }
  }

  async function control(action: "cancel" | "resume") {
    if (!selected) return;
    setBusy(true); setError("");
    try {
      const job = await api(`/coding/runs/${selected.id}/${action}`, { method: "POST",
        body: JSON.stringify({ reason: action === "cancel" ? "用户在编码工作台停止执行" : "用户在编码工作台恢复执行" }),
      });
      choose(job); await refresh();
    } catch (fault) { failure(fault); }
    finally { setBusy(false); }
  }

  async function logout() {
    try { await api("/auth/logout", { method: "POST" }); clearSession(); }
    catch (fault) { failure(fault); }
  }

  if (initializing) return <main className="coding-layout">正在连接工作空间…</main>;
  if (!user) return <Login onLogin={setUser} />;
  const canStart = !!repositoryId && !!grantId && !!providerId && !!goal.trim() && !busy;
  const result = selected?.result;
  return <main className="coding-layout">
    <header className="coding-header">
      <div><a href="/legacy/index.html">← 蜂巢工作空间</a><h1>并行编码</h1></div>
      <span role="status">{health.ready ? "Swarm 执行环境就绪" : "执行环境等待准备"}</span>
      <button onClick={() => { void logout(); }}>退出登录</button>
    </header>
    {error && <div role="alert" className="error">{error}</div>}
    <div className="coding-columns">
      <section className="coding-panel" aria-label="创建编码任务">
        <h2>创建编码任务</h2>
        <label>工具授权<select value={grantId} onChange={event => setGrantId(event.target.value)} required>
          <option value="">选择包含 coding.run 的授权</option>
          {grants.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
        {!grants.length && <p>请在蜂巢工作空间的“长期授权”中选择“蜂巢并行编码”。</p>}
        <label>模型连接<select value={providerId} onChange={event => setProviderId(event.target.value)} required>
          <option value="">选择模型连接</option>{providers.map(item => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}
        </select></label>
        <form onSubmit={upload} className="coding-upload">
          <label>上传源码 ZIP<input name="file" type="file" accept=".zip,application/zip" required /></label>
          <button disabled={busy || !grantId} type="submit">保存源码快照</button>
        </form>
        <label>源码快照<select value={repositoryId} onChange={event => setRepositoryId(event.target.value)} required>
          <option value="">选择源码快照</option>{sources.filter(item => item.status === "ready").map(item => <option key={item.id} value={item.id}>{item.name} · {item.files} 个文件</option>)}
        </select></label>
        <label>开发目标<textarea value={goal} onChange={event => setGoal(event.target.value)} rows={5} placeholder="描述要实现的功能、约束和可验证的验收条件" /></label>
        <label>依赖准备命令，可选<textarea value={setup} onChange={event => setSetup(event.target.value)} rows={2} placeholder="每行一条，例如 npm ci --ignore-scripts" /></label>
        <p>执行使用独立源码副本。交付提供候选源码 ZIP、差异补丁和实际验收记录。Token 用量沿用所选授权设置。</p>
        <div className="coding-actions"><button disabled={!canStart} onClick={() => { void start("plan"); }}>生成计划</button><button disabled={!canStart} onClick={() => { void start("run"); }}>启动编码</button></div>
      </section>
      <section className="coding-panel coding-detail" aria-label="编码任务与进度">
        <h2>编码任务</h2>
        <div className="coding-runs">{runs.map(row => <button key={row.id} aria-pressed={selected?.id === row.id} onClick={() => choose(row)}>
          <span>{row.goal}</span><small>{labels[row.status] ?? row.status}</small>
        </button>)}{!runs.length && <p>创建任务后，在这里查看执行进度与成果。</p>}</div>
        {selected && <>
          <h3>{selected.goal}</h3>
          <p role="status">{labels[selected.status] ?? selected.status} · 模型调用 {selected.model_calls} 次 · {selected.tokens_used} Token</p>
          {selected.reason && <p>{selected.reason}</p>}
          <div className="coding-actions">
            {active.has(selected.status) && <button disabled={busy} onClick={() => { void control("cancel"); }}>停止任务</button>}
            {["failed", "partial", "cancelled", "interrupted"].includes(selected.status) && <button disabled={busy} onClick={() => { void control("resume"); }}>恢复执行</button>}
            {selected.status === "planned" && result?.plan && <button disabled={busy} onClick={() => { void start("run", result.plan); }}>按此计划执行</button>}
            {result?.integrationBranch && <><a href={`/api/coding/runs/${selected.id}/files/candidate.zip`}>下载候选源码</a><a href={`/api/coding/runs/${selected.id}/files/changes.patch`}>下载差异补丁</a></>}
          </div>
          {result?.changed_files?.length > 0 && <><h3>变更文件</h3><ul>{result.changed_files.map((file: string) => <li key={file}>{file}</li>)}</ul></>}
          {result?.plan && <details><summary>查看任务计划</summary><pre>{JSON.stringify(result.plan, null, 2)}</pre></details>}
          <h3>执行记录</h3>
          <ol className="coding-events">{events.map(event => <li key={event.id}>
            <span>{event.taskId ?? "规划与集成"} · {event.type}</span>
            <details><summary>查看记录</summary>{event.payload_truncated ? <p>记录包含 {event.payload_characters} 个字符，完整记录保存在任务事件库。</p> : <pre>{JSON.stringify(event.payload, null, 2)}</pre>}</details>
          </li>)}</ol>
        </>}
      </section>
    </div>
  </main>;
}

createRoot(document.getElementById("root")!).render(<StrictMode><CodingWorkbench /></StrictMode>);
