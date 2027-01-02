import { describe, expect, it } from "vitest";
import type { BusinessRecord, Schema } from "../src/enterprise/api";
import {
  actionAvailability,
  commandFor,
  decimalLabel,
  hasDomainLocks,
  normalizeSummary,
  pendingKey,
  restoreCommand,
} from "../src/enterprise/procurement-model";
import type {
  ProcurementRecord,
  ProcurementSummary,
} from "../src/enterprise/procurement-model";
import { editingSchema, migrationValues } from "../src/enterprise/record-model";

const purchase: ProcurementRecord = {
  id: "purchase-1",
  object_key: "purchase_request",
  title: "设备采购",
  values: { budget: 500, currency: "CNY", quantity: 3 },
  schema_revision: 1,
  status: "draft",
  owner_id: "owner",
  scope: "team",
  version: 7,
};
const summary: ProcurementSummary = {
  kind: "purchase",
  record_id: purchase.id,
  currency: "CNY",
  ordered_quantity: "3",
  accepted_quantity: "0",
  remaining_quantity: "3",
};

describe("procurement commands", () => {
  it("only submits the record version and selected budget, never a client supplied amount", () => {
    const command = commandFor(
      purchase,
      "reserve",
      { budgetId: "budget-1" },
      "stable-key",
    );
    expect(command.body).toEqual({
      version: 7,
      budget_record_id: "budget-1",
      idempotency_key: "stable-key",
    });
    expect(command.body).not.toHaveProperty("amount");
  });
  it("recovers the exact original request after an uncertain result changes the record version", () => {
    const command = commandFor(
      purchase,
      "reserve",
      { budgetId: "budget-1" },
      "same-key",
    );
    const restored = restoreCommand(JSON.stringify(command), {
      ...purchase,
      version: 8,
    });
    expect(restored?.body).toEqual(command.body);
    expect(restored?.path).toBe(command.path);
    expect(restored?.body.version).toBe(7);
  });
  it("does not restore a command targeting another record or an extra client amount", () => {
    const command = commandFor(purchase, "reserve", { budgetId: "budget-1" });
    expect(
      restoreCommand(
        JSON.stringify({ ...command, path: "/procurement/other/reserve" }),
        purchase,
      ),
    ).toBeNull();
    expect(
      restoreCommand(
        JSON.stringify({ ...command, body: { ...command.body, amount: 1 } }),
        purchase,
      ),
    ).toBeNull();
  });
  it("scopes pending command keys by tenant, user and business record", () => {
    expect(
      pendingKey({ tenant_id: "tenant-a", user_id: "owner" }, purchase.id),
    ).not.toBe(
      pendingKey({ tenant_id: "tenant-b", user_id: "owner" }, purchase.id),
    );
    expect(
      pendingKey({ tenant_id: "tenant-a", user_id: "owner" }, purchase.id),
    ).not.toBe(
      pendingKey({ tenant_id: "tenant-a", user_id: "reviewer" }, purchase.id),
    );
  });
  it("rejects a blank release reason before sending", () => {
    expect(() => commandFor(purchase, "release", { reason: "   " })).toThrow(
      "释放原因",
    );
  });
});

describe("domain action availability", () => {
  it("routes allocated demand and each original receipt through its execution batch without changing original recovery", () => {
    const managed = { ...summary, allocation_managed: true, receipt_route_reason: "从执行批次统一办理" };
    for (const action of ["reserve", "release"] as const) expect(actionAvailability(purchase, managed, action, true)).toContain("执行批次");
    const receipt = { ...purchase, id: "receipt", object_key: "purchase_receipt", status: "approved" };
    const normalized = normalizeSummary({ kind: "receipt", record_id: receipt.id, purchase_id: purchase.id, purchase_summary: managed });
    expect(normalized.allocation_managed).toBe(true);
    expect(actionAvailability(receipt, normalized, "post", true)).toContain("执行批次");
    const original = commandFor(receipt, "post", {}, "original-post-key");
    expect(restoreCommand(JSON.stringify(original), { ...receipt, version: 99 })).toEqual(original);
  });
  it("recognizes active reservations and only permits draft or rejected releases", () => {
    const reserved = {
      ...summary,
      reservation: { id: "r", amount: "500", status: "active" },
    };
    expect(actionAvailability(purchase, reserved, "reserve", true)).toContain(
      "已有有效",
    );
    expect(actionAvailability(purchase, reserved, "release", true)).toBeNull();
    expect(
      actionAvailability(
        { ...purchase, status: "approved" },
        reserved,
        "release",
        true,
      ),
    ).toContain("草稿或已退回");
  });
  it("does not offer actions while a process owns the record or to a read-only user", () => {
    expect(
      actionAvailability(
        { ...purchase, active_process_id: "process" },
        summary,
        "reserve",
        true,
      ),
    ).toContain("流程仍在处理");
    expect(actionAvailability(purchase, summary, "reserve", false)).toContain(
      "所有者",
    );
    expect(
      hasDomainLocks({
        ...purchase,
        domain_locks: { budget_reservation: "reservation" },
      }),
    ).toBe(true);
  });
  it("keeps receipt identity and its posting when showing nested purchase aggregates", () => {
    const receipt: ProcurementSummary = {
      kind: "receipt",
      record_id: "receipt-1",
      purchase_id: purchase.id,
      posting: { id: "post", receipt_id: "receipt-1" },
      purchase_summary: {
        ...summary,
        accepted_quantity: "1.5",
        remaining_quantity: "1.5",
      },
    };
    expect(normalizeSummary(receipt)).toMatchObject({
      kind: "receipt",
      record_id: "receipt-1",
      accepted_quantity: "1.5",
      remaining_quantity: "1.5",
      posting: { id: "post" },
    });
    expect(
      actionAvailability(
        {
          ...purchase,
          id: "receipt-1",
          status: "approved",
          object_key: "purchase_receipt",
        },
        receipt,
        "post",
        true,
      ),
    ).toContain("已登记");
  });
});

describe("decimal and version boundaries", () => {
  it("does not round ledger decimal strings through JavaScript floating point", () => {
    expect(decimalLabel("9007199254740993.01")).toBe(
      "9,007,199,254,740,993.01",
    );
    expect(decimalLabel("0.000000000000000001")).toBe("0.000000000000000001");
    expect(decimalLabel("0")).toBe("0");
    expect(decimalLabel(null)).toBe("—");
  });
  it("edits old records with their original field snapshot and migrates explicitly", () => {
    const record: BusinessRecord = {
      ...purchase,
      values: { old_field: "旧值", count: 0, enabled: false },
      schema_snapshot: [
        { key: "old_field", label: "旧字段", type: "string" },
        { key: "count", label: "数量", type: "integer" },
        { key: "enabled", label: "启用", type: "boolean" },
      ],
    };
    const latest: Schema = {
      id: "schema",
      key: "purchase_request",
      name: "采购新版",
      version: 3,
      revision: 2,
      fields: [
        { key: "new_field", label: "新字段", type: "string", required: true },
        { key: "count", label: "数量", type: "integer" },
        { key: "enabled", label: "启用", type: "boolean" },
      ],
    };
    expect(editingSchema(record, latest)?.fields).toEqual(
      record.schema_snapshot,
    );
    expect(editingSchema(record, latest)?.revision).toBe(1);
    expect(migrationValues(record, latest)).toEqual({
      count: 0,
      enabled: false,
    });
  });
});
