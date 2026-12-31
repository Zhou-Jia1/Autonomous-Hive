import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ApiRequestError, bindWorkspaceViewer, type Entity } from "./api";
import { workspaceRequest } from "./workspace-read";

const identity = (user: Entity) => JSON.stringify([user.tenant_id, user.user_id || user.id, user.role]);

function checkedIdentity(value: Entity) {
  if (!value?.tenant_id || !(value.user_id || value.id)) {
    throw new ApiRequestError("The session response was incomplete. Reconnect to continue.", 502);
  }
  return value;
}

/** All workspaces start with server identity, never a browser seed or cached profile. */
export function useWorkspaceAccount() {
  const [user, setUser] = useState<Entity | null>(null);
  const [booting, setBooting] = useState(true);
  const [error, setError] = useState("");
  const login = useCallback((value: Entity) => {
    setUser(checkedIdentity(value));
    setError("");
  }, []);
  const expire = useCallback((message = "Your session expired. Sign in again to continue. Background tasks retain their state.") => {
    setUser(null);
    setError(message);
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void workspaceRequest("/auth/me", { signal }).then(value => {
      if (!signal.aborted) login(value);
    }).catch(fault => {
      if (!signal.aborted && !(fault instanceof ApiRequestError && fault.status === 401)) setError(fault.message);
    }).finally(() => { if (!signal.aborted) setBooting(false); });
    return () => controller.abort();
  }, [login]);
  return { user, booting, error, login, expire };
}

/** Another tab can replace the shared session cookie without closing our page. */
export function useAccountGuard(user: Entity, expire: (message?: string) => void, heartbeat = true) {
  const owner = identity(user);
  const onExpire = useRef(expire);
  onExpire.current = expire;
  const userId = user.user_id || user.id;
  useLayoutEffect(() => bindWorkspaceViewer(userId, () => {
    onExpire.current("The account changed. Sign in again to continue.");
  }), [owner, userId]);
  const probe = useRef<() => void>(() => {});
  useEffect(() => {
    let pending: AbortController | undefined;
    let active = true;
    const invalidate = () => {
      active = false;
      onExpire.current("Your account or permissions changed. Sign in again to continue.");
    };
    const check = () => {
      if (!active) return;
      pending?.abort();
      const controller = new AbortController();
      pending = controller;
      void workspaceRequest("/auth/me", { signal: controller.signal }, 10_000).then(current => {
        if (active && pending === controller && identity(checkedIdentity(current)) !== owner) invalidate();
      }).catch(fault => {
        if (active && pending === controller && fault instanceof ApiRequestError && [401, 403].includes(fault.status)) invalidate();
      }).finally(() => { if (pending === controller) pending = undefined; });
    };
    probe.current = check;
    const visible = () => { if (!document.hidden) check(); };
    const restore = (event: PageTransitionEvent) => { if (event.persisted) check(); };
    window.addEventListener("focus", visible);
    window.addEventListener("online", check);
    window.addEventListener("pageshow", restore);
    document.addEventListener("visibilitychange", visible);
    const timer = heartbeat ? setInterval(() => { if (!pending) check(); }, 15_000) : undefined;
    return () => {
      active = false;
      clearInterval(timer);
      pending?.abort();
      window.removeEventListener("focus", visible);
      window.removeEventListener("online", check);
      window.removeEventListener("pageshow", restore);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [owner, heartbeat]);
  return useCallback(() => probe.current(), []);
}
