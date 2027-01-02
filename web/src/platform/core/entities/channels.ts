// E-commerce, OA, collaboration and platform-operations entities.
import { documentLifecycle, entity, F, flow, step } from "../meta.ts";

export const COMMERCE = [
  entity({
    key: "shop.listing", system: "shop", module: "shop", name: "商品上架", icon: "Store", path: "/shop/listings", scope: "company", owners: ["ECOM"],
    titleField: "title", features: ["EC-01"], seed: 0, views: ["table", "cards"],
    fields: [F.ref("item", "物料", "mdm.item", { required: true, list: true }), F.text("title", "商品标题", { required: true, list: true }), F.money("price", "售价", { required: true, list: true }), F.money("member_price", "会员价"), F.text("category", "类目", { list: true, filter: true }), F.qty("sellable", "可售库存", { system: true, list: true }), F.int("sold", "销量", { system: true, list: true }), F.int("points_rate", "积分倍率", { default: 1 })],
    lifecycle: flow("draft", "draft:待上架:muted:e|on_sale:在售:success:e|off_sale:已下架:neutral:e", [step("publish", "上架", ["draft", "off_sale"], "on_sale", { tone: "primary", guard: "price > 0", guardMsg: "售价必须大于 0" }), step("unpublish", "下架", ["on_sale"], "off_sale", { reason: true })]),
  }),
  entity({
    key: "shop.member", system: "shop", module: "shop", name: "会员", icon: "UserRound", path: "/shop/members", master: true, scope: "company", owners: ["ECOM"],
    titleField: "name", codeField: "code", numbering: "MEM", features: ["EC-03", "EC-09"], seed: 12, importable: true,
    fields: [F.code("code", "会员号"), F.text("name", "昵称", { required: true, list: true }), F.phone("phone", "手机", { required: true, unique: true }), F.enum("level", "等级", "normal:普通|silver:银卡|gold:金卡|platinum:白金", { list: true, filter: true, default: "normal" }), F.int("points", "积分", { system: true, list: true }), F.money("total_spent", "累计消费", { system: true, list: true }), F.ref("referrer", "推荐分销商", "shop.distributor"), F.date("joined", "注册日期", { list: true })],
    dedupe: [["phone"]],
  }),
  entity({
    key: "shop.order", system: "shop", module: "shop", name: "商城订单", icon: "ShoppingCart", path: "/shop/orders", scope: "company", owners: ["ECOM", "WMS"],
    titleField: "code", codeField: "code", numbering: "SHO", features: ["EC-02", "EC-05", "EC-06", "EC-07"], seed: 0,
    lines: { key: "lines", label: "商品", min: 1, fields: [F.ref("listing", "商品", "shop.listing", { required: true }), F.qty("qty", "数量", { required: true, min: 1 }), F.money("price", "成交价", { required: true }), F.money("amount", "小计", { formula: "ROUND(qty * price, 2)" }), F.qty("refunded_qty", "已退", { system: true })] },
    fields: [F.code("code", "订单号"), F.ref("member", "会员", "shop.member", { required: true, list: true }), F.enum("channel", "渠道", "web:H5 商城|app:APP|mini:小程序", { list: true, filter: true }), F.money("subtotal", "商品金额", { formula: "SUM(lines.amount)" }), F.ref("coupon", "优惠券", "shop.coupon"), F.money("discount", "优惠", { system: true }), F.int("points_used", "抵扣积分", { min: 0, default: 0 }), F.money("shipping_fee", "运费", { default: "0" }), F.money("total", "应付", { formula: "MAX(subtotal - discount - points_used / 100 + shipping_fee, 0)", list: true }), F.money("paid", "已付", { system: true, list: true }), F.money("refunded", "已退款", { system: true }), F.text("address", "收货地址", { span: 2 }), F.dt("pay_deadline", "支付截止", { system: true })],
    lifecycle: flow("pending_payment", "pending_payment:待支付:warning:e|paid:已支付:info:l|shipped:已发货:progress:l|delivered:已签收:success:l|completed:已完成:success:t|cancelled:已取消:muted:t|refunding:退款中:warning:l|refunded:已退款:neutral:t", [
      step("cancel", "取消（释放券与积分）", ["pending_payment"], "cancelled", { reason: true, effect: "shop.cancel" }),
      step("ship", "发货", ["paid"], "shipped", { tone: "primary", effect: "shop.ship" }),
      step("deliver", "签收", ["shipped"], "delivered", { internal: true }),
      step("complete", "完成（积分/佣金入账）", ["delivered"], "completed", { effect: "shop.complete" }),
    ]),
  }),
  entity({
    key: "shop.payment", system: "shop", module: "shop", name: "支付流水", icon: "CreditCard", path: "/shop/payments", scope: "company", owners: ["ECOM", "FIN-TR"],
    titleField: "txn_id", features: ["EC-06"], seed: 0, attachments: false,
    fields: [F.ref("order", "订单", "shop.order", { required: true, list: true }), F.enum("provider", "支付渠道", "sandbox:沙箱通道|wechat:微信支付|alipay:支付宝|unionpay:银联", { required: true, list: true, filter: true }), F.text("txn_id", "渠道交易号", { required: true, unique: true, list: true }), F.money("amount", "金额", { required: true, list: true }), F.enum("kind", "类型", "pay:支付|refund:退款", { list: true }), F.bool("signature_ok", "验签通过", { system: true, list: true }), F.dt("received_at", "通知时间", { list: true }), F.int("deliveries", "通知次数", { system: true, list: true })],
    lifecycle: flow("received", "received:已接收:info|verified:已核验:success:l|rejected:验签失败:danger:t|reconciled:已对账:success:t", [step("reconcile", "对账确认", ["verified"], "reconciled")]),
  }),
  entity({
    key: "shop.refund", system: "shop", module: "shop", name: "退款售后", icon: "RotateCcw", path: "/shop/refunds", scope: "company", owners: ["ECOM"],
    titleField: "code", codeField: "code", numbering: "RF", features: ["EC-02", "EC-06"], seed: 0,
    fields: [F.code("code", "退款单号"), F.ref("order", "订单", "shop.order", { required: true, list: true }), F.enum("type", "类型", "refund_only:仅退款|return_refund:退货退款", { required: true, list: true }), F.money("amount", "退款金额", { required: true, min: 0.01, list: true }), F.area("reason", "原因", { required: true })],
    lifecycle: flow("requested", "requested:待审核:info:e|approved:待退货:progress|refunded:已退款:success:t|rejected:已拒绝:muted:t", [step("approve", "同意", ["requested"], "approved", { tone: "primary", effect: "refund.approve" }), step("refund", "确认退款（原路返回）", ["approved"], "refunded", { tone: "primary", sensitive: true, effect: "refund.execute" }), step("reject", "拒绝", ["requested"], "rejected", { reason: true })]),
  }),
  entity({
    key: "shop.shipment", system: "shop", module: "shop", name: "物流跟踪", icon: "Truck", path: "/shop/shipments", scope: "company", owners: ["WMS", "ECOM"],
    titleField: "tracking_no", features: ["EC-07"], seed: 0,
    fields: [F.ref("order", "订单", "shop.order", { required: true, list: true }), F.enum("carrier", "承运商", "sf:顺丰|jd:京东物流|zto:中通", { required: true, list: true }), F.text("tracking_no", "运单号", { required: true, unique: true, list: true }), F.enum("status", "物流状态", "created:已揽收|in_transit:运输中|delivered:已签收:success|exception:异常:danger", { system: true, list: true, filter: true }), F.json("events", "轨迹", { system: true })],
  }),
  entity({
    key: "shop.campaign", system: "shop", module: "shop", name: "营销活动", icon: "Sparkles", path: "/shop/campaigns", scope: "company", owners: ["ECOM", "MKT"],
    titleField: "name", features: ["EC-04"], seed: 4, views: ["table", "calendar"], dateField: "start",
    fields: [F.text("name", "活动名称", { required: true, list: true }), F.enum("type", "类型", "discount:限时折扣|full_reduction:满减|flash:秒杀|bundle:组合价", { required: true, list: true, filter: true }), F.dt("start", "开始", { required: true, list: true }), F.dt("end", "结束", { required: true, list: true }), F.json("rules", "规则"), F.money("budget", "预算", { list: true }), F.money("spent", "已用", { system: true, list: true })],
    lifecycle: flow("draft", "draft:草稿:muted:e|scheduled:已排期:info|running:进行中:progress|ended:已结束:neutral:t", [step("schedule", "排期", ["draft"], "scheduled", { tone: "primary", guard: "end > start", guardMsg: "结束时间需晚于开始时间" }), step("start", "开始", ["scheduled"], "running"), step("end", "结束", ["running", "scheduled"], "ended")]),
  }),
  entity({
    key: "shop.coupon", system: "shop", module: "shop", name: "优惠券", icon: "Ticket", path: "/shop/coupons", scope: "company", owners: ["ECOM"],
    titleField: "name", features: ["EC-10"], seed: 4,
    fields: [F.text("name", "名称", { required: true, list: true }), F.enum("type", "类型", "amount:满减券|percent:折扣券", { required: true, list: true }), F.money("value", "面额/折扣", { required: true, list: true }), F.money("min_spend", "使用门槛", { list: true }), F.int("total", "发行量", { required: true, min: 1, list: true }), F.int("issued", "已领取", { system: true, list: true }), F.int("used", "已使用", { system: true, list: true }), F.date("valid_to", "有效期至", { required: true, list: true }), F.int("per_member", "每人限领", { default: 1, min: 1 })],
    lifecycle: flow("draft", "draft:草稿:muted:e|active:发放中:success|stopped:已停发:neutral:t", [step("activate", "开始发放", ["draft"], "active", { tone: "primary" }), step("stop", "停止发放", ["active"], "stopped")]),
  }),
  entity({
    key: "shop.points_item", system: "shop", module: "shop", name: "积分商品", icon: "Gift", path: "/shop/points-items", scope: "company", owners: ["ECOM"],
    titleField: "name", features: ["EC-09"], seed: 4, views: ["cards", "table"],
    fields: [F.text("name", "名称", { required: true, list: true }), F.int("points", "所需积分", { required: true, min: 1, list: true }), F.int("stock", "库存", { required: true, min: 0, list: true }), F.int("limit", "每人限兑", { default: 1 })],
  }),
  entity({
    key: "shop.review", system: "shop", module: "shop", name: "商品评价", icon: "MessageSquareQuote", path: "/shop/reviews", scope: "company", owners: ["ECOM"],
    titleField: "content", features: ["EC-08"], seed: 0,
    fields: [F.ref("order", "订单", "shop.order", { required: true, list: true }), F.ref("member", "会员", "shop.member", { list: true }), F.rating("rating", "评分", { required: true, list: true }), F.area("content", "内容", { required: true }), F.area("reply", "商家回复")],
    lifecycle: flow("pending", "pending:待审核:info|published:已展示:success:e|hidden:已隐藏:muted", [step("publish", "通过展示", ["pending"], "published", { tone: "primary" }), step("hide", "隐藏（违规）", ["pending", "published"], "hidden", { reason: true })]),
  }),
  entity({
    key: "shop.distributor", system: "shop", module: "shop", name: "分销商", icon: "Share2", path: "/shop/distributors", scope: "company", owners: ["ECOM"],
    titleField: "name", features: ["EC-11"], seed: 3,
    fields: [F.text("name", "名称", { required: true, list: true }), F.ref("parent", "上级分销商", "shop.distributor"), F.pct("commission_rate", "佣金比例%", { required: true, max: 30, list: true }), F.money("commission_total", "累计佣金", { system: true, list: true }), F.int("members", "发展会员", { system: true, list: true })],
    lifecycle: flow("applied", "applied:申请中:info:e|active:合作中:success|frozen:已冻结:warning", [step("approve", "审核通过", ["applied"], "active", { tone: "primary" }), step("freeze", "冻结", ["active"], "frozen", { reason: true, sensitive: true }), step("unfreeze", "解冻", ["frozen"], "active")]),
  }),
];

