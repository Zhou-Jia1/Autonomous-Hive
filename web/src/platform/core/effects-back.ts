// Domain effects for finance, HR/payroll, scheduling, projects, after-sales,
// e-commerce, OA and platform jobs. Same transactional guarantees as trade.
import { dec } from "./decimal.ts";
import type { Effect } from "./engine.ts";
import { consume, move, SHOP_FULFILLMENT } from "./inventory.ts";
import { balanceCheck } from "./ledger.ts";
import type { VoucherLine } from "./ledger.ts";
import { addDays, derive, deptByCode, ensureOpen, fail, get, itemCost, lines, reverseVouchers, setState, touch, voucher, warehouseOf } from "./effects-util.ts";
import type { X } from "./effects-util.ts";
import type { Rec } from "./types.ts";
import { simulateCallback } from "./webhooks.ts";

const doc = (r: Rec) => ({ entity: r.entity, id: r.id, code: String(r.code ?? r.id) });
const today = (x: X) => x.p.today();

/** Monthly IIT bracket table (simplified non-cumulative; backend must implement cumulative withholding). */
const IIT: Array<[number, number, number]> = [[3000, 0.03, 0], [12000, 0.1, 210], [25000, 0.2, 1410], [35000, 0.25, 2660], [55000, 0.3, 4410], [80000, 0.35, 7160], [Infinity, 0.45, 15160]];

function invoicePaid(x: X, key: string, id: string, delta: string, detail: string) {
  const inv = get(x, key, id);
  const paid = dec.add(String(inv.paid_amount ?? 0), delta);
  if (dec.gt(paid, String(inv.total))) fail("OVERPAID", `${String(inv.code)} 核销后将超过价税合计`);
  if (dec.lt(paid, 0)) fail("NEGATIVE", "核销金额不能使已收/已付变为负数");
  const state = dec.isZero(paid) ? (key === "fin.ar_invoice" ? "issued" : "approved") : dec.gte(paid, String(inv.total)) ? "paid" : "partially_paid";
  touch(x, inv, detail, { paid_amount: paid, open_amount: dec.sub(String(inv.total), paid), state });
}

