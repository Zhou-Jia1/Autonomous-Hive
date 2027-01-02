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
        setError("收到无法读取的运行事件，请刷新后重试。");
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
        <Hexagon /> 正在连接工作空间…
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
          <Hexagon size={28} /> HIVE<span>工作空间</span>
        </a>
        <div className="team-chip">
          <span className="avatar">{user.name?.slice(0, 1)}</span>
          <div>
            <strong>{user.name}的空间</strong>
            <small>{user.role === "admin" ? "团队管理员" : "团队成员"}</small>
          </div>
          <ChevronRight size={14} />
        </div>
        <nav aria-label="主导航">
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
          <a className="coding-navigation" href="/assistant/"><Hexagon size={18} /><span>数字助理工作台</span></a>
          <a className="coding-navigation" href="/legacy/coding.html"><GitBranch size={18} /><span>并行编码</span></a>
        </nav>
        <div className="sidebar-bottom">
          <div className={`connection ${connection}`} role="status">
            <span />
            {connection === "connected"
              ? "实时事件已连接"
              : connection === "reconnecting"
                ? "实时事件正在重连…"
                : "正在连接实时事件…"}
          </div>
          <button
            aria-label="退出登录"
            title="退出登录"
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
            <span>{loggingOut ? "退出中…" : "退出登录"}</span>
          </button>
        </div>
      </aside>
      <main>
        <header className="topbar">
          <div>
            工作空间 <ChevronRight size={13} /> <span>{currentNav.label}</span>
          </div>
          <div>
            <a className="text-button" href="/enterprise">企业工作台</a>
            <button className="icon-button" aria-label="刷新" onClick={refresh}>
              <RefreshCw size={16} />
            </button>
            <span className="avatar small">{user.name?.slice(0, 1)}</span>
          </div>
        </header>
        {error && (
          <div className="error banner" role="alert">
            {error}
            <button onClick={() => setError("")} aria-label="关闭错误">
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
                  <h1>{page === "overview" ? "工作空间" : currentNav.label}</h1>
                  <p>
                    {
                      {
                        overview: "跟进当前任务与实时运行状态。",
                        tasks: "跟进每个目标的推进、证据与交付。",
                        observability:
                          "让任务、工蜂、工具与证据的关系变得可见。点击节点查看实际执行记录。",
                        mcp: "连接外部 MCP 工具服务，并为动态工蜂限定工具范围。",
                        goals: "让持续关注的事情，在合适的时机自动推进。",
                        workflows: "将经过验证的方法，沉淀为可复用流程。",
                        memories: "每一次验证，都在更新蜂巢的经验。",
                        capabilities: "发现、构建并验证解决问题所需的工具。",
                        knowledge: "导入、检索并引用任务需要的知识资料。",
                        templates:
                          "把成熟目标、验收和输出契约保存为可复用方法。",
                        grants: "设定蜂巢可以持续自主工作的范围。",
                        credentials: "管理 HTTP 工具使用的加密服务凭据。",
                        settings: "连接支持结构化输出的模型服务。",
                        team: "共享协作空间，每位成员保有独立授权与私有记忆。",
                      }[page]
                    }
                  </p>
                </div>
                {["overview", "tasks", "observability"].includes(page) && (
                  <button className="primary" onClick={() => setCreating(true)}>
                    <Plus size={17} />
                    新建任务
                  </button>
                )}
              </div>
              {page === "overview" && (
                <>
                  <div className="stat-grid">
                    <Stat
                      label="待完成任务"
                      value={String(active.length)}
                      icon={<Activity />}
                    />
                    <Stat
                      label="已交付任务"
                      value={String(metrics.completed_tasks || 0)}
                      icon={<FileCheck2 />}
                    />
                    <Stat
                      label="Token 消耗"
                      value={number(metrics.tokens_used)}
                      icon={<Cpu />}
                    />
                    <Stat
                      label="活跃工蜂"
                      value={`${metrics.active_workers || 0} / ${metrics.capacity || 1}`}
                      icon={<GitBranch />}
                    />
                  </div>
                  <div className="overview-grid">
                    <section className="panel">
                      <div className="section-heading">
                        <h2>当前任务</h2>
                        <button
                          className="text-button"
                          onClick={() => navigate("tasks")}
                        >
                          查看全部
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
                        <h2>蜂巢动态</h2>
                        <span
                          className={`live-indicator ${connection}`}
                          role="status"
                        >
                          <span className="live-dot" />
                          {connection === "connected"
                            ? "实时"
                            : connection === "reconnecting"
                              ? "重连中"
                              : "连接中"}
                        </span>
                      </div>
                      <EventList events={events.slice(-8).reverse()} />
                    </section>
                  </div>
                  {!rootTasks.length && (
                    <section className="mode-explainer">
                      <Hexagon size={38} strokeWidth={1} />
                      <div>
                        <h2>从一个目标开始</h2>
                        <p>
                          先配置模型与授权，再创建任务。执行中可以切换编排、混合或蜂巢模式。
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
                  fallback={<p className="loading">正在加载蜂巢画布…</p>}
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
          Hive <span>持续探索 · 验证交付 · 继承经验</span>
          <span>
            CPU {metrics.cpu_percent || 0}% · 内存 {metrics.memory_percent || 0}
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
