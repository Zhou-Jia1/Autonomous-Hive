import { expect, it } from "vitest";
import { appendDeliveryPreference, deliveryPreference } from "./delivery-preference";

it("保留已有要求及换行，重复点击仅追加缺少的条目", () => {
  const first = deliveryPreference.split("\n")[0];
  const original = "保留内部引用编号。\r\n" + first + "\r\n";
  const result = appendDeliveryPreference(original);
  expect(result.startsWith(original)).toBe(true);
  expect(result.split(first)).toHaveLength(2);
  expect(appendDeliveryPreference(result)).toBe(result);
  expect(appendDeliveryPreference("")).toBe(deliveryPreference);
});

it("按后端字符限制判断长度，保留原有内容", () => {
  const remaining = 30000 - Array.from(deliveryPreference).length - 1;
  const fits = "🌿".repeat(remaining);
  expect(Array.from(appendDeliveryPreference(fits))).toHaveLength(30000);
  expect(() => appendDeliveryPreference(fits + "字")).toThrow("30,000");
});
