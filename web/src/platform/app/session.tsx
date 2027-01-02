// Session: who is signed in, which company/department/position context is
// active, and a client-side mirror of permissions for menus and buttons.
// The mirror is for usability only; the API enforces every request.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import type { ReactNode } from "react";
import { matches, systemOf } from "../core/access.ts";
import { api, ApiClientError } from "../api/client.ts";
import type { ClientSettings } from "../api/client.ts";
import { toast } from "../api/hooks.ts";

export interface Me {
  user: { id: string; name: string; email: string; title: string; color: string; employee_no: string };
  context: { tenant_id: string; user_id: string; company_id: string; dept_id: string; position_id: string; assignment_id?: string; assignment_kind: string; device: string; company?: { short: string; name: string; code: string }; dept?: { name: string; code: string }; position?: { name: string }; assignment_label?: string };
  contexts: Array<{ assignment_id: string; kind: string; company_id: string; dept_id: string; position_id: string; label: string; until: string | null }>;
  roles: Array<{ id: string; name: string; source: { kind: string; label: string; until?: string | null } }>;
  systems: string[];
  grants: string[];
  delegated_in: Array<{ id: string; from_user_id: string; permissions: string[]; end: string; reason: string }>;
  expired_bindings: Array<{ id: string; role_id: string; valid_to: string }>;
  tenant: { name: string; code: string };
}

type Transport = ClientSettings["transport"];
interface Account { user_id: string; tenant_id: string; email: string; name: string; role: string }
interface BackendStatus {
  user: Account;
  contexts: Me["contexts"];
  initialized: boolean;
  can_bootstrap: boolean;
  business_mode: "backend";
}

interface SessionValue {
  me: Me | null;
  backend: BackendStatus | null;
  transport: Transport;
  selectTransport: (transport: Transport) => void;
  loading: boolean;
  error: ApiClientError | null;
  signIn: (userId: string) => Promise<void>;
  signInAccount: (email: string, password: string) => Promise<void>;
  initializeCompany: (companyName: string) => Promise<void>;
  signOut: () => Promise<void>;
  switchContext: (assignmentId: string) => Promise<void>;
  can: (code: string) => boolean;
  canAny: (codes: string[]) => boolean;
  refresh: () => Promise<void>;
  theme: "auto" | "light" | "dark";
  setTheme: (t: "auto" | "light" | "dark") => void;
}

const Ctx = createContext<SessionValue | null>(null);
const KEY = "hy-platform-session"; // Existing contract identities only.
const assignmentKey = (user: Account) => `hy-platform-assignment:${user.tenant_id}:${user.user_id}`;

function demoSession() {
  const sandboxUser = new URLSearchParams(location.search).get("as");
  if (sandboxUser) return { user_id: sandboxUser };
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) ?? "null");
    if (typeof saved?.user_id === "string") return { user_id: saved.user_id, assignment_id: saved.assignment_id };
  } catch { /* optional browser persistence */ }
  return { user_id: "" };
}

type Command =
  | { type: "open" | "refresh" | "logout" }
  | { type: "demo"; userId: string }
  | { type: "login"; email: string; password: string }
  | { type: "bootstrap"; companyName: string }
  | { type: "context"; assignmentId: string };

