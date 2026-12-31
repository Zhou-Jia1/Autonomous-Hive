export type Entity = Record<string, any>;

export class ApiRequestError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string) { super(message); this.name = "ApiRequestError"; }
}

// The assistant, project and work-screen entries each own one browser document.
// The server authenticates the cookie; this header can only reject an identity mismatch.
type Viewer = { userId: string; changed: () => void };
let viewer: Viewer | undefined;
export function bindWorkspaceViewer(userId: string, changed: () => void) {
  const binding = { userId, changed };
  viewer = binding;
  return () => { if (viewer === binding) viewer = undefined; };
}

function checkViewer(expected?: Viewer) {
  if (expected && expected !== viewer) throw new DOMException("Workspace changed.", "AbortError");
}

/** Apply the same identity check to JSON, file downloads and document previews. */
export async function workspaceFetch(path: string, options: RequestInit = {}) {
  const expected = path.startsWith("/auth/") ? undefined : viewer;
  const init: RequestInit = { ...options, credentials: "same-origin", cache: "no-store" };
  if (expected) {
    const headers = new Headers(options.headers);
    headers.set("X-Expected-User-Id", expected.userId);
    init.headers = headers;
  }
  const response = await fetch(`/api${path}`, init);
  checkViewer(expected);
  if (expected && response.status === 409) {
    const fault = await response.clone().json().catch(() => null);
    checkViewer(expected);
    if (fault?.error?.code === "SESSION_CHANGED" || fault?.detail === "Your account changed. Reload the workspace.") {
      expected.changed();
      throw new ApiRequestError("Your account changed. Sign in again.", 409, "SESSION_CHANGED");
    }
  }
  return response;
}

export async function api<T = Entity>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const expected = path.startsWith("/auth/") ? undefined : viewer;
  const response = await workspaceFetch(path, {
    ...options,
    headers: {
      ...(options.body instanceof FormData
        ? {}
        : { "Content-Type": "application/json" }),
      ...options.headers,
    },
  });
  const data = await response.json().catch(() => ({}));
  checkViewer(expected);
  if (!response.ok) {
    const detail =
      typeof data.detail === "string"
        ? data.detail
        : Array.isArray(data.detail)
          ? data.detail
              .map(
                (issue: Entity) =>
                  `${(issue.loc || []).filter((part: string) => part !== "body").join(".")}: ${issue.msg || "Invalid field"}`,
              )
              .join(". ")
          : data.error?.message || data.message || "";
    throw new ApiRequestError(detail || `Request failed (${response.status})`, response.status,
      typeof data.error?.code === "string" ? data.error.code : undefined);
  }
  return data;
}

export async function finishTaskInputs(
  task: Entity,
  files: File[],
): Promise<Entity> {
  if (!files.length) return task;
  try {
    if (
      files.length > 20 ||
      files.reduce((size, file) => size + file.size, 0) > 200_000_000
    )
      throw new Error("Up to 20 attachments and 200 MB in total per task.");
    for (const file of files) {
      const data = new FormData();
      data.append("file", file);
      await api(`/tasks/${task.id}/materials`, { method: "POST", body: data });
    }
    return await post(`/tasks/${task.id}/control`, { action: "resume" });
  } catch (error) {
    let status = "The task is paused. Open its details to continue.";
    try {
      await post(`/tasks/${task.id}/control`, { action: "cancel" });
      status = "The task was cancelled. You can submit it again.";
    } catch {
      /* Keep the staging task visible if the network is unavailable. */
    }
    throw new Error(`Attachments are not ready. ${status}: ${(error as Error).message}`);
  }
}

export function post<T = Entity>(
  path: string,
  body: unknown = {},
  options: RequestInit = {},
): Promise<T> {
  return api<T>(path, {
    ...options,
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function number(value: number | undefined): string {
  return new Intl.NumberFormat("en-US", {
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(value || 0);
}

export function date(value: string | number | undefined): string {
  if (!value) return "—";
  return new Date(
    typeof value === "number" ? value * 1000 : value,
  ).toLocaleString("en-US", {
    month: "2-digit",
    day: "2-digit",
    hourCycle: "h23",
    hour: "2-digit",
    minute: "2-digit",
  });
}
