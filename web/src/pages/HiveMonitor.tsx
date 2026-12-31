import { useEffect, useMemo, useRef, useState } from "react";
import {
  Background,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  useNodesState,
} from "@xyflow/react";
import type { Edge, Node, NodeProps, ReactFlowInstance } from "@xyflow/react";
import { graphlib, layout } from "@dagrejs/dagre";
import {
  Activity,
  ArrowUpRight,
  Bot,
  Box,
  FileCheck2,
  GitBranch,
  Hexagon,
  LayoutGrid,
  List,
  Maximize2,
  Search,
  Sparkles,
  Wrench,
} from "lucide-react";
import "@xyflow/react/dist/style.css";
import { api, date, number } from "../api";
import type { Entity } from "../api";
import { Badge } from "../components/ui";
import { NodeInspector } from "../components/NodeInspector";
import { modes, statuses } from "../config";

const kinds: Record<
  string,
  { label: string; color: string; icon: typeof Bot }
> = {
  tasks: { label: "Objective / worker", color: "#5d65d8", icon: Bot },
  decisions: { label: "Decision", color: "#8b5cf6", icon: GitBranch },
  operations: { label: "Tool calls", color: "#347fea", icon: Wrench },
  artifacts: { label: "Artifacts", color: "#ed9b1b", icon: FileCheck2 },
  memories: { label: "Inherited lessons", color: "#0d9a9b", icon: Sparkles },
};
const relations: Record<string, { label: string; color: string }> = {
  spawn: { label: "Spawned", color: "#19aa8e" },
  dependency: { label: "Dependency", color: "#6863e6" },
  decision: { label: "Decision", color: "#9b79df" },
  call: { label: "Call", color: "#4c8ee9" },
  produce: { label: "Output", color: "#efa325" },
  evidence: { label: "Evidence", color: "#ef6c88" },
  verify: { label: "Review", color: "#df647f" },
  inherit: { label: "Inherited", color: "#1f9f9a" },
};

function RuntimeNode({ data }: NodeProps<Node<Entity>>) {
  const Icon = data.is_root ? Hexagon : kinds[data.kind]?.icon || Box;
  return (
    <div
      className={`runtime-node kind-${data.kind} ${data.is_root ? "is-goal" : ""} ${data.status === "running" ? "is-running" : ""}`}
    >
      <Handle type="target" position={Position.Left} isConnectable={false} />
      <div className="runtime-node-heading">
        <span>
          <Icon size={15} />
          {data.is_root
            ? "Objective"
            : data.kind === "tasks"
              ? data.stage === "verifier"
                ? "Reviewer"
                : data.stage === "diagnostic"
                  ? "Diagnostic worker"
                  : "Agent"
              : kinds[data.kind]?.label}
        </span>
        <Badge
          value={data.status}
          reason={data.cancellation_kind || data.blocked_reason}
        />
      </div>
      <strong>{data.label}</strong>
      <p>{data.summary || "Waiting for activity"}</p>
      <div className="runtime-node-footer">
        <code>{data.record_id.slice(0, 8)}</code>
        {data.kind === "tasks" ? (
          <span>
            {data.decision_count} Decision · {data.operation_count} Call
          </span>
        ) : (
          <span>{date(data.created_at)}</span>
        )}
      </div>
      <Handle type="source" position={Position.Right} isConnectable={false} />
    </div>
  );
}
const nodeTypes = { runtime: RuntimeNode };
const fitOptions = {
  padding: {
    top: "130px",
    bottom: "60px",
    left: "35px",
    right: "35px",
  },
  minZoom: 0.025,
  maxZoom: 1,
} as const;

function positions(nodes: Entity[], edges: Entity[]) {
  const graph = new graphlib.Graph();
  graph.setGraph({
    rankdir: "LR",
    ranksep: 85,
    nodesep: 24,
    marginx: 40,
    marginy: 40,
  });
  graph.setDefaultEdgeLabel(() => ({}));
  for (const node of nodes) graph.setNode(node.id, { width: 240, height: 156 });
  for (const edge of edges) graph.setEdge(edge.source, edge.target);
  layout(graph);
  return Object.fromEntries(
    nodes.map((node) => {
      const position = graph.node(node.id);
      return [node.id, { x: position.x - 120, y: position.y - 78 }];
    }),
  );
}

