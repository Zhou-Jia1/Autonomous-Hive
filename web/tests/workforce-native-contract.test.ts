import { readFileSync } from "node:fs";
import { describe, it, expect } from "vitest";
import {
  parseBootstrap,
  parseWorkforcePage,
  parseWorkforceSummary,
} from "../src/enterprise/workforce-model";
import type { WorkforceSection } from "../src/enterprise/workforce-model";
import { parseBusy } from "../src/enterprise/WorkforceAvailability";
import {
  retainWorkforcePending,
  verifyRecoveredWorkforceReceipt,
} from "../src/enterprise/workforce-commands";
describe("消费真实认证HTTP双库脱敏DTO（不是前端虚构成功）", () => {
  for (const backend of ["sqlite", "postgres"])
    it(backend + " 7分区×4角色、当前安全摘要与原键恢复", () => {
      const f = JSON.parse(
          readFileSync(
            new URL(
              "./fixtures/workforce-v1/" + backend + ".json",
              import.meta.url,
            ),
            "utf8",
          ),
        ),
        boot = parseBootstrap(f.bootstrap, f.bootstrap.identity);
      expect(boot.identity.identity_version).toBe(0);
      for (const partition of Object.values(f.inbox) as Record<
        string,
        unknown
      >[]) {
        for (const [section, page] of Object.entries(partition)) {
          const parsed = parseWorkforcePage(
            page,
            section as WorkforceSection,
            0,
          );
          expect(parsed.count_is_total).toBe(false);
        }
      }
      expect(parseWorkforceSummary(f.summary_manager).actions?.approve).toBe(
        true,
      );
      expect(
        parseWorkforceSummary(f.summary_manager).availability_grant_id,
      ).toBeUndefined();
      expect(parseWorkforceSummary(f.summary_owner).actions?.approve).toBe(
        false,
      );
      expect(
        verifyRecoveredWorkforceReceipt(
          retainWorkforcePending(
            boot.identity,
            "evidence.create",
            "创建私有容器",
            "fixture-recovery",
          ),
          f.evidence_create_recovery,
        ),
      ).toEqual(f.evidence_create);
      const busy = parseBusy(f.availability_planner);
      expect(busy).toHaveLength(1);
      expect(busy[0].state).toBe("busy");
      expect(Object.keys(busy[0]).sort()).toEqual([
        "end_at",
        "start_at",
        "state",
        "version",
      ]);
      expect(f.inbox.hr.evidence.items).toEqual([]);
      expect(f.inbox.manager.grants_received.items).toEqual([]);
      expect(f.inbox.checker.evidence.items).toEqual([]);
      expect(f.inbox.employee.employees.items[0].actions.create_evidence).toBe(
        true,
      );
      expect(f.inbox.hr.employees.items[0].actions.create_evidence).toBe(false);
    });
  it("任一安全字段缺失或混入私有字段，完整摘要拒绝显示", () => {
    const f = JSON.parse(
      readFileSync(
        new URL("./fixtures/workforce-v1/sqlite.json", import.meta.url),
        "utf8",
      ),
    );
    for (const key of Object.keys(f.summary_manager.values)) {
      const row = structuredClone(f.summary_manager);
      delete row.values[key];
      expect(() => parseWorkforceSummary(row)).toThrow();
    }
    expect(() =>
      parseWorkforceSummary({
        ...f.summary_manager,
        values: {
          ...f.summary_manager.values,
          private_description: "不可展示",
        },
      }),
    ).toThrow();
  });
});
