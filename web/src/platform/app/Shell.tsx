import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import type { ComponentType, ReactNode } from "react";
import { Bell, Bot, CheckCheck, ChevronRight, Command, ExternalLink, Home, Inbox, LogOut, Menu, Moon, Search, Settings2, Sun, SunMoon, WifiOff } from "lucide-react";
import { api } from "../api/client.ts";
import { useApi, useClient, useMediaQuery } from "../api/hooks.ts";
import { Avatar, Button, Denied, Dropdown, Empty, Skeleton, Tag, Toasts } from "../ui/kit.tsx";
import { iconFor } from "../ui/icons.ts";
import { MODULES, SECTIONS, moduleByKey } from "./nav.ts";
import type { NavItem, NavModule } from "./nav.ts";
import { navigate, useRoute, useSession } from "./session.tsx";
import { maybeEntity } from "../core/registry.ts";

function lazyNamed<M>(loader: () => Promise<M>, name: keyof M): ComponentType {
  return lazy(async () => ({ default: (await loader())[name] as unknown as ComponentType }));
}

const Work = () => import("../pages/Work.tsx");
const Entity = () => import("../pages/entity/EntityWorkspace.tsx");
const Ai = () => import("../pages/ai/Chat.tsx");
const Kb = () => import("../pages/ai/Knowledge.tsx");
const Test = () => import("../pages/ai/Testing.tsx");
const Studio = () => import("../pages/studio/Studio.tsx");
const Wf = () => import("../pages/studio/WorkflowDesigner.tsx");
const Canvas = () => import("../pages/studio/Canvas.tsx");
const Gov = () => import("../pages/gov/Governance.tsx");
const Plat = () => import("../pages/gov/Platform.tsx");
const Biz = () => import("../pages/biz/Business.tsx");
const Ops = () => import("../pages/biz/Operations.tsx");
const Del = () => import("../pages/delivery/Delivery.tsx");

const HomePage = lazyNamed(Work, "Home");
const InboxPage = lazyNamed(Work, "InboxPage");
const NotificationsPage = lazyNamed(Work, "NotificationsPage");
const SearchPage = lazyNamed(Work, "SearchPage");
const EntityWorkspace = lazy(async () => ({ default: (await Entity()).EntityWorkspace }));
const RecordPage = lazy(async () => ({ default: (await Entity()).RecordPage }));

