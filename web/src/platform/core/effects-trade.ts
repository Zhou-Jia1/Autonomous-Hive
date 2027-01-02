// Domain effects for order-to-cash, procure-to-pay, inventory and
// make-to-order. Each effect runs inside the transition's transaction: any
// thrown error rolls back every document, stock move and voucher it touched.
import { dec } from "./decimal.ts";
import type { Effect } from "./engine.ts";
import { ApiError } from "./engine.ts";
import { consume, move, onHand, release, reserve, reverseDocument } from "./inventory.ts";
import { addDays, derive, deptByCode, fail, get, itemCost, lines, lotNo, reverseVouchers, setState, TERMS_DAYS, touch, voucher, warehouseOf } from "./effects-util.ts";
import type { X } from "./effects-util.ts";
import type { Rec } from "./types.ts";

const doc = (r: Rec) => ({ entity: r.entity, id: r.id, code: String(r.code ?? r.id) });
const sum = (rows: Array<Record<string, unknown>>, key: string) => dec.sum(rows, (l) => String(l[key] ?? 0));

function soExposure(so: Rec) { return dec.mul(String(so.total ?? 0), String(so.fx_rate ?? 1), 2); }

function matchLine(source: Rec, line: Record<string, unknown>, key: string, remaining: (l: Record<string, unknown>) => string): number {
  const idx = line[key];
  if (typeof idx === "number" && source.lines?.[idx]) return idx;
  const found = (source.lines ?? []).findIndex((l) => l.item === line.item && dec.gt(remaining(l), 0));
  if (found < 0) fail("LINE_UNMATCHED", `明细物料 ${String(line.item)} 在来源单据中没有可匹配的剩余数量`);
  return found;
}

