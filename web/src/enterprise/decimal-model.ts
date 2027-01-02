import type { FieldDefinition } from "./api";

export const DECIMAL_MAX_LENGTH = 80;

export function isDecimalString(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= DECIMAL_MAX_LENGTH &&
    /^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$/.test(value) && !/^-0(?:\.0+)?$/.test(value);
}

// Compare the sign, integer digits and padded fraction without floating point conversion.
export function compareDecimals(left: string, right: string): -1 | 0 | 1 {
  if (!isDecimalString(left) || !isDecimalString(right)) throw new Error("请输入有效的十进制数值。");
  const negativeLeft = left.startsWith("-");
  const negativeRight = right.startsWith("-");
  if (negativeLeft !== negativeRight) return negativeLeft ? -1 : 1;
  const [wholeLeft, fractionLeft = ""] = left.replace(/^-/, "").split(".");
  const [wholeRight, fractionRight = ""] = right.replace(/^-/, "").split(".");
  const length = Math.max(fractionLeft.length, fractionRight.length);
  const fractionA = fractionLeft.padEnd(length, "0");
  const fractionB = fractionRight.padEnd(length, "0");
  const absolute = wholeLeft.length !== wholeRight.length
    ? wholeLeft.length < wholeRight.length ? -1 : 1
    : wholeLeft !== wholeRight ? wholeLeft < wholeRight ? -1 : 1
      : fractionA === fractionB ? 0 : fractionA < fractionB ? -1 : 1;
  return (negativeLeft ? -absolute : absolute) as -1 | 0 | 1;
}

export function decimalFieldValue(field: FieldDefinition, value: unknown): string {
  if (!isDecimalString(value))
    throw new Error(`“${field.label}”请输入完整数值，最多80字符；不要使用空格、加号、指数、前导零或负零。`);
  if (field.decimal_places != null && (value.split(".")[1]?.length || 0) > field.decimal_places)
    throw new Error(field.decimal_places === 0
      ? `“${field.label}”不允许小数。`
      : `“${field.label}”最多允许 ${field.decimal_places} 位小数。`);
  if (field.minimum != null) {
    if (!isDecimalString(field.minimum)) throw new Error(`“${field.label}”的最小值设置无效，请联系管理员。`);
    if (compareDecimals(value, field.minimum) < 0) throw new Error(`“${field.label}”不能小于 ${field.minimum}。`);
  }
  if (field.maximum != null) {
    if (!isDecimalString(field.maximum)) throw new Error(`“${field.label}”的最大值设置无效，请联系管理员。`);
    if (compareDecimals(value, field.maximum) > 0) throw new Error(`“${field.label}”不能大于 ${field.maximum}。`);
  }
  return value;
}