export function HiveMonitor({
  tasks,
  revision,
  refresh,
  openTask,
  user,
  requestedRoot,
  onRootChange,
}: {
  tasks: Entity[];
  revision: number;
  refresh: () => void;
  openTask: (id: string) => void;
  user: Entity;
  requestedRoot: string | null;
  onRootChange: (id: string) => void;
}) {
  const roots = tasks.filter((task) => !task.parent_id);
  const [rootId, setRootId] = useState(requestedRoot || roots.at(-1)?.id || "");
  const [snapshot, setSnapshot] = useState<Entity | null>(null);
  const [view, setView] = useState("graph");
  const [layers, setLayers] = useState(["tasks", "artifacts", "memories"]);
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [history, setHistory] = useState(false);
  const [loadingKind, setLoadingKind] = useState("");
  const [reload, setReload] = useState(0);
  const [nodes, setNodes, onNodesChange] = useNodesState<Node<Entity>>([]);
  const flow = useRef<ReactFlowInstance<Node<Entity>, Edge> | null>(null);
  const previousTopology = useRef("");
  useEffect(() => {
    if (!roots.some((root) => root.id === rootId))
      setRootId(roots.at(-1)?.id || "");
  }, [tasks, rootId]);
  useEffect(() => {
    if (!rootId || history) return;
    let live = true;
    setLoading(true);
    setError("");
    api(`/tasks/${rootId}/graph`)
      .then((data) => {
        if (live) setSnapshot(data);
      })
      .catch((error) => {
        if (live) {
          setSnapshot(null);
          setError(error.message);
        }
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [rootId, revision, history, reload]);
  async function loadOlder(kind: string) {
    const cursor = snapshot?.pages?.[kind]?.next_cursor;
    if (!cursor || loadingKind) return;
    setHistory(true);
    setLoading(false);
    setLoadingKind(kind);
    setError("");
    try {
      const page = await api(
        `/tasks/${rootId}/graph?kind=${kind}&cursor=${encodeURIComponent(cursor)}`,
      );
      setSnapshot((previous) => {
        if (!previous || previous.root_task_id !== page.root_task_id)
          return previous;
        return {
          ...previous,
          nodes: Array.from(
            new Map(
              [...previous.nodes, ...page.nodes].map((node: Entity) => [
                node.id,
                node,
              ]),
            ).values(),
          ),
          edges: Array.from(
            new Map(
              [...previous.edges, ...page.edges].map((edge: Entity) => [
                edge.id,
                edge,
              ]),
            ).values(),
          ),
          pages: {
            ...previous.pages,
            [kind]: {
              ...page.pages[kind],
              loaded:
                (previous.pages[kind]?.loaded || 0) + page.pages[kind].loaded,
            },
          },
        };
      });
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setLoadingKind("");
    }
  }
  const visible = useMemo(
    () =>
      (snapshot?.nodes || []).filter(
        (node: Entity) =>
          (view !== "graph" || layers.includes(node.kind)) &&
          (!status || node.status === status || node.is_root) &&
          (!search ||
            `${node.label} ${node.summary}`
              .toLowerCase()
              .includes(search.toLowerCase()) ||
            node.is_root),
      ),
    [snapshot, layers, search, status, view],
  );
  const visibleIds = useMemo(
    () => new Set(visible.map((node: Entity) => node.id)),
    [visible],
  );
  const edges = useMemo(() => {
    const all = [...(snapshot?.edges || [])];
    const evidence = new Map<string, Entity>(
      (snapshot?.nodes || [])
        .filter((node: Entity) =>
          ["operations", "artifacts"].includes(node.kind),
        )
        .map((node: Entity) => [node.record_id, node]),
    );
    for (const node of snapshot?.nodes || []) {
      if (node.kind !== "artifacts") continue;
      for (const id of node.evidence_ids || []) {
        const source = evidence.get(id);
        if (source)
          all.push({
            id: `evidence:${source.id}:${node.id}`,
            source: source.id,
            target: node.id,
            relation: "evidence",
          });
      }
    }
    return Array.from(
      new Map(all.map((edge: Entity) => [edge.id, edge])).values(),
    ).filter(
      (edge: Entity) =>
        visibleIds.has(edge.source) && visibleIds.has(edge.target),
    );
  }, [snapshot, visibleIds]);
  const topology =
    visible.map((node: Entity) => node.id).join("|") +
    edges.map((edge: Entity) => edge.id).join("|");
  const automatic = useMemo(
    () => (view === "graph" ? positions(visible, edges) : {}),
    [topology, view],
  );
  useEffect(() => {
    if (view !== "graph") return;
    const changed = previousTopology.current !== topology;
    setNodes((previous) => {
      const old = new Map(previous.map((node) => [node.id, node.position]));
      return visible.map((node: Entity) => ({
        id: node.id,
        type: "runtime",
        data: node,
        position: changed
          ? automatic[node.id]
          : old.get(node.id) || automatic[node.id],
        selected: node.id === selected,
        ariaLabel: `${kinds[node.kind]?.label}: ${node.label}, ${statuses[node.status] || node.status}`,
      }));
    });
    previousTopology.current = topology;
  }, [visible, automatic, topology, selected, setNodes, view]);
  const flowEdges: Edge[] = edges.map((edge: Entity) => ({
    ...edge,
    id: edge.id,
    source: edge.source,
    target: edge.target,
    type: "smoothstep",
    label: relations[edge.relation]?.label,
    style: {
      stroke: relations[edge.relation]?.color,
      strokeWidth: edge.relation === "spawn" ? 1.8 : 1.1,
      opacity: 0.65,
    },
    labelStyle: { fill: relations[edge.relation]?.color, fontSize: 9 },
    animated:
      edge.relation === "call" &&
      snapshot?.nodes.some(
        (node: Entity) => node.id === edge.target && node.status === "started",
      ),
  }));
  const selectedNode = snapshot?.nodes.find(
    (node: Entity) => node.id === selected,
  );
  const workers = visible.filter((node: Entity) => node.kind === "tasks");
  const lanes = [
    { label: "Running", statuses: ["running"], tone: "running" },
    {
      label: "Waiting / paused",
      statuses: [
        "queued",
        "sleeping",
        "paused",
        "waiting_children",
        "waiting_dependencies",
        "awaiting_parent",
      ],
      tone: "waiting",
    },
    { label: "Attention", statuses: ["blocked", "failed"], tone: "blocked" },
    {
      label: "Completed",
      statuses: ["completed", "cancelled"],
      tone: "completed",
    },
  ];
  function rearrange() {
    setNodes((previous) =>
      previous.map((node) => ({ ...node, position: automatic[node.id] })),
    );
    requestAnimationFrame(() =>
      flow.current?.fitView({ ...fitOptions, duration: 250 }),
    );
  }
  return (
    <div className="hive-monitor">
      <div className="monitor-toolbar">
        <label>
          Selected task
          <select
            aria-label="Selected task"
            value={rootId}
            onChange={(event) => {
              setRootId(event.target.value);
              onRootChange(event.target.value);
              setSnapshot(null);
              setSelected(null);
              setHistory(false);
            }}
          >
            <option value="" disabled>
              Select a task
            </option>
            {roots.map((root) => (
              <option key={root.id} value={root.id}>
                {root.title}
              </option>
            ))}
          </select>
        </label>
        <div className="monitor-view-switch" role="tablist">
          {[
            { id: "graph", label: "Graph", icon: GitBranch },
            { id: "board", label: "Board", icon: LayoutGrid },
            { id: "timeline", label: "Timeline", icon: List },
          ].map(({ id, label, icon: Icon }) => (
            <button
              role="tab"
              aria-selected={view === id}
              className={view === id ? "active" : ""}
              key={id}
              onClick={() => setView(id)}
            >
              <Icon size={15} />
              {label}
            </button>
          ))}
        </div>
        <span className="monitor-live">
          <span />
          {history ? "History" : loading ? "Syncing" : "Follow live activity"}
        </span>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!rootId ? (
        <div className="monitor-empty">
          <Hexagon size={50} />
          <h2>The colony appears when you start a task</h2>
          <p>Create a task to generate its graph automatically.</p>
        </div>
      ) : !snapshot ? (
        <div className="monitor-empty">
          {loading ? "Loading task activity…" : "Activity data is unavailable."}
        </div>
      ) : (
        <>
          <div className="monitor-summary">
            <div>
              <Bot size={17} />
              <strong>{snapshot.worker_count}</strong>
              <span>{snapshot.worker_count === 1 ? "Worker / task" : "Workers / tasks"}</span>
            </div>
            <div>
              <Activity size={17} />
              <strong>{snapshot.counts.running || 0}</strong>
              <span>Running</span>
            </div>
            <div>
              <Wrench size={17} />
              <strong>{snapshot.totals?.operations || 0}</strong>
              <span>{snapshot.totals?.operations === 1 ? "Tool call" : "Tool calls"}</span>
            </div>
            <div>
              <FileCheck2 size={17} />
              <strong>{snapshot.states?.artifacts?.verified || 0}</strong>
              <span>{snapshot.states?.artifacts?.verified === 1 ? "Verified artifact" : "Verified artifacts"}</span>
            </div>
            <div>
              <span>Used</span>
              <strong>{number(snapshot.tokens_used)}</strong>
              <span>Tokens</span>
            </div>
          </div>
          <div className="monitor-filters">
            <div className="monitor-search">
              <Search size={15} />
              <input
                aria-label="Search nodes"
                placeholder="Search loaded workers, decisions, tools or artifacts…"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
            </div>
            <select
              aria-label="Filter by status"
              value={status}
              onChange={(event) => setStatus(event.target.value)}
            >
              <option value="">All statuses</option>
              <option value="running">Running</option>
              <option value="blocked">Attention</option>
              <option value="completed">Completed</option>
              <option value="waiting_children">Waiting for subtasks</option>
            </select>
            {view === "graph" && (
              <button className="text-button" onClick={rearrange}>
                <Maximize2 size={14} />
                Reset layout
              </button>
            )}
          </div>
          <div
            className={`monitor-workspace ${selectedNode ? "with-inspector" : ""}`}
          >
            <section
              className="monitor-surface"
              aria-label={
                view === "graph"
                  ? "Hive activity graph"
                  : view === "board"
                    ? "Hive board"
                    : "Hive timeline"
              }
            >
              {view === "graph" ? (
                <>
                  <div className="graph-legend">
                    <div>
                      {Object.entries(kinds).map(([kind, info]) => (
                        <label key={kind}>
                          <input
                            type="checkbox"
                            checked={layers.includes(kind)}
                            onChange={(event) =>
                              setLayers(
                                event.target.checked
                                  ? [...layers, kind]
                                  : layers.filter((value) => value !== kind),
                              )
                            }
                          />
                          <span style={{ background: info.color }} />
                          {info.label}
                        </label>
                      ))}
                    </div>
                    <div>
                      {Object.values(relations).map((info) => (
                        <span key={info.label}>
                          <i style={{ background: info.color }} />
                          {info.label}
                        </span>
                      ))}
                    </div>
                  </div>
                  <ReactFlow
                    key={rootId}
                    nodes={nodes}
                    edges={flowEdges}
                    nodeTypes={nodeTypes}
                    onNodesChange={onNodesChange}
                    onNodeClick={(_, node) => setSelected(node.id)}
                    onInit={(instance) => {
                      flow.current = instance;
                    }}
                    fitView
                    fitViewOptions={fitOptions}
                    minZoom={0.025}
                    maxZoom={2}
                    nodesConnectable={false}
                    elementsSelectable
                    deleteKeyCode={null}
                    onlyRenderVisibleElements
                    proOptions={{ hideAttribution: false }}
                  >
                    <Background gap={22} size={1} color="#dce1ee" />
                    <Controls
                      showInteractive={false}
                      fitViewOptions={fitOptions}
                    />
                    <MiniMap
                      nodeColor={(node) =>
                        kinds[String(node.data.kind)]?.color || "#7f89a6"
                      }
                      pannable
                      zoomable
                    />
                  </ReactFlow>
                  <div className="graph-hint">
                    Drag to pan · Scroll to zoom · Select a node to inspect work, decisions and evidence
                  </div>
                </>
              ) : view === "board" ? (
                <div className="hive-board">
                  {lanes.map((lane) => {
                    const items = workers.filter((node: Entity) =>
                      lane.statuses.includes(node.status),
                    );
                    return (
                      <section
                        className={`hive-lane lane-${lane.tone}`}
                        key={lane.tone}
                      >
                        <h2>
                          <span />
                          {lane.label}
                          <small>{items.length}</small>
                        </h2>
                        {items.map((node: Entity) => (
                          <button
                            key={node.id}
                            className={`bee-card ${selected === node.id ? "selected" : ""}`}
                            onClick={() => setSelected(node.id)}
                          >
                            <div>
                              <Hexagon size={24} />
                              <Badge
                                value={node.status}
                                reason={
                                  node.cancellation_kind || node.blocked_reason
                                }
                              />
                            </div>
                            <h3>{node.label}</h3>
                            <p>{node.summary || node.goal}</p>
                            <footer>
                              <span>
                                {modes[node.mode as keyof typeof modes]}
                              </span>
                              <span>
                                {node.operation_count} tool calls
                                <ArrowUpRight size={12} />
                              </span>
                            </footer>
                          </button>
                        ))}
                        {!items.length && (
                          <p className="lane-empty">No workers in this state</p>
                        )}
                      </section>
                    );
                  })}
                </div>
              ) : (
                <div className="runtime-timeline">
                  <p className="field-hint">
                    Ordered by creation time. Each item shows its current state.
                  </p>
                  {[...visible]
                    .sort((a: Entity, b: Entity) =>
                      b.created_at.localeCompare(a.created_at),
                    )
                    .map((node: Entity) => (
                      <button
                        key={node.id}
                        onClick={() => setSelected(node.id)}
                      >
                        <span className={`node-kind-dot kind-${node.kind}`} />
                        <div>
                          <small>
                            {kinds[node.kind]?.label} · {date(node.created_at)}
                          </small>
                          <strong>{node.label}</strong>
                          <p>{node.summary}</p>
                        </div>
                        <Badge
                          value={node.status}
                          reason={node.cancellation_kind || node.blocked_reason}
                        />
                      </button>
                    ))}
                </div>
              )}
            </section>
            {selectedNode && (
              <NodeInspector
                key={selectedNode.id}
                node={selectedNode}
                revision={revision}
                close={() => setSelected(null)}
                openTask={openTask}
                refresh={refresh}
                user={user}
              />
            )}
          </div>
          <section className="monitor-history" aria-label="Load full history">
            <div className="section-heading">
              <div>
                <strong>Run history</strong>
                <p className="field-hint">
                  Totals include all visible records. Nodes load in batches.
                  {history
                    ? `Viewing ${date(snapshot.as_of)} records. Load more to reach the oldest records.`
                    : "Workers and artifacts appear by default. Select decisions or tool calls to see execution details."}
                </p>
              </div>
              {history && (
                <button
                  className="secondary"
                  onClick={() => {
                    setHistory(false);
                    setReload((value) => value + 1);
                  }}
                >
                  Back to live
                </button>
              )}
            </div>
            <div className="monitor-history-pages">
              {Object.entries(snapshot.pages || {}).map(([kind, value]) => {
                const page = value as Entity;
                return (
                  <div key={kind}>
                    <span>
                      {kinds[kind]?.label || "Sources of inherited lessons"}: loaded{" "}
                      {page.loaded} / {page.total}
                    </span>
                    {page.next_cursor ? (
                      <button
                        className="secondary"
                        disabled={!!loadingKind}
                        onClick={() => loadOlder(kind)}
                      >
                        {loadingKind === kind
                          ? "Loading…"
                          : `Load more ${kinds[kind]?.label || "Lesson sources"}`}
                      </button>
                    ) : (
                      <small className="muted">All loaded</small>
                    )}
                  </div>
                );
              })}
            </div>
          </section>
        </>
      )}
    </div>
  );
}
