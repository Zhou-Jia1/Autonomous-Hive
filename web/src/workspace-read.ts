import { api, ApiRequestError } from "./api";
import type { Entity } from "./api";

/** A stalled read must not block the next poll. Never time out or replay a mutation here. */
export async function workspaceRequest<T = Entity>(
  path: string,
  options: RequestInit = {},
  deadlineMs = 20_000,
): Promise<T> {
  if ((options.method || "GET").toUpperCase() !== "GET") return api<T>(path, options);
  const parent = options.signal;
  parent?.throwIfAborted();
  const controller = new AbortController();
  const cancel = () => controller.abort();
  parent?.addEventListener("abort", cancel, { once: true });
  const deadline = setTimeout(cancel, deadlineMs);
  try {
    const value = await api<T>(path, { ...options, signal: controller.signal });
    controller.signal.throwIfAborted();
    return value;
  } catch (fault) {
    // Callers ignore navigation cancellation but must retry an expired read.
    parent?.throwIfAborted();
    if (controller.signal.aborted) throw new ApiRequestError("Workspace request timed out. Check your connection and retry.", 408);
    throw fault;
  } finally {
    clearTimeout(deadline);
    parent?.removeEventListener("abort", cancel);
  }
}

/** Keep an older completion from rolling back a newer committed view. */
export class ReadOrder {
  private issued = 0;
  private committed = 0;

  issue() {
    const ticket = ++this.issued;
    return () => {
      if (ticket <= this.committed) return false;
      this.committed = ticket;
      return true;
    };
  }
}