// Authentication is outside /api/platform/v1. Never persist, queue, or retry credentials.
async function authenticate(command: Extract<Command, { type: "login" }> | null, signal: AbortSignal) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  const timer = setTimeout(abort, api.settings.timeoutMs);
  signal.addEventListener("abort", abort);
  try {
    const response = await fetch(command ? "/api/auth/login" : "/api/auth/logout", {
      method: "POST", credentials: "same-origin", cache: "no-store", redirect: "error", signal: controller.signal,
      headers: { "Content-Type": "application/json",
        ...(!command && api.session.user_id ? { "X-Expected-User-Id": api.session.user_id } : {}) },
      body: command ? JSON.stringify({ email: command.email, password: command.password }) : undefined,
    });
    if (!command && response.status === 401) return;
    if (!response.ok) {
      const invalid = command && [401, 403, 422].includes(response.status);
      throw new ApiClientError(response.status, "AUTH_FAILED", invalid ? "邮箱或密码有误，请重新输入。" :
        command ? "暂时无法登录，请稍后重试。" : "未能确认退出，请重新检查会话。");
    }
    const account = await response.json();
    if (command ? !account?.user_id || !account?.tenant_id : account?.ok !== true) {
      throw new ApiClientError(502, "INVALID_RESPONSE", "未收到有效登录回执，请重新检查会话。");
    }
    return account as Account;
  } catch (error) {
    if (error instanceof ApiClientError) throw error;
    throw new ApiClientError(0, "NETWORK", "无法确认登录状态，请检查网络并重新检查会话。");
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", abort);
  }
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [backend, setBackend] = useState<BackendStatus | null>(null);
  const [transport, setTransport] = useState(api.settings.transport);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<ApiClientError | null>(null);
  const [theme, setThemeState] = useState<"auto" | "light" | "dark">(() => { try { return (localStorage.getItem("hy-theme") as "auto") ?? "auto"; } catch { return "auto"; } });
  const pending = useRef<AbortController | null>(null);
  const active = useRef<BackendStatus | null>(null);
  const showStatus = (value: BackendStatus | null) => { active.current = value; setBackend(value); };

  const run = useCallback(async (command: Command) => {
    const mode = api.settings.transport;
    if (command.type === "demo" && mode !== "contract") return;
    if ((command.type === "login" || command.type === "bootstrap") && mode !== "backend") return;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    const { signal } = controller;
    let session = api.session;
    const current = () => !signal.aborted && api.session === session && api.settings.transport === mode;
    const select = (user_id: string, assignment_id?: string) => {
      session = { device: session.device, user_id, assignment_id };
      api.session = session;
    };
    setLoading(true);
    setError(null);
    if (command.type !== "refresh") setMe(null);
    try {
      if (command.type === "open") {
        showStatus(null);
        const initial = mode === "contract" ? demoSession() : { user_id: "" };
        select(initial.user_id, initial.assignment_id);
      }
      if (command.type === "logout") {
        if (mode === "backend") await authenticate(null, signal);
        if (!current()) return;
        api.clearUserLocalData(session.user_id);
        try {
          if (mode === "contract") localStorage.removeItem(KEY);
          else if (active.current) sessionStorage.removeItem(assignmentKey(active.current.user));
        } catch { /* optional browser persistence */ }
        showStatus(null);
        select("");
        location.hash = "#/";
        return;
      }
      if (mode === "contract") {
        if (command.type === "demo") {
          if (session.user_id && session.user_id !== command.userId) api.clearUserLocalData(session.user_id);
          select(command.userId);
        }
        if (!session.user_id) return;
        if (command.type === "context") select(session.user_id, command.assignmentId);
        const key = `hy-platform-me:${session.user_id}:${session.assignment_id ?? ""}`;
        let data: Me | null = null;
        try {
          data = await api.get<Me>("/me", undefined, signal);
          if (!current()) return;
          try { localStorage.setItem(key, JSON.stringify(data)); } catch { /* storage unavailable */ }
        } catch (failure) {
          if (!current()) return;
          if ((failure as ApiClientError).code === "OFFLINE") {
            try { data = JSON.parse(localStorage.getItem(key) ?? "null"); } catch { /* invalid cache */ }
          }
          if (!data || data.user.id !== session.user_id) throw failure;
          toast("warning", "演示离线模式", "显示上次登录时的演示身份与权限。");
        }
        try { localStorage.setItem(KEY, JSON.stringify({ user_id: session.user_id, assignment_id: session.assignment_id })); } catch { /* storage unavailable */ }
        setMe(data);
      } else {
        if (command.type === "login") {
          const account = await authenticate(command, signal);
          if (!current() || !account) return;
          select(account.user_id);
        }
        if (command.type === "bootstrap") {
          const status = active.current;
          if (!status?.can_bootstrap || status.initialized || status.user.role !== "admin" ||
              status.user.user_id !== session.user_id || !command.companyName) {
            throw new ApiClientError(422, "INVALID_BOOTSTRAP", "请确认管理员身份并填写公司全称。");
          }
          await api.request("POST", "/org/bootstrap", { body: { company_name: command.companyName }, retries: 0, signal });
          if (!current()) return;
        }
        const status = await api.request<BackendStatus>("GET", "/session/status", { retries: 0, signal });
        if (!current()) return;
        if (status?.business_mode !== "backend" || !status.user?.user_id || !status.user.tenant_id ||
            !Array.isArray(status.contexts) || (session.user_id && status.user.user_id !== session.user_id)) {
          throw new ApiClientError(409, "SESSION_CHANGED", "登录身份无法核对，请重新检查会话。");
        }
        const user = status.user;
        showStatus(status);
        let assignment = command.type === "context" ? command.assignmentId : session.assignment_id;
        if (!assignment) {
          try { assignment = sessionStorage.getItem(assignmentKey(user)) ?? undefined; } catch { /* optional */ }
        }
        if (!status.contexts.some((item) => item.assignment_id === assignment)) {
          if (command.type === "context") throw new ApiClientError(403, "ASSIGNMENT_INVALID", "该任职已失效，请重新检查会话。");
          assignment = status.contexts[0]?.assignment_id;
        }
        select(user.user_id, assignment);
        if (!assignment) { setMe(null); return; }
        const data = await api.request<Me>("GET", "/me", { retries: 0, signal });
        if (!current()) return;
        if (data?.user?.id !== user.user_id || data.context?.user_id !== user.user_id ||
            data.context.tenant_id !== user.tenant_id || data.context.assignment_id !== assignment) {
          throw new ApiClientError(409, "SESSION_CHANGED", "登录账号、组织或岗位已变动，请重新检查会话。");
        }
        try { sessionStorage.setItem(assignmentKey(user), assignment); } catch { /* optional */ }
        setMe(data);
      }
      if (command.type === "demo" || command.type === "login" || command.type === "bootstrap") location.hash = "#/";
      if (command.type === "context") toast("info", "已切换任职上下文", "菜单、数据范围与可执行操作已按新岗位重新计算");
    } catch (failure) {
      if (!current()) return;
      const err = failure instanceof ApiClientError ? failure : new ApiClientError(500, "SESSION_FAILED", "无法读取当前身份。");
      setMe(null);
      if (mode === "backend" && (err.status === 401 || err.code === "SESSION_CHANGED")) {
        showStatus(null);
        select("");
        if (err.status === 401 && err.code !== "AUTH_FAILED" && command.type === "open") return;
      }
      setError(err);
    } finally {
      if (current()) setLoading(false);
    }
  }, []);

  useEffect(() => {
    let mode = api.settings.transport;
    api.session = { user_id: "", device: window.matchMedia("(max-width: 767px)").matches ? "mobile" : window.matchMedia("(max-width: 1279px)").matches ? "tablet" : "desktop" };
    const unsubscribe = api.subscribe(() => {
      if (api.settings.transport === mode) return;
      mode = api.settings.transport;
      setTransport(mode);
      void run({ type: "open" });
    });
    api.onExpired = () => {
      if (mode !== "backend" || !api.session.user_id) return;
      pending.current?.abort();
      api.session = { user_id: "", device: api.session.device };
      setMe(null);
      showStatus(null);
      setLoading(false);
      setError(new ApiClientError(401, "EXPIRED", "登录已失效或账号已更换，请重新登录。"));
    };
    void run({ type: "open" });
    return () => { pending.current?.abort(); api.onExpired = null; unsubscribe(); };
  }, [run]);

  useEffect(() => {
    const root = document.documentElement;
    if (theme === "auto") root.removeAttribute("data-theme"); else root.setAttribute("data-theme", theme);
  }, [theme]);

  const value = useMemo<SessionValue>(() => ({
    me, loading, error, backend, transport,
    selectTransport: (next) => api.saveSettings({ transport: next, forceOffline: false }),
    signIn: (userId) => run({ type: "demo", userId }),
    signInAccount: (email, password) => run({ type: "login", email, password }),
    initializeCompany: (companyName) => run({ type: "bootstrap", companyName }),
    signOut: () => run({ type: "logout" }),
    switchContext: (assignmentId) => run({ type: "context", assignmentId }),
    can: (code) => !!me && clientCan(me, code),
    canAny: (codes) => !!me && codes.some((c) => clientCan(me, c)),
    refresh: () => run({ type: "refresh" }),
    theme,
    setTheme: (t) => { setThemeState(t); try { localStorage.setItem("hy-theme", t); } catch { /* ignore */ } },
  }), [me, loading, error, run, theme, backend, transport]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function clientCan(me: Me, code: string): boolean {
  const [entity] = code.split(":");
  if (entity === "menu") { const s = code.split(":")[1]; return me.systems.includes(s) || s === "*"; }
  if (entity !== "ai" && entity.includes(".") && !me.systems.includes(systemOf(entity))) return false;
  return me.grants.some((g) => matches(g, code));
}

export function useSession(): SessionValue {
  const v = useContext(Ctx);
  if (!v) throw new Error("SessionProvider missing");
  return v;
}

// ---------------------------------------------------------------- router
function parse() {
  const raw = location.hash.replace(/^#/, "") || "/";
  const [path, qs = ""] = raw.split("?");
  return { path, parts: path.split("/").filter(Boolean), query: Object.fromEntries(new URLSearchParams(qs)) };
}
let current = parse();
const routeListeners = new Set<() => void>();
if (typeof window !== "undefined") window.addEventListener("hashchange", () => { current = parse(); routeListeners.forEach((l) => l()); });

export function useRoute() {
  return useSyncExternalStore((fn) => { routeListeners.add(fn); return () => routeListeners.delete(fn); }, () => current);
}

export function navigate(hash: string) {
  const dirty = (window as unknown as { __dirty?: boolean }).__dirty;
  if (dirty && !window.confirm("有未保存的修改，确定离开吗？")) return;
  if (location.hash === hash) { current = parse(); routeListeners.forEach((l) => l()); return; }
  location.hash = hash;
}

export function recordHref(entity: string, id: string) {
  return `#/r/${entity}/${id}`;
}
