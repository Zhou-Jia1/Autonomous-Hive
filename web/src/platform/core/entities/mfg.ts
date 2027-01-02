// Make-to-order chain: sales demand → production plan (MRP) → work order →
// material issue → production report → inspection → finished-goods receipt,
// with BOM/routing versions pinned on each work order and lot genealogy.
import { documentLifecycle, entity, F, flow, step } from "../meta.ts";

export const MFG = [
  entity({
    key: "mes.plan", system: "mes", module: "mes", name: "生产计划", icon: "CalendarRange", path: "/mes/plans", scope: "company", owners: ["PLAN"],
    titleField: "code", codeField: "code", numbering: "MPS", features: ["MES-01", "ERP-10", "MES-10"], seed: 0,
    lines: { key: "lines", label: "计划明细", min: 1, fields: [F.ref("item", "产品", "mdm.item", { required: true }), F.qty("demand_qty", "需求数量", { required: true, min: 0.0001 }), F.qty("available_qty", "可用库存", { system: true }), F.qty("planned_qty", "计划生产", { required: true, min: 0 }), F.date("due_date", "完工日期", { required: true }), F.ref("sales_order", "来源订单", "erp.sales_order"), F.ref("work_order", "生成工单", "mes.work_order", { system: true })] },
    fields: [F.code("code", "计划编号"), F.text("title", "计划名称", { required: true, list: true }), F.date("period_start", "计划开始", { required: true, list: true }), F.date("period_end", "计划结束", { required: true, list: true }), F.enum("source", "来源", "sales:销售订单|forecast:预测|stock:补库", { list: true, default: "sales" }), F.json("mrp_result", "MRP 结果", { system: true }), F.int("shortage_count", "缺料项", { system: true, list: true })],
    lifecycle: flow("draft", "draft:草稿:muted:e|planned:已运算:info:e|released:已下达:success:l|closed:已关闭:neutral:t|cancelled:已作废:muted:t", [
      step("run_mrp", "运行 MRP", ["draft", "planned"], "planned", { tone: "primary", effect: "mrp.run" }),
      step("release", "下达工单与请购", ["planned"], "released", { tone: "primary", effect: "plan.release", sensitive: true, confirm: "将按计划生成工单并为缺料生成采购申请。" }),
      step("close", "关闭", ["released"], "closed"),
      step("cancel", "作废", ["draft", "planned"], "cancelled", { reason: true }),
    ]),
  }),
  entity({
    key: "mes.work_order", system: "mes", module: "mes", name: "生产工单", icon: "Hammer", path: "/mes/work-orders", scope: "company", owners: ["PROD"],
    titleField: "code", codeField: "code", numbering: "WO", features: ["MES-02", "ERP-04", "XD-09"], seed: 0, views: ["table", "board", "gantt"], boardField: "state", dateField: "start_date",
    relations: [{ entity: "mes.issue", field: "work_order", label: "领料" }, { entity: "mes.report", field: "work_order", label: "报工" }, { entity: "mes.inspection", field: "work_order", label: "检验" }],
    fields: [
      F.code("code", "工单号"), F.ref("item", "产品", "mdm.item", { required: true, list: true }), F.qty("qty", "计划数量", { required: true, min: 0.0001, list: true }),
      F.ref("bom", "BOM 版本", "erp.bom", { required: true, help: "下达后锁定，后续 BOM 变更不影响本工单" }), F.ref("routing", "工艺路线", "erp.routing"), F.dept("workshop", "生产车间", { required: true, list: true, filter: true }),
      F.ref("sales_order", "来源订单", "erp.sales_order"), F.ref("plan", "生产计划", "mes.plan"), F.date("start_date", "计划开工", { required: true, list: true }), F.date("due_date", "计划完工", { required: true, list: true }),
      F.qty("issued_sets", "已领料套数", { system: true }), F.qty("completed_qty", "完工数量", { system: true, list: true }), F.qty("scrap_qty", "报废数量", { system: true }), F.qty("rework_qty", "返工数量", { system: true }),
      F.pct("progress", "进度", { formula: "IF(qty > 0, ROUND(completed_qty / qty * 100, 1), 0)", list: true }), F.text("lot_no", "成品批次", { system: true }), F.json("bom_snapshot", "BOM 快照", { system: true }),
    ],
    lifecycle: flow("planned", "planned:已计划:muted:e|released:已下达:info:l|in_progress:生产中:progress:l|completed:已完工:success:l|closed:已关闭:neutral:t|cancelled:已作废:muted:t", [
      step("release", "下达（齐套检查并预留）", ["planned"], "released", { tone: "primary", effect: "wo.release" }),
      step("start", "开工", ["released"], "in_progress", { tone: "primary" }),
      step("issue", "生成领料单", ["released", "in_progress"], "", { effect: "wo.create_issue", permission: "mes.issue:create" }),
      step("report", "生成报工单", ["in_progress"], "", { effect: "wo.create_report", permission: "mes.report:create" }),
      step("complete", "完工", ["in_progress"], "completed", { tone: "primary", effect: "wo.complete", guard: "completed_qty + scrap_qty > 0", guardMsg: "尚无报工记录" }),
      step("close", "关闭（释放剩余预留）", ["completed"], "closed", { effect: "wo.close" }),
      step("cancel", "作废", ["planned", "released"], "cancelled", { reason: true, tone: "danger", effect: "wo.cancel", guard: "issued_sets == 0", guardMsg: "已领料的工单需先退料" }),
    ]),
  }),
  entity({
    key: "mes.issue", system: "mes", module: "mes", name: "生产领料", icon: "PackageMinus", path: "/mes/issues", scope: "company", owners: ["WMS", "PROD"],
    titleField: "code", codeField: "code", numbering: "MI", features: ["MES-03", "MES-07"], seed: 0,
    lines: { key: "lines", label: "领料明细", min: 1, fields: [F.ref("item", "物料", "mdm.item", { required: true }), F.qty("qty", "领用数量", { required: true, min: 0.0001 }), F.qty("required_qty", "定额数量", { system: true }), F.text("lot", "批次", { help: "留空按先进先出分配" })] },
    fields: [F.code("code", "领料单号"), F.ref("work_order", "工单", "mes.work_order", { required: true, list: true }), F.ref("warehouse", "发料仓库", "mdm.warehouse", { required: true }), F.qty("sets", "领料套数", { required: true, min: 0.0001, list: true }), F.text("over_issue_reason", "超定额原因")],
    lifecycle: flow("draft", "draft:草稿:muted:e|posted:已发料:success:l|reversed:已退料:neutral:t|cancelled:已作废:muted:t", [
      step("post", "发料过账", ["draft"], "posted", { tone: "primary", effect: "issue.post", sensitive: true }),
      step("reverse", "退料冲销", ["posted"], "reversed", { reason: true, effect: "issue.reverse", tone: "danger" }),
      step("cancel", "作废", ["draft"], "cancelled", { reason: true }),
    ]),
  }),
  entity({
    key: "mes.report", system: "mes", module: "mes", name: "生产报工", icon: "ClipboardCheck", path: "/mes/reports", scope: "company", owners: ["PROD"],
    titleField: "code", codeField: "code", numbering: "RPT", features: ["MES-08", "MES-11", "XD-09"], seed: 0,
    fields: [F.code("code", "报工单号"), F.ref("work_order", "工单", "mes.work_order", { required: true, list: true }), F.int("op_seq", "工序号", { min: 1, default: 10 }), F.date("report_date", "报工日期", { required: true, defaultExpr: "TODAY()", list: true }), F.qty("good_qty", "良品数", { required: true, list: true }), F.qty("scrap_qty", "报废数", { default: 0, list: true }), F.qty("rework_qty", "返工数", { default: 0 }), F.enum("scrap_reason", "报废原因", "material:来料不良|process:工艺偏差|equipment:设备异常|operator:操作失误", { requiredIf: "scrap_qty > 0" }), F.user("operator", "操作员", { list: true }), F.ref("equipment", "设备", "mdm.equipment"), F.num("minutes", "工时（分钟）", { min: 0 }), F.pct("yield", "良率", { formula: "IF(good_qty + scrap_qty > 0, ROUND(good_qty / (good_qty + scrap_qty) * 100, 1), 0)", list: true })],
    lifecycle: flow("draft", "draft:草稿:muted:e|posted:已确认:success:l|reversed:已冲销:neutral:t", [
      step("post", "确认报工", ["draft"], "posted", { tone: "primary", effect: "report.post", guard: "good_qty + scrap_qty + rework_qty > 0", guardMsg: "报工数量不能全为 0" }),
      step("reverse", "冲销", ["posted"], "reversed", { reason: true, effect: "report.reverse", tone: "danger" }),
    ]),
  }),
  entity({
    key: "mes.inspection", system: "mes", module: "mes", name: "质量检验", icon: "Microscope", path: "/mes/inspections", scope: "company", owners: ["QA"],
    titleField: "code", codeField: "code", numbering: "QC", features: ["MES-04", "ERP-06"], seed: 0, views: ["table", "board"], boardField: "state",
    fields: [
      F.code("code", "检验单号"), F.enum("type", "检验类型", "incoming:来料检验|process:过程检验|final:成品检验|return:退货检验", { required: true, list: true, filter: true }),
      F.ref("item", "物料", "mdm.item", { required: true, list: true }), F.text("lot", "批次", { list: true }), F.ref("receipt", "收货单", "erp.receipt"), F.ref("work_order", "工单", "mes.work_order"), F.ref("warehouse", "仓库", "mdm.warehouse", { system: true }),
      F.qty("qty", "送检数量", { required: true, list: true }), F.int("sample_size", "抽样数", { min: 0 }), F.qty("accepted_qty", "合格数", { list: true }), F.qty("rejected_qty", "不合格数", { list: true }),
      F.enum("result", "判定", "pass:合格:success|fail:不合格:danger|partial:部分合格:warning|concession:让步接收:warning", { list: true, filter: true }), F.tags("defects", "缺陷"), F.user("inspector", "检验员", { list: true }),
    ],
    lifecycle: flow("pending", "pending:待检:info:e|in_progress:检验中:progress:e|pending_approval:让步审批:progress|completed:已判定:success:l|cancelled:已作废:muted:t", [
      step("start", "开始检验", ["pending"], "in_progress", { tone: "primary" }),
      step("record", "提交判定", ["in_progress"], "completed", { tone: "primary", effect: "qc.complete", guard: "accepted_qty + rejected_qty == qty && result != null && result != 'concession'", guardMsg: "合格数 + 不合格数需等于送检数，且让步接收需走审批" }),
      step("concession", "申请让步接收", ["in_progress"], "pending_approval", { workflow: "qc_concession", guard: "result == 'concession'", guardMsg: "判定需为让步接收" }),
      step("approve", "让步批准", ["pending_approval"], "completed", { internal: true, effect: "qc.complete" }),
      step("reject", "驳回", ["pending_approval"], "in_progress", { internal: true, reason: true }),
      step("cancel", "作废", ["pending"], "cancelled", { reason: true }),
    ]),
  }),
  entity({
    key: "mes.ncr", system: "mes", module: "mes", name: "不合格处理", icon: "ShieldAlert", path: "/mes/ncrs", scope: "company", owners: ["QA"],
    titleField: "code", codeField: "code", numbering: "NCR", features: ["MES-04", "ERP-06", "SVC-11"], seed: 0,
    fields: [F.code("code", "NCR 编号"), F.ref("inspection", "来源检验", "mes.inspection", { list: true }), F.ref("item", "物料", "mdm.item", { required: true, list: true }), F.text("lot", "批次"), F.qty("qty", "数量", { required: true, list: true }), F.text("defect", "缺陷描述", { required: true, list: true }), F.enum("disposition", "处置", "rework:返工|scrap:报废|return:退供应商|concession:让步|sort:挑选", { list: true, filter: true }), F.area("root_cause", "原因分析"), F.area("corrective_action", "纠正预防措施"), F.money("loss", "损失金额", { sensitive: "financial" })],
    lifecycle: documentLifecycle({ workflow: "generic_approval", complete: true }),
  }),
  entity({
    key: "mes.equipment_order", system: "mes", module: "mes", name: "设备维保工单", icon: "Wrench", path: "/mes/equipment-orders", scope: "company", owners: ["EQP"],
    titleField: "code", codeField: "code", numbering: "EMO", features: ["MES-05", "ERP-07"], seed: 0, views: ["table", "calendar"], dateField: "planned_date",
    fields: [F.code("code", "维保单号"), F.ref("equipment", "设备", "mdm.equipment", { required: true, list: true }), F.enum("type", "类型", "preventive:预防保养|corrective:故障维修|inspection:点检", { required: true, list: true, filter: true }), F.date("planned_date", "计划日期", { required: true, list: true }), F.area("fault", "故障描述", { requiredIf: "type == 'corrective'" }), F.num("downtime_hours", "停机时长（小时）", { min: 0 }), F.user("technician", "维修人", { list: true }), F.area("work_done", "处理记录")],
    lifecycle: flow("open", "open:待处理:info:e|in_progress:处理中:progress:e|completed:已完成:success:l|cancelled:已取消:muted:t", [step("start", "开始", ["open"], "in_progress", { tone: "primary", effect: "maintenance.start" }), step("complete", "完成", ["in_progress"], "completed", { tone: "primary", effect: "maintenance.complete", guard: "work_done != null", guardMsg: "请填写处理记录" }), step("cancel", "取消", ["open"], "cancelled", { reason: true })]),
  }),
  entity({
    key: "mes.datapoint", system: "mes", module: "mes", name: "采集数据", icon: "Activity", path: "/mes/datapoints", scope: "company", owners: ["PROD", "EQP"],
    titleField: "metric", features: ["MES-08", "MES-09"], seed: 0, attachments: false,
    fields: [F.ref("equipment", "设备", "mdm.equipment", { required: true, list: true }), F.enum("metric", "指标", "temperature:温度 ℃|pressure:压力 MPa|speed:转速 rpm|count:计数|power:功率 kW", { required: true, list: true, filter: true }), F.num("value", "数值", { required: true, list: true }), F.dt("at", "采集时间", { required: true, list: true }), F.enum("source", "来源", "plc:PLC 网关|scan:扫码|manual:人工", { list: true }), F.ref("work_order", "工单", "mes.work_order")],
  }),
];
