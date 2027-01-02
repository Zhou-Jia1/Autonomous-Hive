// Role catalogue, contextual policies and separation-of-duties rules.
// Permission pattern: "<entity|system.*|*>:<action[,action]|*>", plus
// "menu:<system>" and "ai:<tool>". Data scopes and sensitive-field access are
// declared per role; the backend must evaluate the same catalogue per request.
import type { DataScope, Sensitivity, SystemKey } from "./types.ts";

export type FieldAccess = "none" | "mask" | "read" | "write";

export interface RoleDef {
  id: string;
  name: string;
  description: string;
  inherits?: string[];
  perms: string[];
  /** Default record scope for entities this role reaches. */
  scope: DataScope;
  /** Pattern-specific scope overrides, e.g. {"mdm.*": "company"}. */
  scopes?: Record<string, DataScope>;
  fields?: Partial<Record<Sensitivity, FieldAccess>>;
  systems: SystemKey[];
  /** Holders may delegate this role's permissions temporarily. */
  delegable?: boolean;
  /** High-risk role: binding requires security admin approval and SoD check. */
  privileged?: boolean;
  builtin?: boolean;
}

const R = (role: RoleDef): RoleDef => ({ delegable: true, builtin: true, ...role });
const DOC = "read,create,update,delete,submit,withdraw,cancel,export,print,attach,share";