export const BACK_EFFECTS: Record<string, Effect> = {
  "period.check": (x) => {
    const code = String(x.rec.code);
    const vouchers = Object.values(x.p.table("fin.voucher")).filter((v) => v.company_id === x.rec.company_id && String(v.date ?? "").startsWith(code));
    const drafts = vouchers.filter((v) => ["draft", "pending_approval", "approved"].includes(v.state)).length;
    const arDrafts = Object.values(x.p.table("fin.ar_invoice")).filter((i) => i.company_id === x.rec.company_id && i.state === "draft" && String(i.invoice_date ?? "").startsWith(code)).length;
    const unmatched = Object.values(x.p.table("fin.bank_statement")).filter((b) => b.company_id === x.rec.company_id && b.state === "unmatched" && String(b.date ?? "").startsWith(code)).length;
    x.rec.close_checks = { checked_at: x.p.now(), unposted_vouchers: drafts, draft_invoices: arDrafts, unmatched_bank: unmatched, blocking: drafts > 0 };
  },
  "period.close": (x) => {
    const checks = x.rec.close_checks as { blocking?: boolean; unposted_vouchers?: number } | undefined;
    if (!checks || checks.blocking) fail("CLOSE_BLOCKED", `存在 ${checks?.unposted_vouchers ?? "?"} 张未过账凭证，不能关账`);
  },
  "voucher.post": (x) => {
    const check = balanceCheck((x.rec.lines ?? []) as unknown as VoucherLine[]);
    if (!check.balanced) fail("UNBALANCED", check.problems.join("；"));
    ensureOpen(x, x.rec.company_id, String(x.rec.date));
    x.rec.period = String(x.rec.date).slice(0, 7);
  },
  "voucher.reverse": (x) => {
    const day = today(x);
    ensureOpen(x, x.rec.company_id, day);
    const r = x.p.create(x.p.effective(x.p.systemCtx(x.rec, x.ctx.user_id)), "fin.voucher", { date: day, type: x.rec.type, lines: lines(x.rec).map((l) => ({ ...l, debit: l.credit, credit: l.debit, summary: `冲销：${String(l.summary)}` })), source: "reversal", source_ref: String(x.rec.code), period: day.slice(0, 7), reversal_of: x.rec.id }, { internal: true, state: "posted", links: [{ entity: "fin.voucher", id: x.rec.id, code: String(x.rec.code), relation: "source" }] });
    x.result.created = { entity: "fin.voucher", id: r.id, code: r.code };
  },
  "ar.issue": (x) => {
    if (x.rec.sales_order) {
      const so = get(x, "erp.sales_order", x.rec.sales_order);
      for (const l of lines(x.rec)) {
        const idx = typeof l._so_line === "number" ? l._so_line : lines(so).findIndex((s) => s.item === l.item);
        const sl = so.lines?.[idx];
        if (!sl) fail("LINE_UNMATCHED", "发票明细与订单不匹配");
        const open = dec.sub(String(sl.shipped_qty ?? 0), String(sl.invoiced_qty ?? 0));
        if (dec.gt(String(l.qty), open)) fail("OVER_INVOICE", `开票数量超过已发货未开票数量 ${dec.fixed(open, 2)}`);
        sl.invoiced_qty = dec.add(String(sl.invoiced_qty ?? 0), String(l.qty));
      }
      touch(x, so, `开票 ${String(x.rec.code)}`, { invoiced_amount: dec.add(String(so.invoiced_amount ?? 0), String(x.rec.amount)) });
    }
    x.rec.open_amount = x.rec.total;
    const base = dec.mul(String(x.rec.total), String(x.rec.fx_rate ?? 1), 2);
    const net = dec.mul(String(x.rec.amount), String(x.rec.fx_rate ?? 1), 2);
    voucher(x, x.rec.company_id, "ar", x.rec, [
      { code: "1122", summary: `销售开票 ${String(x.rec.code)}`, debit: base, customer: String(x.rec.customer) },
      { code: "6001", summary: `销售收入 ${String(x.rec.code)}`, credit: net },
      { code: "222101", summary: `销项税 ${String(x.rec.code)}`, credit: dec.sub(base, net) },
    ], String(x.rec.invoice_date));
    x.p.emit(x.rec.tenant_id, "fin.ar_invoice.einvoice_requested", "fin.ar_invoice", x.rec.id, { total: x.rec.total });
  },
  "ar.reverse": (x) => {
    if (x.rec.sales_order) {
      const so = get(x, "erp.sales_order", x.rec.sales_order);
      for (const l of lines(x.rec)) {
        const sl = so.lines?.[typeof l._so_line === "number" ? l._so_line : lines(so).findIndex((s) => s.item === l.item)];
        if (sl) sl.invoiced_qty = dec.max(0, dec.sub(String(sl.invoiced_qty ?? 0), String(l.qty)));
      }
      touch(x, so, `发票 ${String(x.rec.code)} 红冲`, { invoiced_amount: dec.max(0, dec.sub(String(so.invoiced_amount ?? 0), String(x.rec.amount))) });
    }
    reverseVouchers(x, x.rec, x.reason);
  },
  "collection.confirm": (x) => {
    let applied = "0";
    for (const l of lines(x.rec)) {
      const inv = get(x, "fin.ar_invoice", l.invoice);
      if (inv.customer !== x.rec.customer) fail("CUSTOMER_MISMATCH", `发票 ${String(inv.code)} 不属于该客户`);
      if (!["issued", "partially_paid"].includes(inv.state)) fail("INVOICE_NOT_OPEN", `发票 ${String(inv.code)} 不在可核销状态`);
      invoicePaid(x, "fin.ar_invoice", inv.id, String(l.amount), `收款 ${String(x.rec.code)} 核销`);
      applied = dec.add(applied, String(l.amount));
      if (inv.sales_order) {
        const so = get(x, "erp.sales_order", inv.sales_order);
        touch(x, so, `收款 ${String(x.rec.code)}`, { received_amount: dec.add(String(so.received_amount ?? 0), String(l.amount)) });
      }
    }
    if (dec.gt(applied, String(x.rec.amount))) fail("OVER_APPLIED", "核销合计超过收款金额");
    const customer = get(x, "mdm.customer", x.rec.customer);
    touch(x, customer, `收款释放信用`, { credit_used: dec.max(0, dec.sub(String(customer.credit_used ?? 0), applied)) });
    const unapplied = dec.sub(String(x.rec.amount), applied);
    voucher(x, x.rec.company_id, "receipt", x.rec, [
      { code: "1002", summary: `收款 ${String(x.rec.bank_ref)}`, debit: String(x.rec.amount) },
      { code: "1122", summary: `核销应收 ${String(x.rec.code)}`, credit: applied, customer: String(x.rec.customer) },
      { code: "2203", summary: `预收款 ${String(x.rec.code)}`, credit: unapplied, customer: String(x.rec.customer) },
    ], String(x.rec.received_date) < today(x).slice(0, 8) + "01" ? today(x) : String(x.rec.received_date));
    const stmt = Object.values(x.p.table("fin.bank_statement")).find((b) => b.ref === x.rec.bank_ref && b.state === "unmatched");
    if (stmt) touch(x, stmt, "收款确认自动匹配", { state: "matched", matched_ref: String(x.rec.code) });
  },
  "collection.refund": (x) => {
    const available = dec.sub(String(x.rec.unapplied ?? 0), String(x.rec.refunded ?? 0));
    const amount = String(x.payload.amount ?? available);
    if (dec.gt(amount, available)) fail("OVER_REFUND", `可退金额仅 ${dec.format(available)}`);
    const customer = get(x, "mdm.customer", x.rec.customer);
    const pay = derive(x, "fin.payment", { type: "refund", payee: customer.name, amount, currency: x.rec.currency, fx_rate: x.rec.fx_rate, planned_date: addDays(today(x), 2) });
    x.rec.refunded = dec.add(String(x.rec.refunded ?? 0), amount);
    x.result.created = { entity: "fin.payment", id: pay.id, code: pay.code };
  },
  "collection.reverse": (x) => {
    for (const l of lines(x.rec)) invoicePaid(x, "fin.ar_invoice", String(l.invoice), dec.neg(String(l.amount)), `收款 ${String(x.rec.code)} 冲销`);
    if (dec.gt(String(x.rec.refunded ?? 0), 0)) fail("HAS_REFUND", "已退款的收款单不能冲销");
    reverseVouchers(x, x.rec, x.reason);
  },
  "ap.check": (x) => {
    const po = get(x, "erp.purchase_order", x.rec.purchase_order);
    if (po.supplier !== x.rec.supplier) fail("SUPPLIER_MISMATCH", "发票供应商与采购订单不一致");
    const duplicate = Object.values(x.p.table("fin.ap_invoice")).find((i) => i.id !== x.rec.id && i.supplier === x.rec.supplier && i.invoice_no === x.rec.invoice_no && !["cancelled", "reversed"].includes(i.state));
    if (duplicate) fail("DUPLICATE_INVOICE", `发票号 ${String(x.rec.invoice_no)} 已登记于 ${String(duplicate.code)}`);
    const detail = lines(x.rec).map((l) => {
      const pl = lines(po).find((p2) => p2.item === l.item);
      if (!pl) return { item: l.item, issue: "订单无此物料" };
      const open = dec.sub(String(pl.accepted_qty ?? 0), String(pl.invoiced_qty ?? 0));
      const qtyOk = dec.lte(String(l.qty), open);
      const variance = dec.gt(String(pl.price), 0) ? dec.div(dec.abs(dec.sub(String(l.price), String(pl.price))), String(pl.price), 4) : "0";
      const priceOk = dec.lte(variance, "0.02");
      return { item: l.item, invoiced: l.qty, accepted_open: open, po_price: pl.price, invoice_price: l.price, price_variance: dec.mul(variance, 100, 2), qty_ok: qtyOk, price_ok: priceOk };
    });
    x.rec.match_detail = { checked_at: x.p.now(), tolerance: "价格 ±2%，数量 ≤ 检验合格未开票", lines: detail };
    x.rec.match_status = detail.every((d) => d.qty_ok && d.price_ok) ? "matched" : "variance";
  },
  "ap.post": (x) => {
    const po = get(x, "erp.purchase_order", x.rec.purchase_order);
    for (const l of lines(x.rec)) {
      const pl = lines(po).find((p2) => p2.item === l.item);
      if (pl) pl.invoiced_qty = dec.add(String(pl.invoiced_qty ?? 0), String(l.qty));
    }
    touch(x, po, `应付发票 ${String(x.rec.code)}`, { invoiced_amount: dec.add(String(po.invoiced_amount ?? 0), String(x.rec.total)) });
    x.rec.open_amount = x.rec.total;
    voucher(x, x.rec.company_id, "ap", x.rec, [
      { code: "2202", summary: `冲回暂估 ${String(x.rec.invoice_no)}`, debit: String(x.rec.amount), supplier: String(x.rec.supplier) },
      { code: "222102", summary: `进项税 ${String(x.rec.invoice_no)}`, debit: String(x.rec.tax) },
      { code: "2202", summary: `应付账款 ${String(x.rec.invoice_no)}`, credit: String(x.rec.total), supplier: String(x.rec.supplier) },
    ]);
  },
  "ap.reverse": (x) => {
    const po = get(x, "erp.purchase_order", x.rec.purchase_order);
    for (const l of lines(x.rec)) { const pl = lines(po).find((p2) => p2.item === l.item); if (pl) pl.invoiced_qty = dec.max(0, dec.sub(String(pl.invoiced_qty ?? 0), String(l.qty))); }
    touch(x, po, `应付发票 ${String(x.rec.code)} 冲销`);
    reverseVouchers(x, x.rec, x.reason);
  },
  "ap.create_payment": (x) => {
    const committed = Object.values(x.p.table("fin.payment")).filter((p2) => !["cancelled", "failed", "rejected"].includes(p2.state)).flatMap((p2) => lines(p2)).filter((l) => l.invoice === x.rec.id).reduce((s, l) => dec.add(s, String(l.amount)), "0");
    const open = dec.sub(dec.sub(String(x.rec.total), String(x.rec.paid_amount ?? 0)), dec.sub(committed, String(x.rec.paid_amount ?? 0)));
    const amount = dec.sub(String(x.rec.total), committed);
    if (!dec.gt(amount, 0) || !dec.gt(open, 0)) fail("ALREADY_REQUESTED", "该发票的未付金额已全部在付款流程中，防止重复付款");
    const supplier = get(x, "mdm.supplier", x.rec.supplier);
    const pay = derive(x, "fin.payment", { type: "supplier", supplier: supplier.id, payee: supplier.name, payee_account: supplier.bank_account ?? null, amount, planned_date: x.rec.due_date, lines: [{ invoice: x.rec.id, amount }] });
    x.result.created = { entity: "fin.payment", id: pay.id, code: pay.code };
  },
  "payment.execute": (x) => {
    if (x.rec.type === "supplier" && !x.rec.payee_account) fail("PAYEE_ACCOUNT_MISSING", "收款账号缺失，不能提交银行");
    for (const l of lines(x.rec)) if (l.invoice) {
      const inv = get(x, "fin.ap_invoice", l.invoice);
      if (dec.gt(String(l.amount), dec.sub(String(inv.total), String(inv.paid_amount ?? 0)))) fail("OVERPAY", `付款金额超过发票 ${String(inv.code)} 的未付金额`);
    }
    // Same payment instruction id on retry → the bank channel deduplicates.
    x.rec.bank_txn = x.rec.bank_txn ?? `BK${String(x.rec.code).replace(/\W/g, "")}`;
    const payload = { event: x.rec.payee_account === "6222000000000000" ? "bank.payment.failed" : "bank.payment.succeeded", bank_txn: x.rec.bank_txn, amount: x.rec.amount, reason: "收款账户状态异常（沙箱规则）" };
    x.p.onCommit.push(() => simulateCallback(x.p, x.rec.tenant_id, "bank", payload, 1500, true));
    x.result.async = { status: "processing", message: "已提交沙箱银行通道，等待签名回调确认（约 2 秒）" };
  },
  "payment.settle": (x) => {
    for (const l of lines(x.rec)) {
      if (l.invoice) invoicePaid(x, "fin.ap_invoice", String(l.invoice), String(l.amount), `付款 ${String(x.rec.code)}`);
      if (l.expense) { const e = get(x, "fin.expense", l.expense); touch(x, e, `付款 ${String(x.rec.code)}`, { state: "closed" }); }
    }
    const credit = { supplier: "2202", expense: "2241", refund: "2203", payroll: "2211", tax: "2221" }[String(x.rec.type)] ?? "2241";
    const base = dec.mul(String(x.rec.amount), String(x.rec.fx_rate ?? 1), 2);
    voucher(x, x.rec.company_id, "payment", x.rec, [{ code: credit, summary: `付款 ${String(x.rec.payee ?? "")}`, debit: base, supplier: (x.rec.supplier as string) ?? null }, { code: "1002", summary: `付款 ${String(x.rec.bank_txn)}`, credit: base }]);
  },
  "payment.fail": (x) => { x.p.notify([x.rec.owner_id, x.rec.created_by], { kind: "payment_failed", title: "付款被银行退回", body: `${String(x.rec.code)}：${x.reason}`, dedupe: `payfail:${x.rec.id}:${x.rec.version}`, link: `fin.payment/${x.rec.id}` }); },
  "expense.approve": (x) => {
    const year = Number(String(x.rec.date).slice(0, 4));
    const budget = Object.values(x.p.table("fin.budget")).find((b) => b.dept === x.rec.dept_id && b.year === year && b.category === x.rec.category && b.state === "approved");
    if (!budget) { x.result.warning = "该部门无对应预算，按无预算控制处理"; return; }
    const available = dec.sub(dec.sub(String(budget.amount), String(budget.committed ?? 0)), String(budget.spent ?? 0));
    if (dec.gt(String(x.rec.amount), available)) fail("BUDGET_EXCEEDED", `预算不足：${String(budget.name)} 可用 ${dec.format(available)}，申请 ${dec.format(String(x.rec.amount))}`, { budget: budget.id });
    touch(x, budget, `报销 ${String(x.rec.code)} 占用`, { committed: dec.add(String(budget.committed ?? 0), String(x.rec.amount)) });
    x.rec.budget_ref = budget.id;
  },
  "expense.post": (x) => {
    if (x.rec.budget_ref) { const b = get(x, "fin.budget", x.rec.budget_ref); touch(x, b, `报销 ${String(x.rec.code)} 入账`, { committed: dec.max(0, dec.sub(String(b.committed ?? 0), String(x.rec.amount))), spent: dec.add(String(b.spent ?? 0), String(x.rec.amount)) }); }
    if (x.rec.project) { const pj = get(x, "pm.project", x.rec.project); touch(x, pj, `费用 ${String(x.rec.code)} 归集`, { cost_actual: dec.add(String(pj.cost_actual ?? 0), String(x.rec.amount)) }); }
    voucher(x, x.rec.company_id, "expense", x.rec, [{ code: x.rec.category === "marketing" ? "6601" : "6602", summary: `报销 ${String(x.rec.title)}`, debit: String(x.rec.amount), project: (x.rec.project as string) ?? null }, { code: "2241", summary: `应付报销款 ${x.p.org.userName(String(x.rec.claimant))}`, credit: String(x.rec.amount) }]);
    derive(x, "fin.payment", { type: "expense", payee: x.p.org.userName(String(x.rec.claimant)), amount: x.rec.amount, planned_date: addDays(today(x), 3), lines: [{ expense: x.rec.id, amount: x.rec.amount }] }, { dept_id: deptByCode(x, "FIN-ARAP", x.rec.tenant_id) });
  },
  "asset.dispose": (x) => {
    const net = dec.sub(String(x.rec.original_value), String(x.rec.accumulated ?? 0));
    voucher(x, x.rec.company_id, "asset", x.rec, [{ code: "1602", summary: `处置 ${String(x.rec.name)}`, debit: String(x.rec.accumulated ?? 0) }, { code: "6711", summary: `处置损失 ${String(x.rec.name)}`, debit: net }, { code: "1601", summary: `处置 ${String(x.rec.name)}`, credit: String(x.rec.original_value) }]);
  },
  "tax.declare": (x) => { x.p.emit(x.rec.tenant_id, "fin.tax.declared", "fin.tax", x.rec.id, { payable: x.rec.payable }); x.result.external = "税局申报需电子税务局/税控接口（外部依赖，未接入时仅记录申报数据）"; },
  "bank.match": (x) => {
    const receipt = Object.values(x.p.table("fin.receipt")).find((r) => r.bank_ref === x.rec.ref && dec.eq(String(r.amount), String(x.rec.amount)) && r.state === "confirmed");
    const pay = Object.values(x.p.table("fin.payment")).find((r) => r.bank_txn === x.rec.ref && dec.eq(String(r.amount), String(x.rec.amount)) && r.state === "executed");
    if (!receipt && !pay) fail("NO_MATCH", "未找到流水号和金额都一致的收款或付款单，请人工核对");
    x.rec.matched_ref = String((receipt ?? pay)!.code);
    if (pay) setState(x, pay, "reconciled", `银行流水 ${String(x.rec.ref)} 对账`);
  },
  "bank.unmatch": (x) => { x.rec.matched_ref = null; },

  "candidate.hire": (x) => {
    const dept = x.p.org.dept(String(x.rec.dept));
    const position = x.p.db.org.positions.find((p2) => p2.dept_id === x.rec.dept);
    const onb = derive(x, "hr.onboarding", { name: x.rec.name, candidate: x.rec.id, company: dept?.company_id, dept: x.rec.dept, position_id: position?.id ?? "", start_date: addDays(today(x), 7), base_salary: x.rec.expected_salary }, { dept_id: deptByCode(x, "HR", x.rec.tenant_id) });
    x.rec.onboarding = onb.id;
    x.result.created = { entity: "hr.onboarding", id: onb.id, code: onb.code };
  },
  "hr.provision": (x) => {
    if (x.rec.user_id) { x.result.idempotent = "账号已开通，未重复创建"; return; }
    const position = x.p.org.position(String(x.rec.position_id));
    if (!position || position.dept_id !== x.rec.dept) fail("POSITION_INVALID", "岗位不存在或不属于所选部门");
    const org = x.p.db.org;
    if (org.users.some((u) => u.email === x.rec.email)) fail("EMAIL_TAKEN", "工作邮箱已被其他账号使用");
    const userId = `u-${x.p.id("usr").split("-")[1]}`;
    org.users.push({ id: userId, tenant_id: x.rec.tenant_id, name: String(x.rec.name), email: String(x.rec.email), employee_no: "", status: "active", title: position.name, color: "#3E63DD", sso_subject: `oidc|${userId}`, phone: "", joined_at: String(x.rec.start_date) });
    org.assignments.push({ id: x.p.id("as"), tenant_id: x.rec.tenant_id, user_id: userId, position_id: position.id, company_id: position.company_id, dept_id: position.dept_id, kind: "primary", start: String(x.rec.start_date) < today(x) ? String(x.rec.start_date) : today(x), end: null, status: "active", reason: `入职 ${String(x.rec.code)}` });
    const emp = derive(x, "hr.employee", { name: x.rec.name, id_no: x.rec.id_no, email: x.rec.email, dept: x.rec.dept, hire_date: x.rec.start_date, base_salary: x.rec.base_salary, position_name: position.name, manager: x.p.org.manager(userId, position.id, today(x)), user_id: userId }, { company_id: position.company_id, dept_id: deptByCode(x, "HR", x.rec.tenant_id), state: "onboarding" });
    org.users.find((u) => u.id === userId)!.employee_no = String(emp.code);
    x.p.db.orgHistory.push({ at: x.p.now(), actor: x.ctx.user_id, change: "account_provisioned", detail: { user: userId, position: position.id, roles: position.roles, source: x.rec.code } });
    x.p.orgChanged();
    x.rec.user_id = userId;
    x.rec.employee = emp.id;
    x.rec.checklist = { account: "已开通（平台账号 + SSO 主体）", roles: position.roles, position: position.name, equipment: "待行政发放", training: "已加入入职培训" };
    x.p.emit(x.rec.tenant_id, "hr.onboarding.provisioned", "hr.onboarding", x.rec.id, { user: userId, roles: position.roles });
  },
  "hr.onboard_complete": (x) => { if (x.rec.employee) setState(x, get(x, "hr.employee", x.rec.employee), "active", `入职完成 ${String(x.rec.code)}`); },
  "hr.transfer": (x) => {
    const emp = get(x, "hr.employee", x.rec.employee);
    const userId = String(emp.user_id ?? "");
    if (!userId) fail("NO_ACCOUNT", "员工没有平台账号");
    const position = x.p.org.position(String(x.rec.to_position_id));
    if (!position) fail("POSITION_INVALID", "目标岗位不存在");
    const org = x.p.db.org;
    const effective = String(x.rec.effective_date);
    const kind = { transfer: "primary", promotion: "primary", temporary: "temporary", concurrent: "concurrent", acting: "acting" }[String(x.rec.type)] as "primary";
    if (kind === "primary") for (const a of org.assignments.filter((a2) => a2.user_id === userId && a2.kind === "primary" && a2.status !== "ended")) { a.end = addDays(effective, -1); if (effective <= today(x)) a.status = "ended"; }
    org.assignments.push({ id: x.p.id("as"), tenant_id: x.rec.tenant_id, user_id: userId, position_id: position.id, company_id: position.company_id, dept_id: position.dept_id, kind, start: effective, end: (x.rec.end_date as string) ?? null, status: effective <= today(x) ? "active" : "scheduled", reason: `${String(x.rec.code)}：${String(x.rec.reason)}` });
    if (kind === "primary") touch(x, emp, `调动 ${String(x.rec.code)}`, { dept: position.dept_id, position_name: position.name });
    x.rec.from_position = x.rec.from_position ?? emp.position_name;
    org.positions.find((p2) => p2.id === position.id);
    x.p.db.orgHistory.push({ at: x.p.now(), actor: x.ctx.user_id, change: `assignment_${kind}`, detail: { user: userId, to: position.id, effective, end: x.rec.end_date ?? null } });
    x.p.orgChanged();
    x.p.notify([userId], { kind: "org", title: "岗位变动已生效", body: `${position.name}（${x.p.org.deptName(position.dept_id)}），权限将按新岗位计算`, dedupe: `transfer:${x.rec.id}` });
  },
  "hr.revoke": (x) => {
    const emp = get(x, "hr.employee", x.rec.employee);
    const userId = String(emp.user_id ?? "");
    const org = x.p.db.org;
    const now = x.p.now();
    const to = String(x.rec.handover_to);
    if (to === userId) fail("HANDOVER_SELF", "交接人不能是离职员工本人");
    const ended = org.assignments.filter((a) => a.user_id === userId && a.status !== "ended");
    ended.forEach((a) => { a.status = "ended"; a.end = String(x.rec.last_day); });
    const bindings = org.bindings.filter((b) => b.user_id === userId && !b.revoked_at);
    bindings.forEach((b) => (b.revoked_at = now));
    const delegations = org.delegations.filter((d) => (d.from_user_id === userId || d.to_user_id === userId) && !d.revoked_at);
    delegations.forEach((d) => { d.revoked_at = now; d.revoked_by = x.ctx.user_id; });
    const tasks = x.p.db.wf.tasks.filter((t) => t.assignee_id === userId && t.state === "open");
    for (const t of tasks) x.p.wf.reassign(t.id, x.ctx.user_id, to, "离职交接", true);
    let records = 0;
    for (const table of Object.values(x.p.db.tables)) for (const r of Object.values(table)) {
      if (r.owner_id !== userId || r.deleted_at) continue;
      records++;
      r.owner_id = to;
      r.version += 1;
    }
    const user = org.users.find((u) => u.id === userId);
    if (user) { user.status = "offboarded"; user.left_at = String(x.rec.last_day); }
    x.p.db.notifications = x.p.db.notifications.filter((n) => n.user_id !== userId || n.read_at);
    x.rec.revocation = { at: now, assignments_ended: ended.length, role_bindings_revoked: bindings.length, delegations_revoked: delegations.length, tasks_reassigned: tasks.length, records_transferred: records, account: "已停用（会话失效、SSO 禁用事件已发出）", history: "历史单据、审批记录与审计日志保留原始操作人" };
    setState(x, emp, "leaving", `离职 ${String(x.rec.code)}`);
    x.p.db.orgHistory.push({ at: now, actor: x.ctx.user_id, change: "access_revoked", detail: { user: userId, ...x.rec.revocation as object } });
    x.p.orgChanged();
    x.p.emit(x.rec.tenant_id, "hr.offboarding.revoked", "hr.offboarding", x.rec.id, { user: userId });
  },
  "hr.offboard_complete": (x) => { setState(x, get(x, "hr.employee", x.rec.employee), "left", `离职完成 ${String(x.rec.code)}`); },
  "leave.approve": (x) => {
    for (const r of Object.values(x.p.table("sched.roster")).filter((r2) => r2.user === x.rec.employee && String(r2.date) >= String(x.rec.start) && String(r2.date) <= String(x.rec.end))) touch(x, r, `请假 ${String(x.rec.code)}`, { note: "请假", on_leave: true });
  },
  "leave.cancel": (x) => {
    for (const r of Object.values(x.p.table("sched.roster")).filter((r2) => r2.user === x.rec.employee && r2.on_leave && String(r2.date) >= String(x.rec.start) && String(r2.date) <= String(x.rec.end))) touch(x, r, `撤销请假 ${String(x.rec.code)}`, { note: null, on_leave: false });
  },
  "payroll.calculate": (x) => {
    const period = String(x.rec.period);
    if (Object.values(x.p.table("hr.payroll_run")).some((r) => r.id !== x.rec.id && r.period === period && r.company_id === x.rec.company_id && ["approved", "paid", "pending_approval"].includes(r.state))) fail("PERIOD_DONE", `${period} 已有审批中或已批准的薪资批次`);
    const end = `${period}-28`;
    const employees = Object.values(x.p.table("hr.employee")).filter((e) => e.state === "active" && x.p.org.companyTree(x.rec.company_id).includes(e.company_id) && dec.gt(String(e.base_salary ?? 0), 0));
    const policies = Object.values(x.p.table("hr.insurance"));
    const out = employees.map((e) => {
      const policy = policies.filter((p2) => p2.city === e.social_city && String(p2.effective_from) <= end).sort((a, b) => String(b.effective_from).localeCompare(String(a.effective_from)))[0];
      if (!policy) fail("POLICY_MISSING", `${String(e.name)} 的社保缴纳地 ${String(e.social_city)} 未配置政策`);
      const base = String(e.base_salary);
      const daily = dec.div(base, "21.75", 4);
      const att = Object.values(x.p.table("hr.attendance")).filter((a) => a.user === e.user_id && String(a.date).startsWith(period));
      const absent = att.filter((a) => a.status === "absent").length;
      const overtime = dec.sum(att, (a) => String(a.overtime_hours ?? 0));
      const otPay = dec.round(dec.mul(dec.mul(dec.div(daily, 8, 4), overtime), "1.5"), 2);
      const deduction = dec.round(dec.mul(daily, absent), 2);
      const insuredBase = dec.min(dec.max(base, String(policy.base_min)), String(policy.base_max));
      const socialRate = dec.add(String(policy.pension_ee), String(policy.medical_ee), String(policy.unemployment_ee));
      const social = dec.round(dec.mul(insuredBase, dec.div(socialRate, 100, 6)), 2);
      const housing = dec.round(dec.mul(insuredBase, dec.div(String(policy.housing_ee), 100, 6)), 2);
      const gross = dec.sub(dec.add(base, otPay), deduction);
      const taxable = dec.max(0, dec.sub(dec.sub(dec.sub(gross, social), housing), "5000"));
      const bracket = IIT.find(([limit]) => dec.toNumber(taxable) <= limit)!;
      const tax = dec.max(0, dec.round(dec.sub(dec.mul(taxable, String(bracket[1])), String(bracket[2])), 2));
      const net = dec.sub(dec.sub(dec.sub(gross, social), housing), tax);
      const employer = dec.round(dec.mul(insuredBase, dec.div(String(policy.employer_total), 100, 6)), 2);
      return { employee: e.name, base, overtime: otPay, deduction, social_ee: social, housing_ee: housing, tax, net, employer_cost: dec.add(gross, employer), _employee_id: e.id };
    });
    x.rec.lines = out;
    x.rec.headcount = out.length;
    x.rec.total_net = dec.sum(out, (l) => l.net);
    x.rec.total_cost = dec.sum(out, (l) => l.employer_cost);
    x.rec.calculated_by = x.ctx.user_id;
    x.rec.rule_version = "CN-2026.11（月度简化税表；累计预扣法待后端实现）";
  },
  "payroll.pay": (x) => {
    voucher(x, x.rec.company_id, "payroll", x.rec, [{ code: "6602", summary: `${String(x.rec.period)} 工资`, debit: String(x.rec.total_cost) }, { code: "2211", summary: `${String(x.rec.period)} 应付工资`, credit: String(x.rec.total_cost) }]);
    const pay = derive(x, "fin.payment", { type: "payroll", payee: `${String(x.rec.period)} 工资代发（${String(x.rec.headcount)} 人）`, amount: x.rec.total_net, planned_date: addDays(today(x), 1) }, { dept_id: deptByCode(x, "FIN-TR", x.rec.tenant_id) });
    x.result.created = { entity: "fin.payment", id: pay.id, code: pay.code };
  },
  "swap.apply": (x) => {
    const roster = Object.values(x.p.table("sched.roster"));
    const mine = roster.find((r) => r.user === x.rec.requester && r.date === x.rec.date);
    const theirs = roster.find((r) => r.user === x.rec.counterpart && r.date === x.rec.counter_date);
    if (!mine || !theirs) fail("ROSTER_MISSING", "换班双方的原排班记录不存在");
    if (roster.some((r) => r.user === x.rec.counterpart && r.date === x.rec.date && r.id !== theirs.id) || roster.some((r) => r.user === x.rec.requester && r.date === x.rec.counter_date && r.id !== mine.id)) fail("SWAP_CONFLICT", "换班后同一人同一天将出现两个班次");
    touch(x, mine, `换班 ${String(x.rec.code)}`, { user: x.rec.counterpart, source: "swap" });
    touch(x, theirs, `换班 ${String(x.rec.code)}`, { user: x.rec.requester, source: "swap" });
  },

  "project.start": (x) => {
    if (!Object.values(x.p.table("pm.task")).some((t) => t.project === x.rec.id)) fail("NO_TASKS", "请先建立 WBS 任务计划再启动");
    if (!Object.values(x.p.table("pm.allocation")).some((a) => a.project === x.rec.id && a.user === x.rec.manager)) derive(x, "pm.allocation", { project: x.rec.id, user: x.rec.manager, role: "项目经理", start: x.rec.start_date, end: x.rec.end_date, allocation: 50, cost_rate: "300" });
  },
  "project.check_acceptance": (x) => {
    const open = Object.values(x.p.table("pm.task")).filter((t) => t.project === x.rec.id && !["done", "cancelled"].includes(t.state));
    if (open.length) fail("TASKS_OPEN", `仍有 ${open.length} 个任务未完成：${open.slice(0, 3).map((t) => t.name).join("、")}`);
  },
  "project.settle": (x) => {
    if (x.rec.contract) {
      const contract = get(x, "crm.contract", x.rec.contract);
      const remaining = dec.sub(String(contract.total), String(x.rec.invoiced ?? 0));
      if (dec.gt(remaining, 0)) {
        const item = Object.values(x.p.table("mdm.item")).find((i) => i.type === "service")!;
        const inv = derive(x, "fin.ar_invoice", { customer: x.rec.customer, project: x.rec.id, invoice_date: today(x), due_date: addDays(today(x), 30), lines: [{ item: item.id, qty: 1, price: dec.round(dec.div(remaining, "1.13"), 2) }] }, { dept_id: deptByCode(x, "FIN-ARAP", x.rec.tenant_id) });
        x.rec.invoiced = dec.add(String(x.rec.invoiced ?? 0), remaining);
        x.result.created = { entity: "fin.ar_invoice", id: inv.id, code: inv.code };
      }
    }
    voucher(x, x.rec.company_id, "project", x.rec, [{ code: "6401", summary: `项目成本结转 ${String(x.rec.code)}`, debit: String(x.rec.cost_actual ?? 0), project: x.rec.id }, { code: "5001", summary: `项目成本结转 ${String(x.rec.code)}`, credit: String(x.rec.cost_actual ?? 0), project: x.rec.id }]);
  },
  "task.start": (x) => {
    const preds = String(x.rec.predecessors ?? "").split(/[,，]/).map((s) => s.trim()).filter(Boolean);
    const blocking = Object.values(x.p.table("pm.task")).filter((t) => t.project === x.rec.project && preds.includes(String(t.wbs)) && t.state !== "done");
    if (blocking.length) fail("PREDECESSOR_OPEN", `前置任务未完成：${blocking.map((t) => `${String(t.wbs)} ${String(t.name)}`).join("、")}`);
  },
  "task.complete": (x) => {
    x.rec.progress = 100;
    const project = get(x, "pm.project", x.rec.project);
    const tasks = Object.values(x.p.table("pm.task")).filter((t) => t.project === project.id && t.state !== "cancelled");
    const weight = (t: Rec) => Math.max(1, Number(t.duration ?? 1));
    const done = tasks.reduce((s, t) => s + weight(t) * (t.id === x.rec.id ? 100 : Number(t.progress ?? 0)), 0);
    const progress = Math.round(done / Math.max(1, tasks.reduce((s, t) => s + weight(t), 0)));
    const ratio = Number(project.cost_ratio ?? 0);
    touch(x, project, `任务 ${String(x.rec.wbs)} 完成`, { progress, health: ratio > progress + 15 ? "red" : ratio > progress + 5 ? "amber" : "green" });
  },
  "milestone.accept": (x) => { x.rec.accepted_at = today(x); },
  "milestone.invoice": (x) => {
    const project = get(x, "pm.project", x.rec.project);
    if (!project.contract) fail("NO_CONTRACT", "项目未关联合同，不能按里程碑开票");
    const contract = get(x, "crm.contract", project.contract);
    const amount = dec.round(dec.mul(String(contract.total), dec.div(String(x.rec.billing_pct ?? 0), 100, 6)), 2);
    if (!dec.gt(amount, 0)) fail("NO_BILLING", "里程碑开票比例为 0");
    const item = Object.values(x.p.table("mdm.item")).find((i) => i.type === "service")!;
    const inv = derive(x, "fin.ar_invoice", { customer: project.customer, project: project.id, invoice_date: today(x), due_date: addDays(today(x), 30), lines: [{ item: item.id, qty: 1, price: dec.round(dec.div(amount, "1.13"), 2) }] }, { dept_id: deptByCode(x, "FIN-ARAP", x.rec.tenant_id) });
    touch(x, project, `里程碑 ${String(x.rec.name)} 开票`, { invoiced: dec.add(String(project.invoiced ?? 0), amount) });
    x.result.created = { entity: "fin.ar_invoice", id: inv.id, code: inv.code };
  },
  "timesheet.approve": (x) => {
    const sameDay = Object.values(x.p.table("pm.timesheet")).filter((t) => t.user === x.rec.user && t.date === x.rec.date && ["approved", "pending_approval"].includes(t.state) && t.id !== x.rec.id);
    if (dec.gt(dec.add(dec.sum(sameDay, (t) => String(t.hours)), String(x.rec.hours)), 24)) fail("HOURS_EXCEEDED", "同一天工时合计超过 24 小时");
    const allocation = Object.values(x.p.table("pm.allocation")).find((a) => a.project === x.rec.project && a.user === x.rec.user);
    const rate = String(allocation?.cost_rate ?? "150");
    const project = get(x, "pm.project", x.rec.project);
    touch(x, project, `工时 ${String(x.rec.hours)}h 计入成本`, { cost_actual: dec.add(String(project.cost_actual ?? 0), dec.mul(String(x.rec.hours), rate, 2)) });
    if (x.rec.task) { const t = get(x, "pm.task", x.rec.task); touch(x, t, "工时审批", { actual_hours: Number(t.actual_hours ?? 0) + Number(x.rec.hours) }); }
  },

  "ticket.triage": (x) => {
    const hours = { P1: 4, P2: 8, P3: 24, P4: 72 }[String(x.rec.priority)] ?? 24;
    x.rec.sla_due = new Date(Date.parse(x.p.now()) + hours * 3600000).toISOString();
    x.p.notify([String(x.rec.engineer)], { kind: "handoff", title: "新服务工单", body: `${String(x.rec.code)} ${String(x.rec.subject)}（${String(x.rec.priority)}，SLA ${hours} 小时）`, dedupe: `ticket:${x.rec.id}:triage`, link: `svc.ticket/${x.rec.id}` });
    x.rec.participants = [String(x.rec.engineer)];
  },
  "ticket.diagnose": (x) => {
    const serial = String(x.rec.serial ?? "");
    const w = serial ? Object.values(x.p.table("svc.warranty")).find((w2) => w2.item === x.rec.item && (w2.serial === serial || String(w2.serial).startsWith(`${serial}/`))) : undefined;
    x.rec.warranty = !w ? "unknown" : w.state === "active" && String(w.end) >= today(x) ? "in" : "out";
    if (x.rec.fault) { const f = get(x, "svc.fault", x.rec.fault); touch(x, f, `工单 ${String(x.rec.code)}`, { occurrences: Number(f.occurrences ?? 0) + 1 }); }
  },
  "ticket.schedule": (x) => {
    const start = String(x.payload.start ?? `${addDays(today(x), 1)}T10:00:00+08:00`);
    const end = String(x.payload.end ?? new Date(Date.parse(start) + 2 * 3600000).toISOString());
    const clash = Object.values(x.p.table("svc.appointment")).find((a) => a.engineer === x.rec.engineer && ["scheduled", "confirmed"].includes(a.state) && Date.parse(String(a.start)) < Date.parse(end) && Date.parse(start) < Date.parse(String(a.end)));
    if (clash) fail("ENGINEER_BUSY", `工程师在该时段已有预约（${new Date(String(clash.start)).toLocaleString("zh-CN")}），请调整时间`, { conflict: clash.id });
    const ap = derive(x, "svc.appointment", { ticket: x.rec.id, engineer: x.rec.engineer, start, end, address: x.rec.address, geo: x.rec.geo }, { state: "scheduled" });
    x.result.created = { entity: "svc.appointment", id: ap.id, code: ap.id };
  },
  "ticket.start_repair": (x) => {
    const wh = warehouseOf(x, "c-mfg", "spare");
    const rp = derive(x, "svc.repair", { ticket: x.rec.id, engineer: x.rec.engineer, warehouse: wh.id, labor_fee: x.rec.warranty === "in" ? "0" : "300" });
    x.result.created = { entity: "svc.repair", id: rp.id, code: rp.code };
  },
  "ticket.resolve": (x) => {
    const open = Object.values(x.p.table("svc.repair")).filter((r) => r.ticket === x.rec.id && !["completed", "cancelled"].includes(r.state));
    if (open.length) fail("REPAIR_OPEN", `维修单 ${open.map((r) => r.code).join("、")} 未完工`);
  },
  "ticket.settle": (x) => {
    const repairs = Object.values(x.p.table("svc.repair")).filter((r) => r.ticket === x.rec.id && r.state === "completed");
    if (x.rec.warranty === "in") { x.rec.charge = "0"; return; }
    const chargeLines = repairs.flatMap((r) => lines(r).filter((l) => !l.warranty).map((l) => ({ item: l.item, qty: l.qty, price: l.price ?? 0 })));
    const labor = repairs.reduce((s, r) => dec.add(s, String(r.labor_fee ?? 0)), "0");
    const service = Object.values(x.p.table("mdm.item")).find((i) => i.type === "service");
    if (dec.gt(labor, 0) && service) chargeLines.push({ item: service.id, qty: 1, price: labor });
    x.rec.charge = dec.sum(chargeLines, (l) => dec.mul(String(l.qty), String(l.price), 2));
    if (dec.gt(String(x.rec.charge), 0)) {
      const inv = derive(x, "fin.ar_invoice", { customer: x.rec.customer, service_ticket: x.rec.id, invoice_date: today(x), due_date: addDays(today(x), 15), lines: chargeLines }, { company_id: x.rec.company_id, dept_id: deptByCode(x, "FIN-ARAP", x.rec.tenant_id) });
      x.result.created = { entity: "fin.ar_invoice", id: inv.id, code: inv.code };
    }
  },
  "ticket.close": (x) => {
    const review = Object.values(x.p.table("svc.review")).find((r) => r.ticket === x.rec.id);
    if (review) x.rec.rating = review.rating;
    else derive(x, "crm.visit", { subject: `服务 ${String(x.rec.code)} 回访`, customer: x.rec.customer, trigger: "service", planned_at: addDays(today(x), 2) }, { dept_id: deptByCode(x, "SVC", x.rec.tenant_id) });
  },
  "repair.issue_parts": (x) => {
    let cost = "0";
    for (const l of lines(x.rec)) {
      const c = itemCost(x, l.item);
      consume(x.p.db, { tenant_id: x.rec.tenant_id, company_id: get(x, "mdm.warehouse", x.rec.warehouse).company_id, warehouse: String(x.rec.warehouse), item: String(l.item), qty: String(l.qty), doc: doc(x.rec), actor: x.ctx.user_id, reason: "维修备件领用", cost: c }, x.p.now(), () => x.p.id("mv"));
      cost = dec.add(cost, dec.mul(String(l.qty), c, 2));
    }
    x.rec.parts_issued = true;
    const whCompany = get(x, "mdm.warehouse", x.rec.warehouse).company_id;
    voucher(x, whCompany, "inventory", x.rec, [{ code: "6601", summary: `售后备件 ${String(x.rec.code)}`, debit: cost }, { code: "1405", summary: `售后备件 ${String(x.rec.code)}`, credit: cost }]);
  },
  "inspection.complete": (x) => {
    if (x.rec.result === "ok") return;
    if (x.rec.equipment) derive(x, "mes.equipment_order", { equipment: x.rec.equipment, type: "corrective", planned_date: addDays(today(x), x.rec.result === "critical" ? 0 : 3), fault: `巡检发现：${String(x.rec.site)}` }, { dept_id: deptByCode(x, "EQP", x.rec.tenant_id), state: "open" });
    else if (x.rec.customer) derive(x, "svc.ticket", { subject: `巡检问题：${String(x.rec.site)}`, customer: x.rec.customer, item: Object.values(x.p.table("mdm.item")).find((i) => i.type === "finished")?.id, category: "fault", priority: x.rec.result === "critical" ? "P1" : "P3", description: "巡检发现异常", channel: "mobile" });
  },

  "shop.cancel": (x) => {
    if (x.rec.coupon) { const c = get(x, "shop.coupon", x.rec.coupon); touch(x, c, `订单 ${String(x.rec.code)} 取消退券`, { used: Math.max(0, Number(c.used ?? 0) - 1) }); }
    if (Number(x.rec.points_used ?? 0) > 0) { const m = get(x, "shop.member", x.rec.member); touch(x, m, `订单 ${String(x.rec.code)} 取消退积分`, { points: Number(m.points ?? 0) + Number(x.rec.points_used) }); }
  },
  "shop.ship": (x) => {
    const wh = warehouseOf(x, SHOP_FULFILLMENT.company, SHOP_FULFILLMENT.warehouseType);
    let cost = "0";
    for (const l of lines(x.rec)) {
      const listing = get(x, "shop.listing", l.listing);
      const c = itemCost(x, listing.item);
      consume(x.p.db, { tenant_id: x.rec.tenant_id, company_id: wh.company_id, warehouse: wh.id, item: String(listing.item), qty: String(l.qty), doc: doc(x.rec), actor: x.ctx.user_id, reason: "商城发货", cost: c }, x.p.now(), () => x.p.id("mv"));
      touch(x, listing, `订单 ${String(x.rec.code)}`, { sold: Number(listing.sold ?? 0) + Number(l.qty) });
      cost = dec.add(cost, dec.mul(String(l.qty), c, 2));
    }
    const tracking = `DEMO-${x.p.id("tracking")}`;
    derive(x, "shop.shipment", { order: x.rec.id, carrier: "sf", tracking_no: tracking, status: "created", events: [{ at: x.p.now(), status: "created", note: "已揽收" }] });
    voucher(x, wh.company_id, "inventory", x.rec, [{ code: "6401", summary: `商城发货 ${String(x.rec.code)}`, debit: cost }, { code: "1405", summary: `商城发货 ${String(x.rec.code)}`, credit: cost }]);
    x.p.onCommit.push(() => simulateCallback(x.p, x.rec.tenant_id, "logistics", { event: "logistics.track", tracking_no: tracking, status: "delivered", note: "已签收（沙箱物流）" }, 4000, false));
  },
  "shop.complete": (x) => {
    const m = get(x, "shop.member", x.rec.member);
    const spent = dec.add(String(m.total_spent ?? 0), String(x.rec.paid ?? 0));
    const level = dec.gte(spent, 20000) ? "platinum" : dec.gte(spent, 5000) ? "gold" : dec.gte(spent, 1000) ? "silver" : "normal";
    touch(x, m, `订单 ${String(x.rec.code)} 完成`, { points: Number(m.points ?? 0) + Math.floor(dec.toNumber(String(x.rec.paid ?? 0))), total_spent: spent, level });
    if (m.referrer) { const d = get(x, "shop.distributor", m.referrer); touch(x, d, `订单 ${String(x.rec.code)} 佣金`, { commission_total: dec.add(String(d.commission_total ?? 0), dec.round(dec.mul(String(x.rec.paid ?? 0), dec.div(String(d.commission_rate), 100, 6)), 2)) }); }
    const paid = String(x.rec.paid ?? 0);
    const net = dec.round(dec.div(paid, "1.13"), 2);
    voucher(x, "c-trd", "ar", x.rec, [{ code: "1002", summary: `商城收入 ${String(x.rec.code)}`, debit: paid }, { code: "6001", summary: `商城收入 ${String(x.rec.code)}`, credit: net }, { code: "222101", summary: `销项税 ${String(x.rec.code)}`, credit: dec.sub(paid, net) }]);
  },
  "refund.approve": () => {},
  "refund.execute": (x) => {
    const order = get(x, "shop.order", x.rec.order);
    const refundable = dec.sub(String(order.paid ?? 0), String(order.refunded ?? 0));
    if (dec.gt(String(x.rec.amount), refundable)) fail("OVER_REFUND", `可退金额 ${dec.format(refundable)}`);
    const txn = `RF${String(x.rec.code).replace(/\W/g, "")}`;
    if (!Object.values(x.p.table("shop.payment")).some((p2) => p2.txn_id === txn)) x.p.create(x.p.effective(x.p.systemCtx(order)), "shop.payment", { order: order.id, provider: "sandbox", txn_id: txn, amount: x.rec.amount, kind: "refund", received_at: x.p.now() }, { internal: true, state: "verified" });
    const refunded = dec.add(String(order.refunded ?? 0), String(x.rec.amount));
    touch(x, order, `退款 ${String(x.rec.code)}`, { refunded, state: dec.gte(refunded, String(order.paid ?? 0)) ? "refunded" : order.state });
    if (x.rec.type === "return_refund") {
      const wh = warehouseOf(x, SHOP_FULFILLMENT.company, SHOP_FULFILLMENT.warehouseType);
      for (const l of lines(order)) { const listing = get(x, "shop.listing", l.listing); move(x.p.db, { tenant_id: x.rec.tenant_id, company_id: wh.company_id, warehouse: wh.id, item: String(listing.item), lot: "", from: "outside", to: "quarantine", qty: String(l.qty), reason: "商城退货待检", doc: doc(x.rec), actor: x.ctx.user_id }, x.p.now(), x.p.id("mv")); }
    }
  },

  "document.issue": (x) => { const users = x.p.db.org.assignments.filter((a) => a.company_id === x.rec.company_id && a.status !== "ended").map((a) => a.user_id); x.p.notify(users, { kind: "document", title: `发文：${String(x.rec.title)}`, body: String(x.rec.code), dedupe: `doc:${x.rec.id}`, link: `oa.document/${x.rec.id}` }); },
  "notice.publish": (x) => {
    const companies = x.rec.audience === "tenant" ? x.p.db.org.companies.filter((c) => c.tenant_id === x.rec.tenant_id).map((c) => c.id) : [x.rec.company_id];
    if (x.rec.audience === "tenant") x.rec.scope = "tenant";
    const users = x.p.db.org.assignments.filter((a) => companies.includes(a.company_id) && a.status !== "ended").map((a) => a.user_id);
    x.p.notify(users, { kind: "notice", title: `公告：${String(x.rec.title)}`, body: String(x.rec.body).slice(0, 80), dedupe: `notice:${x.rec.id}`, link: `oa.notice/${x.rec.id}` });
  },
  "seal.stamp": (x) => {
    const seal = get(x, "oa.seal", x.rec.seal);
    touch(x, seal, `用印 ${String(x.rec.code)}`, { uses: Number(seal.uses ?? 0) + Number(x.rec.copies ?? 1) });
    derive(x, "oa.archive", { title: `用印存档：${String(x.rec.document_name)}`, category: x.rec.contract ? "contract" : "document", source_ref: String(x.rec.code), retention_years: 10 }, { dept_id: deptByCode(x, "ADM", x.rec.tenant_id), state: "filed" });
  },
  "vehicle.dispatch": (x) => {
    const clash = Object.values(x.p.table("oa.vehicle_request")).find((r) => r.id !== x.rec.id && r.vehicle === x.rec.vehicle && ["approved", "completed"].includes(r.state) && r.dispatched && Date.parse(String(r.start)) < Date.parse(String(x.rec.end)) && Date.parse(String(x.rec.start)) < Date.parse(String(r.end)));
    if (clash) fail("VEHICLE_BUSY", "该车辆在此时段已派出");
    x.rec.dispatched = true;
  },
  "asset.handover": (x) => {
    const asset = get(x, "fin.asset", x.rec.asset);
    if (x.rec.type === "borrow" || x.rec.type === "transfer") { const u = String(x.rec.to_user); const a = x.p.org.activeAssignments(u, today(x))[0]; touch(x, asset, `资产${x.rec.type === "borrow" ? "领用" : "调拨"}`, { custodian: u, dept: a?.dept_id ?? asset.dept, state: "in_use" }); }
    if (x.rec.type === "return") touch(x, asset, "资产归还", { custodian: null, state: "idle" });
    if (x.rec.type === "repair") touch(x, asset, "资产报修", { state: "repair" });
  },
  "report.share_to_manager": (x) => {
    const a = x.p.org.activeAssignments(x.rec.owner_id, today(x))[0];
    const m = a ? x.p.org.manager(x.rec.owner_id, a.position_id, today(x)) : null;
    if (m) { x.rec.participants = [m]; x.p.notify([m], { kind: "report", title: `${x.p.org.userName(x.rec.owner_id)} 提交了${String(x.rec.period)}汇报`, body: String(x.rec.done).slice(0, 80), dedupe: `report:${x.rec.id}`, link: `oa.report/${x.rec.id}` }); }
  },
  "job.run": (x) => runJob(x),
  "integration.test": (x) => {
    if (!x.rec.credential_ref) fail("CREDENTIAL_REF_MISSING", "缺少凭据引用（vault://...），无法测试");
    x.rec.last_success = x.p.now();
    x.result.message = "沙箱连通性测试通过（模拟）；真实服务需在后端以密钥库凭据调用";
  },
};

