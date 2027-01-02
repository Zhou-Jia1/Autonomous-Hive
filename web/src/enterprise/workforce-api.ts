import { WorkViewsError, workViewsRequest } from "./work-views-api";
import type { WorkforceIdentity } from "./workforce-model";
export const workforceRequest = (
  path: string,
  identity: WorkforceIdentity,
  options: RequestInit = {},
) => workViewsRequest("/workforce" + path, identity, options);
export const workforceIdentityLost = (error: unknown) =>
  error instanceof WorkViewsError &&
  (error.status === 401 || error.code === "identity_changed");
export async function downloadWorkforceEvidence(
  id: string,
  identity: Required<WorkforceIdentity>,
  signal?: AbortSignal,
): Promise<{ blob: Blob; sha256: string }> {
  const headers = new Headers({
    "X-Work-Tenant-Id": identity.tenant_id,
    "X-Work-User-Id": identity.user_id,
    "X-Work-Identity-Version": String(identity.identity_version),
  });
  const response = await fetch(
    "/api/enterprise/workforce/evidence-grants/" +
      encodeURIComponent(id) +
      "/download?purpose=workforce.evidence.verify",
    { credentials: "same-origin", cache: "no-store", headers, signal },
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new WorkViewsError(
      body?.detail?.message ?? "当前无法读取核验原件",
      response.status,
      body?.detail?.code ?? "access_denied",
    );
  }
  const sha256 = response.headers.get("X-Content-SHA256");
  if (!sha256 || !/^[a-f0-9]{64}$/.test(sha256))
    throw new Error("原件返回缺少 SHA-256，文件未下载。");
  const blob = await response.blob(),
    actual = Array.from(
      new Uint8Array(
        await crypto.subtle.digest("SHA-256", await blob.arrayBuffer()),
      ),
      (v) => v.toString(16).padStart(2, "0"),
    ).join("");
  if (actual !== sha256) throw new Error("原件 SHA-256 不匹配，文件未下载。");
  return { blob, sha256 };
}
