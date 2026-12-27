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
          {copied ? "已复制" : "复制"}
        </button>
      </div>
      <pre>{expanded ? text : (text || "").slice(0, 4000)}</pre>
      {(text || "").length > 4000 && (
        <button className="text-button" onClick={() => setExpanded(!expanded)}>
          {expanded ? "收起" : "展开当前内容"}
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
        <summary>调用参数</summary>
        <JsonBlock value={operation.arguments} />
      </details>
      {operation.error && <p className="error">{operation.error}</p>}
      {operation.receipt && (
        <>
          <details open>
            <summary>返回摘要</summary>
            <JsonBlock value={operation.receipt.summary} />
          </details>
          {output && <JsonBlock value={output.content} />}
          {(!output || output.next_offset < output.total_characters) && (
            <button className="text-button" disabled={busy} onClick={load}>
              {busy ? "读取中…" : output ? "继续读取回执" : "展开完整回执"}
            </button>
          )}
          {output && (
            <p className="field-hint">
              已读取 {output.next_offset} / {output.total_characters} 字符 ·
              SHA-256 已核验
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
        <span className="trace-step">步骤 {(record.step || 0) + 1}</span>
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
        <p className="field-hint">依据 {decision.evidence.length} 项证据</p>
      )}
      <details>
        <summary>结构化决策</summary>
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
      setMessage("MCP 范围已保存，在下一次工具调用前生效。");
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
        这里进一步收窄这个工蜂的服务范围；实际工具仍受长期授权、上级任务及服务设置限制。
      </p>
      <label className="checkbox-field">
        <input
          type="checkbox"
          checked={inherit}
          onChange={(event) => setInherit(event.target.checked)}
        />
        使用上级和长期授权允许的 MCP 服务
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
                  ? `${server.tools?.length || 0} 个工具`
                  : "已停用"}
              </small>
            </label>
          ))}
        </div>
      )}
      <button className="secondary" onClick={save} disabled={busy}>
        {busy ? "保存中…" : "保存 MCP 范围"}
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
          已加载 {detail?.[kind]?.length || 0} / {detail?.totals?.[kind] || 0}{" "}
          {label}
        </small>
        {detail?.pages?.[kind]?.next_cursor && (
          <button
            className="secondary"
            disabled={!!loadingKind}
            onClick={() => loadOlder(kind)}
          >
            {loadingKind === kind ? "加载中…" : `继续加载${label}`}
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
    <aside className="node-inspector" aria-label="节点详情">
      <div className="node-inspector-heading">
        <div>
          <span className={`node-kind-dot kind-${node.kind}`} />
          <strong>
            {node.kind === "tasks"
              ? "工蜂详情"
              : node.kind === "decisions"
                ? "决策详情"
                : node.kind === "operations"
                  ? "工具调用"
                  : node.kind === "artifacts"
                    ? "产物与证据"
                    : "继承经验"}
          </strong>
        </div>
        <button
          className="icon-button"
          aria-label="关闭节点详情"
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
          {error ? "节点内容暂不可用。" : "正在读取真实运行记录…"}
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
                  打开任务详情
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
                      ? "继续"
                      : "暂停"}
                  </button>
                )}
              </div>
              <div className="inspector-tabs" role="tablist">
                {Object.entries({
                  overview: "概况",
                  decisions: "决策依据",
                  tools: "工具与产物",
                  ...(editable && !terminal ? { mcp: "MCP 范围" } : {}),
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
                          此分支已由新方案接替：{record.cancellation_reason}
                        </p>
                        {record.superseded_by?.task_id && (
                          <button
                            className="text-button"
                            onClick={() =>
                              openTask(record.superseded_by.task_id)
                            }
                          >
                            查看接替方案 · v{record.superseded_by.goal_version}
                          </button>
                        )}
                      </div>
                    )}
                  <h4>工蜂目标</h4>
                  <p className="inspector-prose">{record.goal}</p>
                  {record.parent_goal && (
                    <details>
                      <summary>上级目标</summary>
                      <p className="inspector-prose">{record.parent_goal}</p>
                    </details>
                  )}
                  <div className="inspector-metrics">
                    <span>
                      <small>执行模式</small>
                      {modes[record.mode as keyof typeof modes]}
                    </span>
                    <span>
                      <small>决策记录</small>
                      {detail!.totals?.decisions ?? detail!.decisions.length}
                    </span>
                    <span>
                      <small>工具调用</small>
                      {detail!.totals?.operations ?? detail!.operations.length}
                    </span>
                    <span>
                      <small>Token 用量</small>
                      {number(record.tokens_used)}
                    </span>
                  </div>
                  <h4>最近交付 / 状态</h4>
                  <p className="inspector-prose">
                    {record.last_summary || "尚未记录决策摘要。"}
                  </p>
                  {record.progress && (
                    <>
                      <h4>进度账本</h4>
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
                              项依据（待最终验收）
                            </small>
                          </p>
                        ),
                      )}
                      {!!record.progress.open_questions?.length && (
                        <>
                          <h4>未决问题</h4>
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
                        下一步：{record.progress.next_step}
                      </p>
                    </>
                  )}
                  {record.parent_review && (
                    <p className="notice">
                      已请求父任务重规划：{record.parent_review.summary}
                    </p>
                  )}
                  {record.error && <p className="notice">{record.error}</p>}
                  <p className="field-hint">
                    创建于 {date(record.created_at)} · 更新于{" "}
                    {date(record.updated_at)}
                  </p>
                </>
              )}
              {tab === "decisions" && (
                <>
                  <p className="field-hint">
                    展示工蜂明确输出的决策摘要、简短说明和证据引用。历史步骤未记录单独说明时保留原始摘要。
                  </p>
                  {history && (
                    <button
                      className="text-button"
                      onClick={() => {
                        setHistory(false);
                        setReload((value) => value + 1);
                      }}
                    >
                      返回最新记录
                    </button>
                  )}
                  {detail!.decisions.length ? (
                    detail!.decisions.map((decision: Entity) => (
                      <DecisionItem key={decision.id} record={decision} />
                    ))
                  ) : (
                    <p className="inspector-empty">还没有模型决策记录。</p>
                  )}
                  {historyPage("decisions", "决策")}
                </>
              )}
              {tab === "tools" && (
                <>
                  {detail!.operations.map((operation: Entity) => (
                    <OperationResult key={operation.id} operation={operation} />
                  ))}
                  {historyPage("operations", "工具调用")}
                  {detail!.artifacts.map((artifact: Entity) => (
                    <article className="artifact-inspection" key={artifact.id}>
                      <h4>{artifact.summary}</h4>
                      <Badge value={artifact.status} />
                      <JsonBlock value={artifact.output} />
                      {artifact.evidence?.length > 0 && (
                        <p className="field-hint">
                          引用 {artifact.evidence.length} 项证据
                        </p>
                      )}
                    </article>
                  ))}
                  {historyPage("artifacts", "产物")}
                  {history && (
                    <button
                      className="text-button"
                      onClick={() => {
                        setHistory(false);
                        setReload((value) => value + 1);
                      }}
                    >
                      返回最新记录
                    </button>
                  )}
                  {!detail!.operations.length && !detail!.artifacts.length && (
                    <p className="inspector-empty">
                      工具调用与产物会在执行后出现在这里。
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
                  <summary>证据引用</summary>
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