export const PAGES: Record<string, ComponentType> = {
  "ai.chat": lazyNamed(Ai, "ChatPage"), "ai.assistants": lazyNamed(Ai, "AssistantsPage"), "ai.prompts": lazyNamed(Ai, "PromptsPage"), "ai.gateway": lazyNamed(Ai, "GatewayPage"), "ai.runs": lazyNamed(Ai, "RunsPage"),
  "kb.bases": lazyNamed(Kb, "BasesPage"), "kb.debug": lazyNamed(Kb, "DebugPage"), "kb.jobs": lazyNamed(Kb, "JobsPage"), "kb.eval": lazyNamed(Kb, "EvalPage"),
  "test.cases": lazyNamed(Test, "CasesPage"), "test.generate": lazyNamed(Test, "GeneratePage"), "test.suites": lazyNamed(Test, "SuitesPage"), "test.runs": lazyNamed(Test, "RunsPage"), "test.defects": lazyNamed(Test, "DefectsPage"), "test.ci": lazyNamed(Test, "CiPage"),
  "studio.hub": lazyNamed(Studio, "HubPage"), "studio.forms": lazyNamed(Studio, "FormsPage"), "studio.numbering": lazyNamed(Studio, "NumberingPage"), "studio.codegen": lazyNamed(Studio, "CodegenPage"),
  "studio.workflow": lazyNamed(Wf, "WorkflowPage"), "studio.layout": lazyNamed(Canvas, "LayoutPage"), "studio.print": lazyNamed(Canvas, "PrintPage"),
  "org.structure": lazyNamed(Gov, "OrgPage"), "org.systems": lazyNamed(Gov, "SystemsPage"), "iam.roles": lazyNamed(Gov, "RolesPage"), "iam.effective": lazyNamed(Gov, "EffectivePage"), "iam.data": lazyNamed(Gov, "DataPermPage"), "iam.policies": lazyNamed(Gov, "PoliciesPage"), "iam.delegation": lazyNamed(Gov, "DelegationPage"),
  "core.monitor": lazyNamed(Plat, "MonitorPage"), "core.audit": lazyNamed(Plat, "AuditPage"), "core.backup": lazyNamed(Plat, "BackupPage"), "core.notify": lazyNamed(Plat, "NotifyPage"), "core.settings": lazyNamed(Plat, "SettingsPage"), "core.instances": lazyNamed(Plat, "InstancesPage"),
  "ext.docs": lazyNamed(Plat, "DocsPage"), "ext.im": lazyNamed(Plat, "ImPage"), "ext.screen": lazyNamed(Plat, "ScreenPage"), "ext.deliveries": lazyNamed(Plat, "DeliveriesPage"), "ext.import": lazyNamed(Plat, "ImportPage"), "ext.tenancy": lazyNamed(Plat, "TenancyPage"), "ext.services": lazyNamed(Plat, "ServicesPage"),
  "erp.stock": lazyNamed(Biz, "StockPage"), "erp.costing": lazyNamed(Biz, "CostingPage"), "mes.monitor": lazyNamed(Biz, "MesMonitorPage"), "mes.trace": lazyNamed(Biz, "TracePage"), "fin.ledger": lazyNamed(Biz, "LedgerPage"), "crm.profile": lazyNamed(Biz, "ProfilePage"), "crm.analytics": lazyNamed(Biz, "SalesAnalyticsPage"), "svc.analysis": lazyNamed(Biz, "ServiceAnalysisPage"),
  "sched.roster": lazyNamed(Ops, "RosterPage"), "sched.stats": lazyNamed(Ops, "AttendanceStatsPage"), "pm.gantt": lazyNamed(Ops, "GanttPage"), "pm.report": lazyNamed(Ops, "ProjectReportPage"), "shop.storefront": lazyNamed(Ops, "StorefrontPage"), "office.hub": lazyNamed(Ops, "OfficeHubPage"), "mobile.app": lazyNamed(Ops, "MobilePage"), "device.center": lazyNamed(Ops, "DevicePage"),
  "delivery.matrix": lazyNamed(Del, "MatrixPage"), "delivery.flows": lazyNamed(Del, "FlowsPage"), "delivery.contract": lazyNamed(Del, "ContractPage"), "delivery.assessment": lazyNamed(Del, "AssessmentPage"),
};

const AiDrawer = lazy(async () => ({ default: (await Ai()).AssistantDrawer }));

export function visibleItems(m: NavModule, can: (c: string) => boolean): NavItem[] {
  return m.items.filter((i) => (i.entity ? can(`${i.entity}:read`) : i.perm ? can(i.perm) : true));
}