export const TRADE_EFFECTS: Record<string, Effect> = {
  "master.activate": () => {},

  "opportunity.advance": (x) => {
    if (x.rec.state === "needs_analysis" && !dec.gt(String(x.rec.amount ?? 0), 0)) fail("GUARD_FAILED", "进入方案报价前需填写预计金额");
  },
  "opportunity.lose": (x) => {
    x.rec.lost_reason = x.reason;
    const competitor = Object.values(x.p.table("crm.competitor")).find((c) => c.name && String(x.rec.competitor ?? "").includes(String(c.name)));
    if (competitor) touch(x, competitor, `输单给 ${String(competitor.name)}`, { losses_to: Number(competitor.losses_to ?? 0) + 1 });
  },

  "quote.send": (x) => {
    if (String(x.rec.valid_until) < x.p.today()) fail("QUOTE_EXPIRED", "报价已过有效期，不能发送");
  },
  "quote.accept": (x) => {
    const customer = get(x, "mdm.customer", x.rec.customer);
    const contract = derive(x, "crm.contract", {
      name: `${String(customer.name)} 供货合同`, customer: x.rec.customer, quote: x.rec.id, currency: x.rec.currency,
      start_date: x.p.today(), end_date: addDays(x.p.today(), 365), payment_terms: customer.payment_terms ?? "net30",
      lines: lines(x.rec).map((l) => ({ item: l.item, qty: l.qty, price: dec.round(dec.mul(String(l.price), dec.sub(1, dec.div(String(l.discount ?? 0), 100))), 2), discount: 0 })),
    }, { owner: x.rec.owner_id });
    x.result.created = { entity: "crm.contract", id: contract.id, code: contract.code };
    if (x.rec.opportunity) {
      const opp = get(x, "crm.opportunity", x.rec.opportunity);
      if (["proposal", "negotiation"].includes(opp.state)) setState(x, opp, "won", `报价 ${String(x.rec.code)} 已被客户接受`);
    }
  },

  "contract.sign": (x) => {
    x.rec.signed_at = x.p.today();
    x.p.handoff(x.rec, "ar_accountant", x.rec.company_id, "新签合同待建立信用与回款计划", `${String(x.rec.code)} 金额 ${dec.format(String(x.rec.total))}`);
  },
  "contract.to_order": (x) => {
    const wh = warehouseOf(x, "c-mfg", "finished");
    const so = derive(x, "erp.sales_order", {
      customer: x.rec.customer, contract: x.rec.id, warehouse: wh.id, order_date: x.p.today(), delivery_date: addDays(x.p.today(), 14), currency: x.rec.currency, fx_rate: "1",
      lines: lines(x.rec).map((l) => ({ item: l.item, qty: l.qty, price: l.price })),
    });
    x.rec.ordered_amount = dec.add(String(x.rec.ordered_amount ?? 0), String(so.total));
    x.result.created = { entity: "erp.sales_order", id: so.id, code: so.code };
  },
  "contract.terminate": (x) => {
    for (const so of Object.values(x.p.table("erp.sales_order")).filter((s) => s.contract === x.rec.id && ["approved", "partially_shipped", "on_hold"].includes(s.state))) {
      release(x.p.db, "erp.sales_order", so.id, x.ctx.user_id, String(so.code), so.company_id, x.p.now(), () => x.p.id("mv"));
      setState(x, so, "closed", `合同终止：${x.reason}`);
    }
  },

  "so.credit_check": (x) => {
    const customer = get(x, "mdm.customer", x.rec.customer);
    if (customer.state !== "active") fail("CUSTOMER_INACTIVE", "客户不是生效状态，不能提交订单");
    const limit = String(customer.credit_limit ?? 0);
    const available = dec.sub(limit, String(customer.credit_used ?? 0));
    x.rec.credit_hold = dec.gt(limit, 0) && dec.gt(soExposure(x.rec), available);
    if (x.rec.credit_hold) x.result.warning = `超出信用额度：可用 ${dec.format(available)}，本单 ${dec.format(soExposure(x.rec))}，将进入应收信用审批`;
  },
  "so.approve": (x) => {
    const customer = get(x, "mdm.customer", x.rec.customer);
    touch(x, customer, `销售订单 ${String(x.rec.code)} 占用信用`, { credit_used: dec.add(String(customer.credit_used ?? 0), soExposure(x.rec)) });
    const shortages: string[] = [];
    lines(x.rec).forEach((l, i) => {
      const reserved = reserve(x.p.db, { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, warehouse: String(x.rec.warehouse), item: String(l.item), qty: String(l.qty), doc: { ...doc(x.rec), line: i }, actor: x.ctx.user_id, partial: true }, x.p.now(), () => x.p.id("mv"));
      l.reserved_qty = reserved;
      if (dec.lt(reserved, String(l.qty))) shortages.push(`${x.p.titleOf("mdm.item", String(l.item))} 缺 ${dec.fixed(dec.sub(String(l.qty), reserved), 2)}`);
    });
    x.rec.shortage = shortages.join("；") || null;
    if (shortages.length) {
      x.p.handoff(x.rec, "planner", "c-mfg", "销售订单缺货待排产", `${String(x.rec.code)}：${shortages.join("；")}`);
      x.p.emit(x.rec.tenant_id, "erp.sales_order.shortage", "erp.sales_order", x.rec.id, { shortages });
    }
    x.p.handoff(x.rec, "warehouse_manager", get(x, "mdm.warehouse", x.rec.warehouse).company_id, "销售订单待发货", `${String(x.rec.code)} 已批准${shortages.length ? "（部分缺货）" : ""}`);
  },
  "so.cancel": (x) => {
    if (lines(x.rec).some((l) => dec.gt(String(l.shipped_qty ?? 0), 0))) fail("HAS_SHIPMENTS", "已有发货的订单不能作废，请使用短交关闭或退货");
    if (x.rec.state === "approved") {
      release(x.p.db, "erp.sales_order", x.rec.id, x.ctx.user_id, String(x.rec.code), x.rec.company_id, x.p.now(), () => x.p.id("mv"));
      const customer = get(x, "mdm.customer", x.rec.customer);
      touch(x, customer, `订单 ${String(x.rec.code)} 作废释放信用`, { credit_used: dec.max(0, dec.sub(String(customer.credit_used ?? 0), soExposure(x.rec))) });
    }
  },
  "so.hold": () => {},
  "so.create_delivery": (x) => {
    const open = Object.values(x.p.table("erp.delivery")).filter((d) => d.sales_order === x.rec.id && ["draft", "picked"].includes(d.state));
    const pending = (i: number) => dec.sum(open.flatMap((d) => lines(d).filter((l) => l._so_line === i)), (l) => String(l.qty));
    const out = lines(x.rec).map((l, i) => ({ item: l.item, qty: dec.sub(dec.sub(String(l.qty), String(l.shipped_qty ?? 0)), pending(i)), _so_line: i })).filter((l) => dec.gt(l.qty, 0));
    if (!out.length) fail("NOTHING_TO_SHIP", "没有待发货数量（可能已有未发运的发货单）");
    const wh = get(x, "mdm.warehouse", x.rec.warehouse);
    const customer = get(x, "mdm.customer", x.rec.customer);
    const dn = derive(x, "erp.delivery", { sales_order: x.rec.id, customer: x.rec.customer, warehouse: wh.id, receiver: customer.contact, address: customer.address, lines: out }, { company_id: wh.company_id, dept_id: deptByCode(x, wh.company_id === "c-sz" ? "SZ-WMS" : "WMS", x.rec.tenant_id) });
    dn.participants = [x.rec.owner_id];
    x.result.created = { entity: "erp.delivery", id: dn.id, code: dn.code };
  },
  "so.short_close": (x) => {
    release(x.p.db, "erp.sales_order", x.rec.id, x.ctx.user_id, String(x.rec.code), x.rec.company_id, x.p.now(), () => x.p.id("mv"));
    const unshipped = dec.sub(String(x.rec.total), String(x.rec.shipped_amount ?? 0));
    const customer = get(x, "mdm.customer", x.rec.customer);
    touch(x, customer, `订单 ${String(x.rec.code)} 短交释放信用`, { credit_used: dec.max(0, dec.sub(String(customer.credit_used ?? 0), unshipped)) });
  },
  "so.close": (x) => { release(x.p.db, "erp.sales_order", x.rec.id, x.ctx.user_id, String(x.rec.code), x.rec.company_id, x.p.now(), () => x.p.id("mv")); },
  "so.create_invoice": (x) => {
    const out = lines(x.rec).map((l, i) => ({ item: l.item, qty: dec.sub(String(l.shipped_qty ?? 0), String(l.invoiced_qty ?? 0)), price: l.price, _so_line: i })).filter((l) => dec.gt(l.qty, 0));
    const pendingDraft = Object.values(x.p.table("fin.ar_invoice")).some((inv) => inv.sales_order === x.rec.id && inv.state === "draft");
    if (pendingDraft) fail("DRAFT_EXISTS", "该订单已有未开具的发票草稿，请先处理");
    if (!out.length) fail("NOTHING_TO_INVOICE", "没有已发货未开票的数量");
    const customer = get(x, "mdm.customer", x.rec.customer);
    const inv = derive(x, "fin.ar_invoice", { customer: x.rec.customer, sales_order: x.rec.id, invoice_date: x.p.today(), due_date: addDays(x.p.today(), TERMS_DAYS[String(customer.payment_terms)] ?? 30), currency: x.rec.currency, fx_rate: x.rec.fx_rate, lines: out }, { dept_id: deptByCode(x, "FIN-ARAP", x.rec.tenant_id) });
    inv.participants = [x.rec.owner_id];
    x.result.created = { entity: "fin.ar_invoice", id: inv.id, code: inv.code };
  },

  "delivery.pick": (x) => {
    const so = get(x, "erp.sales_order", x.rec.sales_order);
    if (!["approved", "partially_shipped"].includes(so.state)) fail("SO_NOT_SHIPPABLE", `销售订单状态为“${so.state}”，不能拣货（可能被冻结或关闭）`);
    for (const l of lines(x.rec)) {
      const i = matchLine(so, l, "_so_line", (s) => dec.sub(String(s.qty), String(s.shipped_qty ?? 0)));
      const sl = so.lines![i];
      const remaining = dec.sub(String(sl.qty), String(sl.shipped_qty ?? 0));
      if (dec.gt(String(l.qty), remaining)) fail("OVER_SHIP", `发货数量超过订单剩余数量 ${dec.fixed(remaining, 2)}`);
      const stock = onHand(x.p.db, x.rec.tenant_id, String(l.item), String(x.rec.warehouse));
      const reservedForLine = dec.sum(x.p.db.reservations.filter((r) => r.doc.id === so.id && r.doc.line === i && r.state === "active"), (r) => dec.sub(r.qty, r.consumed));
      if (dec.lt(dec.add(reservedForLine, stock.available), String(l.qty))) fail("STOCK_INSUFFICIENT", `${x.p.titleOf("mdm.item", String(l.item))} 可用+预留 ${dec.fixed(dec.add(reservedForLine, stock.available), 2)}，不足 ${dec.fixed(String(l.qty), 2)}；可分批发货或等待生产入库`, { item: l.item });
      l._so_line = i;
    }
  },
  "delivery.ship": (x) => {
    const so = get(x, "erp.sales_order", x.rec.sales_order);
    let cost = "0";
    let amount = "0";
    for (const l of lines(x.rec)) {
      const i = matchLine(so, l, "_so_line", (s) => dec.sub(String(s.qty), String(s.shipped_qty ?? 0)));
      const unitCost = itemCost(x, l.item);
      const used = consume(x.p.db, { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, warehouse: String(x.rec.warehouse), item: String(l.item), qty: String(l.qty), reservationDoc: { entity: "erp.sales_order", id: so.id, line: i }, doc: doc(x.rec), actor: x.ctx.user_id, reason: "销售出库", cost: unitCost }, x.p.now(), () => x.p.id("mv"));
      l.lot = used.map((u) => u.lot).filter(Boolean).join(",");
      const sl = so.lines![i];
      sl.shipped_qty = dec.add(String(sl.shipped_qty ?? 0), String(l.qty));
      cost = dec.add(cost, dec.mul(String(l.qty), unitCost, 2));
      amount = dec.add(amount, dec.mul(String(l.qty), String(sl.price), 2));
      const item = get(x, "mdm.item", l.item);
      if (Number(item.warranty_months ?? 0) > 0) for (const u of used) {
        const serial = `${u.lot || "NOLOT"}/${String(x.rec.code)}`;
        if (!Object.values(x.p.table("svc.warranty")).some((w) => w.serial === serial)) derive(x, "svc.warranty", { serial, item: l.item, customer: so.customer, delivery: x.rec.id, start: x.p.today(), end: addDays(x.p.today(), Number(item.warranty_months) * 30), terms: `${String(item.warranty_months)} 个月整机保修` }, { company_id: so.company_id, dept_id: deptByCode(x, "SVC", x.rec.tenant_id), state: "active" });
      }
    }
    x.rec.ship_date = x.p.today();
    const fully = lines(so).every((l) => dec.gte(String(l.shipped_qty ?? 0), String(l.qty)));
    touch(x, so, `发货单 ${String(x.rec.code)} 发运`, { shipped_amount: dec.add(String(so.shipped_amount ?? 0), amount), state: fully ? "shipped" : "partially_shipped" });
    voucher(x, x.rec.company_id, "inventory", x.rec, [{ code: "6401", summary: `销售出库 ${String(x.rec.code)}`, debit: cost }, { code: "1405", summary: `销售出库 ${String(x.rec.code)}`, credit: cost }]);
    x.p.handoff(so, "ar_accountant", so.company_id, "已发货待开票", `${String(so.code)} 发运 ${String(x.rec.code)}，金额 ${dec.format(amount)}`);
    x.p.emit(x.rec.tenant_id, "erp.delivery.shipped", "erp.delivery", x.rec.id, { carrier: x.rec.carrier, tracking_no: x.rec.tracking_no });
  },
  "delivery.deliver": (x) => {
    x.rec.delivered_at = x.p.today();
    const so = get(x, "erp.sales_order", x.rec.sales_order);
    derive(x, "crm.visit", { subject: `发货 ${String(x.rec.code)} 签收回访`, customer: so.customer, trigger: "delivery", planned_at: addDays(x.p.today(), 3) }, { company_id: so.company_id, dept_id: so.dept_id, owner: so.owner_id });
  },
  "delivery.cancel": () => {},
  "return.receive": (x) => {
    const dn = get(x, "erp.delivery", x.rec.delivery);
    const so = get(x, "erp.sales_order", dn.sales_order);
    let credit = "0";
    for (const l of lines(x.rec)) {
      const dl = lines(dn).find((d) => d.item === l.item);
      if (!dl) fail("LINE_UNMATCHED", "退货物料不在原发货单中");
      const returnable = dec.sub(String(dl.qty), String(dl.returned_qty ?? 0));
      if (dec.gt(String(l.qty), returnable)) fail("OVER_RETURN", `退货数量超过可退数量 ${dec.fixed(returnable, 2)}`);
      dl.returned_qty = dec.add(String(dl.returned_qty ?? 0), String(l.qty));
      const bucket = l.disposition === "restock" ? "available" : l.disposition === "scrap" ? "damaged" : "quarantine";
      move(x.p.db, { tenant_id: x.rec.tenant_id, company_id: dn.company_id, warehouse: String(dn.warehouse), item: String(l.item), lot: String(l.lot ?? String(dl.lot ?? "").split(",")[0] ?? ""), from: "outside", to: bucket, qty: String(l.qty), reason: "销售退货入库", doc: doc(x.rec), actor: x.ctx.user_id, cost: itemCost(x, l.item) }, x.p.now(), x.p.id("mv"));
      const price = lines(so).find((s) => s.item === l.item)?.price ?? 0;
      credit = dec.add(credit, dec.mul(String(l.qty), String(price), 2));
    }
    x.rec.credit_amount = credit;
    x.p.handoff(x.rec, "ar_accountant", so.company_id, "销售退货待红冲发票", `${String(x.rec.code)} 红冲金额 ${dec.format(credit)}`);
  },
  "visit.escalate": (x) => {
    derive(x, "svc.ticket", { subject: `回访升级：${String(x.rec.subject)}`, customer: x.rec.customer, category: "complaint", priority: "P2", description: x.reason, channel: "phone" }, { dept_id: deptByCode(x, "SVC", x.rec.tenant_id) });
  },

  "pr.to_po": (x) => {
    const groups = new Map<string, Array<Record<string, unknown>>>();
    lines(x.rec).forEach((l, i) => {
      const remaining = dec.sub(String(l.qty), String(l.ordered_qty ?? 0));
      if (!dec.gt(remaining, 0)) return;
      const supplier = String(l.supplier || get(x, "mdm.item", l.item).default_supplier || "");
      if (!supplier) fail("SUPPLIER_REQUIRED", `明细 ${i + 1}（${x.p.titleOf("mdm.item", String(l.item))}）未指定供应商`);
      groups.set(supplier, [...(groups.get(supplier) ?? []), { item: l.item, qty: remaining, price: l.est_price, _pr_line: i }]);
      l.ordered_qty = l.qty;
    });
    if (!groups.size) fail("NOTHING_TO_ORDER", "申请明细已全部下单");
    const wh = warehouseOf(x, x.rec.company_id === "c-sz" ? "c-sz" : "c-mfg", "raw");
    const created = [...groups].map(([supplier, ls]) => derive(x, "erp.purchase_order", { supplier, purchase_request: x.rec.id, warehouse: wh.id, order_date: x.p.today(), expected_date: x.rec.need_date, lines: ls }, { company_id: wh.company_id, dept_id: deptByCode(x, "PUR", x.rec.tenant_id) }));
    setState(x, x.rec, "completed", "全部明细已转采购订单");
    x.result.created = created.map((po) => ({ entity: "erp.purchase_order", id: po.id, code: po.code }));
  },
  "po.approve": (x) => { x.p.handoff(x.rec, "warehouse_manager", x.rec.company_id, "采购订单待到货", `${String(x.rec.code)} 预计 ${String(x.rec.expected_date)} 到货`); },
  "po.cancel": (x) => {
    if (lines(x.rec).some((l) => dec.gt(String(l.received_qty ?? 0), 0))) fail("HAS_RECEIPTS", "已收货的订单不能作废，请短收关闭");
    if (x.rec.purchase_request) {
      const pr = get(x, "erp.purchase_request", x.rec.purchase_request);
      for (const l of lines(x.rec)) if (typeof l._pr_line === "number" && pr.lines?.[l._pr_line]) pr.lines[l._pr_line].ordered_qty = dec.max(0, dec.sub(String(pr.lines[l._pr_line].ordered_qty ?? 0), String(l.qty)));
      if (pr.state === "completed") setState(x, pr, "approved", `采购订单 ${String(x.rec.code)} 作废，恢复待下单数量`);
    }
  },
  "po.create_receipt": (x) => {
    const out = lines(x.rec).map((l, i) => ({ item: l.item, qty: dec.sub(String(l.qty), String(l.received_qty ?? 0)), _po_line: i })).filter((l) => dec.gt(l.qty, 0));
    if (!out.length) fail("NOTHING_TO_RECEIVE", "已全部收货");
    const gr = derive(x, "erp.receipt", { purchase_order: x.rec.id, supplier: x.rec.supplier, warehouse: x.rec.warehouse, receipt_date: x.p.today(), lines: out }, { dept_id: deptByCode(x, "WMS", x.rec.tenant_id) });
    x.result.created = { entity: "erp.receipt", id: gr.id, code: gr.code };
  },
  "po.create_invoice": (x) => {
    const out = lines(x.rec).map((l, i) => ({ item: l.item, qty: dec.sub(String(l.accepted_qty ?? 0), String(l.invoiced_qty ?? 0)), price: l.price, _po_line: i })).filter((l) => dec.gt(l.qty, 0));
    if (!out.length) fail("NOTHING_TO_INVOICE", "没有检验合格且未开票的数量");
    const supplier = get(x, "mdm.supplier", x.rec.supplier);
    const inv = derive(x, "fin.ap_invoice", { supplier: x.rec.supplier, purchase_order: x.rec.id, invoice_no: `待录入-${String(x.rec.code)}`, invoice_date: x.p.today(), due_date: addDays(x.p.today(), TERMS_DAYS[String(supplier.payment_terms)] ?? 30), lines: out }, { dept_id: deptByCode(x, "FIN-ARAP", x.rec.tenant_id) });
    x.result.created = { entity: "fin.ap_invoice", id: inv.id, code: inv.code };
  },
  "receipt.post": (x) => {
    const po = get(x, "erp.purchase_order", x.rec.purchase_order);
    if (!["approved", "confirmed", "partially_received"].includes(po.state)) fail("PO_NOT_RECEIVABLE", "采购订单不在可收货状态");
    let value = "0";
    for (const l of lines(x.rec)) {
      const i = matchLine(po, l, "_po_line", (s) => dec.sub(String(s.qty), String(s.received_qty ?? 0)));
      const pl = po.lines![i];
      const remaining = dec.sub(String(pl.qty), String(pl.received_qty ?? 0));
      const tolerance = dec.mul(String(pl.qty), "0.02", 4);
      if (dec.gt(String(l.qty), dec.add(remaining, tolerance))) fail("OVER_RECEIPT", `${x.p.titleOf("mdm.item", String(l.item))} 超收：剩余 ${dec.fixed(remaining, 2)}，允许超收 2%`);
      const item = get(x, "mdm.item", l.item);
      const lot = String(l.lot || lotNo(x, "R"));
      l.lot = lot;
      l._po_line = i;
      const damaged = String(l.damaged_qty ?? 0);
      const good = dec.sub(String(l.qty), damaged);
      const inspect = item.inspect_on_receipt !== false && ["raw", "spare"].includes(String(item.type));
      if (dec.gt(good, 0)) move(x.p.db, { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, warehouse: String(x.rec.warehouse), item: String(l.item), lot, from: "outside", to: inspect ? "quarantine" : "available", qty: good, reason: inspect ? "采购收货待检" : "采购收货入库", doc: doc(x.rec), actor: x.ctx.user_id, cost: String(pl.price) }, x.p.now(), x.p.id("mv"));
      if (dec.gt(damaged, 0)) move(x.p.db, { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, warehouse: String(x.rec.warehouse), item: String(l.item), lot, from: "outside", to: "damaged", qty: damaged, reason: "收货破损", doc: doc(x.rec), actor: x.ctx.user_id, cost: String(pl.price) }, x.p.now(), x.p.id("mv"));
      pl.received_qty = dec.add(String(pl.received_qty ?? 0), String(l.qty));
      if (inspect && dec.gt(good, 0)) {
        const qc = derive(x, "mes.inspection", { type: "incoming", item: l.item, lot, receipt: x.rec.id, warehouse: x.rec.warehouse, qty: good, sample_size: Math.min(20, Math.ceil(Number(good) * 0.1)) }, { dept_id: deptByCode(x, "QA", x.rec.tenant_id), state: "pending" });
        x.p.handoff(qc, "inspector", x.rec.company_id, "来料待检验", `${String(qc.code)}：${x.p.titleOf("mdm.item", String(l.item))} 批次 ${lot} 数量 ${dec.fixed(good, 2)}`);
      } else pl.accepted_qty = dec.add(String(pl.accepted_qty ?? 0), good);
      value = dec.add(value, dec.mul(good, String(pl.price), 2));
    }
    const fully = lines(po).every((l) => dec.gte(String(l.received_qty ?? 0), String(l.qty)));
    touch(x, po, `收货 ${String(x.rec.code)} 过账`, { state: fully ? "received" : "partially_received" });
    voucher(x, x.rec.company_id, "inventory", x.rec, [{ code: "1403", summary: `采购入库暂估 ${String(x.rec.code)}`, debit: value }, { code: "2202", summary: `采购入库暂估 ${String(x.rec.code)}`, credit: value, supplier: String(x.rec.supplier) }]);
  },
  "receipt.reverse": (x) => {
    const done = Object.values(x.p.table("mes.inspection")).filter((q) => q.receipt === x.rec.id && q.state === "completed");
    if (done.length) fail("INSPECTED", `已有检验完成（${done.map((d) => d.code).join("、")}），请改走采购退货`);
    for (const q of Object.values(x.p.table("mes.inspection")).filter((q2) => q2.receipt === x.rec.id && q2.state !== "cancelled")) setState(x, q, "cancelled", "收货冲销");
    reverseDocument(x.p.db, "erp.receipt", x.rec.id, x.ctx.user_id, x.p.now(), () => x.p.id("mv"));
    const po = get(x, "erp.purchase_order", x.rec.purchase_order);
    for (const l of lines(x.rec)) {
      const pl = po.lines?.[Number(l._po_line)];
      if (pl) pl.received_qty = dec.max(0, dec.sub(String(pl.received_qty ?? 0), String(l.qty)));
    }
    touch(x, po, `收货 ${String(x.rec.code)} 冲销`, { state: lines(po).some((l) => dec.gt(String(l.received_qty ?? 0), 0)) ? "partially_received" : "approved" });
    reverseVouchers(x, x.rec, x.reason);
  },
  "qc.complete": (x) => {
    const accepted = String(x.rec.accepted_qty ?? 0);
    const rejected = String(x.rec.rejected_qty ?? 0);
    if (!dec.eq(dec.add(accepted, rejected), String(x.rec.qty))) fail("QTY_MISMATCH", "合格数 + 不合格数必须等于送检数");
    const company = x.rec.company_id;
    const wh = String(x.rec.warehouse ?? "");
    const base = { tenant_id: x.rec.tenant_id, company_id: company, item: String(x.rec.item), lot: String(x.rec.lot ?? ""), doc: doc(x.rec), actor: x.ctx.user_id, cost: itemCost(x, x.rec.item) };
    if (x.rec.type === "incoming" || x.rec.type === "return") {
      if (dec.gt(accepted, 0)) move(x.p.db, { ...base, warehouse: wh, from: "quarantine", to: "available", qty: accepted, reason: "检验合格放行" }, x.p.now(), x.p.id("mv"));
      if (dec.gt(rejected, 0)) move(x.p.db, { ...base, warehouse: wh, from: "quarantine", to: "damaged", qty: rejected, reason: "检验不合格隔离" }, x.p.now(), x.p.id("mv"));
      if (x.rec.receipt) {
        const gr = get(x, "erp.receipt", x.rec.receipt);
        const po = get(x, "erp.purchase_order", gr.purchase_order);
        const line = lines(gr).find((l) => l.lot === x.rec.lot);
        const pl = line ? po.lines?.[Number(line._po_line)] : undefined;
        if (pl) pl.accepted_qty = dec.add(String(pl.accepted_qty ?? 0), accepted);
        touch(x, po, `检验 ${String(x.rec.code)} 合格 ${accepted}`);
        if (dec.gt(rejected, 0)) x.p.handoff(po, "buyer", po.company_id, "来料不合格待退货", `${String(po.code)} 批次 ${String(x.rec.lot)} 不合格 ${rejected}`);
      }
    }
    if (x.rec.type === "final") {
      const fg = wh || warehouseOf(x, company, "finished").id;
      if (dec.gt(accepted, 0)) move(x.p.db, { ...base, warehouse: fg, from: "outside", to: "available", qty: accepted, reason: "完工检验合格入库" }, x.p.now(), x.p.id("mv"));
      if (dec.gt(rejected, 0)) move(x.p.db, { ...base, warehouse: fg, from: "outside", to: "damaged", qty: rejected, reason: "完工检验不合格" }, x.p.now(), x.p.id("mv"));
      const value = dec.mul(accepted, itemCost(x, x.rec.item), 2);
      voucher(x, company, "inventory", x.rec, [{ code: "1405", summary: `完工入库 ${String(x.rec.lot)}`, debit: value }, { code: "5001", summary: `完工入库 ${String(x.rec.lot)}`, credit: value }]);
      if (x.rec.work_order) {
        const wo = get(x, "mes.work_order", x.rec.work_order);
        if (wo.sales_order) {
          const so = get(x, "erp.sales_order", wo.sales_order);
          const idx = lines(so).findIndex((l) => l.item === wo.item);
          if (idx >= 0 && ["approved", "partially_shipped"].includes(so.state) && dec.gt(accepted, 0)) {
            const need = dec.sub(dec.sub(String(so.lines![idx].qty), String(so.lines![idx].shipped_qty ?? 0)), String(so.lines![idx].reserved_qty ?? 0));
            if (dec.gt(need, 0)) {
              const got = reserve(x.p.db, { tenant_id: so.tenant_id, company_id: so.company_id, warehouse: String(so.warehouse), item: String(wo.item), qty: dec.min(need, accepted), doc: { ...doc(so), line: idx }, actor: x.ctx.user_id, partial: true }, x.p.now(), () => x.p.id("mv"));
              so.lines![idx].reserved_qty = dec.add(String(so.lines![idx].reserved_qty ?? 0), got);
              touch(x, so, `完工入库自动补预留 ${got}`, { shortage: null });
              x.p.handoff(so, "warehouse_manager", get(x, "mdm.warehouse", so.warehouse).company_id, "缺货订单已到货可发", `${String(so.code)} 补预留 ${got}`);
            }
          }
        }
      }
    }
    if (dec.gt(rejected, 0)) {
      const ncr = derive(x, "mes.ncr", { inspection: x.rec.id, item: x.rec.item, lot: x.rec.lot, qty: rejected, defect: (x.rec.defects as string[] | undefined)?.join("、") || "检验不合格", disposition: x.rec.type === "incoming" ? "return" : "rework" });
      x.result.created = { entity: "mes.ncr", id: ncr.id, code: ncr.code };
    }
  },
  "purchase_return.ship": (x) => {
    const po = get(x, "erp.purchase_order", x.rec.purchase_order);
    let value = "0";
    for (const l of lines(x.rec)) {
      const price = lines(po).find((p) => p.item === l.item)?.price ?? itemCost(x, l.item);
      move(x.p.db, { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, warehouse: String(x.rec.warehouse), item: String(l.item), lot: String(l.lot ?? ""), from: (l.bucket as "damaged") ?? "damaged", to: "outside", qty: String(l.qty), reason: "采购退货出库", doc: doc(x.rec), actor: x.ctx.user_id, cost: String(price) }, x.p.now(), x.p.id("mv"));
      value = dec.add(value, dec.mul(String(l.qty), String(price), 2));
    }
    voucher(x, x.rec.company_id, "inventory", x.rec, [{ code: "2202", summary: `采购退货 ${String(x.rec.code)}`, debit: value, supplier: String(x.rec.supplier) }, { code: "1403", summary: `采购退货 ${String(x.rec.code)}`, credit: value }]);
  },
  "transfer.dispatch": (x) => {
    const from = get(x, "mdm.warehouse", x.rec.from_wh);
    const to = get(x, "mdm.warehouse", x.rec.to_wh);
    if (from.company_id !== to.company_id) fail("INTERCOMPANY", "跨法人调拨需要内部交易定价与结算规则（待业务确认），当前仅支持同一公司内调拨");
    for (const l of lines(x.rec)) move(x.p.db, { tenant_id: x.rec.tenant_id, company_id: from.company_id, warehouse: from.id, item: String(l.item), lot: String(l.lot ?? ""), from: "available", to: "in_transit", qty: String(l.qty), reason: "调拨在途", doc: doc(x.rec), actor: x.ctx.user_id }, x.p.now(), x.p.id("mv"));
  },
  "transfer.receive": (x) => {
    for (const l of lines(x.rec)) {
      const base = { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, item: String(l.item), lot: String(l.lot ?? ""), qty: String(l.qty), doc: doc(x.rec), actor: x.ctx.user_id };
      move(x.p.db, { ...base, warehouse: String(x.rec.from_wh), from: "in_transit", to: "outside", reason: "调拨出库" }, x.p.now(), x.p.id("mv"));
      move(x.p.db, { ...base, warehouse: String(x.rec.to_wh), from: "outside", to: "available", reason: "调拨入库" }, x.p.now(), x.p.id("mv"));
    }
  },
  "stocktake.snapshot": (x) => {
    const rows = Object.values(x.p.db.stock).filter((r) => r.warehouse === x.rec.warehouse && r.tenant_id === x.rec.tenant_id);
    const existing = lines(x.rec);
    x.rec.lines = rows.map((r) => ({ item: r.item, lot: r.lot, book_qty: r.available, counted_qty: existing.find((e) => e.item === r.item && e.lot === r.lot)?.counted_qty ?? r.available }));
  },
  "stocktake.post": (x) => {
    let gain = "0";
    let loss = "0";
    for (const l of lines(x.rec)) {
      const diff = dec.sub(String(l.counted_qty), String(l.book_qty ?? 0));
      if (dec.isZero(diff)) continue;
      const cost = itemCost(x, l.item);
      const base = { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, warehouse: String(x.rec.warehouse), item: String(l.item), lot: String(l.lot ?? ""), doc: doc(x.rec), actor: x.ctx.user_id, cost };
      if (dec.gt(diff, 0)) { move(x.p.db, { ...base, from: "outside", to: "available", qty: diff, reason: "盘盈" }, x.p.now(), x.p.id("mv")); gain = dec.add(gain, dec.mul(diff, cost, 2)); }
      else { move(x.p.db, { ...base, from: "available", to: "outside", qty: dec.abs(diff), reason: "盘亏" }, x.p.now(), x.p.id("mv")); loss = dec.add(loss, dec.mul(dec.abs(diff), cost, 2)); }
    }
    voucher(x, x.rec.company_id, "inventory", x.rec, [{ code: "1405", summary: "盘盈", debit: gain }, { code: "6051", summary: "盘盈", credit: gain }, { code: "6711", summary: "盘亏", debit: loss }, { code: "1405", summary: "盘亏", credit: loss }]);
  },
  "bom.release": (x) => releaseVersion(x, "erp.bom"),
  "routing.release": (x) => releaseVersion(x, "erp.routing"),
  "subcontract.send": (x) => {
    if (dec.gt(String(x.rec.sent_qty ?? 0), 0)) fail("ALREADY_SENT", "已发料");
    const bom = Object.values(x.p.table("erp.bom")).find((b) => b.item === x.rec.item && b.state === "released");
    if (!bom) fail("BOM_MISSING", "委外物料没有已发布的 BOM");
    const wh = warehouseOf(x, x.rec.company_id, "raw");
    for (const c of lines(bom)) consume(x.p.db, { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, warehouse: wh.id, item: String(c.component), qty: dec.mul(String(c.qty_per), String(x.rec.qty), 4), doc: doc(x.rec), actor: x.ctx.user_id, reason: "委外发料", cost: itemCost(x, c.component) }, x.p.now(), () => x.p.id("mv"));
    x.rec.sent_qty = x.rec.qty;
  },
  "subcontract.receive": (x) => {
    const qty = String(x.payload.qty ?? dec.sub(String(x.rec.qty), String(x.rec.received_qty ?? 0)));
    if (!dec.gt(qty, 0)) fail("NOTHING_TO_RECEIVE", "委外已全部收回");
    if (!dec.gt(String(x.rec.sent_qty ?? 0), 0)) fail("NOT_SENT", "尚未发料，不能收回");
    const wh = warehouseOf(x, x.rec.company_id, "finished");
    move(x.p.db, { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, warehouse: wh.id, item: String(x.rec.item), lot: lotNo(x, "S"), from: "outside", to: "quarantine", qty, reason: "委外收回待检", doc: doc(x.rec), actor: x.ctx.user_id }, x.p.now(), x.p.id("mv"));
    x.rec.received_qty = dec.add(String(x.rec.received_qty ?? 0), qty);
    if (dec.gte(String(x.rec.received_qty), String(x.rec.qty))) x.rec.state = "completed";
  },

  "mrp.run": (x) => mrp(x),
  "plan.release": (x) => {
    const result = (x.rec.mrp_result ?? {}) as { components?: Array<{ item: string; suggest_qty: string; order_by: string; supplier?: string | null }> };
    const created: Array<{ entity: string; id: string; code: unknown }> = [];
    for (const l of lines(x.rec)) {
      if (!dec.gt(String(l.planned_qty ?? 0), 0)) continue;
      const bom = Object.values(x.p.table("erp.bom")).find((b) => b.item === l.item && b.state === "released");
      if (!bom) fail("BOM_MISSING", `${x.p.titleOf("mdm.item", String(l.item))} 没有已发布 BOM，不能下达工单`);
      const routing = Object.values(x.p.table("erp.routing")).find((r) => r.item === l.item && r.state === "released");
      const item = get(x, "mdm.item", l.item);
      const wo = derive(x, "mes.work_order", { item: l.item, qty: l.planned_qty, bom: bom.id, routing: routing?.id ?? null, workshop: routing?.lines?.[0]?.workcenter ?? "d-prod-w1", sales_order: l.sales_order ?? null, plan: x.rec.id, start_date: addDays(String(l.due_date), -Number(item.lead_time_days ?? 5)) < x.p.today() ? x.p.today() : addDays(String(l.due_date), -Number(item.lead_time_days ?? 5)), due_date: l.due_date }, { dept_id: String(routing?.lines?.[0]?.workcenter ?? "d-prod-w1"), state: "planned" });
      l.work_order = wo.id;
      created.push({ entity: "mes.work_order", id: wo.id, code: wo.code });
    }
    const buy = (result.components ?? []).filter((c) => dec.gt(c.suggest_qty, 0));
    if (buy.length) {
      const pr = derive(x, "erp.purchase_request", { title: `MRP 缺料请购 ${String(x.rec.code)}`, need_date: buy.map((b) => b.order_by).sort()[0] < x.p.today() ? addDays(x.p.today(), 3) : buy.map((b) => b.order_by).sort()[0], source: "mrp", lines: buy.map((b) => ({ item: b.item, qty: b.suggest_qty, est_price: itemCost(x, b.item), supplier: b.supplier ?? null })) }, { dept_id: deptByCode(x, "PLAN", x.rec.tenant_id) });
      created.push({ entity: "erp.purchase_request", id: pr.id, code: pr.code });
      x.p.handoff(pr, "purchasing_manager", pr.company_id, "MRP 缺料请购待处理", `${String(pr.code)}：${buy.length} 项物料`);
    }
    if (!created.length) fail("NOTHING_TO_RELEASE", "计划数量均为 0，没有可下达的工单");
    x.result.created = created;
  },
  "wo.release": (x) => {
    const bom = get(x, "erp.bom", x.rec.bom);
    if (bom.state !== "released") fail("BOM_NOT_RELEASED", "BOM 版本未发布或已失效");
    if (bom.item !== x.rec.item) fail("BOM_MISMATCH", "BOM 父项与工单产品不一致");
    x.rec.bom_snapshot = { bom: bom.id, version: bom.version, lines: lines(bom).map((c) => ({ component: c.component, qty_per: c.qty_per, scrap_rate: c.scrap_rate ?? 0 })) };
    x.rec.lot_no = lotNo(x, "F");
    const wh = warehouseOf(x, x.rec.company_id, "raw");
    const short: string[] = [];
    lines(bom).forEach((c, i) => {
      const need = dec.mul(dec.mul(String(c.qty_per), String(x.rec.qty), 4), dec.add(1, dec.div(String(c.scrap_rate ?? 0), 100)), 4);
      const got = reserve(x.p.db, { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, warehouse: wh.id, item: String(c.component), qty: need, doc: { ...doc(x.rec), line: i }, actor: x.ctx.user_id, partial: true }, x.p.now(), () => x.p.id("mv"));
      if (dec.lt(got, need)) short.push(`${x.p.titleOf("mdm.item", String(c.component))} 缺 ${dec.fixed(dec.sub(need, got), 2)}`);
    });
    if (short.length && x.payload.allow_partial !== true) fail("KIT_SHORTAGE", `齐套检查未通过：${short.join("；")}。可等待到料，或确认部分齐套下达`, { shortages: short });
    x.p.handoff(x.rec, "warehouse_manager", x.rec.company_id, "工单待发料", `${String(x.rec.code)} 批次 ${String(x.rec.lot_no)}`);
  },
  "wo.create_issue": (x) => {
    const snapshot = x.rec.bom_snapshot as { lines: Array<{ component: string; qty_per: string; scrap_rate: number }> } | undefined;
    if (!snapshot) fail("NOT_RELEASED", "工单未下达");
    const sets = dec.sub(String(x.rec.qty), String(x.rec.issued_sets ?? 0));
    if (!dec.gt(sets, 0)) fail("FULLY_ISSUED", "已全部发料");
    const wh = warehouseOf(x, x.rec.company_id, "raw");
    const mi = derive(x, "mes.issue", { work_order: x.rec.id, warehouse: wh.id, sets, lines: snapshot.lines.map((c) => { const q = dec.round(dec.mul(dec.mul(c.qty_per, sets, 4), dec.add(1, dec.div(String(c.scrap_rate ?? 0), 100)), 4), 4); return { item: c.component, qty: q, required_qty: q }; }) }, { dept_id: deptByCode(x, "WMS", x.rec.tenant_id) });
    x.result.created = { entity: "mes.issue", id: mi.id, code: mi.code };
  },
  "wo.create_report": (x) => {
    const remaining = dec.sub(String(x.rec.qty), dec.add(String(x.rec.completed_qty ?? 0), String(x.rec.scrap_qty ?? 0)));
    const rpt = derive(x, "mes.report", { work_order: x.rec.id, report_date: x.p.today(), good_qty: dec.gt(remaining, 0) ? remaining : "0", scrap_qty: "0", rework_qty: "0", operator: x.ctx.user_id });
    x.result.created = { entity: "mes.report", id: rpt.id, code: rpt.code };
  },
  "wo.complete": (x) => { x.p.handoff(x.rec, "planner", x.rec.company_id, "工单完工", `${String(x.rec.code)} 完工 ${String(x.rec.completed_qty)}`); },
  "wo.close": (x) => { release(x.p.db, "mes.work_order", x.rec.id, x.ctx.user_id, String(x.rec.code), x.rec.company_id, x.p.now(), () => x.p.id("mv")); },
  "wo.cancel": (x) => { release(x.p.db, "mes.work_order", x.rec.id, x.ctx.user_id, String(x.rec.code), x.rec.company_id, x.p.now(), () => x.p.id("mv")); },
  "issue.post": (x) => {
    const wo = get(x, "mes.work_order", x.rec.work_order);
    if (!["released", "in_progress"].includes(wo.state)) fail("WO_NOT_OPEN", "工单未下达或已完工");
    let value = "0";
    lines(x.rec).forEach((l) => {
      const required = String(l.required_qty ?? l.qty);
      if (dec.gt(String(l.qty), dec.mul(required, "1.05", 4)) && !x.rec.over_issue_reason) fail("OVER_ISSUE", `${x.p.titleOf("mdm.item", String(l.item))} 超定额 5% 以上，需填写超定额原因`);
      const idx = ((wo.bom_snapshot as { lines?: Array<{ component: string }> })?.lines ?? []).findIndex((c) => c.component === l.item);
      const cost = itemCost(x, l.item);
      const used = consume(x.p.db, { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, warehouse: String(x.rec.warehouse), item: String(l.item), qty: String(l.qty), reservationDoc: idx >= 0 ? { entity: "mes.work_order", id: wo.id, line: idx } : undefined, doc: doc(x.rec), actor: x.ctx.user_id, reason: `工单领料 ${String(wo.code)}`, cost, lot: l.lot ? String(l.lot) : undefined }, x.p.now(), () => x.p.id("mv"));
      l.lot = used.map((u) => `${u.lot}:${u.qty}`).join(",");
      value = dec.add(value, dec.mul(String(l.qty), cost, 2));
    });
    touch(x, wo, `领料 ${String(x.rec.code)}`, { issued_sets: dec.add(String(wo.issued_sets ?? 0), String(x.rec.sets)) });
    voucher(x, x.rec.company_id, "inventory", x.rec, [{ code: "5001", summary: `生产领料 ${String(wo.code)}`, debit: value }, { code: "1403", summary: `生产领料 ${String(wo.code)}`, credit: value }]);
  },
  "issue.reverse": (x) => {
    const wo = get(x, "mes.work_order", x.rec.work_order);
    if (dec.gt(String(wo.completed_qty ?? 0), dec.mul(dec.sub(String(wo.issued_sets ?? 0), String(x.rec.sets)), 1))) fail("CONSUMED", "已有报工消耗该批物料，不能整单退料");
    for (const l of lines(x.rec)) for (const part of String(l.lot ?? "").split(",").filter(Boolean)) {
      const [lot, q] = part.split(":");
      move(x.p.db, { tenant_id: x.rec.tenant_id, company_id: x.rec.company_id, warehouse: String(x.rec.warehouse), item: String(l.item), lot, from: "outside", to: "available", qty: q, reason: "生产退料", doc: doc(x.rec), actor: x.ctx.user_id, cost: itemCost(x, l.item) }, x.p.now(), x.p.id("mv"));
    }
    touch(x, wo, `退料 ${String(x.rec.code)}`, { issued_sets: dec.max(0, dec.sub(String(wo.issued_sets ?? 0), String(x.rec.sets))) });
    reverseVouchers(x, x.rec, x.reason);
  },
  "report.post": (x) => {
    const wo = get(x, "mes.work_order", x.rec.work_order);
    if (wo.state !== "in_progress") fail("WO_NOT_STARTED", "工单未开工或已完工，不能报工");
    const good = String(x.rec.good_qty ?? 0);
    const scrap = String(x.rec.scrap_qty ?? 0);
    const after = dec.add(dec.add(String(wo.completed_qty ?? 0), String(wo.scrap_qty ?? 0)), dec.add(good, scrap));
    if (dec.gt(after, String(wo.issued_sets ?? 0))) fail("EXCEEDS_ISSUED", `累计报工 ${dec.fixed(after, 2)} 超过已领料套数 ${dec.fixed(String(wo.issued_sets ?? 0), 2)}，请先领料`);
    if (dec.gt(after, dec.mul(String(wo.qty), "1.1", 4))) fail("OVER_PRODUCTION", "累计报工超过计划数量 10%");
    touch(x, wo, `报工 ${String(x.rec.code)}`, { completed_qty: dec.add(String(wo.completed_qty ?? 0), good), scrap_qty: dec.add(String(wo.scrap_qty ?? 0), scrap), rework_qty: dec.add(String(wo.rework_qty ?? 0), String(x.rec.rework_qty ?? 0)) });
    if (dec.gt(good, 0)) {
      const fg = warehouseOf(x, wo.company_id, "finished");
      const qc = derive(x, "mes.inspection", { type: "final", item: wo.item, lot: wo.lot_no, work_order: wo.id, warehouse: fg.id, qty: good, sample_size: Math.min(10, Math.ceil(Number(good))) }, { dept_id: deptByCode(x, "QA", x.rec.tenant_id), state: "pending" });
      x.p.handoff(qc, "inspector", wo.company_id, "完工待检验", `${String(qc.code)}：${String(wo.code)} 良品 ${good}`);
      x.result.created = { entity: "mes.inspection", id: qc.id, code: qc.code };
    }
    if (dec.gt(String(x.rec.rework_qty ?? 0), 0)) derive(x, "mes.ncr", { item: wo.item, lot: wo.lot_no, qty: x.rec.rework_qty, defect: "报工返工", disposition: "rework" }, { dept_id: deptByCode(x, "QA", x.rec.tenant_id) });
  },
  "report.reverse": (x) => {
    const qc = Object.values(x.p.table("mes.inspection")).find((q) => (q.links ?? []).some((l) => l.id === x.rec.id) && q.state !== "cancelled");
    if (qc && qc.state === "completed") fail("INSPECTED", "完工检验已判定，不能冲销报工");
    if (qc) setState(x, qc, "cancelled", "报工冲销");
    const wo = get(x, "mes.work_order", x.rec.work_order);
    touch(x, wo, `报工 ${String(x.rec.code)} 冲销`, { completed_qty: dec.max(0, dec.sub(String(wo.completed_qty ?? 0), String(x.rec.good_qty ?? 0))), scrap_qty: dec.max(0, dec.sub(String(wo.scrap_qty ?? 0), String(x.rec.scrap_qty ?? 0))) });
  },
  "maintenance.start": (x) => { const eq = get(x, "mdm.equipment", x.rec.equipment); touch(x, eq, `维保 ${String(x.rec.code)} 开始`, { status: "maintenance" }); },
  "maintenance.complete": (x) => {
    const eq = get(x, "mdm.equipment", x.rec.equipment);
    touch(x, eq, `维保 ${String(x.rec.code)} 完成`, { status: "idle", ...(x.rec.type === "preventive" ? { next_maintenance: addDays(x.p.today(), 90) } : {}) });
  },
};

