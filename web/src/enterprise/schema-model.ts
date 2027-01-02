import type { FieldDefinition } from "./api";
import { compareDecimals, isDecimalString } from "./decimal-model";

export function publishedFields(fields: FieldDefinition[]): FieldDefinition[] {
  return fields.map((field) => {
    for (const [key, label] of [["minimum", "最小值"], ["maximum", "最大值"]] as const) {
      const value = field[key];
      if (value == null) continue;
      if (field.type === "decimal" ? !isDecimalString(value) : typeof value !== "number" || !Number.isFinite(value))
        throw new Error(`“${field.label}”的${label}请输入有效${field.type === "decimal" ? "完整数值，最多80字符且不含空格、加号、指数、前导零或负零" : "数字"}。`);
    }
    if (field.decimal_places != null && (field.type !== "decimal" || !Number.isInteger(field.decimal_places) || field.decimal_places < 0 || field.decimal_places > 78))
      throw new Error(`“${field.label}”的小数位数须为0至78的整数。`);
    if (field.minimum != null && field.maximum != null && (field.type === "decimal"
      ? compareDecimals(field.minimum as string, field.maximum as string) > 0
      : (field.minimum as number) > (field.maximum as number)))
      throw new Error(`“${field.label}”的最小值不能大于最大值。`);
    const options = field.options?.map(option => typeof option === "string" ? option : option.value);
    return { ...field, options: field.type === "enum" ? options || [] : [],
      reference_key: field.type === "string" ? field.reference_key || null : null };
  });
}
