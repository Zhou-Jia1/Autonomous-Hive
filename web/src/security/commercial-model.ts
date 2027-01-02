import type { Row } from "./model";

export const commercialTabs = [
  ["graphs", "资产与探索双图"], ["goals", "目标验收与回归"], ["verify", "验证优先工具"],
  ["knowledge", "专家知识与审批"], ["governance", "请求保护策略"], ["delivery", "Word交付与体检"],
  ["credentials", "凭据保险库"],
  ["maintenance", "项目数据维护"],
  ["intelligence", "情报与资产关联"],
  ["deployment", "部署验收"],
] as const;
export type CommercialTab = typeof commercialTabs[number][0];
export function objectInput(value: string): Row {
  let result: unknown;
  try { result = JSON.parse(value); } catch { throw new Error("请输入有效的 JSON 对象。"); }
  if (!result || typeof result !== "object" || Array.isArray(result)) throw new Error("内容必须是 JSON 对象。");
  return result as Row;
}
export const verificationSamples: Record<string, Row> = {
  "access.comparison": { observations: [] },
  "jwt.configuration": { token: "", allowed_algorithms: ["RS256"], require_expiration: true, require_issuer: true, require_audience: true },
  "cors.matrix": { trusted_origins: [], exchanges: [] },
  "graphql.exposure": { schema: "", unauthenticated: false },
  "upload.policy": { filename: "", size_bytes: 0, policy: { allowed_extensions: [], allowed_media_types: [], max_bytes: 1048576, serve_as_attachment: true, execution_disabled: true } },
  "payment.hmac": { self_owned: true, payload: "", secret: "", signature: "", timestamp: 0, observed_at: 0, nonce: "", key_id: "local", tolerance_seconds: 300 },
};
export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob), link = document.createElement("a");
  link.href = url; link.download = filename.replace(/[\\/:*?"<>|]/g, "_");
  document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}