export const ROLES: RoleDef[] = [
  R({ id: "employee", name: "全员基础", description: "所有在职员工：OA、个人假勤、移动办公、文档与 AI 助手", perms: [
    "oa.*:read", "oa.notice:read", "oa.event:*", "oa.report:*", "oa.meeting:read,create,update,submit,withdraw", "oa.seal_request:read,create,update,submit,withdraw", "oa.vehicle_request:read,create,update,submit,withdraw",
    "hr.leave:read,create,update,submit,withdraw", "hr.attendance:read,create", "fin.expense:read,create,update,submit,withdraw", "pm.timesheet:read,create,update,submit,withdraw", "sched.swap:read,create,submit,withdraw", "sched.roster:read", "sched.shift:read", "sched.holiday:read",
    "ext.doc:*", "ext.channel:*", "svc.kb:read", "mdm.item:read", "mdm.currency:read", "mdm.uom:read", "mdm.warehouse:read", "mdm.equipment:read",
    "ai:assistant", "ai:search", "ai:draft", "menu:oa", "menu:office", "menu:mobile", "menu:device", "menu:ext",
  ], scope: "self", scopes: { "oa.notice": "company", "oa.seal": "tenant", "oa.vehicle": "tenant", "oa.event": "self", "mdm.*": "tenant", "svc.kb": "company", "sched.shift": "company", "sched.holiday": "company", "ext.doc": "self" }, systems: ["oa", "office", "mobile", "device", "ext", "hr", "sched", "pm", "fin", "mdm", "svc"] }),
  R({ id: "executive", name: "经营管理层", description: "集团经营看板与全域只读，重大事项终审", perms: ["*:read,export,print", "fin.payment:approve_large", "ai:*", "menu:*"], scope: "tenant", fields: { financial: "read", pii: "mask" }, systems: ["core", "crm", "erp", "mes", "fin", "hr", "pm", "svc", "shop", "sched", "office", "ext"], delegable: true }),
  R({ id: "platform_admin", name: "平台管理员", description: "系统设置、字典、作业、备份、集成与低代码发布；不含业务审批", perms: ["core.*:*", "lc.*:*", "ext.*:*", "mdm.*:read", "iam.role:read", "iam.binding:read", "ai:*", "menu:core", "menu:lowcode", "menu:ext", "menu:iam", "menu:mdm"], scope: "tenant", systems: ["core", "lowcode", "ext", "iam", "mdm"], privileged: true, delegable: false }),
  R({ id: "security_admin", name: "安全管理员", description: "角色、授权、策略、委托与审计；与业务审批职责分离", perms: ["iam.*:*", "core.audit:read,export", "core.session:*", "menu:iam", "menu:core"], scope: "tenant", systems: ["iam", "core"], privileged: true, delegable: false }),
  R({ id: "it_operator", name: "运维工程师", description: "系统监控、作业、备份与集成运行状态", perms: ["core.job:*", "core.backup:read,create", "core.monitor:read", "ext.integration:read,update", "ext.webhook:*", "ext.service:read", "menu:core", "menu:ext"], scope: "tenant", systems: ["core", "ext"] }),
  R({ id: "auditor", name: "审计只读", description: "全域只读与审计日志；敏感个人信息脱敏", perms: ["*:read,export", "core.audit:read,export", "menu:*"], scope: "tenant", fields: { financial: "read", payroll: "mask", pii: "mask", confidential: "read" }, systems: ["core", "fin", "erp", "hr", "crm", "pm", "mes", "svc", "shop", "iam"], delegable: false }),
  R({ id: "lowcode_developer", name: "低代码开发者", description: "表单、布局、打印、编码、流程设计与代码生成；发布需平台管理员", perms: ["lc.*:read,create,update,submit,validate,preview,export", "lc.test:*", "core.dict:read", "menu:lowcode"], scope: "tenant", systems: ["lowcode"] }),

  R({ id: "finance_director", name: "财务总监", description: "财务全模块、期间关闭、大额付款审批", inherits: ["gl_accountant", "ar_accountant", "ap_accountant"], perms: ["fin.*:*", "fin.payment:approve_large", "fin.period:close,reopen", "hr.payroll_run:read,approve", "pm.project:read", "erp.*:read", "crm.contract:read", "menu:fin"], scope: "company", fields: { financial: "write", payroll: "read", pii: "mask" }, systems: ["fin", "erp", "crm", "pm", "hr", "mdm"] }),
  R({ id: "gl_accountant", name: "总账会计", description: "凭证、账簿、报表、期间与固定资产", perms: [`fin.voucher:${DOC},post,reverse`, "fin.account:*", "fin.period:read", "fin.asset:*", "fin.tax:*", "fin.budget:read", "fin.report:read,export", "mdm.currency:*", "mdm.fx_rate:*", "menu:fin"], scope: "company", fields: { financial: "write" }, systems: ["fin", "mdm"] }),
  R({ id: "ar_accountant", name: "应收会计", description: "销售开票、收款认领、对账与信用", perms: [`fin.ar_invoice:${DOC},issue,reverse`, `fin.receipt:${DOC},confirm,allocate,refund`, "fin.bank_statement:read,match", "erp.sales_order:read", "erp.delivery:read", "crm.contract:read", "mdm.customer:read,update", "menu:fin"], scope: "company", fields: { financial: "write", pii: "read" }, systems: ["fin", "crm", "erp"] }),
  R({ id: "ap_accountant", name: "应付会计", description: "采购发票三单匹配与付款申请", perms: [`fin.ap_invoice:${DOC},check,match,pay,reverse`, `fin.payment:read,create,update,submit,withdraw,export,print`, "erp.purchase_order:read", "erp.receipt:read", "mdm.supplier:read", "menu:fin"], scope: "company", fields: { financial: "write" }, systems: ["fin", "erp"] }),
  R({ id: "cashier", name: "出纳", description: "付款执行与银行对账；不能创建付款申请", perms: ["fin.payment:read,execute,export", "fin.receipt:read,confirm", "fin.bank_statement:*", "menu:fin"], scope: "company", fields: { financial: "write", credential: "none" }, systems: ["fin"] }),

  R({ id: "hr_director", name: "人力资源总监", description: "人事全模块与薪资审批", inherits: ["hr_specialist", "payroll_specialist"], perms: ["hr.*:*", "sched.*:*", "iam.binding:read", "iam.org:*", "menu:hr", "menu:sched"], scope: "tenant", fields: { pii: "write", payroll: "read" }, systems: ["hr", "sched", "mdm", "iam"] }),
  R({ id: "hr_specialist", name: "人事专员", description: "档案、招聘、入转调离与培训", perms: [`hr.employee:${DOC},activate,transfer,offboard`, `hr.candidate:${DOC},advance,offer,hire`, `hr.onboarding:${DOC},provision,complete`, `hr.offboarding:${DOC},revoke,complete`, `hr.transfer:${DOC}`, `hr.training:${DOC}`, `hr.review:${DOC}`, "hr.job:*", "hr.succession:*", "hr.relation:*", "hr.leave:read", "hr.attendance:read", "sched.*:read", "menu:hr"], scope: "company", scopes: { "hr.employee": "tenant" }, fields: { pii: "write", payroll: "none", confidential: "write" }, systems: ["hr", "sched"] }),
  R({ id: "payroll_specialist", name: "薪酬专员", description: "考勤汇总、薪资核算、社保与个税", perms: [`hr.payroll_run:${DOC},calculate,lock,pay`, "hr.payslip:read,export,print", "hr.insurance:*", "hr.attendance:read,export", "hr.leave:read", "hr.employee:read", "sched.roster:read", "menu:hr"], scope: "tenant", fields: { pii: "read", payroll: "write" }, systems: ["hr", "sched", "fin"] }),
  R({ id: "admin_officer", name: "行政主管", description: "公文、会议、印章、车辆、资产与档案", perms: ["oa.*:*", "fin.asset:read,update", "menu:oa"], scope: "company", systems: ["oa", "mdm"] }),

  R({ id: "pmo_director", name: "项目总监", description: "项目组合、立项审批与资源平衡", inherits: ["project_manager"], perms: ["pm.*:*", "hr.employee:read", "menu:pm"], scope: "tenant", fields: { financial: "read" }, systems: ["pm", "crm", "fin"] }),
  R({ id: "project_manager", name: "项目经理", description: "计划、任务、资源、风险、工时与验收", perms: [`pm.project:${DOC},start,accept,settle,close`, `pm.task:${DOC},start,complete,reopen`, "pm.milestone:*", `pm.timesheet:${DOC}`, "pm.risk:*", "pm.allocation:*", "fin.expense:read,create,update,submit,withdraw", "hr.employee:read", "crm.contract:read", "mdm.customer:read", "menu:pm"], scope: "self", scopes: { "pm.*": "department_tree", "hr.employee": "company", "mdm.*": "company", "crm.contract": "company" }, fields: { financial: "read" }, systems: ["pm"] }),

  R({ id: "production_director", name: "生产总监", description: "MES 全模块、计划下达与产能决策", inherits: ["workshop_supervisor", "planner"], perms: ["mes.*:*", "erp.bom:*", "erp.routing:*", "erp.stock:read", "sched.*:*", "menu:mes", "menu:sched"], scope: "company", systems: ["mes", "erp", "sched", "mdm"] }),
  R({ id: "planner", name: "生产计划员", description: "MRP 运算、生产计划、工单下达与委外", perms: [`mes.plan:${DOC},run_mrp,release`, `mes.work_order:${DOC},release,close`, `erp.subcontract:${DOC}`, "erp.purchase_request:read,create,submit", "erp.sales_order:read", "erp.stock:read", "erp.bom:read", "erp.routing:read", "menu:mes", "menu:erp"], scope: "company", systems: ["mes", "erp"] }),
  R({ id: "workshop_supervisor", name: "车间主任", description: "工单执行、领料、报工、返工与设备点检", inherits: ["operator"], perms: ["mes.work_order:read,start,complete,update", `mes.issue:${DOC},post`, `mes.report:${DOC},post,reverse`, "mes.equipment_order:read,create,submit", "mes.datapoint:*", "sched.roster:*", "sched.swap:read,approve", "menu:mes", "menu:sched"], scope: "department_tree", systems: ["mes", "sched"] }),
  R({ id: "operator", name: "生产操作工", description: "扫码报工、数据采集、异常上报", perms: ["mes.work_order:read", "mes.report:read,create,submit", "mes.datapoint:read,create", "mes.ncr:create", "menu:mes"], scope: "department", systems: ["mes"] }),
  R({ id: "quality_manager", name: "质量经理", description: "检验标准、判定放行、不合格处理与追溯", inherits: ["inspector"], perms: ["mes.inspection:*", "mes.ncr:*", "mes.lot:read", "erp.receipt:read", "svc.fault:read", "menu:mes"], scope: "company", systems: ["mes", "erp", "svc"] }),
  R({ id: "inspector", name: "检验员", description: "来料、过程、成品检验记录", perms: ["mes.inspection:read,create,update,start,record,submit,concession", "mes.ncr:read,create", "mes.lot:read", "menu:mes"], scope: "company", systems: ["mes"] }),
  R({ id: "equipment_manager", name: "设备主管", description: "设备台账、维保工单与 OEE", perms: ["mdm.equipment:*", "mes.equipment_order:*", "mes.datapoint:read", "svc.inspection:*", "menu:mes"], scope: "company", systems: ["mes", "svc", "mdm"] }),
  R({ id: "purchasing_manager", name: "采购经理", description: "采购申请审批、订单、供应商准入", inherits: ["buyer"], perms: ["erp.purchase_request:*", "erp.purchase_order:*", "mdm.supplier:*", "erp.subcontract:*", "menu:erp"], scope: "company", fields: { financial: "read" }, systems: ["erp", "mdm"] }),
  R({ id: "buyer", name: "采购员", description: "询价、下单、跟催与退货", perms: [`erp.purchase_request:${DOC}`, `erp.purchase_order:${DOC},confirm,close`, "erp.receipt:read", "erp.purchase_return:read,create,submit", "mdm.supplier:read,create,update", "mdm.item:read", "menu:erp"], scope: "department", scopes: { "mdm.*": "company" }, fields: { financial: "read" }, systems: ["erp", "mdm"] }),
  R({ id: "warehouse_manager", name: "仓库主管", description: "收发存、调拨、盘点、批次与库位", perms: ["erp.receipt:*", "erp.delivery:read,create,update,pick,ship,deliver,cancel,return", "erp.stock:*", "erp.transfer:*", "erp.stocktake:*", "mes.issue:read,create,update,post,reverse", "mes.lot:read", "mes.work_order:read", "mdm.warehouse:*", "shop.shipment:*", "menu:erp"], scope: "company", systems: ["erp", "mes", "shop"] }),
  R({ id: "engineer", name: "研发工程师", description: "物料、BOM 与工艺版本", perms: ["mdm.item:*", "erp.bom:*", "erp.routing:*", "mes.ncr:read", "pm.task:read,update,start,complete", "menu:erp", "menu:mes"], scope: "company", systems: ["erp", "mes", "pm", "mdm"] }),

  R({ id: "sales_director", name: "销售总监", description: "销售全模块、价格折扣与信用审批", inherits: ["sales_manager", "marketing_manager"], perms: ["crm.*:*", "erp.sales_order:*", "shop.*:read", "menu:crm"], scope: "company", fields: { financial: "read", pii: "read" }, systems: ["crm", "erp", "shop"] }),
  R({ id: "sales_manager", name: "销售经理", description: "团队商机、报价与合同", inherits: ["sales_rep"], perms: ["crm.*:read,export,assign", "crm.quote:approve", "erp.sales_order:read,export", "menu:crm"], scope: "department_tree", fields: { financial: "read", pii: "read" }, systems: ["crm", "erp"] }),
  R({ id: "sales_rep", name: "销售代表", description: "客户、跟进、商机、报价、合同与销售订单", perms: [
    `crm.opportunity:${DOC},advance,win,lose`, `crm.quote:${DOC},send,accept,decline`, `crm.contract:${DOC},sign,to_order,terminate`, `crm.followup:${DOC}`, `crm.visit:${DOC}`, "crm.competitor:read,create,update", "crm.campaign:read",
    "mdm.customer:read,create,update,activate,share", "mdm.item:read", `erp.sales_order:${DOC}`, "erp.delivery:read", "erp.stock:read", "fin.ar_invoice:read", "fin.receipt:read", "menu:crm", "menu:erp",
  ], scope: "self", scopes: { "mdm.customer": "company", "mdm.item": "tenant", "crm.campaign": "company", "crm.competitor": "company" }, fields: { pii: "write", financial: "read" }, systems: ["crm", "erp"] }),
  R({ id: "marketing_manager", name: "市场经理", description: "市场活动、线索与渠道", perms: ["crm.campaign:*", "crm.competitor:*", "shop.campaign:*", "shop.coupon:*", "crm.opportunity:read", "menu:crm", "menu:shop"], scope: "company", systems: ["crm", "shop"] }),
  R({ id: "ecommerce_operator", name: "电商运营", description: "商品上架、订单、会员、营销、积分与分销", perms: ["shop.*:*", "mdm.item:read", "erp.stock:read", "erp.delivery:read", "menu:shop"], scope: "company", fields: { pii: "mask", financial: "read" }, systems: ["shop", "crm", "erp"] }),
  R({ id: "service_manager", name: "售后经理", description: "服务工单、派工、结算、知识库与保修", inherits: ["service_engineer"], perms: ["svc.*:*", "fin.ar_invoice:read,create,submit", "menu:svc"], scope: "company", fields: { pii: "write", financial: "read" }, systems: ["svc", "crm", "erp"] }),
  R({ id: "service_engineer", name: "服务工程师", description: "诊断、预约、维修、备件领用与远程协助", perms: [`svc.ticket:read,update,diagnose,schedule,start_repair,remote_fix,resolve,attach`, "svc.fault:read", "svc.appointment:*", `svc.repair:${DOC},issue_parts,complete`, "svc.kb:read,create,update,submit", "svc.remote:*", "svc.inspection:read,create,update,complete", "svc.warranty:read", "erp.stock:read", "mdm.customer:read", "menu:svc"], scope: "self", scopes: { "svc.kb": "company", "svc.warranty": "company", "mdm.customer": "company", "svc.fault": "company" }, fields: { pii: "write" }, systems: ["svc"] }),
];