export function Shell() {
  const { me, can, signOut, switchContext, theme, setTheme } = useSession();
  const route = useRoute();
  const settings = useClient();
  const [expanded, setExpanded] = useState(false);
  const [aiOpen, setAiOpen] = useState(false);
  const [palette, setPalette] = useState(false);
  const [openModules, setOpenModules] = useState<Record<string, boolean>>({});
  const small = useMediaQuery("(max-width: 1279px)");
  const notif = useApi<{ unread: number }>("/notifications", { unread: "1" }, [route.path]);
  const inbox = useApi<{ tasks: unknown[] }>("/inbox", undefined, [route.path]);
  const [online, setOnline] = useState(api.online);
  useEffect(() => {
    // Flush only on an offline → online transition; client change events also fire for queue writes.
    let was = api.online;
    const on = () => { const now = api.online; setOnline(now); if (now && !was && api.queue().some((q) => q.status === "pending")) void api.flushQueue(); was = now; };
    window.addEventListener("online", on); window.addEventListener("offline", on);
    const unsub = api.subscribe(on);
    return () => { window.removeEventListener("online", on); window.removeEventListener("offline", on); unsub(); };
  }, []);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setPalette(true); }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "j") { e.preventDefault(); setAiOpen((o) => !o); }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);
  useEffect(() => { setExpanded(false); }, [route.path]);

  const activeModule = route.parts[0] === "m" ? route.parts[1] : route.parts[0] === "r" ? MODULES.find((m) => m.items.some((i) => i.entity === route.parts[1]))?.key : undefined;
  const modules = useMemo(() => MODULES.map((m) => ({ m, items: visibleItems(m, can) })).filter((x) => x.items.length), [can]);
  if (!me) return null;
  const queued = api.queue().length;
  const tasks = inbox.data?.tasks.length ?? 0;

  return (
    <div className={`shell${expanded ? " expanded" : ""}`}>
      <a className="sr-only" href="#main">跳到主要内容</a>
      <aside className="sidebar" aria-label="主导航">
        <div className="brand"><span className="logo">衡</span><span className="brand-text">衡远协同平台<small>{me.tenant.name}</small></span></div>
        <nav className="nav">
          <NavLink icon={Home} label="工作台" href="#/" active={route.path === "/"} />
          <NavLink icon={Inbox} label="待办中心" href="#/inbox" active={route.parts[0] === "inbox"} count={tasks} />
          <NavLink icon={Bell} label="消息通知" href="#/notifications" active={route.parts[0] === "notifications"} count={notif.data?.unread} />
          {SECTIONS.filter((s) => s.key !== "work").map((s) => {
            const list = modules.filter((x) => x.m.section === s.key);
            if (!list.length) return null;
            return (
              <div className="nav-section" key={s.key}>
                <div className="label">{s.label}</div>
                {s.key === "ai" && <NavLink icon={Bot} label="数字助理工作台" href="/assistant/" active={false} />}
                {list.map(({ m, items }) => {
                  const Icon = iconFor(m.icon);
                  const open = openModules[m.key] ?? activeModule === m.key;
                  return (
                    <div key={m.key}>
                      <button className={`nav-item${activeModule === m.key ? " active" : ""}`} aria-expanded={open} onClick={() => { if (small && !expanded) { navigate(`#/m/${m.key}/${items[0].key}`); return; } setOpenModules((o) => ({ ...o, [m.key]: !open })); }} title={m.label}>
                        <Icon size={17} /><span>{m.label}</span><ChevronRight size={14} style={{ marginLeft: "auto", transform: open ? "rotate(90deg)" : undefined, transition: "transform .15s" }} className="hide-collapsed" />
                      </button>
                      {open && <div className="nav-sub">{items.map((i) => <a key={i.key} className={`nav-item${route.parts[1] === m.key && route.parts[2] === i.key ? " active" : ""}`} href={`#/m/${m.key}/${i.key}`}><span>{i.label || maybeEntity(i.entity ?? "")?.name}</span></a>)}</div>}
                    </div>
                  );
                })}
              </div>
            );
          })}
        </nav>
        <div className="sidebar-foot">{api.settings.transport === "contract" ? "数据源：浏览器契约模拟" : "数据源：后端 /api/platform/v1"}</div>
      </aside>
      <header className="topbar">
        <Button kind="ghost" icon={<Menu size={18} />} aria-label="展开导航" onClick={() => setExpanded((x) => !x)} className={small ? "" : "hide-sm"} />
        <div className="search">
          <Search size={15} />
          <input aria-label="全局搜索" placeholder="搜索单据、客户、物料、知识…（支持中英文）" onKeyDown={(e) => { if (e.key === "Enter") navigate(`#/search?q=${encodeURIComponent((e.target as HTMLInputElement).value)}`); }} onFocus={(e) => { if (route.parts[0] === "search") e.currentTarget.select(); }} />
          <kbd>Ctrl K</kbd>
        </div>
        <div className="grow" />
        {!online && <Tag tone="warning" title="离线：可读缓存的页面，部分操作进入待同步队列"><WifiOff size={12} /> 离线{queued ? ` · ${queued} 待同步` : ""}</Tag>}
        {online && queued > 0 && <Button size="sm" onClick={() => void api.flushQueue()}>同步 {queued} 项</Button>}
        <span className={`mode-badge${settings.transport === "backend" ? " live" : ""} hide-sm`} title="平台业务接口的数据来源">{settings.transport === "backend" ? "实时业务" : "契约模拟数据"}</span>
        <Button kind="ghost" icon={<Bot size={18} />} aria-label="AI 助手（Ctrl+J）" title="AI 助手（Ctrl+J）" onClick={() => setAiOpen(true)} />
        <Button kind="ghost" icon={<Bell size={18} />} aria-label={`消息通知，${notif.data?.unread ?? 0} 条未读`} onClick={() => navigate("#/notifications")} className="hide-sm" />
        <Dropdown align="right" kind="ghost" label={<span className="row" style={{ gap: 8 }}><Avatar name={me.user.name} color={me.user.color} /><span className="who hide-sm" style={{ textAlign: "left", lineHeight: 1.2 }}><b style={{ fontSize: 12.5, display: "block" }}>{me.user.name}</b><span className="xs muted">{me.context.company?.short} · {me.context.dept?.name} · {me.context.position?.name}</span></span></span>}>
          {(close) => (
            <>
              <div className="hd">切换任职上下文（公司 / 部门 / 岗位）</div>
              {me.contexts.map((c) => (
                <button key={c.assignment_id} onClick={() => { close(); void switchContext(c.assignment_id); }} aria-current={c.position_id === me.context.position_id && c.company_id === me.context.company_id}>
                  <CheckCheck size={14} style={{ opacity: c.position_id === me.context.position_id && c.company_id === me.context.company_id ? 1 : 0 }} />
                  <span className="grow">{c.label}{c.kind !== "primary" && <span className="pill" style={{ marginLeft: 6 }}>{{ concurrent: "兼岗", temporary: "借调", acting: "代理" }[c.kind]}{c.until ? ` 至 ${c.until}` : ""}</span>}</span>
                </button>
              ))}
              <div className="sep" />
              <button onClick={() => { close(); navigate("#/m/iam/effective"); }}><Settings2 size={14} />我的有效权限</button>
              <button onClick={() => { close(); setTheme(theme === "auto" ? "dark" : theme === "dark" ? "light" : "auto"); }}>{theme === "dark" ? <Moon size={14} /> : theme === "light" ? <Sun size={14} /> : <SunMoon size={14} />}主题：{{ auto: "跟随系统", dark: "深色", light: "浅色" }[theme]}</button>
              <button onClick={() => { close(); setPalette(true); }}><Command size={14} />命令面板（Ctrl+K）</button>
              <a href="enterprise.html" onClick={close}><ExternalLink size={14} />现有企业工作台（已发布）</a>
              <a href="/assistant/" onClick={close}><Bot size={14} />数字助理工作台</a>
              <a href="coding.html" onClick={close}><ExternalLink size={14} />并行编码工作台</a>
              <div className="sep" />
              <button onClick={() => { close(); signOut(); }}><LogOut size={14} />切换演示身份 / 退出</button>
            </>
          )}
        </Dropdown>
      </header>
      <main className="main" id="main" tabIndex={-1}>
        <Suspense fallback={<div className="page"><Skeleton rows={8} /></div>}>
          <Outlet />
        </Suspense>
      </main>
      <nav className="bottom-nav" aria-label="移动端导航">
        <button className={route.path === "/" ? "on" : ""} onClick={() => navigate("#/")}><Home size={19} />工作台</button>
        <button className={route.parts[0] === "inbox" ? "on" : ""} onClick={() => navigate("#/inbox")}><Inbox size={19} />待办{tasks > 0 && <span className="dot">{tasks}</span>}</button>
        <button onClick={() => setAiOpen(true)}><Bot size={19} />助手</button>
        <button className={route.parts[1] === "mobile" ? "on" : ""} onClick={() => navigate("#/m/mobile/app")}><CheckCheck size={19} />打卡</button>
        <button onClick={() => setExpanded(true)}><Menu size={19} />全部</button>
      </nav>
      {aiOpen && <Suspense fallback={null}><AiDrawer onClose={() => setAiOpen(false)} /></Suspense>}
      {!aiOpen && <button className="ai-fab no-print" aria-label="打开 AI 助手" title="AI 助手（Ctrl+J）" onClick={() => setAiOpen(true)}><Bot size={22} /></button>}
      {palette && <Palette onClose={() => setPalette(false)} modules={modules.map((x) => ({ ...x.m, items: x.items }))} />}
      <Toasts />
    </div>
  );
}