export const OFFICE = [
  entity({
    key: "oa.document", system: "oa", module: "oa", name: "公文", icon: "ScrollText", path: "/oa/documents", scope: "company", owners: ["ADM", "EXEC"],
    titleField: "title", codeField: "code", numbering: "DOC", features: ["OA-01", "OA-02"], seed: 0,
    fields: [F.code("code", "文号"), F.text("title", "标题", { required: true, list: true }), F.enum("doc_type", "文种", "notice:通知|request:请示|report:报告|decision:决定|letter:函", { required: true, list: true, filter: true }), F.enum("security", "密级", "public:公开|internal:内部|confidential:秘密", { required: true, list: true, filter: true, default: "internal" }), F.enum("urgency", "缓急", "normal:普通|urgent:急|very_urgent:特急", { list: true }), F.tags("recipients", "主送"), F.area("body", "正文", { required: true, sensitive: undefined }), F.int("read_count", "已阅", { system: true, list: true })],
    lifecycle: documentLifecycle({ workflow: "official_document", complete: true, extraStates: { issued: { label: "已发文", tone: "success", locked: true } }, extra: [step("issue", "编号发文", ["approved"], "issued", { tone: "primary", effect: "document.issue" })] }),
  }),
  entity({
    key: "oa.meeting", system: "oa", module: "oa", name: "会议", icon: "Presentation", path: "/oa/meetings", scope: "company", owners: ["ADM"],
    titleField: "subject", features: ["OA-03", "MO-03"], seed: 0, views: ["table", "calendar"], dateField: "start",
    fields: [F.text("subject", "会议主题", { required: true, list: true }), F.enum("room", "会议室", "r101:101 大会议室|r203:203 中会议室|r305:305 小会议室|online:线上会议", { required: true, list: true, filter: true }), F.dt("start", "开始", { required: true, list: true }), F.dt("end", "结束", { required: true, list: true }), F.user("organizer", "组织人", { list: true, defaultExpr: "$user.id" }), F.tags("attendees", "参会人"), F.area("agenda", "议程"), F.area("minutes", "会议纪要")],
    lifecycle: flow("scheduled", "scheduled:已预订:info:e|in_progress:进行中:progress:e|ended:已结束:success:e|cancelled:已取消:muted:t", [step("start", "开始", ["scheduled"], "in_progress"), step("end", "结束", ["in_progress"], "ended", { tone: "primary" }), step("cancel", "取消", ["scheduled"], "cancelled", { reason: true })]),
  }),
  entity({
    key: "oa.event", system: "oa", module: "oa", name: "日程", icon: "Calendar", path: "/oa/events", scope: "private", owners: ["ADM"],
    titleField: "title", features: ["OA-04", "MO-03"], seed: 0, views: ["calendar", "table"], dateField: "start",
    fields: [F.text("title", "标题", { required: true, list: true }), F.dt("start", "开始", { required: true, list: true }), F.dt("end", "结束", { required: true, list: true }), F.bool("all_day", "全天"), F.text("location", "地点"), F.int("remind_minutes", "提前提醒（分钟）", { default: 15 }), F.enum("visibility", "可见性", "private:仅自己|busy:显示忙碌|public:公开", { default: "busy" })],
  }),
  entity({
    key: "oa.notice", system: "oa", module: "oa", name: "通知公告", icon: "BellRing", path: "/oa/notices", scope: "company", owners: ["ADM", "HR"],
    titleField: "title", features: ["OA-05", "CORE-06", "MO-07"], seed: 0,
    fields: [F.text("title", "标题", { required: true, list: true }), F.enum("category", "类别", "policy:制度|news:新闻|hr:人事|it:IT 通知|safety:安全", { list: true, filter: true }), F.area("body", "内容", { required: true }), F.enum("audience", "范围", "company:本公司|tenant:全集团", { default: "company", list: true }), F.bool("pinned", "置顶", { list: true }), F.date("expire_at", "失效日期"), F.int("read_count", "阅读数", { system: true, list: true })],
    lifecycle: documentLifecycle({ workflow: "generic_approval", extraStates: { published: { label: "已发布", tone: "success", locked: true } }, extra: [step("publish", "发布", ["approved"], "published", { tone: "primary", effect: "notice.publish" })] }),
  }),
  entity({
    key: "oa.seal", system: "oa", module: "oa", name: "印章", icon: "Stamp", path: "/oa/seals", master: true, scope: "company", owners: ["ADM"],
    titleField: "name", features: ["OA-07"], seed: 0,
    fields: [F.text("name", "印章名称", { required: true, list: true }), F.enum("type", "类型", "official:公章|contract:合同章|finance:财务章|legal:法人章", { required: true, list: true }), F.user("custodian", "保管人", { required: true, list: true }), F.int("uses", "用印次数", { system: true, list: true })],
  }),
  entity({
    key: "oa.seal_request", system: "oa", module: "oa", name: "用印申请", icon: "Stamp", path: "/oa/seal-requests", scope: "department", owners: ["ADM"],
    titleField: "document_name", codeField: "code", numbering: "SEAL", features: ["OA-07"], seed: 0,
    fields: [F.code("code", "申请号"), F.ref("seal", "印章", "oa.seal", { required: true, list: true }), F.text("document_name", "文件名称", { required: true, list: true }), F.ref("contract", "关联合同", "crm.contract"), F.int("copies", "份数", { required: true, min: 1, list: true }), F.area("purpose", "用途", { required: true })],
    lifecycle: documentLifecycle({ workflow: "seal", complete: true, extraStates: { stamped: { label: "已用印", tone: "success", locked: true } }, extra: [step("stamp", "保管人确认用印", ["approved"], "stamped", { tone: "primary", effect: "seal.stamp" })] }),
  }),
  entity({
    key: "oa.vehicle", system: "oa", module: "oa", name: "车辆", icon: "Car", path: "/oa/vehicles", master: true, scope: "company", owners: ["ADM"],
    titleField: "plate", features: ["OA-09"], seed: 0,
    fields: [F.text("plate", "车牌", { required: true, unique: true, list: true }), F.text("model", "车型", { list: true }), F.int("seats", "座位", { list: true }), F.int("mileage", "里程", { list: true }), F.date("insurance_until", "保险到期", { list: true })],
  }),
  entity({
    key: "oa.vehicle_request", system: "oa", module: "oa", name: "用车申请", icon: "CarFront", path: "/oa/vehicle-requests", scope: "department", owners: ["ADM"],
    titleField: "destination", features: ["OA-09"], seed: 0, views: ["table", "calendar"], dateField: "start",
    fields: [F.ref("vehicle", "车辆", "oa.vehicle", { list: true }), F.dt("start", "用车开始", { required: true, list: true }), F.dt("end", "用车结束", { required: true, list: true }), F.text("destination", "目的地", { required: true, list: true }), F.int("passengers", "人数", { min: 1, default: 1 }), F.area("purpose", "事由", { required: true })],
    lifecycle: documentLifecycle({ workflow: "generic_approval", complete: true, extra: [step("dispatch", "派车", ["approved"], "", { effect: "vehicle.dispatch", guard: "vehicle != null", guardMsg: "请先选择车辆" })] }),
  }),
  entity({
    key: "oa.asset_request", system: "oa", module: "oa", name: "资产领用与调拨", icon: "PackageSearch", path: "/oa/asset-requests", scope: "department", owners: ["ADM"],
    titleField: "type", features: ["OA-08"], seed: 0,
    fields: [F.ref("asset", "资产", "fin.asset", { required: true, list: true }), F.enum("type", "类型", "borrow:领用|return:归还|transfer:调拨|repair:报修", { required: true, list: true }), F.user("to_user", "新保管人", { requiredIf: "type == 'borrow' || type == 'transfer'" }), F.area("reason", "原因", { required: true })],
    lifecycle: documentLifecycle({ workflow: "generic_approval", approveEffect: "asset.handover" }),
  }),
  entity({
    key: "oa.archive", system: "oa", module: "oa", name: "档案", icon: "Archive", path: "/oa/archives", scope: "company", owners: ["ADM"],
    titleField: "title", codeField: "code", numbering: "ARC", features: ["OA-10", "CORE-09"], seed: 0,
    fields: [F.code("code", "档号"), F.text("title", "题名", { required: true, list: true }), F.enum("category", "门类", "document:文书|contract:合同|accounting:会计|personnel:人事|project:项目", { required: true, list: true, filter: true }), F.text("source_ref", "来源单据", { list: true }), F.int("retention_years", "保管期限（年）", { required: true, min: 1, list: true }), F.enum("security", "密级", "public:公开|internal:内部|confidential:秘密", { default: "internal" }), F.text("location", "存放位置")],
    lifecycle: flow("filed", "filed:已归档:success|borrowed:借阅中:progress|destroyed:已销毁:muted:t", [step("borrow", "借阅", ["filed"], "borrowed", { reason: true }), step("return", "归还", ["borrowed"], "filed"), step("destroy", "到期销毁", ["filed"], "destroyed", { reason: true, sensitive: true, guard: "retention_years <= 0", guardMsg: "未到保管期限，不能销毁" })]),
  }),
  entity({
    key: "oa.report", system: "oa", module: "oa", name: "工作汇报", icon: "NotebookPen", path: "/oa/reports", scope: "department", owners: ["ADM"],
    titleField: "period", features: ["OA-11", "MO-06"], seed: 0,
    fields: [F.enum("type", "类型", "daily:日报|weekly:周报|monthly:月报", { required: true, list: true, filter: true }), F.text("period", "周期", { required: true, list: true }), F.area("done", "本期完成", { required: true }), F.area("plan", "下期计划"), F.area("issues", "问题与求助"), F.tags("recipients", "汇报对象")],
    lifecycle: flow("draft", "draft:草稿:muted:e|submitted:已提交:success:l|commented:已批阅:info:l", [step("submit", "提交", ["draft"], "submitted", { tone: "primary", effect: "report.share_to_manager" }), step("comment", "批阅", ["submitted"], "commented", { reason: true })]),
  }),
];

