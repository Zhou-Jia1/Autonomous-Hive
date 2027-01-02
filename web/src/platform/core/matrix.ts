// Traceable feature matrix for all 243 requested features. Links point to
// entity keys or page keys; everything else (pages, permissions, APIs, roles,
// rules) is derived so the matrix cannot drift from the implementation.
import { ROLES } from "./roles.ts";
import { matches } from "./access.ts";
import { ENTITIES, maybeEntity } from "./registry.ts";

export type Fe = "complete" | "generic" | "partial" | "none";
export interface FeatureSeed { id: string; zh: string; en: string; links: string[]; fe?: Fe; ext?: string; decision?: string; note?: string; live?: boolean }
export interface Category { code: string; zh: string; en: string; system: string; features: FeatureSeed[] }

const f = (id: string, zh: string, en: string, links: string[], o: Partial<FeatureSeed> = {}): FeatureSeed => ({ id, zh, en, links, ...o });

export const CATEGORIES: Category[] = [
  { code: "XD", zh: "多终端适配", en: "Cross-Device Support", system: "device", features: [
    f("XD-01", "响应式设计", "Responsive design", ["page:device.center"], { note: "三档断点（≥1280 桌面、768–1279 平板、<768 手机），表格在手机端转卡片" }),
    f("XD-02", "移动端适配", "Mobile adaptation", ["page:mobile.app", "page:device.center"], { note: "移动底部导航、移动工作台、触控尺寸" }),
    f("XD-03", "小程序适配", "Mini-program support", ["page:device.center"], { fe: "partial", ext: "微信/钉钉小程序账号、审核发布与原生组件开发", note: "仅提供小程序尺寸预览与接口契约；未交付小程序包" }),
    f("XD-04", "APP开发", "App development", ["page:device.center"], { fe: "partial", ext: "原生/跨端 APP 工程、签名证书与商店发布", note: "PWA 清单可安装；未交付原生 APP" }),
    f("XD-05", "平板适配", "Tablet support", ["page:device.center"]),
    f("XD-06", "多屏互动", "Multi-screen interaction", ["page:device.center", "page:ext.screen"], { note: "同浏览器多窗口通过 BroadcastChannel 同步；跨设备投屏需后端 WebSocket" }),
    f("XD-07", "离线功能", "Offline capabilities", ["page:device.center"], { fe: "partial", note: "离线待同步队列（幂等键重放、冲突识别、切换身份清除）；Service Worker 缓存未实现" }),
    f("XD-08", "消息推送", "Push notifications", ["page:core.notify", "page:device.center"], { ext: "系统级推送需厂商推送/APNs/FCM 与设备令牌", note: "站内通知去重合并；浏览器 Notification API 演示" }),
    f("XD-09", "扫码功能", "QR/barcode scanning", ["page:device.center", "erp.receipt", "mes.report"], { ext: "浏览器 BarcodeDetector 支持有限（安卓/ChromeOS）；PDA 扫码枪按键盘输入", note: "条码生成（Code128）+ 摄像头识别（支持时）+ 手工输入兜底" }),
    f("XD-10", "地图定位", "Maps and geolocation", ["page:device.center", "hr.attendance", "svc.appointment"], { ext: "地图底图服务（高德/百度 Key 由后端代理）", note: "Geolocation 定位与距离校验；坐标示意图" }),
  ] },
  { code: "CG", zh: "代码生成器", en: "Code Generator", system: "lowcode", features: [
    f("CG-01", "表单生成", "Form generation", ["page:studio.codegen", "page:studio.forms"]), f("CG-02", "列表生成", "List generation", ["page:studio.codegen"]), f("CG-03", "增删改查", "CRUD operations", ["page:studio.codegen"]),
    f("CG-04", "代码预览", "Code previews", ["page:studio.codegen"]), f("CG-05", "模板定制", "Customizable templates", ["page:studio.codegen"]), f("CG-06", "关联配置", "Relationship configuration", ["page:studio.codegen"]),
    f("CG-07", "批量生成", "Batch generation", ["page:studio.codegen"]), f("CG-08", "文档生成", "Documentation generation", ["page:studio.codegen", "page:delivery.contract"]), f("CG-09", "接口生成", "API generation", ["page:delivery.contract", "page:studio.codegen"]),
    f("CG-10", "前后端分离", "Separate frontend/backend architectures", ["page:studio.codegen"], { note: "生成 React 前端与 FastAPI 后端骨架（预览/下载），需开发者合入工程并评审" }),
  ] },
  { code: "AC", zh: "权限管控", en: "Access Control", system: "iam", features: [
    f("AC-01", "角色权限", "Role-based permissions", ["page:iam.roles"]), f("AC-02", "数据权限", "Data-level permissions", ["page:iam.data"]), f("AC-03", "字段权限", "Field-level permissions", ["page:iam.data"]),
    f("AC-04", "按钮权限", "Button-level permissions", ["page:iam.effective"], { note: "按钮可用性由服务端返回的 _actions 计算，含阻断原因" }), f("AC-05", "接口权限", "API permissions", ["page:iam.effective", "page:delivery.contract"]),
    f("AC-06", "部门权限", "Department-level permissions", ["page:org.systems"]), f("AC-07", "多维权限", "Multidimensional access policies", ["page:iam.policies"]), f("AC-08", "动态权限", "Dynamic permissions", ["page:iam.policies", "page:iam.effective"]),
    f("AC-09", "权限继承", "Permission inheritance", ["page:iam.roles"]), f("AC-10", "权限委托", "Permission delegation", ["page:iam.delegation"]),
  ] },
  { code: "PT", zh: "打印模板设计器", en: "Print Template Designer", system: "lowcode", features: [
    f("PT-01", "模板设计", "Template design", ["page:studio.print"]), f("PT-02", "数据绑定", "Data binding", ["page:studio.print"]), f("PT-03", "打印预览", "Print previews", ["page:studio.print"]),
    f("PT-04", "批量打印", "Batch printing", ["page:studio.print"], { note: "列表批量选择后批量打印（浏览器打印）；服务端 PDF 生成为后端契约" }), f("PT-05", "水印设置", "Watermark settings", ["page:studio.print"]), f("PT-06", "纸张设置", "Paper settings", ["page:studio.print"]),
    f("PT-07", "字体配置", "Font configuration", ["page:studio.print"]), f("PT-08", "条码打印", "Barcode printing", ["page:studio.print"]), f("PT-09", "图片打印", "Image printing", ["page:studio.print"]),
    f("PT-10", "套打功能", "Precise printing onto preprinted forms", ["page:studio.print"], { ext: "需按实际预印纸张校准偏移（毫米级），打印机驱动差异需现场测试" }),
  ] },
  { code: "NR", zh: "编码设计器", en: "Identifier & Numbering Rule Designer", system: "lowcode", features: [
    f("NR-01", "编码规则", "Numbering rules", ["page:studio.numbering"]), f("NR-02", "序列管理", "Sequence management", ["page:studio.numbering"]), f("NR-03", "前缀配置", "Prefix configuration", ["page:studio.numbering"]),
    f("NR-04", "日期格式", "Date formats", ["page:studio.numbering"]), f("NR-05", "流水号", "Sequential numbers", ["page:studio.numbering"]), f("NR-06", "随机码", "Random codes", ["page:studio.numbering"]),
    f("NR-07", "自定义函数", "Custom functions", ["page:studio.numbering"], { note: "受控表达式与校验位（mod10/mod11），不执行任意脚本" }), f("NR-08", "编码预览", "Code previews", ["page:studio.numbering"]), f("NR-09", "批量生成", "Batch generation", ["page:studio.numbering"]), f("NR-10", "规则校验", "Rule validation", ["page:studio.numbering"]),
  ] },
  { code: "WF", zh: "工作流设计器", en: "Workflow Designer", system: "lowcode", features: [
    f("WF-01", "流程设计", "Process design", ["page:studio.workflow"]), f("WF-02", "节点配置", "Node configuration", ["page:studio.workflow"]), f("WF-03", "条件分支", "Conditional branches", ["page:studio.workflow"]),
    f("WF-04", "并行网关", "Parallel gateways", ["page:studio.workflow"]), f("WF-05", "子流程", "Subprocesses", ["page:studio.workflow"]), f("WF-06", "表单关联", "Form associations", ["page:studio.workflow"]),
    f("WF-07", "权限控制", "Access control", ["page:studio.workflow"]), f("WF-08", "催办提醒", "Follow-up reminders", ["page:core.instances", "core.job"]), f("WF-09", "流程监控", "Process monitoring", ["page:core.instances"]),
    f("WF-10", "历史查看", "History viewing", ["page:core.instances"]), f("WF-11", "流程分析", "Process analytics", ["page:core.instances"]),
  ] },
  { code: "LD", zh: "布局设计器", en: "Layout Designer", system: "lowcode", features: [
    f("LD-01", "拖拽布局", "Drag-and-drop layouts", ["page:studio.layout"]), f("LD-02", "栅格系统", "Grid system", ["page:studio.layout"]), f("LD-03", "组件库", "Component library", ["page:studio.layout", "page:studio.hub"]),
    f("LD-04", "样式配置", "Style configuration", ["page:studio.layout"]), f("LD-05", "响应式设计", "Responsive design", ["page:studio.layout"]), f("LD-06", "主题定制", "Theme customization", ["page:studio.layout"]),
    f("LD-07", "模板管理", "Template management", ["page:studio.layout"]), f("LD-08", "页面预览", "Page previews", ["page:studio.layout"]), f("LD-09", "代码生成", "Code generation", ["page:studio.layout", "page:studio.codegen"]), f("LD-10", "组件嵌套", "Nested components", ["page:studio.layout"]),
  ] },
  { code: "DA", zh: "动态属性", en: "Dynamic Attributes", system: "lowcode", features: [
    f("DA-01", "自定义字段", "Custom fields", ["page:studio.forms"]), f("DA-02", "数据类型", "Data types", ["page:studio.forms"]), f("DA-03", "校验规则", "Validation rules", ["page:studio.forms"]),
    f("DA-04", "联动规则", "Field dependencies", ["page:studio.forms"]), f("DA-05", "计算公式", "Calculation formulas", ["page:studio.forms"]), f("DA-06", "默认值", "Default values", ["page:studio.forms"]),
    f("DA-07", "显示控制", "Visibility rules", ["page:studio.forms"]), f("DA-08", "权限控制", "Access control", ["page:studio.forms", "page:iam.data"]), f("DA-09", "数据源配置", "Data source configuration", ["page:studio.forms"], { fe: "partial", note: "枚举/字典与引用对象；外部 API 数据源为后端契约" }), f("DA-10", "历史记录", "Change history", ["page:studio.forms"]),
  ] },
  { code: "LC", zh: "低代码平台", en: "Low-Code Platform", system: "lowcode", features: [
    f("LC-01", "可视化设计", "Visual design", ["page:studio.hub"]), f("LC-02", "拖拽开发", "Drag-and-drop development", ["page:studio.layout", "page:studio.hub"]), f("LC-03", "表单设计", "Form design", ["page:studio.forms"]),
    f("LC-04", "布局设计", "Layout design", ["page:studio.layout"]), f("LC-05", "工作流设计", "Workflow design", ["page:studio.workflow"]), f("LC-06", "打印模板", "Print templates", ["page:studio.print"]),
    f("LC-07", "动态属性", "Dynamic attributes", ["page:studio.forms"]), f("LC-08", "编码规则", "Numbering rules", ["page:studio.numbering"]), f("LC-09", "多终端适配", "Cross-device support", ["page:device.center"]),
    f("LC-10", "在线预览", "Live previews", ["page:studio.layout", "page:studio.forms"]), f("LC-11", "一键发布", "One-click publishing", ["page:studio.hub"]),
  ] },
  { code: "MES", zh: "MES系统", en: "Manufacturing Execution System", system: "mes", features: [
    f("MES-01", "生产计划", "Production planning", ["mes.plan"]), f("MES-02", "工单管理", "Work order management", ["mes.work_order"]), f("MES-03", "物料管理", "Material management", ["mes.issue", "mdm.item"]),
    f("MES-04", "质量管理", "Quality management", ["mes.inspection", "mes.ncr"]), f("MES-05", "设备管理", "Equipment management", ["mdm.equipment", "mes.equipment_order"]), f("MES-06", "工艺管理", "Process management", ["erp.routing", "erp.bom"]),
    f("MES-07", "生产追溯", "Production traceability", ["page:mes.trace"]), f("MES-08", "数据采集", "Data collection", ["mes.datapoint", "mes.report"], { ext: "PLC/设备网关与现场网络（OPC UA/Modbus）" }), f("MES-09", "生产监控", "Production monitoring", ["page:mes.monitor"]),
    f("MES-10", "产能分析", "Capacity analysis", ["page:mes.monitor"], { fe: "partial", note: "按工艺标准工时与额定产能的负荷估算；有限产能排程未实现" }), f("MES-11", "良品率统计", "Production yield statistics", ["page:mes.monitor"]),
  ] },
  { code: "SCH", zh: "排班管理", en: "Shift Scheduling", system: "sched", features: [
    f("SCH-01", "智能排班", "Intelligent scheduling", ["page:sched.roster"], { note: "确定性约束启发式（非学习模型），可解释、可复现" }), f("SCH-02", "班次管理", "Shift management", ["sched.shift"]), f("SCH-03", "人员排班", "Employee scheduling", ["page:sched.roster", "sched.roster"]),
    f("SCH-04", "节假日管理", "Holiday management", ["sched.holiday"]), f("SCH-05", "换班管理", "Shift swaps", ["sched.swap"]), f("SCH-06", "考勤统计", "Attendance statistics", ["page:sched.stats"]),
    f("SCH-07", "工时统计", "Working-hour statistics", ["page:sched.stats", "pm.timesheet"]), f("SCH-08", "排班冲突检测", "Scheduling conflict detection", ["page:sched.roster"]), f("SCH-09", "自动排班", "Automatic scheduling", ["page:sched.roster"]), f("SCH-10", "排班模板", "Scheduling templates", ["sched.template"]),
  ] },
  { code: "IO", zh: "智能办公", en: "Intelligent Office", system: "office", features: [
    f("IO-01", "智能审批", "Intelligent approvals", ["page:office.hub", "page:studio.workflow"], { note: "AI 节点只给风险建议，审批由人完成" }), f("IO-02", "智能填单", "Form completion", ["page:office.hub"], { note: "模拟规则抽取，结果为草稿需核对" }), f("IO-03", "智能提醒", "Reminders", ["page:office.hub", "core.job"]),
    f("IO-04", "智能分析", "Analytics", ["page:office.hub", "page:ai.chat"]), f("IO-05", "智能预警", "Early warnings", ["page:office.hub"]), f("IO-06", "智能推荐", "Recommendations", ["page:office.hub"], { note: "规则/统计推荐（共现、跟进间隔），非学习模型" }),
    f("IO-07", "智能客服", "Customer support", ["page:office.hub", "page:ai.chat"]), f("IO-08", "智能检索", "Search", ["page:kb.debug"]), f("IO-09", "智能报表", "Reports", ["page:office.hub"], { fe: "partial", note: "预置分析与报表设计；自然语言生成报表依赖真实模型" }), f("IO-10", "智能助手", "AI assistant", ["page:ai.chat"]),
  ] },
  { code: "MO", zh: "移动办公", en: "Mobile Office", system: "mobile", features: [
    f("MO-01", "移动审批", "Mobile approvals", ["page:mobile.app"]), f("MO-02", "移动签到", "Check-ins", ["page:mobile.app", "hr.attendance"]), f("MO-03", "移动日程", "Calendars", ["page:mobile.app", "oa.event"]),
    f("MO-04", "移动通讯录", "Employee directories", ["page:mobile.app"]), f("MO-05", "移动工作台", "Workspaces", ["page:mobile.app"]), f("MO-06", "移动报表", "Reports", ["page:mobile.app"]),
    f("MO-07", "移动门户", "Portals", ["page:mobile.app", "oa.notice"]), f("MO-08", "移动考勤", "Attendance tracking", ["page:mobile.app", "hr.attendance"]), f("MO-09", "移动办公", "Office operations", ["page:mobile.app"]),
    f("MO-10", "移动CRM", "CRM", ["page:mobile.app", "crm.followup"]), f("MO-11", "移动库存", "Inventory management", ["page:mobile.app", "page:erp.stock"]),
  ] },
  { code: "EC", zh: "商城系统", en: "E-Commerce", system: "shop", features: [
    f("EC-01", "商品管理", "Product management", ["shop.listing"]), f("EC-02", "订单管理", "Order management", ["shop.order", "shop.refund"]), f("EC-03", "会员管理", "Membership management", ["shop.member"]),
    f("EC-04", "营销活动", "Marketing campaigns", ["shop.campaign"]), f("EC-05", "购物车", "Shopping carts", ["page:shop.storefront"]), f("EC-06", "支付管理", "Payment management", ["shop.payment", "page:shop.storefront"], { ext: "微信支付/支付宝商户号与证书" , note: "沙箱支付：签名回调、按交易号去重、金额核对" }),
    f("EC-07", "物流配送", "Shipping and delivery", ["shop.shipment"], { ext: "物流服务商轨迹接口" }), f("EC-08", "评价管理", "Review management", ["shop.review"]), f("EC-09", "积分商城", "Points redemption store", ["shop.points_item", "page:shop.storefront"]),
    f("EC-10", "优惠券", "Coupons", ["shop.coupon", "page:shop.storefront"]), f("EC-11", "分销管理", "Distributor/affiliate management", ["shop.distributor"]),
  ] },
  { code: "HR", zh: "人力资源", en: "Human Resources", system: "hr", features: [
    f("HR-01", "人事档案", "Employee records", ["hr.employee", "hr.onboarding"]), f("HR-02", "招聘管理", "Recruitment", ["hr.candidate"]), f("HR-03", "培训管理", "Training", ["hr.training"]),
    f("HR-04", "绩效考核", "Performance reviews", ["hr.review"]), f("HR-05", "薪资管理", "Payroll", ["hr.payroll_run"], { decision: "个税累计预扣与专项附加扣除口径、薪资结构需 HR/财务确认" }), f("HR-06", "社保管理", "Social insurance", ["hr.insurance"], { decision: "各城市缴费基数与比例需按当年政策维护" }),
    f("HR-07", "考勤管理", "Attendance", ["hr.attendance", "hr.leave"]), f("HR-08", "员工关系", "Employee relations", ["hr.relation"]), f("HR-09", "职位管理", "Position management", ["hr.job", "hr.transfer"]),
    f("HR-10", "人才梯队", "Succession planning", ["hr.succession"]), f("HR-11", "离职管理", "Employee offboarding", ["hr.offboarding"]),
  ] },
  { code: "PM", zh: "项目管理", en: "Project Management", system: "pm", features: [
    f("PM-01", "项目立项", "Project initiation", ["pm.project"]), f("PM-02", "任务分配", "Task assignment", ["pm.task"]), f("PM-03", "进度管理", "Progress tracking", ["pm.task", "page:pm.gantt"]),
    f("PM-04", "资源管理", "Resource management", ["pm.allocation"]), f("PM-05", "成本控制", "Cost control", ["pm.project", "pm.timesheet", "fin.expense"]), f("PM-06", "风险管理", "Risk management", ["pm.risk"]),
    f("PM-07", "文档管理", "Document management", ["page:pm.report"], { fe: "partial", note: "项目附件（版本、密级）与在线文档；文档模板库未实现" }), f("PM-08", "团队协作", "Team collaboration", ["page:pm.report", "page:ext.im"]), f("PM-09", "里程碑", "Milestones", ["pm.milestone"]),
    f("PM-10", "项目报表", "Project reports", ["page:pm.report"]), f("PM-11", "甘特图", "Gantt charts", ["page:pm.gantt"]),
  ] },
  { code: "FIN", zh: "财务管理", en: "Financial Management", system: "fin", features: [
    f("FIN-01", "凭证管理", "Accounting vouchers", ["fin.voucher"]), f("FIN-02", "账簿管理", "Ledgers", ["page:fin.ledger", "fin.account", "fin.period"]), f("FIN-03", "报表管理", "Financial statements", ["page:fin.ledger"], { decision: "报表格式需按适用会计准则（企业会计准则）确认" }),
    f("FIN-04", "资金管理", "Cash and funds management", ["fin.receipt", "fin.payment", "fin.bank_statement"], { ext: "银企直连" }), f("FIN-05", "预算管理", "Budgets", ["fin.budget"]), f("FIN-06", "费用管理", "Expenses", ["fin.expense"]),
    f("FIN-07", "税务管理", "Tax management", ["fin.tax"], { ext: "电子税务局/税控" }), f("FIN-08", "固定资产", "Fixed assets", ["fin.asset"]), f("FIN-09", "往来账务", "Accounts receivable and payable", ["fin.ar_invoice", "fin.ap_invoice"]),
    f("FIN-10", "财务分析", "Financial analysis", ["page:fin.ledger"]), f("FIN-11", "发票管理", "Invoice management", ["fin.ar_invoice", "fin.ap_invoice"], { ext: "电子发票平台（开具/验真）" }),
  ] },
  { code: "EXT", zh: "扩展功能", en: "Extended Capabilities", system: "ext", features: [
    f("EXT-01", "在线编辑", "Online document editing", ["page:ext.docs"], { fe: "partial", note: "保存时乐观版本冲突检测 + 冲突对比（覆盖或载入最新）+ 同浏览器多标签在线提示；多人实时协同（OT/CRDT）未实现" }), f("EXT-02", "即时通讯", "Instant messaging", ["page:ext.im"], { fe: "partial", note: "频道消息与 @提及（本地）；实时推送需 WebSocket 后端" }), f("EXT-03", "移动端APP", "Mobile apps", ["page:device.center"], { fe: "partial", ext: "原生 APP 工程与上架" }),
    f("EXT-04", "数据大屏", "Data visualization dashboards", ["page:ext.screen"]), f("EXT-05", "智能助手", "AI assistant", ["page:ai.chat"]), f("EXT-06", "低代码平台", "Low-code platform", ["page:studio.hub"]),
    f("EXT-07", "多租户", "Multi-tenancy", ["page:ext.tenancy"], { note: "租户硬隔离已在契约模拟中强制并测试；租户开通/计费为后端契约" }), f("EXT-08", "单点登录", "Single sign-on", ["page:ext.tenancy"], { ext: "企业 IdP（OIDC/SAML/LDAP）", note: "现有后端无 SSO；提供 IdP 集成契约" }), f("EXT-09", "三方集成", "Third-party integrations", ["ext.integration", "page:ext.deliveries", "page:ext.import"]),
    f("EXT-10", "微服务架构", "Microservices architecture", ["page:ext.services"], { fe: "partial", decision: "是否拆分微服务需按规模与团队评估；当前建议模块化单体 + 事件发件箱" }),
  ] },
  { code: "CORE", zh: "基础功能", en: "Core Platform Features", system: "core", features: [
    f("CORE-01", "用户权限", "User and permission management", ["page:iam.roles", "page:iam.effective"]), f("CORE-02", "组织架构", "Organizational structure", ["page:org.structure"]), f("CORE-03", "系统设置", "System settings", ["page:core.settings"]),
    f("CORE-04", "数据字典", "Data dictionaries", ["core.dict", "mdm.uom"]), f("CORE-05", "日志审计", "Audit logs", ["page:core.audit"]), f("CORE-06", "消息通知", "Notifications", ["page:core.notify"]),
    f("CORE-07", "工作流引擎", "Workflow engine", ["page:studio.workflow", "page:core.instances"]), f("CORE-08", "报表设计", "Report design", ["page:studio.layout"], { fe: "partial", note: "布局设计器中的指标/图表/列表组件绑定业务对象；独立报表 SQL 设计未实现" }), f("CORE-09", "数据备份", "Data backups", ["page:core.backup"], { ext: "生产需数据库级备份、异地存储与恢复演练" }),
    f("CORE-10", "系统监控", "System monitoring", ["page:core.monitor"]), f("CORE-11", "定时任务", "Scheduled jobs", ["core.job"]),
  ] },
  { code: "SVC", zh: "云售后", en: "Cloud After-Sales Service", system: "svc", features: [
    f("SVC-01", "工单管理", "Service tickets", ["svc.ticket"]), f("SVC-02", "维修管理", "Repairs", ["svc.repair"]), f("SVC-03", "配件管理", "Spare parts", ["svc.repair", "page:erp.stock"]),
    f("SVC-04", "服务评价", "Service reviews", ["svc.review"]), f("SVC-05", "数据统计", "Statistics", ["page:svc.analysis"]), f("SVC-06", "知识库", "Knowledge base", ["svc.kb", "page:kb.bases"]),
    f("SVC-07", "远程协助", "Remote assistance", ["svc.remote"], { ext: "音视频/屏幕共享 RTC 服务", note: "会话台账与同意管理；实时音视频未实现" }), f("SVC-08", "预约管理", "Appointment scheduling", ["svc.appointment"]), f("SVC-09", "巡检管理", "Inspections", ["svc.inspection"]),
    f("SVC-10", "保修管理", "Warranty management", ["svc.warranty"]), f("SVC-11", "故障分析", "Fault analysis", ["svc.fault", "page:svc.analysis"]),
  ] },
  { code: "CRM", zh: "CRM客户", en: "Customer Relationship Management", system: "crm", features: [
    f("CRM-01", "客户管理", "Customer management", ["mdm.customer"]), f("CRM-02", "商机管理", "Opportunity management", ["crm.opportunity"]), f("CRM-03", "合同管理", "Contract management", ["crm.contract"]),
    f("CRM-04", "跟进记录", "Follow-up records", ["crm.followup"]), f("CRM-05", "统计分析", "Analytics", ["page:crm.analytics"]), f("CRM-06", "市场活动", "Marketing campaigns", ["crm.campaign"]),
    f("CRM-07", "竞争对手", "Competitor tracking", ["crm.competitor"]), f("CRM-08", "产品管理", "Product management", ["mdm.item"]), f("CRM-09", "报价管理", "Quotations", ["crm.quote"]),
    f("CRM-10", "回访管理", "Customer follow-ups", ["crm.visit"]), f("CRM-11", "客户画像", "Customer profiles", ["page:crm.profile"]),
  ] },
  { code: "ERP", zh: "ERP管理", en: "Enterprise Resource Planning", system: "erp", features: [
    f("ERP-01", "采购管理", "Procurement", ["erp.purchase_request", "erp.purchase_order", "erp.receipt", "erp.purchase_return"], { live: true, note: "现有后端已有采购寻源/批次/结算等已发布能力（/enterprise）" }), f("ERP-02", "销售管理", "Sales", ["erp.sales_order", "erp.delivery", "erp.sales_return"]), f("ERP-03", "库存管理", "Inventory", ["page:erp.stock", "erp.transfer", "erp.stocktake"]),
    f("ERP-04", "生产管理", "Production", ["mes.work_order", "mes.plan"]), f("ERP-05", "成本核算", "Cost accounting", ["page:erp.costing"], { fe: "partial", decision: "成本核算方法（标准成本/实际成本/分步）需财务确认；当前按标准成本" }), f("ERP-06", "质量管理", "Quality management", ["mes.inspection", "mes.ncr"]),
    f("ERP-07", "设备管理", "Equipment management", ["mdm.equipment", "mes.equipment_order"]), f("ERP-08", "BOM管理", "Bill of materials", ["erp.bom"]), f("ERP-09", "工艺管理", "Manufacturing processes", ["erp.routing"]),
    f("ERP-10", "计划排产", "Production planning and scheduling", ["mes.plan"], { fe: "partial", note: "MRP + 提前期倒推；有限产能排程未实现" }), f("ERP-11", "委外加工", "Subcontract manufacturing", ["erp.subcontract"]),
  ] },
  { code: "OA", zh: "OA办公", en: "Office Automation", system: "oa", features: [
    f("OA-01", "公文管理", "Official document management", ["oa.document"]), f("OA-02", "工作流程", "Workflows", ["page:studio.workflow", "page:core.instances"]), f("OA-03", "会议管理", "Meetings", ["oa.meeting"]),
    f("OA-04", "日程管理", "Calendars", ["oa.event"]), f("OA-05", "通知公告", "Announcements", ["oa.notice"]), f("OA-06", "考勤管理", "Attendance", ["hr.attendance", "page:sched.stats"]),
    f("OA-07", "印章管理", "Company seal management", ["oa.seal", "oa.seal_request"]), f("OA-08", "资产管理", "Asset management", ["fin.asset", "oa.asset_request"]), f("OA-09", "车辆管理", "Vehicle management", ["oa.vehicle", "oa.vehicle_request"]),
    f("OA-10", "档案管理", "Archives", ["oa.archive"]), f("OA-11", "工作汇报", "Work reports", ["oa.report"]),
  ] },
];