function NavLink({ icon: Icon, label, href, active, count }: { icon: typeof Home; label: string; href: string; active: boolean; count?: number }) {
  return <a className={`nav-item${active ? " active" : ""}`} href={href} title={label}><Icon size={17} /><span>{label}</span>{!!count && <span className="count">{count}</span>}</a>;
}

function Outlet() {
  const route = useRoute();
  const { can } = useSession();
  const [a, b, c] = route.parts;
  let page: ReactNode;
  if (!a) page = <HomePage />;
  else if (a === "inbox") page = <InboxPage />;
  else if (a === "notifications") page = <NotificationsPage />;
  else if (a === "search") page = <SearchPage />;
  else if (a === "r" && b && c) page = <RecordPage entity={b} id={c} key={`${b}/${c}`} />;
  else if (a === "m" && b) {
    // Items resolve by nav key, page key or entity key, so links like #/m/erp/erp.stock also work.
    const match = (i: NavModule["items"][number]) => i.key === c || i.page === c || i.entity === c;
    const m = (moduleByKey(b) && (!c || moduleByKey(b)!.items.some(match)) ? moduleByKey(b) : undefined) ?? (c ? MODULES.find((x) => x.items.some(match)) : undefined);
    if (!m) page = <Empty title="页面不存在" />;
    else {
      const items = visibleItems(m, can);
      const item = items.find(match) ?? (c ? undefined : items[0]);
      if (!item) page = m.items.some(match) ? <div className="page"><Denied /></div> : <Empty title="页面不存在" />;
      else if (item.entity) page = <EntityWorkspace entity={item.entity} module={m} key={item.entity} />;
      else {
        const P = PAGES[item.page!];
        page = P ? <P key={item.page} /> : <Empty title="页面建设中" />;
      }
    }
  } else page = <Empty title="页面不存在" />;
  return <>{page}</>;
}

