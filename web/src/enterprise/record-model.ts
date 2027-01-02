import type { BusinessRecord, Schema } from "./api";
import { isDecimalString } from "./decimal-model";

export function editingSchema(
  record: BusinessRecord,
  latest?: Schema,
): Schema | undefined {
  if (!record.schema_snapshot) return latest;
  return {
    id: latest?.id || record.object_key,
    key: record.object_key,
    name: latest?.name || record.object_key,
    fields: record.schema_snapshot,
    revision: record.schema_revision,
    version: latest?.version || 1,
  };
}

export function migrationValues(
  record: BusinessRecord,
  target: Schema,
): Record<string, unknown> {
  return Object.fromEntries(
    target.fields
      .filter((field) =>
        Object.prototype.hasOwnProperty.call(record.values, field.key) &&
        !decimalReentryFields(record, target).some(item => item.key === field.key),
      )
      .map((field) => [field.key, record.values[field.key]]),
  );
}

export function decimalReentryFields(record: BusinessRecord, target: Schema) {
  return target.fields.filter(field => field.type === "decimal" &&
    record.values[field.key] != null && record.values[field.key] !== "" &&
    !isDecimalString(record.values[field.key]));
}