export const PLATFORM = [
  entity({ key: "ext.doc", system: "ext", module: "ext", name: "在线文档", icon: "FileEdit", path: "/ext/docs", scope: "private", owners: ["IT"], titleField: "title", features: ["EXT-01"], seed: 0, fields: [F.text("title", "标题", { required: true, list: true }), F.text("folder", "目录", { list: true }), F.area("body", "正文"), F.int("revision", "修订号", { system: true, list: true }), F.user("locked_by", "编辑锁", { system: true })] }),
  entity({
    key: "core.dict", system: "core", module: "core", name: "数据字典", icon: "BookMarked", path: "/core/dicts", master: true, scope: "tenant", owners: ["IT"], titleField: "name", codeField: "code", features: ["CORE-04"], seed: 0,
    fields: [F.text("code", "字典编码", { required: true, unique: true, list: true, pattern: "^[a-z][a-z0-9_]*$", patternMsg: "小写字母开头，仅字母数字下划线" }), F.text("name", "名称", { required: true, list: true }), F.json("items", "字典项", { required: true }), F.bool("system_dict", "系统内置", { list: true })],
  }),
  entity({
    key: "core.job", system: "core", module: "core", name: "定时任务", icon: "TimerReset", path: "/core/jobs", scope: "tenant", owners: ["IT"], titleField: "name", features: ["CORE-11"], seed: 0,
    fields: [F.text("name", "任务名称", { required: true, list: true }), F.text("cron", "Cron 表达式", { required: true, list: true, pattern: "^(\\S+\\s){4}\\S+$", patternMsg: "5 段 cron，如 0 2 * * *" }), F.enum("handler", "处理器", "depreciation:固定资产折旧|sla_scan:SLA 超时扫描|reminder:流程催办|order_timeout:未支付订单关闭|warranty_expire:保修到期|backup:数据备份|fx_sync:汇率同步|attendance_calc:考勤计算", { required: true, list: true }), F.int("timeout_s", "超时（秒）", { default: 300 }), F.int("max_retries", "最大重试", { default: 3 }), F.dt("last_run", "上次运行", { system: true, list: true }), F.enum("last_result", "结果", "success:成功:success|failed:失败:danger|running:运行中:progress|skipped:跳过（未持锁）:neutral", { system: true, list: true })],
    lifecycle: flow("active", "active:启用:success|paused:暂停:warning", [step("pause", "暂停", ["active"], "paused"), step("resume", "恢复", ["paused"], "active"), step("run_now", "立即执行", ["active", "paused"], "", { effect: "job.run", tone: "primary" })]),
  }),
  entity({
    key: "ext.integration", system: "ext", module: "ext", name: "三方集成", icon: "Plug", path: "/ext/integrations", scope: "tenant", owners: ["IT"], titleField: "name", features: ["EXT-09", "EXT-08", "IO-02"], seed: 0,
    fields: [F.text("name", "名称", { required: true, list: true }), F.enum("kind", "类型", "idp:身份认证|messaging:消息通道|payment:支付|logistics:物流|accounting:财务/税控|einvoice:电子发票|bank:银企直连|map:地图|push:推送", { required: true, list: true, filter: true }), F.text("provider", "服务商", { required: true, list: true }), F.url("endpoint", "接口地址"), F.text("credential_ref", "凭据引用", { help: "仅保存密钥库引用名，密钥值不进入前端与日志", pattern: "^vault://[a-z0-9/_-]+$", patternMsg: "格式 vault://path" }), F.bool("webhook_signed", "Webhook 验签", { default: true }), F.dt("last_success", "最近成功", { system: true, list: true }), F.pct("error_rate", "24h 失败率", { system: true, list: true })],
    lifecycle: flow("draft", "draft:未配置:muted:e|testing:联调中:progress:e|active:已启用:success|disabled:已停用:neutral:e", [step("test", "连通性测试", ["draft", "testing", "disabled"], "testing", { effect: "integration.test" }), step("enable", "启用", ["testing"], "active", { sensitive: true, tone: "primary" }), step("disable", "停用", ["active"], "disabled", { reason: true })]),
  }),
];
