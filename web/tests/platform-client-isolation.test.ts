import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiClient } from "../src/platform/api/client";

const alice = { user_id: "alice", assignment_id: "sales", device: "desktop" as const };
const bob = { ...alice, user_id: "bob" };
const finance = { ...alice, assignment_id: "finance" };
const body = { comment: "离线跟进" };

function client() {
  const api = new ApiClient();
  api.session = alice;
  api.saveSettings({ transport: "backend", forceOffline: false, latency: [1, 1] });
  return api;
}

function offline(api: ApiClient, key: string) {
  api.saveSettings({ forceOffline: true });
  return expect(api.post("/followups", body, { idempotencyKey: key, queueOffline: "跟进" }))
    .rejects.toMatchObject({ code: "QUEUED_OFFLINE" });
}

function delayed() {
  let release!: (response: Response) => void;
  let start!: () => void;
  const sent = new Promise<void>(resolve => { start = resolve; });
  const response = new Promise<Response>(resolve => { release = resolve; });
  const fetcher = vi.fn().mockImplementationOnce(() => { start(); return response; })
    .mockImplementation(() => Response.json({ ok: true }));
  vi.stubGlobal("fetch", fetcher);
  return { sent, release, fetcher };
}

beforeEach(() => {
  const storage: Record<string, unknown> = {};
  Object.defineProperties(storage, {
    getItem: { value: (key: string) => storage[key] ?? null },
    setItem: { value: vi.fn((key: string, value: string) => { storage[key] = String(value); }) },
    removeItem: { value: (key: string) => { delete storage[key]; } },
  });
  vi.stubGlobal("localStorage", storage);
  vi.stubGlobal("navigator", { onLine: true });
});
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("offline writes belong to the originating identity, transport and assignment", () => {
  it("preserves ambiguous legacy records and never sends them to a server", async () => {
    const api = client();
    const legacy = JSON.stringify([{ id: "old", user: "alice", method: "POST", path: "/followups", status: "pending" }]);
    localStorage.setItem("hy-platform-offline-queue", legacy);
    const fetcher = vi.fn(); vi.stubGlobal("fetch", fetcher);
    await api.flushQueue();
    api.saveSettings({ transport: "contract" });
    await offline(api, "local");
    api.saveSettings({ transport: "backend", forceOffline: false });
    expect(api.queue()).toEqual([]);
    await api.flushQueue(); api.clearUserLocalData("alice");
    expect(fetcher).not.toHaveBeenCalled();
    expect(localStorage.getItem("hy-platform-offline-queue")).toEqual(legacy);
    api.saveSettings({ transport: "contract" });
    expect(api.queue().map(q => q.idempotencyKey)).toEqual(["local"]);
  });

  it("coalesces repeated clicks and updates only the matching row on receipt", async () => {
    const api = client();
    await offline(api, "one"); await offline(api, "one"); await offline(api, "two");
    const second = api.queue()[1];
    expect(api.queue()).toHaveLength(2);
    api.saveSettings({ forceOffline: false });
    const { sent, release, fetcher } = delayed();
    const result = api.flushQueue();
    expect(api.flushQueue()).toBe(result);
    await sent;
    const other = client();
    other.session = finance;
    other.dropQueued(second.id);
    expect(api.queue()).toHaveLength(2);
    other.session = alice;
    other.dropQueued(second.id);
    await offline(other, "three");
    release(Response.json({ ok: true }));
    expect(await result).toEqual({ sent: 1, conflicts: 0, failed: 0 });
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher).toHaveBeenCalledWith("/api/platform/v1/followups", expect.objectContaining({
      headers: expect.objectContaining({ "Idempotency-Key": "one", "X-Assignment-Id": "sales", "X-Expected-User-Id": "alice" }),
    }));
    expect(api.queue().map(q => q.idempotencyKey)).toEqual(["three"]);
  });

  it.each(["user", "assignment", "transport", "leave-and-return"])("stops after %s change during sync", async reason => {
    const api = client();
    await offline(api, "first"); await offline(api, "second");
    api.saveSettings({ forceOffline: false });
    const { sent, release, fetcher } = delayed();
    const run = api.flushQueue();
    await sent;
    if (reason === "user") api.session = bob;
    if (reason === "assignment") api.session = finance;
    if (reason === "transport") api.saveSettings({ transport: "contract" });
    if (reason === "leave-and-return") { api.session = bob; api.session = alice; }
    else expect(api.queue()).toEqual([]);
    release(Response.json({ ok: true }));
    expect(await run).toEqual({ sent: 0, conflicts: 0, failed: 0 });
    expect(fetcher).toHaveBeenCalledOnce();
    api.session = alice; api.saveSettings({ transport: "backend" });
    expect(api.queue().map(q => q.idempotencyKey)).toEqual(["first", "second"]);
  });

  it("never reports a successful enqueue when local storage is unavailable", async () => {
    const api = client();
    api.saveSettings({ forceOffline: true });
    vi.mocked(localStorage.setItem).mockImplementationOnce(() => { throw new Error("full"); });
    await expect(api.post("/followups", body, { queueOffline: "跟进" })).rejects.toMatchObject({ code: "OFFLINE_STORAGE_FAILED" });
    expect(api.queue()).toEqual([]);
  });

  it("pauses without losing data on server-confirmed account change, rate limit or unstructured outage", async () => {
    const api = client(), expired = vi.fn(); api.onExpired = expired;
    await offline(api, "first"); await offline(api, "second");
    api.saveSettings({ forceOffline: false });
    const fetcher = vi.fn().mockResolvedValueOnce(Response.json({ error: { code: "SESSION_CHANGED" } }, { status: 409 }))
      .mockResolvedValueOnce(new Response("retry later", { status: 429 }))
      .mockResolvedValueOnce(new Response("temporarily unavailable", { status: 503 }));
    vi.stubGlobal("fetch", fetcher);
    for (let i = 0; i < 3; i++) {
      expect(await api.flushQueue()).toEqual({ sent: 0, conflicts: 0, failed: 0 });
      expect(api.queue().map(q => q.idempotencyKey)).toEqual(["first", "second"]);
    }
    expect(expired).toHaveBeenCalledOnce();
    expect(fetcher).toHaveBeenCalledTimes(3);
  });

  it("serializes concurrent tabs and re-reads the queue after acquiring the lock", async () => {
    const first = client(), second = client();
    await offline(first, "first");
    first.saveSettings({ forceOffline: false });
    let tail: Promise<unknown> = Promise.resolve();
    const request = vi.fn((_name: string, run: () => Promise<unknown>) => {
      tail = tail.then(run);
      return tail;
    });
    vi.stubGlobal("navigator", { onLine: true, locks: { request } });
    const fetcher = vi.fn().mockImplementation(() => Response.json({ ok: true }));
    vi.stubGlobal("fetch", fetcher);
    await Promise.all([first.flushQueue(), second.flushQueue()]);
    expect(request).toHaveBeenCalledTimes(2);
    expect(fetcher).toHaveBeenCalledOnce();
    expect(first.queue()).toEqual([]);
  });

  it("retains an unconfirmed entry on invalid JSON or expiry, and records genuine business conflicts", async () => {
    const api = client();
    await offline(api, "first"); await offline(api, "second");
    api.saveSettings({ forceOffline: false });
    const fetcher = vi.fn().mockResolvedValueOnce(new Response("application shell"))
      .mockResolvedValueOnce(new Response("expired", { status: 401 }))
      .mockResolvedValueOnce(Response.json({ error: { code: "VERSION_CONFLICT", message: "版本冲突" } }, { status: 409 }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetcher);
    await api.flushQueue(); await api.flushQueue();
    expect(api.queue().map(q => q.status)).toEqual(["pending", "pending"]);
    expect(await api.flushQueue()).toEqual({ sent: 1, conflicts: 1, failed: 0 });
    expect(api.queue()[0]).toMatchObject({ idempotencyKey: "first", status: "conflict" });
  });
});