export interface MatrixRow {
  id: string; category: string; category_en: string; zh: string; en: string; system: string;
  pages: string[]; entities: string[]; roles: string[]; permissions: string[]; apis: string[]; rules: string[];
  frontend: Fe; backend: "contract_reference" | "contract_reference+existing"; integration: "contract_mock" | "contract_mock+existing_live" | "external_required";
  data: "contract_mock_seeded" ; testing: string[]; external: string | null; decision: string | null; note: string | null; acceptance: string[];
}

export function buildMatrix(testedEntities: Set<string> = new Set(), testedPages: Set<string> = new Set()): MatrixRow[] {
  const rows: MatrixRow[] = [];
  for (const c of CATEGORIES) for (const s of c.features) {
    const entities = s.links.filter((l) => !l.startsWith("page:")).filter((k) => maybeEntity(k));
    const pages = s.links.filter((l) => l.startsWith("page:")).map((l) => l.slice(5));
    const perms = [...new Set(entities.flatMap((k) => { const d = maybeEntity(k)!; return [`${k}:read`, `${k}:create`, ...(d.lifecycle?.transitions.filter((t) => !t.internal).slice(0, 4).map((t) => t.permission ?? `${k}:${t.action}`) ?? [])]; }))];
    const roles = ROLES.filter((r) => perms.some((p) => r.perms.some((g) => matches(g, p)))).map((r) => r.name).slice(0, 8);
    const apis = entities.flatMap((k) => { const d = maybeEntity(k)!; return [`GET ${d.path}`, `POST ${d.path}`, ...(d.lifecycle ? [`POST ${d.path}/{id}/actions/{action}`] : [])]; });
    const rules = entities.flatMap((k) => (maybeEntity(k)!.lifecycle?.transitions ?? []).filter((t) => t.guardMsg || t.sod || t.workflow || t.effect).slice(0, 4).map((t) => `${maybeEntity(k)!.name}·${t.label}：${[t.guardMsg, t.sod ? "职责分离" : "", t.workflow ? `流程 ${t.workflow}` : "", t.effect ? `效果 ${t.effect}` : ""].filter(Boolean).join("，")}`));
    const fe: Fe = s.fe ?? (pages.length ? "complete" : entities.length ? "generic" : "none");
    const testing = [...(entities.some((e) => testedEntities.has(e)) ? ["kernel-unit"] : []), ...(pages.some((p) => testedPages.has(p)) ? ["ui-verified"] : []), "contract-schema"];
    const acceptance = [
      ...entities.map((k) => { const d = maybeEntity(k)!; return `${d.name}：有权角色可完成${d.lifecycle ? ` ${Object.values(d.lifecycle.states).slice(0, 4).map((x) => x.label).join("→")} 等状态流转` : "增删改查"}；无权/越范围请求被拒绝（403/404）；字段权限与必填/格式校验生效`; }),
      ...pages.map((p) => `页面 ${p}：加载/空/错误/无权限状态完整，关键操作有成功/失败/处理中反馈`),
      ...(s.ext ? [`外部依赖到位后完成联调：${s.ext}`] : []),
    ];
    rows.push({
      id: s.id, category: c.zh, category_en: c.en, zh: s.zh, en: s.en, system: c.system, pages, entities, roles, permissions: perms, apis, rules,
      frontend: fe, backend: s.live ? "contract_reference+existing" : "contract_reference", integration: s.ext ? "external_required" : s.live ? "contract_mock+existing_live" : "contract_mock",
      data: "contract_mock_seeded", testing, external: s.ext ?? null, decision: s.decision ?? null, note: s.note ?? null, acceptance,
    });
  }
  return rows;
}

export const FEATURE_COUNT = CATEGORIES.reduce((n, c) => n + c.features.length, 0);
export { ENTITIES };
