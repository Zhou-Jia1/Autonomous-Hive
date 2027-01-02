import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import type { BusinessRecord, ProcessInstance, RecordAccess, Schema } from "../src/enterprise/api";
import { editableSchema, permitted, visibleFields, writableValues } from "../src/enterprise/permission-model";
import { canHandleApproval, transferCandidates, transferRequest } from "../src/enterprise/process-transfer";
import { handoverRequest, restoreHandover } from "../src/enterprise/lifecycle-model";
import type { OffboardingReport } from "../src/enterprise/lifecycle-model";
import { BusinessFields } from "../src/enterprise/BusinessFields";

const access: RecordAccess = { actions: { read: true, update: true, submit: false },
  readable_fields: ["count", "enabled"], writable_fields: ["enabled"], policy_version: 3 };
const schema: Schema = { id: "schema", key: "sample", name: "样例", version: 1, revision: 1, fields: [
  { key: "secret", label: "机密", type: "string", required: true },
  { key: "count", label: "数量", type: "number", required: true },
  { key: "enabled", label: "启用", type: "boolean", required: true },
] };
const process: ProcessInstance = { id: "p1", version: 4, title: "会签", definition_id: "def", record_id: "rec",
  status: "waiting_approval", current_node: "review", assignee_ids: ["a", "b"], approvals: { review: ["a"] }, record_scope: "team" };

describe("effective record permissions", () => {
  it("omits hidden fields and preserves readable readonly fields", () => {
    expect(visibleFields(schema.fields, access).map((field) => field.key)).toEqual(["count", "enabled"]);
    expect(editableSchema(schema, access).fields.map((field) => field.key)).toEqual(["enabled"]);
    expect(writableValues({ secret: "hidden", count: 0, enabled: false }, access)).toEqual({ enabled: false });
  });
  it("fails closed for actions missing from an effective permission response", () => {
    const record = { access } as BusinessRecord;
    expect(permitted(record, "update")).toBe(true);
    expect(permitted(record, "submit")).toBe(false);
    expect(permitted(record, "domain")).toBe(false);
  });
  it("renders hidden fields absent and readonly zero without editable inputs", () => {
    const html = renderToStaticMarkup(createElement(BusinessFields, { fields: schema.fields, access,
      values: { secret: "never-visible-secret", count: 0, enabled: false }, onChange: () => {} }));
    expect(html).not.toContain("never-visible-secret");
    expect(html).not.toContain("机密");
    expect(html).toContain("数量 · 只读");
    expect(html).toContain("<pre>0</pre>");
    expect(html).toContain('type="checkbox"');
    expect(html).not.toContain('type="number"');
  });
});

describe("manual approval transfer", () => {
  it("does not offer already approved or unassigned users an action", () => {
    expect(canHandleApproval(process, "a")).toBe(false);
    expect(canHandleApproval(process, "b")).toBe(true);
    expect(canHandleApproval(process, "admin")).toBe(false);
    expect(canHandleApproval({ ...process, status: "waiting_ai" }, "b")).toBe(false);
  });
  it("excludes current signers and never transfers private records to colleagues", () => {
    const members = ["a", "b", "c"].map((id) => ({ user_id: id, name: id }));
    expect(transferCandidates(process, members, "b").map((member) => member.user_id)).toEqual(["c"]);
    expect(transferCandidates({ ...process, record_scope: "private" }, members, "b")).toEqual([]);
  });
  it("uses the version shown and requires a concrete reason", () => {
    expect(() => transferRequest(process, "c", "  ")).toThrow("原因");
    expect(transferRequest(process, "c", "  由领域负责人复核  ")).toEqual({ action: "transfer", version: 4,
      target_user_id: "c", comment: "由领域负责人复核" });
  });
});

describe("explicit member handover", () => {
  const report: OffboardingReport = { member: { user_id: "a", name: "A", role: "member" }, can_remove: false,
    blocker_count: 2, private_blocker_count: 1, blockers: [], checked_at: "2026-11-10", handoverable_records: [
      { record_id: "r1", version: 7, title: "团队预算", object_key: "budget_plan" },
    ] };
  it("transfers only checked record IDs with their original versions", () => {
    expect(handoverRequest(report, "b", ["r1", "r1"], "  接续负责  ", "command-1")).toEqual({ source_user_id: "a",
      target_user_id: "b", records: [{ record_id: "r1", version: 7 }], reason: "接续负责", idempotency_key: "command-1" });
    expect(() => handoverRequest(report, "b", ["private-hidden"], "交接", "key")).toThrow("范围");
    expect(() => handoverRequest(report, "a", ["r1"], "交接", "key")).toThrow("另一位");
  });
  it("restores a pending command unchanged for response-loss reconciliation", () => {
    const command = handoverRequest(report, "b", ["r1"], "正式交接", "stable-key");
    expect(restoreHandover(JSON.stringify(command))).toEqual(command);
    expect(restoreHandover(JSON.stringify({ ...command, records: [{ record_id: "r1", version: 0 }] }))).toBeNull();
    expect(restoreHandover("broken")).toBeNull();
  });
});