describe("in-flight request identity", () => {
  it("sends only verified real identities to published APIs", async () => {
    const api = client();
    const fetcher = vi.fn().mockImplementation(() => Response.json({ user_id: "real" }));
    vi.stubGlobal("fetch", fetcher);
    await api.liveRequest("/tasks/one");
    expect(fetcher.mock.calls[0][1].headers.get("X-Expected-User-Id")).toBe("alice");
    api.saveSettings({ transport: "contract" });
    await api.liveRequest("/tasks/one");
    expect(fetcher.mock.calls[1][1].headers.has("X-Expected-User-Id")).toBe(false);
    await api.probeLive(); await api.liveRequest("/tasks/one");
    expect(fetcher.mock.calls[3][1].headers.get("X-Expected-User-Id")).toBe("real");
  });

  it("does not retry after switching assignments during retry backoff", async () => {
    vi.useFakeTimers();
    const api = client();
    const fetcher = vi.fn().mockImplementation(() => Response.json({}, { status: 503 }));
    vi.stubGlobal("fetch", fetcher);
    const request = expect(api.post("/followups", body)).rejects.toMatchObject({ code: "STALE_CONTEXT" });
    await vi.advanceTimersByTimeAsync(10); api.session = finance;
    await vi.advanceTimersByTimeAsync(500);
    await request;
    expect(fetcher).toHaveBeenCalledOnce();
  });

  it.each([200, 401, 503])("discards a late %i without expiring or retrying under the next account", async status => {
    const api = client(), expired = vi.fn(); api.onExpired = expired;
    const { sent, release, fetcher } = delayed();
    const pending = api.get("/me"); await sent;
    api.session = bob;
    release(Response.json({ private: "alice" }, { status }));
    await expect(pending).rejects.toMatchObject({ code: "STALE_CONTEXT" });
    expect(expired).not.toHaveBeenCalled();
    expect(fetcher).toHaveBeenCalledOnce();
  });

  it("still expires the current user on a current 401", async () => {
    const api = client(), expired = vi.fn(); api.onExpired = expired;
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({}, { status: 401 })));
    await expect(api.get("/me")).rejects.toMatchObject({ status: 401 });
    expect(expired).toHaveBeenCalledOnce();
  });

  it("does not replay a contract operation against a newly selected backend", async () => {
    const api = client(), fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    api.saveSettings({ transport: "contract", latency: [20, 20] });
    const request = api.post("/followups", body);
    api.saveSettings({ transport: "backend" });
    await expect(request).rejects.toMatchObject({ code: "STALE_CONTEXT" });
    expect(fetcher).not.toHaveBeenCalled();
  });
});
