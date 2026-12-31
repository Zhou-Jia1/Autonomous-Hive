import { countLabel } from '../count';
import { useEffect, useState } from "react";
import { ArrowUpRight, Copy, Pause, Play, X } from "lucide-react";
import { api, date, number, post } from "../api";
import type { Entity } from "../api";
import { Badge } from "./ui";
import { modes } from "../config";

export function JsonBlock({ value }: { value: unknown }) {
  const [expanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);
  const text =
    typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return (
    <div className="inspection-json">
      <div>
        <button
          className="text-button"
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(text || "");
              setCopied(true);
            } catch {
              setCopied(false);
            }
          }}
        >
          <Copy size={12} />
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre>{expanded ? text : (text || "").slice(0, 4000)}</pre>
      {(text || "").length > 4000 && (
        <button className="text-button" onClick={() => setExpanded(!expanded)}>
          {expanded ? "Collapse" : "Expand content"}
        </button>
      )}
    </div>
  );
}

export function OperationResult({ operation }: { operation: Entity }) {
  const [output, setOutput] = useState<Entity | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function load() {
    setBusy(true);
    setError("");
    try {
      const page = await api(
        `/operations/${operation.id}/content?offset=${output?.next_offset || 0}&limit=5000`,
      );
      setOutput((previous) => ({
        ...page,
        content: (previous?.content || "") + page.content,
      }));
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="operation-inspection">
      <p>
        <Badge value={operation.status} />{" "}
        <small>{date(operation.created_at)}</small>
      </p>
      <h4>{operation.mcp_tool_name || operation.name}</h4>
      <details>
        <summary>Arguments</summary>
        <JsonBlock value={operation.arguments} />
      </details>
      {operation.error && <p className="error">{operation.error}</p>}
      {operation.receipt && (
        <>
          <details open>
            <summary>Result summary</summary>
            <JsonBlock value={operation.receipt.summary} />
          </details>
          {output && <JsonBlock value={output.content} />}
          {(!output || output.next_offset < output.total_characters) && (
            <button className="text-button" disabled={busy} onClick={load}>
              {busy ? "Reading…" : output ? "Read more" : "Expand full receipt"}
            </button>
          )}
          {output && (
            <p className="field-hint">
              Read {output.next_offset} / {countLabel(output.total_characters, 'character')} · SHA-256 verified
            </p>
          )}
        </>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

function DecisionItem({ record }: { record: Entity }) {
  const decision = record.decision || {};
  return (
    <article className="decision-inspection">
      <div>
        <span className="trace-step">Step {(record.step || 0) + 1}</span>
        <small>
          {date(record.created_at)} · {record.tokens || 0} Token
        </small>
      </div>
      <h4>{decision.summary}</h4>
      {decision.explanation && (
        <p className="decision-explanation">{decision.explanation}</p>
      )}
      <div className="trace-meta">
        {decision.action}
        {decision.tool ? ` · ${decision.tool}` : ""}
        {record.model ? ` · ${record.model}` : ""}
      </div>
      {decision.evidence?.length > 0 && (
        <p className="field-hint">Rationale {countLabel(decision.evidence.length, 'piece of evidence', 'pieces of evidence')}</p>
      )}
      <details>
        <summary>Structured decision</summary>
        <JsonBlock value={decision} />
      </details>
    </article>
  );
}

function MCPAccess({ task, refresh }: { task: Entity; refresh: () => void }) {
  const [servers, setServers] = useState<Entity[]>([]);
  const [inherit, setInherit] = useState(task.mcp_server_ids == null);
  const [ids, setIds] = useState<string[]>(task.mcp_server_ids || []);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  useEffect(() => {
    api<Entity[]>("/mcp/servers")
      .then(setServers)
      .catch((error) => setMessage(error.message));
  }, []);
  async function save() {
    setBusy(true);
    setMessage("");
    try {
      await api(`/tasks/${task.id}/mcp-access`, {
        method: "PATCH",
        body: JSON.stringify({ server_ids: inherit ? null : ids }),
      });
      setMessage("MCP scope saved. It applies before the next tool call.");
      refresh();
    } catch (error) {
      setMessage((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div>
      <p className="field-hint">
        Further restrict this worker’s servers. The grant, parent task and server settings still apply.
      </p>
      <label className="checkbox-field">
        <input
          type="checkbox"
          checked={inherit}
          onChange={(event) => setInherit(event.target.checked)}
        />
        Use the MCP servers allowed by the parent task and grant
      </label>
      {!inherit && (
        <div className="worker-mcp-list">
          {servers.map((server) => (
            <label className="checkbox-field" key={server.id}>
              <input
                type="checkbox"
                checked={ids.includes(server.id)}
                onChange={(event) =>
                  setIds(
                    event.target.checked
                      ? [...ids, server.id]
                      : ids.filter((id) => id !== server.id),
                  )
                }
              />
              {server.name}
              <small>
                {server.enabled
                  ? `${countLabel(server.tools?.length || 0, 'tool')}`
                  : "Disabled"}
              </small>
            </label>
          ))}
        </div>
      )}
      <button className="secondary" onClick={save} disabled={busy}>
        {busy ? "Saving…" : "Save MCP scope"}
      </button>
      {message && (
        <p role="status" className="notice">
          {message}
        </p>
      )}
    </div>
  );
}

export function NodeInspector({
  node,
  revision,
  close,
  openTask,
  refresh,
  user,
}: {
  node: Entity;
  revision: number;
  close: () => void;
  openTask: (id: string) => void;
  refresh: () => void;
  user: Entity;
}) {
  const [detail, setDetail] = useState<Entity | null>(null);
  const [tab, setTab] = useState("overview");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [history, setHistory] = useState(false);
  const [loadingKind, setLoadingKind] = useState("");
  const [reload, setReload] = useState(0);
  useEffect(() => {
    if (history) return;
    let live = true;
    setError("");
    api(`/observability/nodes/${node.kind}/${node.record_id}`)
      .then((value) => {
        if (live) setDetail(value);
      })
      .catch((error) => {
        if (live) {
          setDetail(null);
          setError(error.message);
        }
      });
    return () => {
      live = false;
    };
  }, [node.kind, node.record_id, revision, history, reload]);
  async function loadOlder(kind: string) {
    const cursor = detail?.pages?.[kind]?.next_cursor;
    if (!cursor || loadingKind) return;
    setHistory(true);
    setLoadingKind(kind);
    setError("");
    try {
      const page = await api(
        `/observability/nodes/tasks/${node.record_id}/records/${kind}?cursor=${encodeURIComponent(cursor)}`,
      );
      setDetail((previous) =>
        previous
          ? {
              ...previous,
              [kind]: Array.from(
                new Map(
                  [...(previous[kind] || []), ...page.records].map(
                    (record: Entity) => [record.id, record],
                  ),
                ).values(),
              ),
              pages: { ...previous.pages, [kind]: page.page },
            }
          : previous,
      );
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setLoadingKind("");
    }
  }
  function historyPage(kind: string, label: string) {
    return (
      <div className="inspector-history-page">
        <small>
          Loaded {detail?.[kind]?.length || 0} / {detail?.totals?.[kind] || 0}{" "}
          {label}
        </small>
        {detail?.pages?.[kind]?.next_cursor && (
          <button
            className="secondary"
            disabled={!!loadingKind}
            onClick={() => loadOlder(kind)}
          >
            {loadingKind === kind ? "Loading…" : `Load more ${label}`}
          </button>
        )}
      </div>
    );
  }
  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [close]);
  const record = detail?.record;
  const editable =
    record &&
    (record.owner_id === user.user_id ||
      (user.role === "admin" && record.scope === "team"));
  const terminal =
    record && ["completed", "cancelled", "failed"].includes(record.status);
  async function control() {
    setBusy(true);
    setError("");
    try {
      await post(`/tasks/${record!.id}/control`, {
        action: ["paused", "blocked"].includes(record!.status)
          ? "resume"
          : "pause",
      });
      refresh();
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <aside className="node-inspector" aria-label="Node details">
      <div className="node-inspector-heading">
        <div>
          <span className={`node-kind-dot kind-${node.kind}`} />
          <strong>
            {node.kind === "tasks"
              ? "Worker details"
              : node.kind === "decisions"
                ? "Decision details"
                : node.kind === "operations"
                  ? "Tool calls"
                  : node.kind === "artifacts"
                    ? "Artifacts and evidence"
                    : "Inherited lessons"}
          </strong>
        </div>
        <button
          className="icon-button"
          aria-label="Close details"
          onClick={close}
        >
          <X size={19} />
        </button>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!record ? (
        <p className="inspector-empty">
          {error ? "Node details unavailable." : "Reading runtime records…"}
        </p>
      ) : (
        <div className="inspector-body">
          <div className="inspector-title">
            <Badge
              value={record.status || "recorded"}
              reason={record.cancellation_kind || record.blocked_reason}
            />
            <h3>
              {record.title ||
                record.summary ||
                record.problem ||
                record.name ||
                node.label}
            </h3>
            <code>{record.id}</code>
          </div>
          {node.kind === "tasks" ? (
            <>
              <div className="inspector-actions">
                <button
                  className="text-button"
                  onClick={() => openTask(record.id)}
                >
                  Open task
                  <ArrowUpRight size={14} />
                </button>
                {editable && !terminal && (
                  <button
                    className="secondary"
                    disabled={busy}
                    onClick={control}
                  >
                    {["paused", "blocked"].includes(record.status) ? (
                      <Play size={13} />
                    ) : (
                      <Pause size={13} />
                    )}
                    {["paused", "blocked"].includes(record.status)
                      ? "Continue"
                      : "Pause"}
                  </button>
                )}
              </div>
              <div className="inspector-tabs" role="tablist">
                {Object.entries({
                  overview: "Overview",
                  decisions: "Decision basis",
                  tools: "Tools and artifacts",
                  ...(editable && !terminal ? { mcp: "MCP scope" } : {}),
                }).map(([id, label]) => (
                  <button
                    role="tab"
                    aria-selected={tab === id}
                    className={tab === id ? "active" : ""}
                    key={id}
                    onClick={() => setTab(id)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              {tab === "overview" && (
                <>
                  {record.status === "cancelled" &&
                    record.cancellation_kind === "replanned" && (
                      <div className="notice">
                        <p>
                          Branch superseded by a new plan: {record.cancellation_reason}
                        </p>
                        {record.superseded_by?.task_id && (
                          <button
                            className="text-button"
                            onClick={() =>
                              openTask(record.superseded_by.task_id)
                            }
                          >
                            View replacement · v{record.superseded_by.goal_version}
                          </button>
                        )}
                      </div>
                    )}
                  <h4>Worker objective</h4>
                  <p className="inspector-prose">{record.goal}</p>
                  {record.parent_goal && (
                    <details>
                      <summary>Parent objective</summary>
                      <p className="inspector-prose">{record.parent_goal}</p>
                    </details>
                  )}
                  <div className="inspector-metrics">
                    <span>
                      <small>Execution mode</small>
                      {modes[record.mode as keyof typeof modes]}
                    </span>
                    <span>
                      <small>Decision log</small>
                      {detail!.totals?.decisions ?? detail!.decisions.length}
                    </span>
                    <span>
                      <small>Tool calls</small>
                      {detail!.totals?.operations ?? detail!.operations.length}
                    </span>
                    <span>
                      <small>Tokens</small>
                      {number(record.tokens_used)}
                    </span>
                  </div>
                  <h4>Latest result / status</h4>
                  <p className="inspector-prose">
                    {record.last_summary || "No decision summary recorded."}
                  </p>
                  {record.progress && (
                    <>
                      <h4>Progress log</h4>
                      <p className="inspector-prose">
                        {record.progress.summary}
                      </p>
                      {record.progress.findings?.map(
                        (finding: Entity, index: number) => (
                          <p className="inspector-prose" key={index}>
                            {finding.statement}
                            <small className="muted">
                              {" "}
                              · {finding.evidence?.length || 0}{" "}
                               references awaiting final review
                            </small>
                          </p>
                        ),
                      )}
                      {!!record.progress.open_questions?.length && (
                        <>
                          <h4>Open questions</h4>
                          {record.progress.open_questions.map(
                            (question: string, index: number) => (
                              <p className="inspector-prose" key={index}>
                                {question}
                              </p>
                            ),
                          )}
                        </>
                      )}
                      <p className="field-hint">
                        Next: {record.progress.next_step}
                      </p>
                    </>
                  )}
                  {record.parent_review && (
                    <p className="notice">
                      Parent replanning requested: {record.parent_review.summary}
                    </p>
                  )}
                  {record.error && <p className="notice">{record.error}</p>}
                  <p className="field-hint">
                    Created {date(record.created_at)} · Updated{" "}
                    {date(record.updated_at)}
                  </p>
                </>
              )}
              {tab === "decisions" && (
                <>
                  <p className="field-hint">
                    Worker summaries, explanations and evidence references. Older steps show their original summaries when no separate explanation was recorded.
                  </p>
                  {history && (
                    <button
                      className="text-button"
                      onClick={() => {
                        setHistory(false);
                        setReload((value) => value + 1);
                      }}
                    >
                      Back to latest
                    </button>
                  )}
                  {detail!.decisions.length ? (
                    detail!.decisions.map((decision: Entity) => (
                      <DecisionItem key={decision.id} record={decision} />
                    ))
                  ) : (
                    <p className="inspector-empty">No model decisions yet.</p>
                  )}
                  {historyPage("decisions", "Decision")}
                </>
              )}
              {tab === "tools" && (
                <>
                  {detail!.operations.map((operation: Entity) => (
                    <OperationResult key={operation.id} operation={operation} />
                  ))}
                  {historyPage("operations", "Tool calls")}
                  {detail!.artifacts.map((artifact: Entity) => (
                    <article className="artifact-inspection" key={artifact.id}>
                      <h4>{artifact.summary}</h4>
                      <Badge value={artifact.status} />
                      <JsonBlock value={artifact.output} />
                      {artifact.evidence?.length > 0 && (
                        <p className="field-hint">
                          References {countLabel(artifact.evidence.length, 'piece of evidence', 'pieces of evidence')}
                        </p>
                      )}
                    </article>
                  ))}
                  {historyPage("artifacts", "Artifacts")}
                  {history && (
                    <button
                      className="text-button"
                      onClick={() => {
                        setHistory(false);
                        setReload((value) => value + 1);
                      }}
                    >
                      Back to latest
                    </button>
                  )}
                  {!detail!.operations.length && !detail!.artifacts.length && (
                    <p className="inspector-empty">
                      Tool calls and artifacts will appear after execution.
                    </p>
                  )}
                </>
              )}
              {tab === "mcp" && (
                <MCPAccess key={record.id} task={record} refresh={refresh} />
              )}
            </>
          ) : node.kind === "decisions" ? (
            <DecisionItem record={record} />
          ) : node.kind === "operations" ? (
            <OperationResult operation={record} />
          ) : (
            <>
              <JsonBlock
                value={
                  node.kind === "artifacts"
                    ? record.output
                    : {
                        problem: record.problem,
                        solution: record.solution,
                        applicability: record.applicability,
                        successes: record.successes,
                        failures: record.failures,
                      }
                }
              />
              {record.evidence && (
                <details>
                  <summary>Evidence references</summary>
                  <JsonBlock value={record.evidence} />
                </details>
              )}
            </>
          )}
        </div>
      )}
    </aside>
  );
}
