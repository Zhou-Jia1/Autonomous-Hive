// Procure-to-pay and inventory documents, plus engineering data (BOM and
// routing versions) shared by ERP and MES.
import { CURRENCIES, documentLifecycle, entity, F, flow, step } from "../meta.ts";

export const SUPPLY = [
  entity({
    key: "erp.purchase_request", system: "erp", module: "erp", name: "采购申请", icon: "ClipboardList", path: "/erp/purchase-requests", scope: "department", owners: ["PUR"],
    titleField: "code", codeField: "code", numbering: "PR", features: ["ERP-01"], seed: 0,
    lines: { key: "lines", label: "申请明细", min: 1, fields: [F.ref("item", "物料", "mdm.item", { required: true }), F.qty("qty", "数量", { required: true, min: 0.0001 }), F.money("est_price", "预估单价", { required: true }), F.money("amount", "金额", { formula: "ROUND(qty * est_price, 2)" }), F.ref("supplier", "建议供应商", "mdm.supplier"), F.qty("ordered_qty", "已下单", { system: true })] },
    relations: [{ entity: "erp.purchase_order", field: "purchase_request", label: "采购订单" }],
    fields: [
      F.code("code", "申请单号"), F.text("title", "申请事由", { required: true, list: true }), F.date("need_date", "需求日期", { required: true, list: true }),
      F.enum("source", "来源", "manual:手工申请|mrp:MRP 缺料|stock:安全库存|project:项目采购", { list: true, filter: true, default: "manual" }),
      F.ref("project", "关联项目", "pm.project"), F.money("total", "预估总额", { formula: "SUM(lines.amount)", list: true }),
    ],
    lifecycle: documentLifecycle({ workflow: "purchase_request", complete: true, extra: [step("to_order", "生成采购订单", ["approved"], "", { tone: "primary", effect: "pr.to_po", permission: "erp.purchase_order:create" })] }),
  }),
  entity({
    key: "erp.purchase_order", system: "erp", module: "erp", name: "采购订单", icon: "ShoppingCart", path: "/erp/purchase-orders", scope: "company", owners: ["PUR"],
    titleField: "code", codeField: "code", numbering: "PO", features: ["ERP-01", "PT-03"], seed: 0,
    lines: { key: "lines", label: "订单明细", min: 1, fields: [F.ref("item", "物料", "mdm.item", { required: true }), F.qty("qty", "数量", { required: true, min: 0.0001 }), F.money("price", "单价", { required: true }), F.money("amount", "金额", { formula: "ROUND(qty * price, 2)" }), F.qty("received_qty", "已收货", { system: true }), F.qty("accepted_qty", "检验合格", { system: true }), F.qty("invoiced_qty", "已开票", { system: true })] },
    relations: [{ entity: "erp.receipt", field: "purchase_order", label: "收货单" }, { entity: "fin.ap_invoice", field: "purchase_order", label: "应付发票" }],
    fields: [
      F.code("code", "订单号"), F.ref("supplier", "供应商", "mdm.supplier", { required: true, list: true }), F.ref("purchase_request", "采购申请", "erp.purchase_request", { list: true }),
      F.ref("warehouse", "收货仓库", "mdm.warehouse", { required: true }), F.date("order_date", "下单日期", { required: true, defaultExpr: "TODAY()" }), F.date("expected_date", "预计到货", { required: true, list: true }),
      F.enum("currency", "币种", CURRENCIES, { default: "CNY" }), F.rate("fx_rate", "汇率", { default: "1" }), F.money("total", "订单金额", { formula: "SUM(lines.amount)", list: true }),
      F.money("invoiced_amount", "已开票", { system: true }), F.money("paid_amount", "已付款", { system: true }),
    ],
    lifecycle: documentLifecycle({ workflow: "purchase_order", approveEffect: "po.approve", cancelEffect: "po.cancel", extraStates: { confirmed: { label: "供应商已确认", tone: "info", locked: true }, partially_received: { label: "部分到货", tone: "progress", locked: true }, received: { label: "已到货", tone: "success", locked: true }, closed: { label: "已关闭", tone: "neutral", terminal: true, locked: true } }, extra: [
      step("confirm", "供应商确认", ["approved"], "confirmed", { tone: "primary" }),
      step("receive", "生成收货单", ["approved", "confirmed", "partially_received"], "", { tone: "primary", effect: "po.create_receipt", permission: "erp.receipt:create" }),
      step("invoice", "登记采购发票", ["partially_received", "received", "closed"], "", { effect: "po.create_invoice", permission: "fin.ap_invoice:create" }),
      step("short_close", "短收关闭", ["partially_received"], "closed", { reason: true, sensitive: true }),
      step("close", "关闭", ["received"], "closed"),
    ] }),
  }),
  entity({
    key: "erp.receipt", system: "erp", module: "erp", name: "采购收货", icon: "PackageOpen", path: "/erp/receipts", scope: "company", owners: ["WMS"],
    titleField: "code", codeField: "code", numbering: "GR", features: ["ERP-01", "ERP-03", "XD-09"], seed: 0,
    lines: { key: "lines", label: "收货明细", min: 1, fields: [F.ref("item", "物料", "mdm.item", { required: true }), F.qty("qty", "实收数量", { required: true, min: 0.0001 }), F.text("lot", "批次号", { help: "留空则按编码规则自动生成" }), F.qty("damaged_qty", "破损数量", { default: 0 })] },
    fields: [F.code("code", "收货单号"), F.ref("purchase_order", "采购订单", "erp.purchase_order", { required: true, list: true }), F.ref("supplier", "供应商", "mdm.supplier", { system: true, list: true }), F.ref("warehouse", "仓库", "mdm.warehouse", { required: true }), F.date("receipt_date", "收货日期", { required: true, defaultExpr: "TODAY()", list: true }), F.text("delivery_note", "送货单号")],
    lifecycle: flow("draft", "draft:草稿:muted:e|posted:已过账:success:l|reversed:已冲销:neutral:t|cancelled:已作废:muted:t", [
      step("post", "过账入库", ["draft"], "posted", { tone: "primary", effect: "receipt.post", sensitive: true }),
      step("reverse", "冲销", ["posted"], "reversed", { reason: true, effect: "receipt.reverse", sensitive: true, tone: "danger", confirm: "仅未检验的收货可冲销；已检验部分请走采购退货。" }),
      step("cancel", "作废", ["draft"], "cancelled", { reason: true }),
    ]),
  }),
  entity({
    key: "erp.purchase_return", system: "erp", module: "erp", name: "采购退货", icon: "Undo2", path: "/erp/purchase-returns", scope: "company", owners: ["PUR", "WMS"],
    titleField: "code", codeField: "code", numbering: "RT", features: ["ERP-01"], seed: 0,
    lines: { key: "lines", label: "退货明细", min: 1, fields: [F.ref("item", "物料", "mdm.item", { required: true }), F.qty("qty", "数量", { required: true, min: 0.0001 }), F.text("lot", "批次"), F.enum("bucket", "出库库存", "damaged:不良品|available:可用|quarantine:待检", { default: "damaged" })] },
    fields: [F.code("code", "退货单号"), F.ref("purchase_order", "采购订单", "erp.purchase_order", { required: true, list: true }), F.ref("supplier", "供应商", "mdm.supplier", { system: true, list: true }), F.ref("warehouse", "仓库", "mdm.warehouse", { required: true }), F.area("reason", "退货原因", { required: true })],
    lifecycle: documentLifecycle({ workflow: "generic_approval", complete: true, completeEffect: "purchase_return.ship" }),
  }),
  entity({
    key: "erp.transfer", system: "erp", module: "erp", name: "库存调拨", icon: "ArrowRightLeft", path: "/erp/transfers", scope: "company", owners: ["WMS"],
    titleField: "code", codeField: "code", numbering: "TR", features: ["ERP-03", "MO-11"], seed: 0,
    lines: { key: "lines", label: "调拨明细", min: 1, fields: [F.ref("item", "物料", "mdm.item", { required: true }), F.qty("qty", "数量", { required: true, min: 0.0001 }), F.text("lot", "批次")] },
    fields: [F.code("code", "调拨单号"), F.ref("from_wh", "调出仓库", "mdm.warehouse", { required: true, list: true }), F.ref("to_wh", "调入仓库", "mdm.warehouse", { required: true, list: true }), F.date("planned_date", "计划日期", { list: true })],
    lifecycle: flow("draft", "draft:草稿:muted:e|in_transit:在途:progress:l|received:已收货:success:l|cancelled:已作废:muted:t", [
      step("dispatch", "调出发运", ["draft"], "in_transit", { tone: "primary", effect: "transfer.dispatch", guard: "from_wh != to_wh", guardMsg: "调出与调入仓库不能相同" }),
      step("receive", "调入确认", ["in_transit"], "received", { tone: "primary", effect: "transfer.receive" }),
      step("cancel", "作废", ["draft"], "cancelled", { reason: true }),
    ]),
  }),
  entity({
    key: "erp.stocktake", system: "erp", module: "erp", name: "库存盘点", icon: "ListChecks", path: "/erp/stocktakes", scope: "company", owners: ["WMS", "FIN-GL"],
    titleField: "code", codeField: "code", numbering: "ST", features: ["ERP-03", "MO-11", "XD-09"], seed: 0,
    lines: { key: "lines", label: "盘点明细", min: 0, fields: [F.ref("item", "物料", "mdm.item", { required: true }), F.text("lot", "批次"), F.qty("book_qty", "账面数量", { system: true }), F.qty("counted_qty", "实盘数量", { required: true }), F.qty("diff", "差异", { formula: "counted_qty - book_qty" })] },
    fields: [F.code("code", "盘点单号"), F.ref("warehouse", "仓库", "mdm.warehouse", { required: true, list: true }), F.date("count_date", "盘点日期", { required: true, list: true }), F.qty("total_diff", "差异合计", { formula: "SUM(lines.diff)", list: true })],
    lifecycle: postingLifecycleLite(),
  }),
  entity({
    key: "erp.bom", system: "erp", module: "erp", name: "物料清单 BOM", icon: "Network", path: "/erp/boms", scope: "company", owners: ["RD"],
    titleField: "name", codeField: "code", numbering: "BOM", features: ["ERP-08", "MES-06"], seed: 0,
    lines: { key: "lines", label: "子件", min: 1, fields: [F.ref("component", "子件物料", "mdm.item", { required: true }), F.qty("qty_per", "单位用量", { required: true, min: 0.0001 }), F.pct("scrap_rate", "损耗率%", { default: 0 }), F.int("op_seq", "投料工序")] },
    fields: [F.code("code", "BOM 编号"), F.text("name", "名称", { required: true, list: true }), F.ref("item", "父项物料", "mdm.item", { required: true, list: true }), F.text("version", "版本", { required: true, list: true, pattern: "^V\\d+\\.\\d+$", patternMsg: "版本格式如 V1.0" }), F.date("effective_from", "生效日期", { required: true, list: true }), F.area("change_note", "变更说明")],
    lifecycle: versionLifecycle("bom.release"),
  }),
  entity({
    key: "erp.routing", system: "erp", module: "erp", name: "工艺路线", icon: "Route", path: "/erp/routings", scope: "company", owners: ["RD", "PROD"],
    titleField: "name", codeField: "code", numbering: "RTG", features: ["ERP-09", "MES-06"], seed: 0,
    lines: { key: "lines", label: "工序", min: 1, fields: [F.int("seq", "工序号", { required: true, min: 1 }), F.text("operation", "工序名称", { required: true }), F.dept("workcenter", "工作中心", { required: true }), F.num("std_minutes", "标准工时（分钟/件）", { required: true, min: 0 }), F.ref("equipment", "设备", "mdm.equipment"), F.bool("inspection", "需过程检验")] },
    fields: [F.code("code", "路线编号"), F.text("name", "名称", { required: true, list: true }), F.ref("item", "物料", "mdm.item", { required: true, list: true }), F.text("version", "版本", { required: true, list: true, pattern: "^V\\d+\\.\\d+$", patternMsg: "版本格式如 V1.0" }), F.date("effective_from", "生效日期", { required: true })],
    lifecycle: versionLifecycle("routing.release"),
  }),
  entity({
    key: "erp.subcontract", system: "erp", module: "erp", name: "委外加工", icon: "Factory", path: "/erp/subcontracts", scope: "company", owners: ["PUR", "PLAN"],
    titleField: "code", codeField: "code", numbering: "SC", features: ["ERP-11"], seed: 0,
    fields: [F.code("code", "委外单号"), F.ref("supplier", "加工商", "mdm.supplier", { required: true, list: true }), F.ref("item", "加工物料", "mdm.item", { required: true, list: true }), F.qty("qty", "加工数量", { required: true, min: 0.0001, list: true }), F.money("process_price", "加工单价", { required: true }), F.money("total", "加工费", { formula: "ROUND(qty * process_price, 2)", list: true }), F.qty("sent_qty", "已发料套数", { system: true }), F.qty("received_qty", "已收回", { system: true, list: true }), F.date("due_date", "交期", { list: true })],
    lifecycle: documentLifecycle({ workflow: "purchase_order", complete: true, extra: [step("send_materials", "发料", ["approved"], "", { effect: "subcontract.send" }), step("receive", "收回成品", ["approved"], "", { effect: "subcontract.receive", tone: "primary" })] }),
  }),
];

