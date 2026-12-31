import { countLabel } from './count';
import { StrictMode, useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { api, ApiRequestError } from "./api";
import type { Entity } from "./api";
import { Login } from "./pages/Login";
import "./style.css";
import "./coding.css";

const labels: Record<string, string> = {
  queued: "Waiting to run", starting: "Preparing workspace", running: "Running", cancel_requested: "Stopping",
  passed: "Verified", planned: "Plan ready", partial: "Partial delivery", failed: "Execution failed",
  cancelled: "Stopped", interrupted: "Waiting to resume",
};
const active = new Set(["queued", "starting", "running", "cancel_requested"]);

function CodingWorkbench() {
  const [sourceName, setSourceName] = useState("");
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
        body: JSON.stringify({ reason: action === "cancel" ? "Stopped from the coding workspace" : "Resumed from the coding workspace" }),
      });
      choose(job); await refresh();
    } catch (fault) { failure(fault); }
    finally { setBusy(false); }
  }

  async function logout() {
    try { await api("/auth/logout", { method: "POST" }); clearSession(); }
    catch (fault) { failure(fault); }
  }

  if (initializing) return <main className="coding-layout">Connecting to the workspace…</main>;
  if (!user) return <Login onLogin={setUser} />;
  const canStart = !!repositoryId && !!grantId && !!providerId && !!goal.trim() && !busy;
  const result = selected?.result;
  return <main className="coding-layout">
    <header className="coding-header">
      <div><a href="/legacy/index.html">← Hive workspace</a><h1>Parallel coding</h1></div>
      <span role="status">{health.ready ? "Swarm runtime ready" : "Runtime not ready"}</span>
      <button onClick={() => { void logout(); }}>Sign out</button>
    </header>
    {error && <div role="alert" className="error">{error}</div>}
    <div className="coding-columns">
      <section className="coding-panel" aria-label="New coding task">
        <h2>New coding task</h2>
        <label>Tool grant<select value={grantId} onChange={event => setGrantId(event.target.value)} required>
          <option value="">Select a grant with coding.run</option>
          {grants.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
        {!grants.length && <p>Enable parallel coding in a workspace grant.</p>}
        <label>Model connection<select value={providerId} onChange={event => setProviderId(event.target.value)} required>
          <option value="">Select a model connection</option>{providers.map(item => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}
        </select></label>
        <form onSubmit={upload} className="coding-upload">
          <label>Upload source ZIP
            <span className="upload-inline secondary">
              <span aria-hidden="true">Choose ZIP</span>
              <input name="file" aria-label="Upload source ZIP" type="file" accept=".zip,application/zip" required
                onChange={event => setSourceName(event.currentTarget.files?.[0]?.name ?? "")} />
            </span>
            <small role="status">{sourceName || "No file selected"}</small>
          </label>
          <button disabled={busy || !grantId} type="submit">Save source snapshot</button>
        </form>
        <label>Source snapshot<select value={repositoryId} onChange={event => setRepositoryId(event.target.value)} required>
          <option value="">Choose a snapshot</option>{sources.filter(item => item.status === "ready").map(item => <option key={item.id} value={item.id}>{item.name} · {countLabel(item.files, 'file')}</option>)}
        </select></label>
        <label>Development goal<textarea value={goal} onChange={event => setGoal(event.target.value)} rows={5} placeholder="Describe the feature, constraints and testable acceptance criteria" /></label>
        <label>Setup commands (optional)<textarea value={setup} onChange={event => setSetup(event.target.value)} rows={2} placeholder="One per line, e.g. npm ci --ignore-scripts" /></label>
        <p>Each run uses an isolated copy. Download a candidate ZIP, patch and verification log. Token usage follows the selected grant.</p>
        <div className="coding-actions"><button disabled={!canStart} onClick={() => { void start("plan"); }}>Generate plan</button><button disabled={!canStart} onClick={() => { void start("run"); }}>Start coding</button></div>
      </section>
      <section className="coding-panel coding-detail" aria-label="Coding tasks and progress">
        <h2>Coding tasks</h2>
        <div className="coding-runs">{runs.map(row => <button key={row.id} aria-pressed={selected?.id === row.id} onClick={() => choose(row)}>
          <span>{row.goal}</span><small>{labels[row.status] ?? row.status}</small>
        </button>)}{!runs.length && <p>Create a task to see progress and deliverables here.</p>}</div>
        {selected && <>
          <h3>{selected.goal}</h3>
          <p role="status">{labels[selected.status] ?? selected.status} · Model calls {selected.model_calls} · {selected.tokens_used} Token</p>
          {selected.reason && <p>{selected.reason}</p>}
          <div className="coding-actions">
            {active.has(selected.status) && <button disabled={busy} onClick={() => { void control("cancel"); }}>Stop task</button>}
            {["failed", "partial", "cancelled", "interrupted"].includes(selected.status) && <button disabled={busy} onClick={() => { void control("resume"); }}>Resume run</button>}
            {selected.status === "planned" && result?.plan && <button disabled={busy} onClick={() => { void start("run", result.plan); }}>Run this plan</button>}
            {result?.integrationBranch && <><a href={`/api/coding/runs/${selected.id}/files/candidate.zip`}>Download candidate</a><a href={`/api/coding/runs/${selected.id}/files/changes.patch`}>Download patch</a></>}
          </div>
          {result?.changed_files?.length > 0 && <><h3>Changed files</h3><ul>{result.changed_files.map((file: string) => <li key={file}>{file}</li>)}</ul></>}
          {result?.plan && <details><summary>View plan</summary><pre>{JSON.stringify(result.plan, null, 2)}</pre></details>}
          <h3>Run log</h3>
          <ol className="coding-events">{events.map(event => <li key={event.id}>
            <span>{event.taskId ?? "Planning and integration"} · {event.type}</span>
            <details><summary>View log</summary>{event.payload_truncated ? <p>Log length {countLabel(event.payload_characters, 'character')}. The full log is in the task event store.</p> : <pre>{JSON.stringify(event.payload, null, 2)}</pre>}</details>
          </li>)}</ol>
        </>}
      </section>
    </div>
  </main>;
}

createRoot(document.getElementById("root")!).render(<StrictMode><CodingWorkbench /></StrictMode>);
