import { afterEach, describe, expect, it, vi } from "vitest";
import { parseAssets } from "./AssetImport";
import { coverageRows, grantUsable, normalizeWorkspace, statusLabel } from "./model";

afterEach(() => vi.useRealTimers());

describe("security workspace authority and truthfulness", () => {
  it("does not promote ordinary, revoked, expired or unknown-expiry grants", () => {
    vi.useFakeTimers(); vi.setSystemTime(new Date("2026-11-30T12:00:00Z"));
    expect(grantUsable({ tools: ["web.*", "coding.*"] })).toBe(false);
    expect(grantUsable({ tools: ["security.*"], revoked: true })).toBe(false);
    expect(grantUsable({ tools: ["*"], expires_at: 0 })).toBe(false);
    expect(grantUsable({ tools: ["security.*"], expires_at: "unavailable" })).toBe(false);
    expect(grantUsable({ tools: ["security.*"], expires_at: Date.now() / 1000 + 60 })).toBe(true);
  });

  it("keeps server coverage failures and unknown coverage separate from passed receipts", () => {
    const workspace = normalizeWorkspace({ project: { id: "p" }, coverage: { edges: [{ asset_id: "a", check_id: "c", status: "failed" }, { asset_id: "b", check_id: "c", status: "unreviewed" }] } });
    expect(coverageRows(workspace.coverage).map(row => row.status)).toEqual(["failed", "unreviewed"]);
    expect(statusLabel("unreviewed")).toBe("未测试");
    expect(statusLabel("failed")).toBe("执行失败");
    expect(statusLabel("completed_with_errors")).toBe("已结束·存在未完成检查");
    expect(workspace.findings).toEqual([]);
  });
});

describe("authorized asset import boundary", () => {
  it("supports quoted labels without adding source-owned metadata", () => {
    expect(parseAssets('url,label\r\nhttps://authorized.example/portal,"客户,门户"')).toEqual([{ asset_type: "url", url: "https://authorized.example/portal", label: "客户,门户" }]);
    expect(parseAssets(JSON.stringify([{ url: "https://authorized.example", name: "目标", tenant_id: "other", project_id: "other", asset_type: "lab" }]))).toEqual([{ asset_type: "url", url: "https://authorized.example", label: "目标" }]);
  });

  it("rejects persisted query credentials, non-HTTP URLs and malformed imports", () => {
    for (const source of ["https://authorized.example/?session=secret", "https://user:password@authorized.example/", "file:///private/source", "url,label\nhttps://authorized.example,\"broken", '{"assets":{}}']) expect(() => parseAssets(source)).toThrow();
  });
});
