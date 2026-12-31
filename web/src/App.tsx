import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import {
  Activity,
  ArrowUpRight,
  ChevronRight,
  Cpu,
  FileCheck2,
  GitBranch,
  Hexagon,
  LogOut,
  Plus,
  RefreshCw,
  X,
} from "lucide-react";
import { api, post, number } from "./api";
import { createTaskCacheScope } from "./task-cache-scope";
import type { Entity } from "./api";
import { navigation } from "./config";
import type { Page } from "./config";
import { mergeEvents, EventList } from "./components/events";
import { Login } from "./pages/Login";
import { TaskList, CreateTask, TaskDetail } from "./pages/Tasks";
import { Resources } from "./pages/Resources";
import { MCPSettings } from "./pages/MCPSettings";
import { CapabilityLibrary } from "./pages/CapabilityLibrary";
import { KnowledgeLibrary } from "./pages/KnowledgeLibrary";
import { TaskTemplates } from "./pages/TaskTemplates";
const HiveMonitor = lazy(() =>
  import("./pages/HiveMonitor").then((module) => ({
    default: module.HiveMonitor,
  })),
);

export default function App() {
  const [user, setUser] = useState<Entity | null>(null);
  const [initializing, setInitializing] = useState(true);
  const [page, setPage] = useState<Page>("overview");
  const [cachedTasks, setTasks] = useState<Entity[]>([]);
  const [cachedMetrics, setMetrics] = useState<Entity>({});
  const [cachedEvents, setEvents] = useState<Entity[]>([]);
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<string | null>(() => new URLSearchParams(location.search).get('task'));
  const [creating, setCreating] = useState(false);
  const [observing, setObserving] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [connection, setConnection] = useState<
    "connecting" | "connected" | "reconnecting"
  >("connecting");
  const [loggingOut, setLoggingOut] = useState(false);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const owner = JSON.stringify([user?.tenant_id ?? "", user?.user_id ?? ""]);
  const dataOwner = useRef(owner), cacheScope = useRef(createTaskCacheScope(owner));
  cacheScope.current.setOwner(owner);
  const tasks = dataOwner.current === owner ? cacheScope.current.tasks(cachedTasks) : [];
  const metrics = dataOwner.current === owner ? cachedMetrics : {};
  const events = dataOwner.current === owner ? cacheScope.current.events(cachedEvents) : [];
  const knownTasks = useRef<Entity[]>(tasks); knownTasks.current = tasks;
  const eventGeneration = useRef(0); const [eventEpoch, setEventEpoch] = useState(0);
  const forgetTaskRead = useCallback((rootId: string) => {
    const first = cacheScope.current.deny(rootId, knownTasks.current);
    if (first) { eventGeneration.current += 1; setEvents([]); setEventEpoch(eventGeneration.current); }
    setTasks(previous => cacheScope.current.tasks(previous));
    setEvents(previous => cacheScope.current.events(previous));
  }, []);
  const confirmTaskRead = useCallback((rootId: string) => {
    if (cacheScope.current.allow(rootId)) refresh();
  }, [refresh]);
  useEffect(() => {
    dataOwner.current = owner; setTasks([]); setMetrics({}); setEvents([]); setError("");
  }, [owner]);

  useEffect(() => {
    const url = new URL(location.href);
    if (selected) url.searchParams.set('task',selected);
    else url.searchParams.delete('task');
    history.replaceState(null,'',url);
  }, [selected]);
  useEffect(() => {
    api("/auth/me")
      .then(setUser)
      .catch(() => {})
      .finally(() => setInitializing(false));
  }, []);
  useEffect(() => {
    if (!user) return;
    let cancelled = false;
    Promise.all([api<Entity[]>("/tasks"), api("/metrics")])
      .then(([tasks, metrics]) => {
        if (!cancelled) {
          setTasks(cacheScope.current.tasks(tasks));
          setMetrics(metrics);
          setError("");
        }
      })
      .catch((error) => {
        if (!cancelled) setError(error.message);
      });
    return () => {
      cancelled = true;
    };
  }, [user, revision]);
  useEffect(() => {
    if (!user) return;
    let timer: ReturnType<typeof setTimeout> | undefined,
      disposed = false;
    const generation = eventGeneration.current;
    setEvents([]);
    setConnection("connecting");
    api<Entity[]>("/events")
      .then((initial) => {
        if (!disposed && eventGeneration.current === generation) setEvents((previous) => cacheScope.current.events(mergeEvents(previous, initial)));
      })
      .catch((error) => {
        if (!disposed && eventGeneration.current === generation) setError(error.message);
      });
    const source = new EventSource("/api/events/stream");
    source.onopen = () => { if (!disposed && eventGeneration.current === generation) setConnection("connected"); };
    source.onerror = () => { if (!disposed && eventGeneration.current === generation) setConnection("reconnecting"); };
    source.onmessage = (message) => {
      if (disposed || eventGeneration.current !== generation) return;
      try {
        const event = JSON.parse(message.data);
        setEvents((previous) => cacheScope.current.events(mergeEvents(previous, [event])));
      } catch {
        setError("Could not read a runtime event. Refresh and try again.");
      }
      if (!timer)
        timer = setTimeout(() => {
          refresh();
          timer = undefined;
        }, 800);
    };
    const fallback = setInterval(refresh, 15000);
    return () => {
      disposed = true;
      source.close();
      clearInterval(fallback);
      clearTimeout(timer);
    };
  }, [user, refresh, eventEpoch]);
  if (initializing)
    return (
      <div className="loading">
        <Hexagon /> Connecting to the workspace…
      </div>
    );
  if (!user) return <Login onLogin={setUser} />;
  const rootTasks = tasks.filter((task) => !task.parent_id);
  const active = rootTasks.filter(
    (task) => !["completed", "cancelled", "failed"].includes(task.status),
  );
  const currentNav = navigation.find((item) => item.id === page)!;
  const navigate = (page: Page) => {
    setPage(page);
    setSelected(null);
  };
  return (
    <div className="shell">
      <aside className="sidebar">
        <a className="brand" href="#" onClick={() => navigate("overview")}>
          <Hexagon size={28} /> HIVE<span>Workspace</span>
        </a>
        <div className="team-chip">
          <span className="avatar">{user.name?.slice(0, 1)}</span>
          <div>
            <strong>{user.name}</strong>
            <small>{user.role === "admin" ? "Team admin" : "Team member"}</small>
          </div>
          <ChevronRight size={14} />
        </div>
        <nav aria-label="Main navigation">
          {navigation.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              aria-label={label}
              aria-current={page === id ? "page" : undefined}
              title={label}
              className={page === id ? "selected" : ""}
              onClick={() => navigate(id)}
            >
              <Icon size={18} />
              <span>{label}</span>
              {id === "tasks" && active.length > 0 && (
                <small>{active.length}</small>
              )}
            </button>
          ))}
          <a className="coding-navigation" href="/work-screen/"><Hexagon size={18} /><span>Work screen</span></a>
          <a className="coding-navigation" href="/legacy/coding.html"><GitBranch size={18} /><span>Parallel coding</span></a>
        </nav>
        <div className="sidebar-bottom">
          <div className={`connection ${connection}`} role="status">
            <span />
            {connection === "connected"
              ? "Events connected"
              : connection === "reconnecting"
                ? "Reconnecting to events…"
                : "Connecting to events…"}
          </div>
          <button
            aria-label="Sign out"
            title="Sign out"
            disabled={loggingOut}
            onClick={async () => {
              setLoggingOut(true);
              try {
                await post("/auth/logout");
                setUser(null);
                setSelected(null);
                setPage("overview");
                setTasks([]);
                setMetrics({});
                setEvents([]);
              } catch (error) {
                setError((error as Error).message);
              } finally {
                setLoggingOut(false);
              }
            }}
          >
            <LogOut size={16} />
            <span>{loggingOut ? "Signing out…" : "Sign out"}</span>
          </button>
        </div>
      </aside>
      <main>
        <header className="topbar">
          <div>
            <span className="workspace-crumb">Workspace</span><ChevronRight size={13} /> <span title={currentNav.label}>{currentNav.label}</span>
          </div>
          <div>
            <a className="text-button" href="/console/">Hive console</a>
            <button className="icon-button" aria-label="Refresh" onClick={refresh}>
              <RefreshCw size={16} />
            </button>
            <span className="avatar small">{user.name?.slice(0, 1)}</span>
          </div>
        </header>
        {error && (
          <div className="error banner" role="alert">
            {error}
            <button onClick={() => setError("")} aria-label="Dismiss error">
              <X size={15} />
            </button>
          </div>
        )}
        <div className="page-content">
          {selected ? (
            <TaskDetail
              key={JSON.stringify([user.tenant_id, user.user_id, selected])}
              owner={JSON.stringify([user.tenant_id, user.user_id])}
              onReadDenied={(rootId) => { if (dataOwner.current === owner) forgetTaskRead(rootId); }}
              onReadAllowed={(rootId) => { if (dataOwner.current === owner) confirmTaskRead(rootId); }}
              id={selected}
              revision={revision}
              tasks={tasks}
              back={() => setSelected(null)}
              refresh={refresh}
              select={setSelected}
              observe={(id) => {
                const task = tasks.find((item) => item.id === id);
                setObserving(task?.root_id || id);
                setSelected(null);
                setPage("observability");
              }}
            />
          ) : (
            <>
              <div className="page-heading">
                <div>
                  <h1>{currentNav.label}</h1>
                  <p>
                    {
                      {
                        overview: "Track tasks and runtime activity.",
                        tasks: "Follow each objective from progress to evidence and delivery.",
                        observability:
                          "Select a node to see how tasks, workers, tools and evidence connect.",
                        mcp: "Connect MCP servers and choose which tools each worker can use.",
                        goals: "Schedule recurring work.",
                        workflows: "Turn verified methods into reusable workflows.",
                        memories: "Review what the colony has learned from verified results.",
                        capabilities: "Find, build and verify tools for your tasks.",
                        knowledge: "Import, search and cite reference material.",
                        templates:
                          "Save objectives, acceptance criteria and output contracts for reuse.",
                        grants: "Define what the colony can do on your behalf.",
                        credentials: "Manage encrypted credentials for HTTP tools.",
                        settings: "Connect models that support structured output.",
                        team: "Work together while keeping grants and private memories separate.",
                      }[page]
                    }
                  </p>
                </div>
                {["overview", "tasks", "observability"].includes(page) && (
                  <button className="primary" onClick={() => setCreating(true)}>
                    <Plus size={17} />
                    New task
                  </button>
                )}
              </div>
              {page === "overview" && (
                <>
                  <div className="stat-grid">
                    <Stat
                      label="Open tasks"
                      value={String(active.length)}
                      icon={<Activity />}
                    />
                    <Stat
                      label="Delivered tasks"
                      value={String(metrics.completed_tasks || 0)}
                      icon={<FileCheck2 />}
                    />
                    <Stat
                      label="Tokens used"
                      value={number(metrics.tokens_used)}
                      icon={<Cpu />}
                    />
                    <Stat
                      label="Active agents"
                      value={`${metrics.active_workers || 0} / ${metrics.capacity || 1}`}
                      icon={<GitBranch />}
                    />
                  </div>
                  <div className="overview-grid">
                    <section className="panel">
                      <div className="section-heading">
                        <h2>Recent tasks</h2>
                        <button
                          className="text-button"
                          onClick={() => navigate("tasks")}
                        >
                          View all
                          <ArrowUpRight size={14} />
                        </button>
                      </div>
                      <TaskList
                        tasks={rootTasks.slice(0, 6)}
                        select={setSelected}
                      />
                    </section>
                    <section className="panel activity">
                      <div className="section-heading">
                        <h2>Activity</h2>
                        <span
                          className={`live-indicator ${connection}`}
                          role="status"
                        >
                          <span className="live-dot" />
                          {connection === "connected"
                            ? "Live"
                            : connection === "reconnecting"
                              ? "Reconnecting"
                              : "Connecting"}
                        </span>
                      </div>
                      <EventList events={events.slice(-8).reverse()} />
                    </section>
                  </div>
                  {!rootTasks.length && (
                    <section className="mode-explainer">
                      <Hexagon size={38} strokeWidth={1} />
                      <div>
                        <h2>Start with an objective</h2>
                        <p>
                          Set up a model and a grant, then create a task. You can switch between orchestrated, hybrid and hive modes as it runs.
                        </p>
                      </div>
                    </section>
                  )}
                </>
              )}
              {page === "tasks" && (
                <section className="panel">
                  <TaskList tasks={rootTasks} select={setSelected} searchable />
                </section>
              )}
              {page === "observability" && (
                <Suspense
                  fallback={<p className="loading">Loading the colony…</p>}
                >
                  <HiveMonitor
                    tasks={tasks}
                    revision={revision}
                    refresh={refresh}
                    openTask={setSelected}
                    user={user}
                    requestedRoot={observing}
                    onRootChange={setObserving}
                  />
                </Suspense>
              )}
              {page === "mcp" && (
                <MCPSettings
                  revision={revision}
                  refresh={refresh}
                  user={user}
                />
              )}
              {page === "capabilities" && (
                <CapabilityLibrary
                  revision={revision}
                  refresh={refresh}
                  user={user}
                  openMCP={() => navigate("mcp")}
                />
              )}
              {page === "knowledge" && (
                <KnowledgeLibrary
                  revision={revision}
                  refresh={refresh}
                  user={user}
                />
              )}
              {page === "templates" && (
                <TaskTemplates
                  revision={revision}
                  refresh={refresh}
                  user={user}
                  openTask={setSelected}
                />
              )}
              {![
                "overview",
                "tasks",
                "observability",
                "mcp",
                "capabilities",
                "knowledge",
                "templates",
              ].includes(page) && (
                <Resources
                  key={page}
                  page={page}
                  revision={revision}
                  refresh={refresh}
                  user={user}
                />
              )}
            </>
          )}
        </div>
        <footer>
          Hive <span>Explore, verify and reuse what works</span>
          <span>
            CPU {metrics.cpu_percent || 0}% · Memory {metrics.memory_percent || 0}
            %
          </span>
        </footer>
      </main>
      {creating && (
        <CreateTask
          close={() => setCreating(false)}
          done={(task) => {
            setCreating(false);
            refresh();
            setSelected(task.id);
          }}
        />
      )}
    </div>
  );
}

function Stat({
  label,
  value,
  icon,
}: {
  label: string;
  value: string;
  icon: ReactNode;
}) {
  return (
    <div className="stat">
      <div>
        <span>{label}</span>
        {icon}
      </div>
      <strong>{value}</strong>
    </div>
  );
}
