// General ledger helpers: chart of accounts seed, balanced voucher checks,
// trial balance, balance sheet and income statement from posted vouchers.
import { dec } from "./decimal.ts";
import type { Dec } from "./decimal.ts";
import type { Rec } from "./types.ts";

export const ACCOUNTS: Array<[string, string, string, "debit" | "credit"]> = [
  ["1001", "库存现金", "asset", "debit"], ["1002", "银行存款", "asset", "debit"], ["1122", "应收账款", "asset", "debit"], ["1123", "预付账款", "asset", "debit"],
  ["1221", "其他应收款", "asset", "debit"], ["1403", "原材料", "asset", "debit"], ["1405", "库存商品", "asset", "debit"], ["1601", "固定资产", "asset", "debit"],
  ["1602", "累计折旧", "asset", "credit"], ["2202", "应付账款", "liability", "credit"], ["2203", "预收账款", "liability", "credit"], ["2211", "应付职工薪酬", "liability", "credit"],
  ["2221", "应交税费", "liability", "credit"], ["222101", "应交增值税（销项）", "liability", "credit"], ["222102", "应交增值税（进项）", "liability", "debit"], ["2241", "其他应付款", "liability", "credit"],
  ["4001", "实收资本", "equity", "credit"], ["4103", "本年利润", "equity", "credit"], ["5001", "生产成本", "cost", "debit"], ["5101", "制造费用", "cost", "debit"],
  ["6001", "主营业务收入", "revenue", "credit"], ["6051", "其他业务收入", "revenue", "credit"], ["6401", "主营业务成本", "expense", "debit"], ["6601", "销售费用", "expense", "debit"],
  ["6602", "管理费用", "expense", "debit"], ["6603", "财务费用", "expense", "debit"], ["6711", "营业外支出", "expense", "debit"],
];

export interface VoucherLine { summary: string; account: string; debit: Dec; credit: Dec; currency?: string; fx_rate?: Dec; aux_customer?: string | null; aux_supplier?: string | null; aux_project?: string | null }

export function balanceCheck(lines: VoucherLine[]): { debit: Dec; credit: Dec; balanced: boolean; problems: string[] } {
  const problems: string[] = [];
  lines.forEach((l, i) => {
    const d = dec.parse(l.debit || 0);
    const c = dec.parse(l.credit || 0);
    if (dec.gt(d, 0) && dec.gt(c, 0)) problems.push(`第 ${i + 1} 行不能同时有借方和贷方`);
    if (dec.isZero(d) && dec.isZero(c)) problems.push(`第 ${i + 1} 行金额为 0`);
    if (dec.lt(d, 0) || dec.lt(c, 0)) problems.push(`第 ${i + 1} 行金额不能为负，冲销请使用红字冲销`);
    if (!dec.eq(dec.round(d, 2), d) || !dec.eq(dec.round(c, 2), c)) problems.push(`第 ${i + 1} 行金额超过 2 位小数`);
  });
  const debit = dec.sum(lines, (l) => l.debit || 0);
  const credit = dec.sum(lines, (l) => l.credit || 0);
  if (!dec.eq(debit, credit)) problems.push(`借贷不平衡：借方 ${dec.format(debit)}，贷方 ${dec.format(credit)}`);
  if (lines.length < 2) problems.push("凭证至少需要两条分录");
  return { debit, credit, balanced: problems.length === 0, problems };
}

export interface BalanceRow { account: string; name: string; type: string; direction: "debit" | "credit"; opening: Dec; debit: Dec; credit: Dec; closing: Dec }

/** Trial balance from posted vouchers; account ids map to fin.account records. */
export function trialBalance(vouchers: Rec[], accounts: Rec[], period?: string): BalanceRow[] {
  const map = new Map<string, BalanceRow>();
  for (const a of accounts) map.set(a.id, { account: String(a.code), name: String(a.name), type: String(a.type), direction: a.direction as "debit" | "credit", opening: "0", debit: "0", credit: "0", closing: "0" });
  for (const v of vouchers) {
    if (v.state !== "posted" && v.state !== "reversed") continue;
    const before = period ? String(v.period) < period : false;
    const inPeriod = !period || v.period === period;
    if (!before && !inPeriod) continue;
    for (const line of (v.lines ?? []) as unknown as VoucherLine[]) {
      const row = map.get(line.account);
      if (!row) continue;
      const net = row.direction === "debit" ? dec.sub(line.debit || 0, line.credit || 0) : dec.sub(line.credit || 0, line.debit || 0);
      if (before) row.opening = dec.add(row.opening, net);
      else {
        row.debit = dec.add(row.debit, line.debit || 0);
        row.credit = dec.add(row.credit, line.credit || 0);
      }
    }
  }
  for (const row of map.values()) {
    const net = row.direction === "debit" ? dec.sub(row.debit, row.credit) : dec.sub(row.credit, row.debit);
    row.closing = dec.add(row.opening, net);
  }
  return [...map.values()].sort((a, b) => a.account.localeCompare(b.account));
}

export function statements(rows: BalanceRow[]) {
  // Postings go to leaf accounts only; contra accounts (e.g. 1602, 222102) carry the opposite direction.
  const natural: Record<string, "debit" | "credit"> = { asset: "debit", expense: "debit", cost: "debit", liability: "credit", equity: "credit", revenue: "credit" };
  const sum = (type: string) => dec.sum(rows.filter((r) => r.type === type), (r) => (r.direction === natural[type] ? r.closing : dec.neg(r.closing)));
  const revenue = sum("revenue");
  const expense = dec.add(sum("expense"), sum("cost"));
  const profit = dec.sub(revenue, expense);
  const assets = sum("asset");
  const liabilities = sum("liability");
  const equity = dec.add(sum("equity"), profit);
  return { revenue, expense, profit, assets, liabilities, equity, balanced: dec.eq(assets, dec.add(liabilities, equity)) };
}