function versionLifecycle(effect: string) {
  return flow("draft", "draft:草稿:muted:e|pending_approval:审核中:progress|released:已发布:success:l|obsolete:已失效:neutral:t", [
    step("submit", "提交审核", ["draft"], "pending_approval", { workflow: "engineering_change", tone: "primary" }),
    step("approve", "审核通过并发布", ["pending_approval"], "released", { internal: true, effect }),
    step("reject", "退回", ["pending_approval"], "draft", { internal: true, reason: true }),
    step("obsolete", "失效", ["released"], "obsolete", { reason: true, sensitive: true, confirm: "失效后新工单不能引用此版本，已下达工单保留原版本。" }),
  ]);
}

function postingLifecycleLite() {
  return flow("draft", "draft:盘点中:muted:e|pending_approval:差异审核:progress|posted:已过账:success:l|cancelled:已作废:muted:t", [
    step("snapshot", "冻结账面数", ["draft"], "", { effect: "stocktake.snapshot" }),
    step("submit", "提交差异审核", ["draft"], "pending_approval", { workflow: "generic_approval", tone: "primary", guard: "LEN(lines) > 0", guardMsg: "请先冻结账面数并录入实盘数量" }),
    step("approve", "审核通过并调整", ["pending_approval"], "posted", { internal: true, effect: "stocktake.post" }),
    step("reject", "退回", ["pending_approval"], "draft", { internal: true, reason: true }),
    step("cancel", "作废", ["draft"], "cancelled", { reason: true }),
  ]);
}