export interface Policy {
  id: string;
  name: string;
  effect: "deny" | "require";
  /** Permission patterns the policy applies to. */
  applies: string[];
  /** Expression over {subject, resource, env}. */
  when: string;
  /** For "require": an additional permission that must be held. */
  require?: string;
  message: string;
  enabled: boolean;
  version: number;
}

export const POLICIES: Policy[] = [
  { id: "pol-large-payment", name: "大额付款需财务总监授权", effect: "require", applies: ["fin.payment:approve", "fin.payment:execute"], when: "resource.amount_base > 500000", require: "fin.payment:approve_large", message: "金额超过 50 万元的付款，需要持有“大额付款审批”权限。", enabled: true, version: 1 },
  { id: "pol-payroll-export", name: "薪资数据仅限薪酬组导出", effect: "deny", applies: ["hr.payslip:export", "hr.payroll_run:export"], when: "subject.dept_code != 'HR-PAY' && subject.dept_code != 'HR'", message: "薪资明细只能由人力资源部薪酬组导出。", enabled: true, version: 1 },
  { id: "pol-mobile-export", name: "移动端禁止批量导出", effect: "deny", applies: ["*:export"], when: "env.device == 'mobile'", message: "移动设备上不允许批量导出数据，请在受管电脑上操作。", enabled: true, version: 2 },
  { id: "pol-temp-payroll", name: "临时/借调岗位不可查看薪资", effect: "deny", applies: ["hr.payslip:read", "hr.payroll_run:read"], when: "subject.assignment_kind == 'temporary'", message: "借调或临时岗位不能查看薪资数据。", enabled: true, version: 1 },
  { id: "pol-closed-period", name: "已关账期间禁止过账", effect: "deny", applies: ["fin.voucher:post", "fin.voucher:reverse"], when: "resource.period_status == 'closed'", message: "会计期间已关闭，不能过账或冲销；请在当前开放期间生成调整凭证。", enabled: true, version: 1 },
  { id: "pol-ai-sensitive", name: "AI 不得直接执行资金与权限操作", effect: "deny", applies: ["fin.payment:execute", "iam.*:*", "*:delete"], when: "env.via == 'ai'", message: "AI 助手只能起草，资金执行、权限变更和删除必须由本人确认后执行。", enabled: true, version: 1 },
];

