import { afterEach, describe, expect, it, vi } from "vitest";
import { ReadOrder, workspaceRequest } from "../../src/zh/workspace-read";
import { bindWorkspaceViewer, workspaceFetch } from "../../src/zh/api";

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("workspace projection ordering", () => {
  it("does not roll the view back or apply the same response twice", () => {
    const order = new ReadOrder();
    const background = order.issue(), manual = order.issue();
    expect(manual()).toBe(true);
    expect(background()).toBe(false);
    expect(manual()).toBe(false);
  });

  it("keeps a usable result if the next read is still pending or fails", () => {
    const order = new ReadOrder();
    const first = order.issue();
    order.issue();
    expect(first()).toBe(true);
    expect(order.issue()()).toBe(true);
  });
});

describe("workspace transport", () => {
  it("checks the active account without changing authentication or mistaking version conflicts for logout", async () => {
    const expire = vi.fn();
    const off = bindWorkspaceViewer("alice", expire);
    try {
      const fetcher = vi.fn().mockResolvedValueOnce(Response.json({ user_id: "alice" }))
        .mockResolvedValueOnce(Response.json({ error: { code: "VERSION_CONFLICT" } }, { status: 409 }))
        .mockResolvedValueOnce(Response.json({ error: { code: "SESSION_CHANGED" } }, { status: 409 }));
      vi.stubGlobal("fetch", fetcher);
      await workspaceRequest("/auth/me");
      expect(new Headers(fetcher.mock.calls[0][1].headers).has("X-Expected-User-Id")).toBe(false);
      await expect(workspaceRequest("/platform/v1/ai/sessions", {
        method: "POST", headers: { "Idempotency-Key": "stable" },
      })).rejects.toMatchObject({ code: "VERSION_CONFLICT" });
      const headers = fetcher.mock.calls[1][1].headers;
      expect(headers.get("X-Expected-User-Id")).toBe("alice");
      expect(headers.get("Idempotency-Key")).toBe("stable");
      expect(expire).not.toHaveBeenCalled();
      await expect(workspaceFetch("/platform/v1/security/reports/a/content")).rejects.toMatchObject({ code: "SESSION_CHANGED" });
      expect(expire).toHaveBeenCalledOnce();
    } finally { off(); }
  });

  it("does not let a previous viewer's late identity mismatch revoke a new viewer", async () => {
    const expired = vi.fn();
    const off = bindWorkspaceViewer("alice", expired);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ error: { code: "SESSION_CHANGED" } }, { status: 409 })));
    const reply = workspaceRequest("/platform/v1/work-screen");
    const next = bindWorkspaceViewer("bob", expired);
    off();
    try {
      await expect(reply).rejects.toMatchObject({ name: "AbortError" });
      expect(expired).not.toHaveBeenCalled();
    } finally { next(); }
  });

  it("separates a stalled read from a cancelled navigation and permits subsequent polls", async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockImplementation((_url, { signal }) => new Promise((_resolve, reject) => {
      signal.addEventListener("abort", () => reject(signal.reason));
    }));
    vi.stubGlobal("fetch", fetcher);
    const session = new AbortController();
    const pending = expect(workspaceRequest("/read", { signal: session.signal }, 500)).rejects.toMatchObject({ status: 408 });
    await vi.advanceTimersByTimeAsync(500);
    await pending;
    expect(session.signal.aborted).toBe(false);
    fetcher.mockResolvedValueOnce(Response.json({ id: "ready" }));
    expect(await workspaceRequest("/read", { signal: session.signal })).toEqual({ id: "ready" });
    const navigation = workspaceRequest("/read", { signal: session.signal });
    session.abort();
    await expect(navigation).rejects.toMatchObject({ name: "AbortError" });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("discards a body delivered after cancellation even if the transport ignored abort", async () => {
    const session = new AbortController();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ id: "previous" })));
    const pending = workspaceRequest("/read", { signal: session.signal });
    session.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    await expect(workspaceRequest("/read", { signal: session.signal })).rejects.toMatchObject({ name: "AbortError" });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("leaves mutation deadlines, idempotency and retries to the caller", async () => {
    vi.useFakeTimers();
    const command = new AbortController();
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => {
      await new Promise(resolve => setTimeout(resolve, 1_000));
      return Response.json({ ok: true });
    }));
    const result = workspaceRequest("/save", { method: "POST", signal: command.signal, headers: { "Idempotency-Key": "same-key" } }, 1);
    await vi.advanceTimersByTimeAsync(1_001);
    expect(await result).toEqual({ ok: true });
    expect(fetch).toHaveBeenCalledOnce();
    expect(fetch).toHaveBeenCalledWith("/api/save", expect.objectContaining({
      method: "POST", signal: command.signal, headers: expect.objectContaining({ "Idempotency-Key": "same-key" }),
    }));
  });
});
