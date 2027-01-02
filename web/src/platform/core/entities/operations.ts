// Project delivery (initiation → planning → resources → execution → cost →
// acceptance → settlement) and after-sales service (request → ticket →
// diagnosis → appointment → repair → spare parts → settlement → feedback).
import { documentLifecycle, entity, F, flow, step } from "../meta.ts";

export const OPERATIONS = [
  entity({
    key: "pm.project", system: "pm", module: "pm", name: "项目", icon: "FolderKanban", path: "/pm/projects", master: true, scope: "department", owners: ["PMO"],
    titleField: "name", codeField: "code", numbering: "PRJ", features: ["PM-01", "PM-04", "PM-05", "PM-10"], seed: 0, views: ["table", "board", "gantt"], boardField: "state", dateField: "start_date",
    relations: [{ entity: "pm.task", field: "project", label: "任务" }, { entity: "pm.milestone", field: "project", label: "里程碑" }, { entity: "pm.allocation", field: "project", label: "资源" }, { entity: "pm.timesheet", field: "project", label: "工时" }, { entity: "pm.risk", field: "project", label: "风险" }, { entity: "fin.expense", field: "project", label: "费用" }],
    fields: [
      F.code("code", "项目编号"), F.text("name", "项目名称", { required: true, list: true }), F.enum("type", "项目类型", "delivery:客户交付|internal:内部改进|rd:研发", { required: true, list: true, filter: true }),
      F.ref("customer", "客户", "mdm.customer", { requiredIf: "type == 'delivery'" }), F.ref("contract", "合同", "crm.contract"), F.user("manager", "项目经理", { required: true, list: true }), F.user("sponsor", "发起人"),
      F.date("start_date", "开始", { required: true, list: true }), F.date("end_date", "结束", { required: true, list: true }), F.money("budget", "成本预算", { required: true, list: true }), F.money("revenue_plan", "收入计划"),
      F.money("cost_actual", "实际成本", { system: true, list: true }), F.money("committed", "已承诺成本", { system: true }), F.pct("cost_ratio", "预算消耗%", { formula: "IF(budget > 0, ROUND(cost_actual / budget * 100, 1), 0)", list: true }),
      F.pct("progress", "进度", { system: true, list: true }), F.enum("health", "健康度", "green:正常:success|amber:关注:warning|red:风险:danger", { system: true, list: true, filter: true }), F.money("invoiced", "已开票", { system: true }),
    ],
    lifecycle: flow("draft", "draft:立项草稿:muted:e|pending_approval:立项审批:progress|approved:已立项:info:e|in_progress:执行中:progress:e|suspended:暂停:warning|accepting:验收中:progress:l|accepted:已验收:success:l|settled:已结算:success:l|closed:已关闭:neutral:t|rejected:已驳回:danger:e|cancelled:已取消:muted:t", [
      step("submit", "提交立项", ["draft", "rejected"], "pending_approval", { workflow: "project_initiation", tone: "primary", guard: "end_date >= start_date", guardMsg: "结束日期不能早于开始日期" }),
      step("approve", "批准立项", ["pending_approval"], "approved", { internal: true }), step("reject", "驳回", ["pending_approval"], "rejected", { internal: true, reason: true }),
      step("start", "启动执行", ["approved"], "in_progress", { tone: "primary", effect: "project.start" }),
      step("suspend", "暂停", ["in_progress"], "suspended", { reason: true }), step("resume", "恢复", ["suspended"], "in_progress"),
      step("request_acceptance", "提请验收", ["in_progress"], "accepting", { tone: "primary", effect: "project.check_acceptance" }),
      step("accept", "验收通过", ["accepting"], "accepted", { workflow: "project_acceptance", tone: "primary" }),
      step("settle", "财务结算", ["accepted"], "settled", { sensitive: true, effect: "project.settle", tone: "primary", confirm: "将按合同未开票金额生成应收发票草稿，并归集项目成本凭证。" }),
      step("close", "关闭", ["settled"], "closed"), step("cancel", "取消", ["draft", "approved", "suspended"], "cancelled", { reason: true, tone: "danger" }),
    ]),
  }),
  entity({
    key: "pm.task", system: "pm", module: "pm", name: "项目任务", icon: "ListTodo", path: "/pm/tasks", scope: "department", owners: ["PMO"],
    titleField: "name", features: ["PM-02", "PM-03", "PM-08", "PM-11"], seed: 0, views: ["table", "board", "gantt"], boardField: "state", dateField: "start",
    fields: [F.ref("project", "项目", "pm.project", { required: true, list: true, filter: true }), F.text("wbs", "WBS", { required: true, list: true, pattern: "^\\d+(\\.\\d+)*$", patternMsg: "如 1.2.3" }), F.text("name", "任务", { required: true, list: true }), F.user("assignee", "负责人", { list: true }), F.date("start", "开始", { required: true, list: true }), F.date("end", "结束", { required: true, list: true }), F.int("duration", "工期（天）", { formula: "DATEDIFF(end, start) + 1" }), F.text("predecessors", "前置任务（WBS，逗号分隔）"), F.pct("progress", "完成%", { list: true }), F.num("estimate_hours", "预估工时", { min: 0 }), F.num("actual_hours", "实际工时", { system: true, list: true }), F.ref("milestone", "里程碑", "pm.milestone")],
    lifecycle: flow("todo", "todo:待开始:muted:e|in_progress:进行中:progress:e|blocked:受阻:danger:e|done:已完成:success:l|cancelled:已取消:muted:t", [step("start", "开始", ["todo", "blocked"], "in_progress", { tone: "primary", effect: "task.start" }), step("block", "标记受阻", ["in_progress"], "blocked", { reason: true }), step("complete", "完成", ["in_progress"], "done", { tone: "primary", effect: "task.complete" }), step("reopen", "重新打开", ["done"], "in_progress", { reason: true }), step("cancel", "取消", ["todo", "blocked"], "cancelled", { reason: true })]),
  }),
  entity({
    key: "pm.milestone", system: "pm", module: "pm", name: "里程碑", icon: "Flag", path: "/pm/milestones", scope: "department", owners: ["PMO"],
    titleField: "name", features: ["PM-09", "PM-01"], seed: 0, views: ["table", "calendar"], dateField: "due",
    fields: [F.ref("project", "项目", "pm.project", { required: true, list: true }), F.text("name", "里程碑", { required: true, list: true }), F.date("due", "计划日期", { required: true, list: true }), F.pct("billing_pct", "开票比例%", { list: true }), F.area("criteria", "验收标准", { required: true }), F.date("accepted_at", "验收日期", { system: true, list: true })],
    lifecycle: flow("planned", "planned:计划:info:e|reached:已达成:progress|accepted:客户已验收:success:l|invoiced:已开票:success:t", [step("reach", "达成", ["planned"], "reached", { tone: "primary" }), step("accept", "客户验收", ["reached"], "accepted", { effect: "milestone.accept" }), step("invoice", "开票", ["accepted"], "invoiced", { effect: "milestone.invoice", sensitive: true })]),
  }),
  entity({
    key: "pm.allocation", system: "pm", module: "pm", name: "资源分配", icon: "Users", path: "/pm/allocations", scope: "department", owners: ["PMO"],
    titleField: "role", features: ["PM-04", "SCH-03"], seed: 0,
    fields: [F.ref("project", "项目", "pm.project", { required: true, list: true }), F.user("user", "成员", { required: true, list: true }), F.text("role", "角色", { required: true, list: true }), F.date("start", "开始", { required: true, list: true }), F.date("end", "结束", { required: true, list: true }), F.pct("allocation", "投入比例%", { required: true, min: 1, list: true }), F.money("cost_rate", "小时成本", { sensitive: "financial" })],
  }),
  entity({
    key: "pm.timesheet", system: "pm", module: "pm", name: "工时填报", icon: "Timer", path: "/pm/timesheets", scope: "department", owners: ["PMO"],
    titleField: "date", features: ["PM-03", "PM-05", "SCH-07"], seed: 0,
    fields: [F.user("user", "填报人", { required: true, list: true, defaultExpr: "$user.id" }), F.ref("project", "项目", "pm.project", { required: true, list: true }), F.ref("task", "任务", "pm.task", { list: true }), F.date("date", "日期", { required: true, list: true }), F.num("hours", "工时", { required: true, min: 0.5, max: 24, list: true }), F.bool("billable", "可计费", { default: true }), F.text("note", "工作内容")],
    lifecycle: documentLifecycle({ workflow: "timesheet", approveEffect: "timesheet.approve" }),
  }),
  entity({
    key: "pm.risk", system: "pm", module: "pm", name: "项目风险", icon: "AlertTriangle", path: "/pm/risks", scope: "department", owners: ["PMO"],
    titleField: "title", features: ["PM-06"], seed: 0,
    fields: [F.ref("project", "项目", "pm.project", { required: true, list: true }), F.text("title", "风险", { required: true, list: true }), F.int("probability", "可能性 1-5", { min: 1, max: 5, required: true }), F.int("impact", "影响 1-5", { min: 1, max: 5, required: true }), F.int("score", "风险值", { formula: "probability * impact", list: true }), F.user("owner", "责任人", { list: true }), F.area("mitigation", "应对措施", { requiredIf: "probability * impact >= 12" })],
    lifecycle: flow("open", "open:识别:warning:e|mitigating:应对中:progress:e|closed:已关闭:success:t", [step("mitigate", "开始应对", ["open"], "mitigating"), step("close", "关闭", ["open", "mitigating"], "closed", { reason: true })]),
  }),
  entity({
    key: "svc.ticket", system: "svc", module: "svc", name: "服务工单", icon: "LifeBuoy", path: "/svc/tickets", scope: "company", owners: ["SVC"],
    titleField: "subject", codeField: "code", numbering: "SVC", features: ["SVC-01", "SVC-05", "MO-09", "IO-07"], seed: 0, views: ["table", "board", "map"], boardField: "state",
    relations: [{ entity: "svc.appointment", field: "ticket", label: "预约" }, { entity: "svc.repair", field: "ticket", label: "维修单" }, { entity: "svc.review", field: "ticket", label: "评价" }, { entity: "svc.remote", field: "ticket", label: "远程协助" }],
    fields: [
      F.code("code", "工单号"), F.text("subject", "问题摘要", { required: true, list: true }), F.ref("customer", "客户", "mdm.customer", { required: true, list: true }), F.text("contact", "联系人"), F.phone("phone", "联系电话"),
      F.ref("item", "产品", "mdm.item", { required: true }), F.text("serial", "序列号/批次", { help: "用于保修与追溯判断" }), F.enum("channel", "受理渠道", "phone:电话|web:官网|wechat:微信|email:邮件|mobile:移动端", { list: true, filter: true }),
      F.enum("category", "类别", "fault:故障报修|install:安装调试|consult:技术咨询|complaint:投诉", { required: true, list: true, filter: true }), F.enum("priority", "优先级", "P1:P1 紧急:danger|P2:P2 高:warning|P3:P3 中:info|P4:P4 低:neutral", { required: true, list: true, filter: true, default: "P3" }),
      F.dt("sla_due", "SLA 截止", { system: true, list: true }), F.area("description", "问题描述", { required: true }), F.area("diagnosis", "诊断结论"), F.ref("fault", "故障代码", "svc.fault"),
      F.enum("warranty", "保修判定", "in:保内:success|out:保外:warning|unknown:待核实:neutral", { system: true, list: true }), F.user("engineer", "服务工程师", { list: true }), F.text("address", "服务地址"), F.geo("geo", "位置"),
      F.money("charge", "应收费用", { system: true }), F.rating("rating", "客户评分", { system: true, list: true }),
    ],
    lifecycle: flow("new", "new:新建:info:e|triaged:已分派:info:e|diagnosing:诊断中:progress:e|scheduled:已预约:progress:e|in_repair:维修中:progress:e|resolved:已解决:success|settled:已结算:success:l|closed:已关闭:neutral:t|cancelled:已取消:muted:t", [
      step("triage", "分派", ["new"], "triaged", { tone: "primary", effect: "ticket.triage", guard: "engineer != null", guardMsg: "请先指定服务工程师" }),
      step("diagnose", "开始诊断（保修核验）", ["triaged"], "diagnosing", { effect: "ticket.diagnose" }),
      step("schedule", "预约上门", ["diagnosing"], "scheduled", { effect: "ticket.schedule", guard: "diagnosis != null", guardMsg: "请先填写诊断结论" }),
      step("remote_fix", "远程解决", ["diagnosing"], "resolved", { guard: "diagnosis != null", guardMsg: "请先填写诊断结论" }),
      step("start_repair", "开始维修", ["scheduled"], "in_repair", { tone: "primary", effect: "ticket.start_repair" }),
      step("resolve", "维修完成", ["in_repair"], "resolved", { tone: "primary", effect: "ticket.resolve" }),
      step("settle", "服务结算", ["resolved"], "settled", { tone: "primary", effect: "ticket.settle", sensitive: true }),
      step("close", "关闭（需客户评价或超时）", ["settled"], "closed", { effect: "ticket.close" }),
      step("reopen", "重新打开", ["resolved", "settled"], "diagnosing", { reason: true }),
      step("cancel", "取消", ["new", "triaged", "diagnosing"], "cancelled", { reason: true }),
    ]),
  }),
  entity({
    key: "svc.appointment", system: "svc", module: "svc", name: "上门预约", icon: "CalendarClock", path: "/svc/appointments", scope: "company", owners: ["SVC"],
    titleField: "address", features: ["SVC-08", "MO-03"], seed: 0, views: ["table", "calendar", "map"], dateField: "start",
    fields: [F.ref("ticket", "工单", "svc.ticket", { required: true, list: true }), F.user("engineer", "工程师", { required: true, list: true }), F.dt("start", "开始", { required: true, list: true }), F.dt("end", "结束", { required: true, list: true }), F.text("address", "地址", { list: true }), F.geo("geo", "位置")],
    lifecycle: flow("scheduled", "scheduled:已预约:info:e|confirmed:客户已确认:progress|done:已上门:success:l|missed:未上门:danger|cancelled:已取消:muted:t", [step("confirm", "客户确认", ["scheduled"], "confirmed"), step("check_in", "到场签到", ["scheduled", "confirmed"], "done", { tone: "primary" }), step("miss", "爽约", ["scheduled", "confirmed"], "missed", { reason: true }), step("cancel", "取消", ["scheduled", "confirmed"], "cancelled", { reason: true })]),
  }),
  entity({
    key: "svc.repair", system: "svc", module: "svc", name: "维修单", icon: "Wrench", path: "/svc/repairs", scope: "company", owners: ["SVC"],
    titleField: "code", codeField: "code", numbering: "REP", features: ["SVC-02", "SVC-03"], seed: 0,
    lines: { key: "lines", label: "备件", min: 0, fields: [F.ref("item", "备件", "mdm.item", { required: true }), F.qty("qty", "数量", { required: true, min: 0.0001 }), F.money("price", "单价"), F.bool("warranty", "保内免费")] },
    fields: [F.code("code", "维修单号"), F.ref("ticket", "工单", "svc.ticket", { required: true, list: true }), F.user("engineer", "工程师", { list: true }), F.ref("warehouse", "备件仓库", "mdm.warehouse", { required: true }), F.num("labor_hours", "工时", { min: 0 }), F.money("labor_fee", "工时费"), F.area("work_done", "维修内容"), F.money("parts_charge", "备件收费", { formula: "SUMPRODUCT(lines.qty, lines.price)", list: true }), F.bool("parts_issued", "备件已出库", { system: true, list: true })],
    lifecycle: flow("draft", "draft:草稿:muted:e|parts_issued:备件已领用:info:e|completed:已完工:success:l|cancelled:已作废:muted:t", [step("issue_parts", "领用备件（扣库存）", ["draft"], "parts_issued", { tone: "primary", effect: "repair.issue_parts", sensitive: true }), step("complete", "完工", ["draft", "parts_issued"], "completed", { tone: "primary", guard: "work_done != null", guardMsg: "请填写维修内容" }), step("cancel", "作废", ["draft"], "cancelled", { reason: true })]),
  }),
  entity({
    key: "svc.review", system: "svc", module: "svc", name: "服务评价", icon: "Star", path: "/svc/reviews", scope: "company", owners: ["SVC"],
    titleField: "comment", features: ["SVC-04"], seed: 0,
    fields: [F.ref("ticket", "工单", "svc.ticket", { required: true, list: true }), F.rating("rating", "评分", { required: true, list: true }), F.tags("tags", "标签"), F.area("comment", "评价内容"), F.user("engineer", "工程师", { system: true, list: true })],
  }),
  entity({
    key: "svc.kb", system: "svc", module: "svc", name: "知识库", icon: "Library", path: "/svc/kb", scope: "company", owners: ["SVC"],
    titleField: "title", features: ["SVC-06", "IO-07", "IO-08"], seed: 6, views: ["table", "cards"],
    fields: [F.text("title", "标题", { required: true, list: true }), F.enum("category", "分类", "fault:故障处理|install:安装|maintain:保养|faq:常见问题", { list: true, filter: true }), F.ref("fault", "故障代码", "svc.fault"), F.area("symptoms", "现象", { required: true }), F.area("solution", "解决方法", { required: true }), F.tags("tags", "标签"), F.int("views", "浏览", { system: true, list: true }), F.int("helpful", "有用", { system: true, list: true })],
    lifecycle: documentLifecycle({ workflow: "generic_approval", extraStates: { archived: { label: "已归档", tone: "muted", terminal: true } }, extra: [step("archive", "归档", ["approved"], "archived")] }),
  }),
  entity({
    key: "svc.inspection", system: "svc", module: "svc", name: "巡检", icon: "ClipboardCheck", path: "/svc/inspections", scope: "company", owners: ["SVC", "EQP"],
    titleField: "site", features: ["SVC-09"], seed: 0, views: ["table", "calendar", "map"], dateField: "planned_date",
    fields: [F.text("site", "巡检点位", { required: true, list: true }), F.ref("customer", "客户", "mdm.customer"), F.ref("equipment", "设备", "mdm.equipment"), F.date("planned_date", "计划日期", { required: true, list: true }), F.user("inspector", "巡检人", { list: true }), F.json("checklist", "检查项"), F.enum("result", "结论", "ok:正常:success|issue:发现问题:warning|critical:严重:danger", { list: true }), F.geo("geo", "签到位置")],
    lifecycle: flow("planned", "planned:计划:info:e|in_progress:巡检中:progress:e|completed:已完成:success:l|missed:漏检:danger", [step("start", "开始巡检（定位签到）", ["planned"], "in_progress", { tone: "primary" }), step("complete", "提交结果", ["in_progress"], "completed", { tone: "primary", effect: "inspection.complete", guard: "result != null", guardMsg: "请填写结论" }), step("miss", "标记漏检", ["planned"], "missed", { reason: true })]),
  }),
  entity({
    key: "svc.warranty", system: "svc", module: "svc", name: "保修档案", icon: "BadgeCheck", path: "/svc/warranties", scope: "company", owners: ["SVC"],
    titleField: "serial", features: ["SVC-10"], seed: 0,
    fields: [F.text("serial", "序列号/批次", { required: true, unique: true, list: true }), F.ref("item", "产品", "mdm.item", { required: true, list: true }), F.ref("customer", "客户", "mdm.customer", { list: true }), F.ref("delivery", "发货单", "erp.delivery"), F.date("start", "保修开始", { required: true, list: true }), F.date("end", "保修结束", { required: true, list: true }), F.text("terms", "保修条款")],
    lifecycle: flow("active", "active:保修中:success|expired:已过保:muted|void:已失效:danger:t", [step("expire", "过保", ["active"], "expired", { internal: true }), step("void", "作废", ["active"], "void", { reason: true, sensitive: true })]),
  }),
  entity({
    key: "svc.remote", system: "svc", module: "svc", name: "远程协助", icon: "MonitorSmartphone", path: "/svc/remote-sessions", scope: "company", owners: ["SVC"],
    titleField: "channel", features: ["SVC-07"], seed: 0,
    fields: [F.ref("ticket", "工单", "svc.ticket", { required: true, list: true }), F.user("engineer", "工程师", { list: true }), F.enum("channel", "方式", "video:视频|screen:屏幕共享|ar:AR 标注", { required: true, list: true }), F.bool("consent", "客户已同意录制与共享", { required: true }), F.dt("started_at", "开始", { list: true }), F.int("minutes", "时长（分钟）", { list: true }), F.area("notes", "记录")],
    lifecycle: flow("requested", "requested:待接入:info:e|live:进行中:progress|ended:已结束:success:t", [step("start", "开始会话", ["requested"], "live", { tone: "primary", guard: "consent == true", guardMsg: "需要客户同意后才能开始" }), step("end", "结束", ["live"], "ended")]),
  }),
  entity({
    key: "svc.fault", system: "svc", module: "svc", name: "故障代码", icon: "Bug", path: "/svc/faults", master: true, scope: "company", owners: ["SVC", "QA"],
    titleField: "name", codeField: "code", features: ["SVC-11", "SVC-05"], seed: 8,
    fields: [F.text("code", "代码", { required: true, unique: true, list: true }), F.text("name", "故障名称", { required: true, list: true }), F.enum("category", "类别", "electrical:电气|mechanical:机械|software:软件|usage:使用不当", { list: true, filter: true }), F.area("root_cause", "常见原因"), F.int("occurrences", "发生次数", { system: true, list: true }), F.num("avg_hours", "平均修复工时", { system: true, list: true })],
  }),
];