export interface SodRule { id: string; name: string; a: string; b: string; severity: "block" | "warn"; rationale: string }

export const SOD_RULES: SodRule[] = [
  { id: "sod-pay", name: "付款申请与付款执行分离", a: "fin.payment:create", b: "fin.payment:execute", severity: "block", rationale: "防止同一人发起并执行付款" },
  { id: "sod-vendor-pay", name: "供应商建档与付款执行分离", a: "mdm.supplier:create", b: "fin.payment:execute", severity: "block", rationale: "防止虚构供应商付款" },
  { id: "sod-iam-biz", name: "权限管理与资金执行分离", a: "iam.role:update", b: "fin.payment:execute", severity: "block", rationale: "防止自行授权后执行资金操作" },
  { id: "sod-voucher", name: "凭证制单与过账分离（单据级）", a: "fin.voucher:create", b: "fin.voucher:post", severity: "warn", rationale: "允许同时持有，但同一凭证的制单人不能过账" },
  { id: "sod-po-receipt", name: "采购下单与入库过账分离", a: "erp.purchase_order:create", b: "erp.receipt:post", severity: "warn", rationale: "收货应由仓库独立确认" },
  { id: "sod-payroll", name: "薪资核算与薪资审批分离", a: "hr.payroll_run:calculate", b: "hr.payroll_run:approve", severity: "warn", rationale: "核算人不能审批本人核算的薪资批次（单据级强制）" },
];

export function roleById(id: string): RoleDef | undefined {
  return ROLES.find((r) => r.id === id);
}
