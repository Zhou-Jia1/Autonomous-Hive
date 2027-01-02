// Data hooks: cancellable loads with retry, mutations with duplicate-click
// protection and accurate success / failure / still-processing feedback.
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { api, ApiClientError } from "./client.ts";

export interface Toast { id: number; kind: "success" | "error" | "warning" | "info" | "pending"; title: string; detail?: string; requestId?: string }
let toasts: Toast[] = [];
let seq = 0;
const toastListeners = new Set<() => void>();
export function toast(kind: Toast["kind"], title: string, detail?: string, requestId?: string, ttl = kind === "error" ? 8000 : 4000): number {
  const id = ++seq;
  toasts = [...toasts, { id, kind, title, detail, requestId }].slice(-5);
  toastListeners.forEach((l) => l());
  if (ttl > 0) setTimeout(() => dismissToast(id), ttl);
  return id;
}
export function dismissToast(id: number) {
  toasts = toasts.filter((t) => t.id !== id);
  toastListeners.forEach((l) => l());
}
export function useToasts(): Toast[] {
  return useSyncExternalStore((fn) => { toastListeners.add(fn); return () => toastListeners.delete(fn); }, () => toasts);
}

export function useClient() {
  return useSyncExternalStore((fn) => api.subscribe(fn), () => api.settings);
}

export interface Loadable<T> { data: T | undefined; error: ApiClientError | null; loading: boolean; reload: () => void; setData: (d: T) => void }

export function useApi<T>(path: string | null, query?: Record<string, unknown>, deps: unknown[] = []): Loadable<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<ApiClientError | null>(null);
  const [loading, setLoading] = useState(!!path);
  const [tick, setTick] = useState(0);
  const key = path ? `${path}|${JSON.stringify(query ?? {})}|${api.session.user_id}|${api.session.assignment_id}` : "";
  useEffect(() => {
    if (!path) { setLoading(false); return; }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    api.get<T>(path, query, controller.signal)
      .then((d) => { if (!controller.signal.aborted) setData(d); })
      .catch((e: ApiClientError) => { if (!controller.signal.aborted && e.code !== "ABORTED") setError(e); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, tick, ...deps]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { data, error, loading, reload, setData };
}

/** Run a mutation once at a time; reports pending → success/failure precisely. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const run = useCallback(async <T,>(fn: () => Promise<T>, opts: { success?: string | ((r: T) => string); pending?: string; silentError?: boolean } = {}): Promise<T | undefined> => {
    if (running.current) return undefined;
    running.current = true;
    setBusy(true);
    const pendingId = opts.pending ? toast("pending", opts.pending, "处理中，请勿重复提交", undefined, 0) : 0;
    try {
      const result = await fn();
      if (opts.success) toast("success", typeof opts.success === "function" ? opts.success(result) : opts.success);
      return result;
    } catch (error) {
      const e = error as ApiClientError;
      if (e.code === "QUEUED_OFFLINE") toast("warning", "已离线保存", e.message);
      else if (e.code === "TIMEOUT") toast("warning", "结果未知：请求超时", "操作可能仍在处理。请刷新核对后再决定是否重试（重试使用同一幂等键，不会重复执行）。", e.requestId);
      else if (!opts.silentError) toast("error", e.message || "操作失败", e.fields?.length > 1 ? e.fields.map((f) => f.message).join("；") : e.code ? `错误码 ${e.code}` : undefined, e.requestId);
      throw e;
    } finally {
      if (pendingId) dismissToast(pendingId);
      running.current = false;
      setBusy(false);
    }
  }, []);
  return { run, busy };
}

/** Warn before leaving with unsaved edits (browser close + in-app navigation). */
const dirtyForms = new Set<symbol>();
export function useUnsaved(dirty: boolean) {
  const token = useRef(Symbol("form"));
  const handler = useCallback((e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; }, []);
  const clear = useCallback(() => {
    if (!dirtyForms.delete(token.current)) return;
    window.removeEventListener("beforeunload", handler);
    (window as unknown as { __dirty?: boolean }).__dirty = dirtyForms.size > 0;
  }, [handler]);
  useEffect(() => {
    if (!dirty) return;
    dirtyForms.add(token.current);
    window.addEventListener("beforeunload", handler);
    (window as unknown as { __dirty?: boolean }).__dirty = true;
    return clear;
  }, [dirty, handler, clear]);
  return clear;
}

export function useMediaQuery(query: string): boolean {
  const get = () => typeof window !== "undefined" && window.matchMedia(query).matches;
  const [match, setMatch] = useState(get);
  useEffect(() => {
    const m = window.matchMedia(query);
    const fn = () => setMatch(m.matches);
    m.addEventListener("change", fn);
    return () => m.removeEventListener("change", fn);
  }, [query]);
  return match;
}
