import type { BusinessRecord, FieldDefinition, ObjectPermission, RecordAccess, Schema, SubjectRule } from "./api";

export const actionNames: Record<string, string> = {
  read: "读取记录", create: "创建记录", update: "修改记录", archive: "归档记录",
  submit: "发起流程", export: "导出记录", domain: "业务领域操作",
};

export function permitted(record: BusinessRecord, action: string): boolean {
  return record.access ? record.access.actions[action] === true : true;
}
export function visibleFields(fields: FieldDefinition[], access?: RecordAccess): FieldDefinition[] {
  return access ? fields.filter((field) => access.readable_fields.includes(field.key)) : fields;
}
export function editableSchema(schema: Schema, access?: RecordAccess): Schema {
  return { ...schema, fields: access ? schema.fields.filter((field) =>
    access.readable_fields.includes(field.key) && access.writable_fields.includes(field.key)) : schema.fields };
}
export function writableValues(values: Record<string, unknown>, access?: RecordAccess): Record<string, unknown> {
  return access ? Object.fromEntries(Object.entries(values).filter(([key]) => access.writable_fields.includes(key))) : values;
}
export function ruleMode(rule: SubjectRule): "inherit" | "deny" | "custom" {
  return rule === undefined ? "inherit" : rule.length ? "custom" : "deny";
}
export function blankPolicy(key: string): ObjectPermission {
  return { object_key: key, version: 0, enabled: true, actions: {}, fields: {} };
}
