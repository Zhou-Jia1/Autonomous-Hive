import { api, ApiRequestError, workspaceFetch } from "../zh/api";
import { workspaceRequest } from "../zh/workspace-read";
import type { Row } from "./model";

export const prefix = "/platform/v1/security";
export const id = (value: unknown) => encodeURIComponent(String(value ?? ""));
export const request = <T = Row>(path: string, options: RequestInit = {}) => api<T>(`${prefix}${path}`, options);
export const readWorkspace = <T = Row>(path: string, signal?: AbortSignal) => workspaceRequest<T>(`${prefix}${path}`, { signal });

// Only a digest and a key are persisted. Request bodies, including imported traffic, stay out of browser storage.
export async function command<T = Row>(owner: string, path: string, body: Row = {}, method = "POST"): Promise<T> {
  const bytes = new TextEncoder().encode(JSON.stringify([path, method, body]));
  const digest = [...new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))].map(byte => byte.toString(16).padStart(2, "0")).join("");
  const storage = `hive-security-command:${owner}:${digest}`;
  let key: string | null = null;
  try { key = sessionStorage.getItem(storage); } catch { /* Storage is optional. */ }
  key ||= pendingKeys.get(storage) || crypto.randomUUID();
  pendingKeys.set(storage, key);
  try { sessionStorage.setItem(storage, key); } catch { /* In-memory retries still retain the key. */ }
  const result = await request<T>(path, { method, headers: { "Idempotency-Key": key }, body: JSON.stringify(body) });
  pendingKeys.delete(storage);
  try { sessionStorage.removeItem(storage); } catch { /* Storage is optional. */ }
  return result;
}
const pendingKeys = new Map<string, string>();

export async function uploadSource(file: File, grantId: string, signal?: AbortSignal): Promise<Row> {
  if (file.size > 50_000_000) throw new Error("源码 ZIP 最大为 50 MB。");
  const digest = [...new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer()))].map(byte => byte.toString(16).padStart(2, "0")).join("");
  const storage = `hive-security-source:${grantId}:${digest}`;
  let key: string | null = null;
  try { key = sessionStorage.getItem(storage); } catch { /* Storage is optional. */ }
  key ||= pendingKeys.get(storage) || crypto.randomUUID(); pendingKeys.set(storage, key);
  try { sessionStorage.setItem(storage, key); } catch { /* Keep the in-memory key. */ }
  const data = new FormData(); data.append("file", file); data.append("grant_id", grantId);
  const result = await request("/sources", { method: "POST", headers: { "Idempotency-Key": key }, body: data, signal });
  pendingKeys.delete(storage);
  try { sessionStorage.removeItem(storage); } catch { /* Storage is optional. */ }
  return result;
}

export async function protectedContent(path: string, signal?: AbortSignal): Promise<{ blob: Blob; contentType: string; filename: string }> {
  const response = await workspaceFetch(`${prefix}${path}`, { signal });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const reason = body?.error?.message ?? body?.detail;
    throw new ApiRequestError(typeof reason === "string" ? reason : `读取失败 (${response.status})`, response.status);
  }
  const disposition = response.headers.get("Content-Disposition") || "";
  return { blob: await response.blob(), contentType: response.headers.get("Content-Type") || "", filename: disposition.match(/filename\*?=(?:UTF-8''|["']?)([^"';]+)/i)?.[1] || "" };
}
export type ReportFormat = "json" | "docx" | "md" | "zip";
export async function downloadReport(report: Row, signal?: AbortSignal, format: ReportFormat = "json") {
  const resource = format === "json" ? "content" : `export?format=${format}`;
  const result = await protectedContent(`/reports/${id(report.id)}/${resource}`, signal);
  if (signal?.aborted) return;
  const url = URL.createObjectURL(result.blob), link = document.createElement("a");
  link.href = url;
  let filename = result.filename;
  try { filename = decodeURIComponent(filename); } catch { /* Use the server filename as text. */ }
  link.download = filename.replace(/[\\/:*?"<>|]/g, "_") || `security-report-${String(report.id).slice(0, 12)}.${format}`;
  document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}
