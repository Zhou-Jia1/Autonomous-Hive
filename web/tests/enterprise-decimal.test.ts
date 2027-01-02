import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { create, displayValue, formValues } from "../src/enterprise/api";
import type { BusinessRecord, FieldDefinition, Schema } from "../src/enterprise/api";
import { FieldInput } from "../src/enterprise/BusinessFields";
import { compareDecimals, isDecimalString } from "../src/enterprise/decimal-model";
import { decimalReentryFields, editingSchema, migrationValues } from "../src/enterprise/record-model";
import { publishedFields } from "../src/enterprise/schema-model";

const field: FieldDefinition = { key: "amount", label: "金额", type: "decimal", minimum: "0", required: true };
const schema: Schema = { id: "schema", key: "contract", name: "合同", version: 2, revision: 2, fields: [field] };
const record: BusinessRecord = { id: "r", object_key: "contract", title: "旧合同", status: "draft", scope: "team", owner_id: "owner",
  version: 1, schema_revision: 1, schema_snapshot: [{ ...field, type: "number", minimum: 0 }], values: { amount: 0.1 } };

afterEach(() => vi.unstubAllGlobals());

describe("exact decimal business forms", () => {
  it.each(["9007199254740993.01", "0.1", "0.2", "0.30", "0", "0." + "1".repeat(78)])("preserves %s through form, display and JSON", async value => {
    const values = formValues(schema, { amount: value });
    expect(values.amount).toBe(value);
    expect(displayValue(values.amount)).toBe(value);
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ values })));
    vi.stubGlobal("fetch", fetchMock);
    await create("/records", { object_key: schema.key, values });
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).values.amount).toBe(value);
  });
  it.each([1, 0.1, true, NaN, Infinity, " 0.1", "0.1 ", "0.1\n", "1e3", "1E-3", "NaN", "Infinity", "+1", "01", ".1", "1.", "1,000", "-0", "-0.00", "1".repeat(81)])("rejects noncanonical input %s without numeric coercion", value => {
    expect(isDecimalString(value)).toBe(false);
    expect(() => formValues(schema, { amount: value })).toThrow("金额");
  });
  it("keeps optional decimal values absent and requires an actual required value", () => {
    expect(formValues({ ...schema, fields: [{ ...field, required: false }] }, {})).toEqual({});
    expect(() => formValues(schema, { amount: "" })).toThrow("请填写");
  });
  it("checks adjacent huge bounds, fractions and negative values exactly", () => {
    const bounded = { ...schema, fields: [{ ...field, minimum: "9007199254740993.01", maximum: "9007199254740993.02" }] };
    expect(() => formValues(bounded, { amount: "9007199254740993.00" })).toThrow("不能小于");
    expect(() => formValues(bounded, { amount: "9007199254740993.03" })).toThrow("不能大于");
    expect(formValues(bounded, { amount: "9007199254740993.010" }).amount).toBe("9007199254740993.010");
    expect(compareDecimals("-9007199254740993.01", "-9007199254740993.02")).toBe(1);
    expect(compareDecimals("-0.01", "0")).toBe(-1);
    expect(compareDecimals("1.00", "1")).toBe(0);
    expect(compareDecimals("0.1", "0.2")).toBe(-1);
    expect(compareDecimals("10", "9.9999")).toBe(1);
    expect(compareDecimals("0." + "0".repeat(76) + "1", "0." + "0".repeat(76) + "2")).toBe(-1);
  });
  it("validates configured precision without applying money rules to every decimal", () => {
    expect(formValues(schema, { amount: "0.001" }).amount).toBe("0.001");
    expect(() => formValues({ ...schema, fields: [{ ...field, decimal_places: 2 }] }, { amount: "0.001" })).toThrow("2 位小数");
    expect(() => formValues({ ...schema, fields: [{ ...field, decimal_places: 0 }] }, { amount: "1.0" })).toThrow("不允许小数");
    expect(formValues({ ...schema, fields: [{ ...field, minimum: null, maximum: null, decimal_places: null }] }, { amount: "-0.1" }).amount).toBe("-0.1");
  });
  it("renders a precision preserving text input with decimal keyboard and exact limits", () => {
    const html = renderToStaticMarkup(createElement(FieldInput, { field: { ...field, maximum: "9007199254740993.02" }, value: "9007199254740993.01", onChange: () => {} }));
    expect(html).toContain('type="text"');
    expect(html).toContain('inputMode="decimal"');
    expect(html).toContain('maxLength="80"');
    expect(html).toContain('value="9007199254740993.01"');
    expect(html).toContain("最大 9007199254740993.02");
    expect(html).not.toContain('type="number"');
  });
});

describe("explicit decimal schema publication and historical records", () => {
  it("publishes exact string bounds while retaining legacy numeric boundaries", () => {
    const fields = publishedFields([{ ...field, minimum: "9007199254740993.01", maximum: "9007199254740993.02", decimal_places: 2 },
      { key: "count", label: "数量", type: "number", minimum: 0, maximum: 10 }]);
    expect(fields[0].minimum).toBe("9007199254740993.01");
    expect(fields[0].maximum).toBe("9007199254740993.02");
    expect(fields[1].minimum).toBe(0);
    expect(() => publishedFields([{ ...field, minimum: 0 }])).toThrow("最小值");
    expect(() => publishedFields([{ ...field, minimum: "0.2", maximum: "0.1" }])).toThrow("不能大于");
    expect(() => publishedFields([{ ...field, decimal_places: 79 }])).toThrow("0至78");
    expect(() => publishedFields([{ ...field, decimal_places: 1.5 }])).toThrow("0至78");
    expect(() => publishedFields([{ ...field, type: "number", minimum: 0, decimal_places: 2 }])).toThrow("小数位数");
  });
  it("edits historical numbers using their original snapshot until explicit migration", () => {
    expect(editingSchema(record, schema)?.fields[0].type).toBe("number");
    expect(formValues(editingSchema(record, schema)!, { amount: "0.1" }).amount).toBe(0.1);
    expect(record.schema_snapshot?.[0].type).toBe("number");
    expect(schema.fields[0].type).toBe("decimal");
  });
  it("requires manual reentry of legacy numbers and preserves exact existing strings", () => {
    expect(decimalReentryFields(record, schema).map(field => field.key)).toEqual(["amount"]);
    expect(migrationValues(record, schema)).toEqual({});
    const exact = { ...record, values: { amount: "9007199254740993.01" } };
    expect(decimalReentryFields(exact, schema)).toEqual([]);
    expect(migrationValues(exact, schema)).toEqual(exact.values);
    expect(record.values.amount).toBe(0.1);
  });
});
