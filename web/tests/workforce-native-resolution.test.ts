import { readFileSync } from "node:fs";
import { describe, it, expect } from "vitest";
import {
  retainWorkforcePending,
  verifyWorkforceResolution,
} from "../src/enterprise/workforce-commands";
describe("真实双库认证HTTP原请求栅栏元状态（无原文和历史回执）", () => {
  for (const backend of ["sqlite", "postgres"])
    it(backend + " 永久取消/迟到409/已提交但当前读403", () => {
      const f = JSON.parse(
        readFileSync(
          new URL(
            "./fixtures/workforce-resolution-v2/" + backend + ".json",
            import.meta.url,
          ),
          "utf8",
        ),
      );
      // Tenant/user names are local parser scope placeholders, not captured real
      // principal evidence. The backend fixture carries only its own key and epoch.
      const identity = {
        tenant_id: "fixture-parser-scope",
        user_id: "fixture-parser-user",
        identity_version: f.known_abandoned.identity_version,
      };
      const abandoned = retainWorkforcePending(
        identity,
        "employee.create",
        "原请求",
        f.known_abandoned.idempotency_key,
      );
      expect(verifyWorkforceResolution(abandoned, f.known_abandoned)).toBe(
        "known_abandoned",
      );
      expect(f.tombstone.found).toBe(true);
      expect(verifyWorkforceResolution(abandoned, f.tombstone)).toBe(
        "known_abandoned",
      );
      expect(f.late_original).toEqual({
        status: 409,
        code: "workforce_command_abandoned",
      });
      const committed = retainWorkforcePending(
        { ...identity, identity_version: f.known_committed.identity_version },
        "summary.publish",
        "原已提交请求",
        f.known_committed.idempotency_key,
      );
      expect(verifyWorkforceResolution(committed, f.known_committed)).toBe(
        "known_committed",
      );
      expect(f.receipt_read_after_acl_withdrawal.status).toBe(403);
      for (const value of [f.known_abandoned, f.tombstone, f.known_committed]) {
        expect(value.receipt).toBeUndefined();
        expect(value.body).toBeUndefined();
        expect(value.action).toBeUndefined();
      }
    });
});