function Palette({ onClose, modules }: { onClose: () => void; modules: NavModule[] }) {
  const [q, setQ] = useState("");
  const [i, setI] = useState(0);
  const all = modules.flatMap((m) => m.items.map((it) => ({ label: `${m.label} / ${it.label || maybeEntity(it.entity ?? "")?.name}`, href: `#/m/${m.key}/${it.key}` })));
  const list = [{ label: "工作台", href: "#/" }, { label: "待办中心", href: "#/inbox" }, ...all].filter((x) => !q || x.label.toLowerCase().includes(q.toLowerCase())).slice(0, 12);
  const go = (href: string) => { onClose(); navigate(href); };
  return (
    <div className="overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }} style={{ alignItems: "flex-start", paddingTop: "12vh" }}>
      <div className="modal" role="dialog" aria-label="命令面板">
        <div className="bd" style={{ padding: 10 }}>
          <input className="input" autoFocus placeholder="跳转到页面，或输入关键词后回车全局搜索" value={q} onChange={(e) => { setQ(e.target.value); setI(0); }} onKeyDown={(e) => {
            if (e.key === "Escape") onClose();
            if (e.key === "ArrowDown") setI((x) => Math.min(list.length - 1, x + 1));
            if (e.key === "ArrowUp") setI((x) => Math.max(0, x - 1));
            if (e.key === "Enter") go(list[i]?.href ?? `#/search?q=${encodeURIComponent(q)}`);
          }} />
          <div className="col" style={{ gap: 2, marginTop: 8 }} role="listbox">
            {list.map((x, k) => <button key={x.href} role="option" aria-selected={k === i} className={`btn ghost${k === i ? " on" : ""}`} style={{ justifyContent: "flex-start", background: k === i ? "var(--primary-soft)" : undefined }} onMouseEnter={() => setI(k)} onClick={() => go(x.href)}>{x.label}</button>)}
            {q && <button className="btn ghost" style={{ justifyContent: "flex-start" }} onClick={() => go(`#/search?q=${encodeURIComponent(q)}`)}><Search size={14} />全局搜索“{q}”</button>}
          </div>
        </div>
      </div>
    </div>
  );
}
