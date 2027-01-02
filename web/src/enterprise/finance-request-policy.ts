/** Account credentials have a separate transient endpoint, never a saved command. */
const accountSecrets = new Set(["account_number", "account_holder", "bank_name", "routing_number", "iban", "account_ciphertext", "ciphertext", "sealed", "sealed_account", "plaintext", "bank_secret"]);
export function containsFinanceSecret(value: unknown): boolean {
  if (typeof value === "string" && /^[\s]*[\[{]/.test(value)) {
    try { return containsFinanceSecret(JSON.parse(value)); } catch { return false; }
  }
  if (Array.isArray(value)) return value.some(containsFinanceSecret);
  if (!value || typeof value !== "object") return false;
  return Object.entries(value).some(([key, item]) => accountSecrets.has(key.toLowerCase()) || containsFinanceSecret(item));
}
export function assertSafeFinanceCommand(body: unknown): void {
  if (containsFinanceSecret(body)) throw new Error("账户资料只能通过独立安全提交，不能保存到业务原请求中。");
}
