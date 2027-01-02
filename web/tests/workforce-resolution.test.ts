import { describe, it, expect } from "vitest";
import {
  retainWorkforcePending,
  verifyWorkforceResolution,
} from "../src/enterprise/workforce-commands";
const actor = { tenant_id: "tenant", user_id: "alice", identity_version: 2 },
  pending = retainWorkforcePending(
    actor,
    "employee.create",
    "登记人员",
    "original-key",
  );
describe("原请求永久取消栅栏UI元状态契约（合成反例）", () => {
  it.each(["known_abandoned", "known_committed"] as const)(
    "仅原key/当前epoch匹配才确认%s",
    (state) => {
      expect(
        verifyWorkforceResolution(pending, {
          state,
          identity_version: 2,
          idempotency_key: "original-key",
        }),
      ).toBe(state);
    },
  );
  it.each([
    { state: "pending" },
    { state: "known_abandoned", identity_version: 4 },
    { state: "known_committed", idempotency_key: "other-key" },
    { state: "known_abandoned", identity_version: "2" },
    { found: false },
    { state: undefined, ok: true },
  ])("破损或串身份/串请求状态不清原pending：%j", (patch) => {
    expect(() =>
      verifyWorkforceResolution(pending, {
        state: "known_abandoned",
        identity_version: 2,
        idempotency_key: "original-key",
        ...patch,
      }),
    ).toThrow();
  });
});