function runJob(x: X) {
  const started = x.p.now();
  let detail = "";
  let status: "success" | "failed" | "skipped" = "success";
  const running = x.p.db.jobs.find((j) => j.job === x.rec.id && j.status === "success" && Date.parse(started) - Date.parse(j.started_at) < 1000);
  if (running) { status = "skipped"; detail = "上一实例仍持有锁，跳过以防重复执行"; }
  else switch (x.rec.handler) {
    case "reminder": { const r = x.p.wf.tick(); detail = `催办 ${r.reminded}，超时升级 ${r.escalated}`; break; }
    case "sla_scan": {
      const overdue = Object.values(x.p.table("svc.ticket")).filter((t) => t.sla_due && String(t.sla_due) < started && !["resolved", "settled", "closed", "cancelled"].includes(t.state));
      for (const t of overdue) x.p.notify([String(t.engineer), ...x.p.org.usersWithRole("service_manager", t.company_id, x.p.today())], { kind: "overdue", title: "服务工单超出 SLA", body: `${String(t.code)} ${String(t.subject)}`, dedupe: `sla:${t.id}`, link: `svc.ticket/${t.id}` });
      detail = `超时工单 ${overdue.length} 个`;
      break;
    }
    case "order_timeout": {
      const expired = Object.values(x.p.table("shop.order")).filter((o) => o.state === "pending_payment" && o.pay_deadline && String(o.pay_deadline) < started);
      for (const o of expired) setState(x, o, "cancelled", "超时未支付自动关闭");
      detail = `关闭未支付订单 ${expired.length} 个`;
      break;
    }
    case "depreciation": {
      const assets = Object.values(x.p.table("fin.asset")).filter((a) => ["in_use", "idle"].includes(a.state));
      const byCompany = new Map<string, string>();
      for (const a of assets) {
        const monthly = dec.round(dec.div(dec.mul(String(a.original_value), dec.sub(1, dec.div(String(a.salvage_rate ?? 5), 100, 6))), String(a.life_months)), 2);
        const remaining = dec.sub(dec.mul(String(a.original_value), dec.sub(1, dec.div(String(a.salvage_rate ?? 5), 100, 6))), String(a.accumulated ?? 0));
        const amount = dec.min(monthly, dec.max(0, remaining));
        if (!dec.gt(amount, 0)) continue;
        touch(x, a, "月度折旧", { accumulated: dec.add(String(a.accumulated ?? 0), amount) });
        byCompany.set(a.company_id, dec.add(byCompany.get(a.company_id) ?? 0, amount));
      }
      for (const [company, amount] of byCompany) voucher(x, company, "asset", x.rec, [{ code: "6602", summary: "固定资产折旧", debit: amount }, { code: "1602", summary: "固定资产折旧", credit: amount }]);
      detail = `计提 ${assets.length} 项资产`;
      break;
    }
    case "warranty_expire": {
      const expired = Object.values(x.p.table("svc.warranty")).filter((w) => w.state === "active" && String(w.end) < x.p.today());
      for (const w of expired) setState(x, w, "expired", "保修到期");
      detail = `过保 ${expired.length} 条`;
      break;
    }
    case "backup": detail = "已生成快照（浏览器模拟：导出存储快照；生产需数据库级备份与恢复演练）"; break;
    case "fx_sync": status = "failed"; detail = "外部汇率源未配置（外部依赖）"; break;
    default: detail = "已执行";
  }
  x.p.db.jobs.push({ id: x.p.id("job"), tenant_id: x.rec.tenant_id, job: x.rec.id, started_at: started, finished_at: x.p.now(), status, detail });
  x.rec.last_run = started;
  x.rec.last_result = status;
  x.result.message = detail;
}