function releaseVersion(x: X, key: string) {
  const same = Object.values(x.p.table(key)).filter((r) => r.id !== x.rec.id && r.item === x.rec.item);
  if (same.some((r) => r.version === x.rec.version && r.state !== "obsolete")) fail("VERSION_EXISTS", `版本 ${String(x.rec.version)} 已存在`);
  if (key === "erp.bom") {
    for (const c of lines(x.rec)) {
      if (c.component === x.rec.item) fail("BOM_SELF", "BOM 子件不能是父项本身");
      if (bomContains(x, String(c.component), String(x.rec.item), new Set())) fail("BOM_CYCLE", `子件 ${x.p.titleOf("mdm.item", String(c.component))} 的 BOM 中包含父项，形成循环`);
    }
  }
  for (const r of same.filter((s) => s.state === "released")) setState(x, r, "obsolete", `被 ${String(x.rec.version)} 替代（已下达工单保留原版本快照）`);
}

function bomContains(x: X, parent: string, target: string, seen: Set<string>): boolean {
  if (seen.has(parent)) return false;
  seen.add(parent);
  const bom = Object.values(x.p.table("erp.bom")).find((b) => b.item === parent && b.state === "released");
  return !!bom && lines(bom).some((c) => c.component === target || bomContains(x, String(c.component), target, seen));
}

