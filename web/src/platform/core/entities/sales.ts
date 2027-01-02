// Order-to-cash chain: opportunity → quotation → contract → sales order →
// delivery → AR invoice → receipt. Each hand-off is an explicit transition
// with a domain effect; downstream documents keep links to their source.
import { CURRENCIES, documentLifecycle, entity, F, flow, step } from "../meta.ts";

const ITEM_LINES = (extra: ReturnType<typeof F.text>[] = []) => ({
  key: "lines", label: "明细", min: 1,
  fields: [F.ref("item", "物料/产品", "mdm.item", { required: true }), F.qty("qty", "数量", { required: true, min: 0.0001 }), F.money("price", "单价", { required: true }), F.pct("discount", "折扣%", { default: 0 }), F.money("amount", "金额", { formula: "ROUND(qty * price * (1 - discount / 100), 2)" }), ...extra],
});

export const SALES = [
  entity({
    key: "crm.opportunity", system: "crm", module: "crm", name: "商机", icon: "Target", path: "/crm/opportunities", scope: "department", owners: ["SALES"],
    titleField: "name", codeField: "code", numbering: "OPP", features: ["CRM-02", "CRM-09", "MO-10"], seed: 0, views: ["table", "board"], boardField: "state",
    relations: [{ entity: "crm.quote", field: "opportunity", label: "报价" }, { entity: "crm.followup", field: "opportunity", label: "跟进" }],
    fields: [
      F.code("code", "商机编号"), F.text("name", "商机名称", { required: true, list: true }), F.ref("customer", "客户", "mdm.customer", { required: true, list: true }),
      F.money("amount", "预计金额", { required: true, list: true }), F.enum("currency", "币种", CURRENCIES, { default: "CNY" }), F.pct("probability", "赢单率", { formula: "IF(state == 'qualification', 10, IF(state == 'needs_analysis', 25, IF(state == 'proposal', 50, IF(state == 'negotiation', 75, IF(state == 'won', 100, 0)))))", list: true }),
      F.date("expected_close", "预计成交", { required: true, list: true }), F.enum("source", "来源", "inbound:官网咨询|referral:老客户推荐|campaign:市场活动|outbound:主动开发|partner:渠道伙伴", { filter: true }),
      F.ref("campaign", "关联市场活动", "crm.campaign"), F.text("competitor", "主要竞争对手"), F.area("next_step", "下一步行动"), F.text("lost_reason", "输单原因", { system: true }),
    ],
    lifecycle: flow("qualification", "qualification:初步接洽:info:e|needs_analysis:需求确认:info:e|proposal:方案报价:progress:e|negotiation:商务谈判:progress:e|won:赢单:success:t|lost:输单:muted:t", [
      step("advance", "推进阶段", ["qualification", "needs_analysis", "proposal"], "@next", { tone: "primary", effect: "opportunity.advance" }),
      step("win", "赢单", ["proposal", "negotiation"], "won", { tone: "primary", guard: "amount > 0", guardMsg: "赢单前需确认预计金额" }),
      step("lose", "输单", ["qualification", "needs_analysis", "proposal", "negotiation"], "lost", { reason: true, tone: "danger", effect: "opportunity.lose" }),
    ]),
  }),
  entity({
    key: "crm.quote", system: "crm", module: "crm", name: "报价单", icon: "FileSpreadsheet", path: "/crm/quotes", scope: "department", owners: ["SALES"],
    titleField: "code", codeField: "code", numbering: "QUO", features: ["CRM-10", "PT-02"], seed: 0,
    lines: ITEM_LINES(),
    fields: [
      F.code("code", "报价单号"), F.ref("customer", "客户", "mdm.customer", { required: true, list: true }), F.ref("opportunity", "商机", "crm.opportunity", { list: true }),
      F.date("valid_until", "有效期至", { required: true, list: true }), F.enum("currency", "币种", CURRENCIES, { default: "CNY" }),
      F.money("subtotal", "未税金额", { formula: "SUM(lines.amount)", list: true }), F.pct("tax_rate", "税率%", { default: 13 }),
      F.money("tax", "税额", { formula: "ROUND(subtotal * tax_rate / 100, 2)" }), F.money("total", "含税总额", { formula: "subtotal + tax", list: true }),
      F.pct("max_discount", "最大行折扣%", { formula: "MAX(lines.discount)", list: true, help: "超过 15% 需销售经理审批，超过 25% 需销售总监审批" }), F.area("terms", "报价条款"),
    ],
    lifecycle: documentLifecycle({ workflow: "quote_discount", extraStates: { sent: { label: "已发送", tone: "info", locked: true }, accepted: { label: "客户接受", tone: "success", locked: true, terminal: true }, declined: { label: "客户拒绝", tone: "muted", terminal: true }, expired: { label: "已过期", tone: "muted", terminal: true } }, extra: [
      step("send", "发送客户", ["approved"], "sent", { tone: "primary", effect: "quote.send" }),
      step("accept", "客户接受→生成合同", ["sent"], "accepted", { tone: "primary", effect: "quote.accept", guard: "valid_until >= TODAY()", guardMsg: "报价已过有效期，请重新报价" }),
      step("decline", "客户拒绝", ["sent"], "declined", { reason: true }),
      step("expire", "标记过期", ["approved", "sent"], "expired", { internal: true }),
    ] }),
  }),
  entity({
    key: "crm.contract", system: "crm", module: "crm", name: "销售合同", icon: "FileSignature", path: "/crm/contracts", scope: "department", owners: ["SALES", "FIN-ARAP"],
    titleField: "name", codeField: "code", numbering: "CON", features: ["CRM-03", "OA-07"], seed: 0,
    lines: ITEM_LINES(), relations: [{ entity: "erp.sales_order", field: "contract", label: "销售订单" }, { entity: "pm.project", field: "contract", label: "交付项目" }],
    fields: [
      F.code("code", "合同编号"), F.text("name", "合同名称", { required: true, list: true }), F.ref("customer", "客户", "mdm.customer", { required: true, list: true }), F.ref("quote", "来源报价", "crm.quote"),
      F.enum("currency", "币种", CURRENCIES, { default: "CNY" }), F.money("total", "合同金额（含税）", { formula: "ROUND(SUM(lines.amount) * 1.13, 2)", list: true }),
      F.date("start_date", "开始日期", { required: true }), F.date("end_date", "结束日期", { required: true, list: true }), F.date("signed_at", "签署日期", { system: true, list: true }),
      F.enum("payment_terms", "付款条件", "prepaid:预付|net30:月结30天|net60:月结60天|milestone:按里程碑", { default: "net30" }), F.money("ordered_amount", "已下单金额", { system: true }), F.area("special_terms", "特殊条款"),
    ],
    lifecycle: documentLifecycle({ workflow: "contract_review", complete: true, extraStates: { signed: { label: "已签署", tone: "success", locked: true }, terminated: { label: "已终止", tone: "danger", terminal: true, locked: true } }, extra: [
      step("sign", "确认签署（用印）", ["approved"], "signed", { tone: "primary", effect: "contract.sign" }),
      step("to_order", "生成销售订单", ["signed"], "", { tone: "primary", effect: "contract.to_order", guard: "ordered_amount < total", guardMsg: "合同金额已全部下单" }),
      step("terminate", "终止合同", ["signed"], "terminated", { reason: true, sensitive: true, tone: "danger", confirm: "终止会关闭未发货订单的剩余数量，已开票部分需单独红冲。", effect: "contract.terminate" }),
    ] }),
  }),
  entity({
    key: "erp.sales_order", system: "erp", module: "erp", name: "销售订单", icon: "ShoppingBag", path: "/erp/sales-orders", scope: "department", owners: ["SALES", "WMS"],
    titleField: "code", codeField: "code", numbering: "SO", features: ["ERP-02", "MES-01"], seed: 0,
    lines: { key: "lines", label: "订单明细", min: 1, fields: [F.ref("item", "产品", "mdm.item", { required: true }), F.qty("qty", "数量", { required: true, min: 0.0001 }), F.money("price", "单价", { required: true }), F.money("amount", "金额", { formula: "ROUND(qty * price, 2)" }), F.qty("reserved_qty", "已预留", { system: true }), F.qty("shipped_qty", "已发货", { system: true }), F.qty("invoiced_qty", "已开票", { system: true })] },
    relations: [{ entity: "erp.delivery", field: "sales_order", label: "发货单" }, { entity: "fin.ar_invoice", field: "sales_order", label: "应收发票" }, { entity: "mes.work_order", field: "sales_order", label: "生产工单" }],
    fields: [
      F.code("code", "订单号"), F.ref("customer", "客户", "mdm.customer", { required: true, list: true }), F.ref("contract", "合同", "crm.contract", { list: true }),
      F.ref("warehouse", "发货仓库", "mdm.warehouse", { required: true }), F.date("order_date", "下单日期", { required: true, defaultExpr: "TODAY()" }), F.date("delivery_date", "要求交期", { required: true, list: true }),
      F.enum("currency", "币种", CURRENCIES, { default: "CNY" }), F.rate("fx_rate", "汇率", { default: "1", help: "原币→本位币，按下单日汇率锁定" }),
      F.money("total", "订单金额", { formula: "SUM(lines.amount)", list: true }), F.money("shipped_amount", "已发货金额", { system: true }), F.money("invoiced_amount", "已开票金额", { system: true }), F.money("received_amount", "已收款金额", { system: true, list: true }),
      F.bool("credit_hold", "信用冻结", { system: true }), F.text("shortage", "缺料说明", { system: true }),
    ],
    lifecycle: documentLifecycle({ workflow: "sales_order_credit", submitEffect: "so.credit_check", approveEffect: "so.approve", cancelEffect: "so.cancel", extraStates: { partially_shipped: { label: "部分发货", tone: "progress", locked: true }, shipped: { label: "已发货", tone: "success", locked: true }, closed: { label: "已关闭", tone: "neutral", terminal: true, locked: true }, on_hold: { label: "信用冻结", tone: "warning", locked: true } }, extra: [
      step("ship", "生成发货单", ["approved", "partially_shipped"], "", { tone: "primary", effect: "so.create_delivery", permission: "erp.delivery:create" }),
      step("invoice", "生成销售发票", ["partially_shipped", "shipped", "closed"], "", { effect: "so.create_invoice", permission: "fin.ar_invoice:create" }),
      step("hold", "冻结", ["approved", "partially_shipped"], "on_hold", { reason: true, effect: "so.hold" }),
      step("release_hold", "解除冻结", ["on_hold"], "approved", { sensitive: true }),
      step("short_close", "短交关闭", ["partially_shipped"], "closed", { reason: true, sensitive: true, effect: "so.short_close", confirm: "未发货数量的库存预留将被释放，订单不能再发货。" }),
      step("close", "关闭", ["shipped"], "closed", { effect: "so.close" }),
    ] }),
  }),
  entity({
    key: "erp.delivery", system: "erp", module: "erp", name: "发货单", icon: "PackageCheck", path: "/erp/deliveries", scope: "company", owners: ["WMS"],
    titleField: "code", codeField: "code", numbering: "DN", features: ["ERP-02", "EC-07", "MO-11"], seed: 0,
    lines: { key: "lines", label: "发货明细", min: 1, fields: [F.ref("item", "产品", "mdm.item", { required: true }), F.qty("qty", "发货数量", { required: true, min: 0.0001 }), F.text("lot", "批次"), F.qty("returned_qty", "已退货", { system: true })] },
    fields: [
      F.code("code", "发货单号"), F.ref("sales_order", "销售订单", "erp.sales_order", { required: true, list: true }), F.ref("customer", "客户", "mdm.customer", { list: true, system: true }),
      F.ref("warehouse", "仓库", "mdm.warehouse", { required: true }), F.date("ship_date", "发货日期", { list: true }), F.enum("carrier", "承运商", "sf:顺丰|jd:京东物流|zto:中通|self:自提|own:自有车队", { list: true }),
      F.text("tracking_no", "运单号", { list: true }), F.text("receiver", "收货人"), F.text("address", "收货地址", { span: 2 }), F.date("delivered_at", "签收日期", { system: true }),
    ],
    lifecycle: flow("draft", "draft:待拣货:muted:e|picked:已拣货:info|shipped:已发运:progress:l|delivered:已签收:success:l|cancelled:已作废:muted:t", [
      step("pick", "拣货确认", ["draft"], "picked", { tone: "primary", effect: "delivery.pick" }),
      step("ship", "确认发运（扣减库存）", ["picked"], "shipped", { tone: "primary", effect: "delivery.ship", sensitive: true, guard: "carrier != null", guardMsg: "请先选择承运商" }),
      step("deliver", "客户签收", ["shipped"], "delivered", { effect: "delivery.deliver" }),
      step("cancel", "作废", ["draft", "picked"], "cancelled", { reason: true, tone: "danger", effect: "delivery.cancel" }),
    ]),
  }),
  entity({
    key: "erp.sales_return", system: "erp", module: "erp", name: "销售退货", icon: "Undo2", path: "/erp/sales-returns", scope: "company", owners: ["WMS", "SALES"],
    titleField: "code", codeField: "code", numbering: "SR", features: ["ERP-02"], seed: 0,
    lines: { key: "lines", label: "退货明细", min: 1, fields: [F.ref("item", "产品", "mdm.item", { required: true }), F.qty("qty", "退货数量", { required: true, min: 0.0001 }), F.text("lot", "批次"), F.enum("disposition", "处理方式", "restock:合格入库|quarantine:待检|scrap:报废", { default: "quarantine" })] },
    fields: [F.code("code", "退货单号"), F.ref("delivery", "原发货单", "erp.delivery", { required: true, list: true }), F.ref("customer", "客户", "mdm.customer", { system: true, list: true }), F.area("reason", "退货原因", { required: true }), F.money("credit_amount", "红冲金额", { system: true, list: true })],
    lifecycle: documentLifecycle({ workflow: "generic_approval", complete: true, completeEffect: "return.receive" }),
  }),
  entity({
    key: "crm.followup", system: "crm", module: "crm", name: "跟进记录", icon: "MessagesSquare", path: "/crm/followups", scope: "department", owners: ["SALES"],
    titleField: "subject", features: ["CRM-04", "MO-10"], seed: 0, views: ["table", "calendar"], dateField: "date", attachments: true,
    fields: [F.text("subject", "主题", { required: true, list: true }), F.ref("customer", "客户", "mdm.customer", { required: true, list: true }), F.ref("opportunity", "商机", "crm.opportunity"), F.enum("method", "方式", "visit:拜访|call:电话|wechat:微信|email:邮件|meeting:会议", { list: true, filter: true }), F.dt("date", "跟进时间", { required: true, list: true }), F.area("content", "内容", { required: true }), F.date("next_date", "下次跟进", { list: true }), F.geo("geo", "签到位置")],
  }),
  entity({
    key: "crm.visit", system: "crm", module: "crm", name: "客户回访", icon: "PhoneCall", path: "/crm/visits", scope: "department", owners: ["SALES", "SVC"],
    titleField: "subject", features: ["CRM-11"], seed: 0,
    fields: [F.text("subject", "回访主题", { required: true, list: true }), F.ref("customer", "客户", "mdm.customer", { required: true, list: true }), F.enum("trigger", "触发来源", "delivery:发货签收后|service:服务完成后|periodic:定期回访|complaint:投诉处理", { list: true, filter: true }), F.date("planned_at", "计划日期", { required: true, list: true }), F.rating("satisfaction", "满意度", { list: true }), F.area("feedback", "客户反馈")],
    lifecycle: flow("planned", "planned:待回访:info:e|done:已回访:success:l|escalated:已升级:warning|cancelled:已取消:muted:t", [step("complete", "完成回访", ["planned"], "done", { tone: "primary", guard: "satisfaction != null", guardMsg: "请填写满意度" }), step("escalate", "升级为投诉", ["planned", "done"], "escalated", { reason: true, effect: "visit.escalate" }), step("cancel", "取消", ["planned"], "cancelled", { reason: true })]),
  }),
  entity({
    key: "crm.campaign", system: "crm", module: "crm", name: "市场活动", icon: "Megaphone", path: "/crm/campaigns", scope: "company", owners: ["MKT"],
    titleField: "name", features: ["CRM-06", "EC-04"], seed: 6, views: ["table", "calendar"], dateField: "start_date",
    fields: [F.text("name", "活动名称", { required: true, list: true }), F.enum("channel", "渠道", "expo:展会|webinar:线上研讨|ads:广告投放|seminar:客户沙龙|email:邮件营销", { list: true, filter: true }), F.date("start_date", "开始", { required: true, list: true }), F.date("end_date", "结束", { required: true }), F.money("budget", "预算", { list: true }), F.money("actual_cost", "实际费用"), F.int("leads", "线索数", { list: true }), F.money("pipeline", "带来商机金额", { system: true, list: true })],
    lifecycle: documentLifecycle({ workflow: "generic_approval", complete: true }),
  }),
  entity({
    key: "crm.competitor", system: "crm", module: "crm", name: "竞争对手", icon: "Swords", path: "/crm/competitors", scope: "company", owners: ["MKT", "SALES"],
    titleField: "name", features: ["CRM-07"], seed: 5,
    fields: [F.text("name", "名称", { required: true, list: true }), F.enum("threat", "威胁程度", "high:高:danger|medium:中:warning|low:低:neutral", { list: true, filter: true }), F.text("products", "主要产品", { list: true }), F.text("price_position", "价格定位"), F.area("strengths", "优势"), F.area("weaknesses", "劣势"), F.int("wins_against", "对其赢单", { system: true, list: true }), F.int("losses_to", "对其输单", { system: true, list: true })],
  }),
];
