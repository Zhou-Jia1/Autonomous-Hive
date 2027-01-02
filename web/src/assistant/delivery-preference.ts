const lines = [
  "用简体中文回答，先写结论，再列出可以执行的步骤。",
  "给关键结论注明依据和日期。证据不足时，写明还需要核实什么。",
  "最后列出验收方法，分别标明已验证项、阻塞项和下一步。",
];

export const deliveryPreference = lines.join("\n");

export function appendDeliveryPreference(original: string) {
  const existing = new Set(original.split(/\r?\n/).map(line => line.trim()));
  const missing = lines.filter(line => !existing.has(line));
  if (!missing.length) return original;
  const separator = original.length && !original.endsWith("\n") ? "\n" : "";
  const updated = original + separator + missing.join("\n");
  if (Array.from(updated).length > 30000) throw new Error("追加后会超过工作要求的 30,000 字上限，请先精简已有文字。");
  return updated;
}