/** MRP: net requirements per product, BOM explosion, lead-time offset, infeasibility report. */
function mrp(x: X) {
  const tenant = x.rec.tenant_id;
  const today = x.p.today();
  const availableOf = (item: string) => Object.values(x.p.db.stock).filter((r) => r.tenant_id === tenant && r.item === item).reduce((s, r) => dec.add(s, r.available), "0");
  const openWo = (item: string) => Object.values(x.p.table("mes.work_order")).filter((w) => w.item === item && ["planned", "released", "in_progress"].includes(w.state)).reduce((s, w) => dec.add(s, dec.max(0, dec.sub(String(w.qty), String(w.completed_qty ?? 0)))), "0");
  const openPo = (item: string) => Object.values(x.p.table("erp.purchase_order")).filter((p) => ["approved", "confirmed", "partially_received"].includes(p.state)).flatMap((p) => lines(p).filter((l) => l.item === item)).reduce((s, l) => dec.add(s, dec.max(0, dec.sub(String(l.qty), String(l.received_qty ?? 0)))), "0");
  const explanations: Array<Record<string, unknown>> = [];
  const gross = new Map<string, { qty: string; need_by: string }>();
  const infeasible: string[] = [];
  for (const l of lines(x.rec)) {
    const item = get(x, "mdm.item", l.item);
    const available = availableOf(String(l.item));
    const scheduled = openWo(String(l.item));
    const safety = String(item.safety_stock ?? 0);
    const net = dec.max(0, dec.sub(dec.add(String(l.demand_qty), safety), dec.add(available, scheduled)));
    l.available_qty = available;
    if (!dec.gt(String(l.planned_qty ?? 0), 0) || x.payload.reset === true) l.planned_qty = net;
    const start = addDays(String(l.due_date), -Number(item.lead_time_days ?? 5));
    if (start < today) infeasible.push(`${String(item.name)}：需在 ${start} 开工，已晚于今天；按提前期最早完工 ${addDays(today, Number(item.lead_time_days ?? 5))}`);
    explanations.push({ item: l.item, name: item.name, demand: l.demand_qty, safety, available, scheduled_receipts: scheduled, net, planned: l.planned_qty, start, rule: "净需求 = 需求 + 安全库存 − 可用库存 − 在制工单" });
    const bom = Object.values(x.p.table("erp.bom")).find((b) => b.item === l.item && b.state === "released");
    if (!bom) { infeasible.push(`${String(item.name)}：缺少已发布 BOM`); continue; }
    for (const c of lines(bom)) {
      const need = dec.mul(dec.mul(String(c.qty_per), String(l.planned_qty), 4), dec.add(1, dec.div(String(c.scrap_rate ?? 0), 100)), 4);
      const prev = gross.get(String(c.component));
      gross.set(String(c.component), { qty: dec.add(prev?.qty ?? 0, need), need_by: prev && prev.need_by < start ? prev.need_by : start });
    }
  }
  const components = [...gross].map(([item, g]) => {
    const def = get(x, "mdm.item", item);
    const available = availableOf(item);
    const onOrder = openPo(item);
    const safety = String(def.safety_stock ?? 0);
    const suggest = dec.max(0, dec.sub(dec.add(g.qty, safety), dec.add(available, onOrder)));
    const orderBy = addDays(g.need_by, -Number(def.lead_time_days ?? 7));
    if (dec.gt(suggest, 0) && orderBy < today) infeasible.push(`${String(def.name)}：应于 ${orderBy} 下单，已来不及；最早到货 ${addDays(today, Number(def.lead_time_days ?? 7))}`);
    return { item, name: def.name, gross: g.qty, available, on_order: onOrder, safety, suggest_qty: dec.round(suggest, 4), need_by: g.need_by, order_by: orderBy, supplier: def.default_supplier ?? null };
  });
  x.rec.mrp_result = { generated_at: x.p.now(), algorithm: "MRP v1（确定性规则：净需求 + BOM 展开 + 提前期倒推；无产能约束优化）", lines: explanations, components, infeasible };
  x.rec.shortage_count = components.filter((c) => dec.gt(c.suggest_qty, 0)).length;
}
