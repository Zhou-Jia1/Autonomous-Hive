import { RequestError } from "./api";
import type { BusinessRecord } from "./api";
import type {
  BusinessMaterial,
  MaterialCommand,
  RevenueEntry,
  EntryType,
} from "./revenue-model";

export async function revenueResponse<T>(response: Response): Promise<T> {
  const data = await response.json().catch(() => {
    if (response.ok)
      throw new RequestError(
        "响应正文不完整，执行结果仍需核对。请保留原请求和原标识。",
        response.status,
      );
    return {};
  });
  if (!response.ok)
    throw new RequestError(
      typeof data.detail === "string"
        ? data.detail
        : Array.isArray(data.detail)
          ? data.detail
              .map(
                (item: { loc?: string[]; msg?: string }) =>
                  `${(item.loc || []).filter((part) => part !== "body").join(".")}：${item.msg || "字段无效"}`,
              )
              .join("；")
          : response.status === 401
            ? "登录已失效，请重新登录后核对原请求。"
            : response.status === 403
              ? "当前权限或成员状态已变化，请联系管理员并保留待核对请求。"
              : `请求失败（HTTP ${response.status}）`,
      response.status,
    );
  return data as T;
}
export async function revenueRecordPage(
  objectKey: string,
  search: string,
  offset: number,
  signal: AbortSignal,
): Promise<{ items: BusinessRecord[]; total: number }> {
  const query = new URLSearchParams({
    object_key: objectKey,
    status: "approved",
    search,
    offset: String(offset),
    limit: "20",
  });
  const response = await fetch(`/api/enterprise/records?${query}`, {
    credentials: "same-origin",
    signal,
  });
  const items = await revenueResponse<BusinessRecord[]>(response);
  const total = Number(response.headers.get("X-Total-Count") ?? items.length);
  return { items, total: Number.isFinite(total) ? total : items.length };
}
export async function revenueEntryPage(
  type: EntryType,
  search: string,
  offset: number,
  signal: AbortSignal,
): Promise<{ items: RevenueEntry[]; total: number }> {
  const query = new URLSearchParams({
    entry_type: type,
    search,
    offset: String(offset),
    limit: "20",
  });
  return revenueResponse(
    await fetch(`/api/enterprise/revenue/entries?${query}`, {
      credentials: "same-origin",
      signal,
    }),
  );
}
export async function uploadBusinessMaterial(
  command: MaterialCommand,
  file: File,
): Promise<{
  material: BusinessMaterial;
  record: BusinessRecord;
  replayed: boolean;
}> {
  const form = new FormData();
  form.set("file", file);
  form.set("version", String(command.version));
  form.set("idempotency_key", command.idempotency_key);
  return revenueResponse(
    await fetch(
      `/api/enterprise/records/${encodeURIComponent(command.record_id)}/materials`,
      { method: "POST", credentials: "same-origin", body: form },
    ),
  );
}
export async function fileSha256(file: File): Promise<string> {
  const hash = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(hash), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}
