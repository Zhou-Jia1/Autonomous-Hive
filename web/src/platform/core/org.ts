// Organization model: tenant → companies (group / subsidiary / branch) →
// departments (tree) → positions (reporting lines) → users with multiple
// assignments (primary, concurrent, temporary, acting) plus project and
// cross-functional teams. Seed data is fictional and relationship-consistent.
import type { SystemKey } from "./types.ts";

export interface Tenant { id: string; name: string; code: string; region: string; timezone: string; base_currency: string }
export interface Company {
  id: string; tenant_id: string; name: string; short: string; code: string;
  kind: "group" | "subsidiary" | "branch"; parent_id: string | null;
  currency: string; region: string; tax_id: string; active: boolean;
}
export interface Department {
  id: string; tenant_id: string; company_id: string; name: string; code: string;
  parent_id: string | null; head_user_id: string | null; kind: "department" | "subdepartment";
  /** Systems this department may enter (menu/system-level access). */
  systems: SystemKey[]; active: boolean;
}
export interface Position {
  id: string; tenant_id: string; company_id: string; dept_id: string; name: string; code: string;
  grade: string; reports_to: string | null; roles: string[]; active: boolean;
}
export type AssignmentKind = "primary" | "concurrent" | "temporary" | "acting";
export interface Assignment {
  id: string; tenant_id: string; user_id: string; position_id: string; company_id: string; dept_id: string;
  kind: AssignmentKind; start: string; end: string | null; status: "scheduled" | "active" | "ended";
  reason?: string;
}
export interface User {
  id: string; tenant_id: string; name: string; email: string; employee_no: string;
  status: "onboarding" | "active" | "suspended" | "offboarded"; title: string; color: string;
  sso_subject: string | null; phone: string; joined_at: string; left_at?: string | null;
}
export interface Team {
  id: string; tenant_id: string; name: string; kind: "project" | "cross_functional";
  lead_user_id: string; members: Array<{ user_id: string; role: string }>;
  company_ids: string[]; dept_ids: string[]; project_code?: string; valid_to?: string | null; purpose: string;
}
export interface RoleBinding {
  id: string; tenant_id: string; user_id: string; role_id: string;
  company_id: string | null; dept_id: string | null;
  source: "direct" | "position" | "team" | "delegation";
  source_id: string | null; valid_from: string; valid_to: string | null; revoked_at: string | null;
  granted_by: string; reason?: string;
}
export interface Delegation {
  id: string; tenant_id: string; from_user_id: string; to_user_id: string;
  permissions: string[]; company_id: string | null; start: string; end: string;
  reason: string; created_at: string; revoked_at: string | null; revoked_by?: string | null;
}
export interface OrgData {
  tenants: Tenant[]; companies: Company[]; departments: Department[]; positions: Position[];
  users: User[]; assignments: Assignment[]; teams: Team[]; bindings: RoleBinding[]; delegations: Delegation[];
}

// Self-service systems every department may enter; role permissions still limit what is visible.
const ALL_BUSINESS: SystemKey[] = ["oa", "office", "mobile", "device", "hr", "sched", "pm", "fin", "mdm", "svc", "ext"];

export const TENANT_ID = "t-hy";
export const OTHER_TENANT_ID = "t-qm";

function seedOrg(): OrgData {
  const tenants: Tenant[] = [
    { id: TENANT_ID, name: "衡远集团", code: "HY", region: "华东", timezone: "Asia/Shanghai", base_currency: "CNY" },
    { id: OTHER_TENANT_ID, name: "启明科技（隔离测试租户）", code: "QM", region: "华南", timezone: "Asia/Shanghai", base_currency: "CNY" },
  ];
  const companies: Company[] = [
    { id: "c-hq", tenant_id: TENANT_ID, name: "衡远集团有限公司", short: "集团总部", code: "HY", kind: "group", parent_id: null, currency: "CNY", region: "上海", tax_id: "91310000MA1HY0001X", active: true },
    { id: "c-mfg", tenant_id: TENANT_ID, name: "衡远智能制造有限公司", short: "智能制造", code: "HYM", kind: "subsidiary", parent_id: "c-hq", currency: "CNY", region: "无锡", tax_id: "91320200MA1HY0002X", active: true },
    { id: "c-trd", tenant_id: TENANT_ID, name: "衡远商贸有限公司", short: "商贸公司", code: "HYT", kind: "subsidiary", parent_id: "c-hq", currency: "CNY", region: "杭州", tax_id: "91330100MA1HY0003X", active: true },
    { id: "c-sz", tenant_id: TENANT_ID, name: "衡远智能制造有限公司苏州分公司", short: "苏州分公司", code: "HYM-SZ", kind: "branch", parent_id: "c-mfg", currency: "CNY", region: "苏州", tax_id: "91320500MA1HY0004X", active: true },
    { id: "c-qm", tenant_id: OTHER_TENANT_ID, name: "启明科技有限公司", short: "启明科技", code: "QM", kind: "group", parent_id: null, currency: "CNY", region: "深圳", tax_id: "91440300MA1QM0001X", active: true },
  ];
  const d = (id: string, company_id: string, name: string, code: string, parent_id: string | null, head: string | null, systems: SystemKey[], tenant = TENANT_ID): Department => ({
    id, tenant_id: tenant, company_id, name, code, parent_id, head_user_id: head, kind: parent_id ? "subdepartment" : "department", systems: [...ALL_BUSINESS, ...systems], active: true,
  });
  const departments: Department[] = [
    d("d-exec", "c-hq", "总经办", "EXEC", null, "u-ceo", ["core", "crm", "erp", "mes", "fin", "hr", "pm", "svc", "shop", "sched", "ext"]),
    d("d-it", "c-hq", "信息技术部", "IT", null, "u-admin", ["core", "iam", "mdm", "lowcode", "ext"]),
    d("d-fin", "c-hq", "财务共享中心", "FIN", null, "u-cfo", ["fin", "mdm", "erp", "crm", "pm", "hr"]),
    d("d-fin-gl", "c-hq", "总账组", "FIN-GL", "d-fin", "u-gl", ["fin", "mdm"]),
    d("d-fin-arap", "c-hq", "应收应付组", "FIN-ARAP", "d-fin", "u-ar", ["fin", "mdm", "crm", "erp"]),
    d("d-fin-tr", "c-hq", "资金组", "FIN-TR", "d-fin", "u-cashier", ["fin"]),
    d("d-hr", "c-hq", "人力资源部", "HR", null, "u-hrd", ["hr", "sched", "mdm", "iam"]),
    d("d-hr-rec", "c-hq", "招聘与培训组", "HR-REC", "d-hr", "u-hrbp", ["hr"]),
    d("d-hr-pay", "c-hq", "薪酬福利组", "HR-PAY", "d-hr", "u-payroll", ["hr", "sched", "fin"]),
    d("d-adm", "c-hq", "行政部", "ADM", null, "u-adm", ["mdm"]),
    d("d-pmo", "c-hq", "项目管理部", "PMO", null, "u-pmo", ["pm", "crm", "fin"]),
    d("d-aud", "c-hq", "审计监察部", "AUD", null, "u-aud", ["core", "fin", "erp", "hr", "crm", "pm"]),
    d("d-prod", "c-mfg", "生产部", "PROD", null, "u-pd", ["mes", "erp", "sched", "mdm"]),
    d("d-prod-w1", "c-mfg", "一车间", "PROD-W1", "d-prod", "u-w1", ["mes", "sched"]),
    d("d-prod-w2", "c-mfg", "二车间", "PROD-W2", "d-prod", "u-w2", ["mes", "sched"]),
    d("d-plan", "c-mfg", "计划部", "PLAN", null, "u-plan", ["mes", "erp"]),
    d("d-qa", "c-mfg", "质量部", "QA", null, "u-qa", ["mes", "erp", "svc"]),
    d("d-eqp", "c-mfg", "设备部", "EQP", null, "u-eqp", ["mes", "svc"]),
    d("d-pur", "c-mfg", "采购部", "PUR", null, "u-pur", ["erp", "mdm"]),
    d("d-wms", "c-mfg", "仓储物流部", "WMS", null, "u-wms", ["erp", "mes", "shop"]),
    d("d-rd", "c-mfg", "研发部", "RD", null, "u-rd", ["mes", "erp", "pm", "mdm"]),
    d("d-sales", "c-trd", "销售部", "SALES", null, "u-sd", ["crm", "erp", "shop"]),
    d("d-sales-e", "c-trd", "华东销售组", "SALES-E", "d-sales", "u-se", ["crm", "erp"]),
    d("d-sales-s", "c-trd", "华南销售组", "SALES-S", "d-sales", "u-rep2", ["crm", "erp"]),
    d("d-mkt", "c-trd", "市场部", "MKT", null, "u-mkt", ["crm", "shop"]),
    d("d-ecom", "c-trd", "电商运营部", "ECOM", null, "u-ecom", ["shop", "crm", "erp"]),
    d("d-svc", "c-trd", "售后服务部", "SVC", null, "u-svc", ["svc", "crm", "erp"]),
    d("d-sz-prod", "c-sz", "苏州生产部", "SZ-PROD", null, "u-sz", ["mes", "erp", "sched"]),
    d("d-sz-wms", "c-sz", "苏州仓库", "SZ-WMS", null, "u-sz", ["erp", "mes"]),
    d("d-qm-ops", "c-qm", "运营部", "QM-OPS", null, "u-qm", ["core", "crm", "erp", "fin", "hr"], OTHER_TENANT_ID),
  ];
  const p = (id: string, dept_id: string, name: string, grade: string, reports_to: string | null, roles: string[]): Position => {
    const dept = departments.find((x) => x.id === dept_id)!;
    return { id, tenant_id: dept.tenant_id, company_id: dept.company_id, dept_id, name, code: id.replace(/^p-/, "").toUpperCase(), grade, reports_to, roles, active: true };
  };
  const positions: Position[] = [
    p("p-ceo", "d-exec", "总经理", "M5", null, ["executive", "employee"]),
    p("p-cio", "d-it", "信息化负责人", "M3", "p-ceo", ["platform_admin", "lowcode_developer", "employee"]),
    p("p-secadm", "d-it", "安全管理员", "P4", "p-cio", ["security_admin", "employee"]),
    p("p-ops", "d-it", "运维工程师", "P3", "p-cio", ["it_operator", "employee"]),
    p("p-cfo", "d-fin", "财务总监", "M4", "p-ceo", ["finance_director", "employee"]),
    p("p-gl", "d-fin-gl", "总账会计", "P3", "p-cfo", ["gl_accountant", "employee"]),
    p("p-ar", "d-fin-arap", "应收会计", "P3", "p-cfo", ["ar_accountant", "employee"]),
    p("p-ap", "d-fin-arap", "应付会计", "P3", "p-cfo", ["ap_accountant", "employee"]),
    p("p-cashier", "d-fin-tr", "出纳", "P2", "p-cfo", ["cashier", "employee"]),
    p("p-hrd", "d-hr", "人力资源总监", "M4", "p-ceo", ["hr_director", "employee"]),
    p("p-hrbp", "d-hr-rec", "招聘与培训专员", "P3", "p-hrd", ["hr_specialist", "employee"]),
    p("p-payroll", "d-hr-pay", "薪酬专员", "P3", "p-hrd", ["payroll_specialist", "employee"]),
    p("p-adm", "d-adm", "行政主管", "M2", "p-ceo", ["admin_officer", "employee"]),
    p("p-pmo", "d-pmo", "项目总监", "M3", "p-ceo", ["pmo_director", "employee"]),
    p("p-pm", "d-pmo", "项目经理", "P4", "p-pmo", ["project_manager", "employee"]),
    p("p-aud", "d-aud", "内审经理", "M2", "p-ceo", ["auditor", "employee"]),
    p("p-pd", "d-prod", "生产总监", "M4", "p-ceo", ["production_director", "employee"]),
    p("p-pd-deputy", "d-prod", "生产副总监", "M3", "p-pd", ["production_director", "employee"]),
    p("p-w1", "d-prod-w1", "一车间主任", "M2", "p-pd", ["workshop_supervisor", "employee"]),
    p("p-op", "d-prod-w1", "生产操作工", "P1", "p-w1", ["operator", "employee"]),
    p("p-w2", "d-prod-w2", "二车间主任", "M2", "p-pd", ["workshop_supervisor", "employee"]),
    p("p-plan", "d-plan", "生产计划员", "P3", "p-pd", ["planner", "employee"]),
    p("p-qa", "d-qa", "质量经理", "M2", "p-pd", ["quality_manager", "employee"]),
    p("p-qc", "d-qa", "检验员", "P2", "p-qa", ["inspector", "employee"]),
    p("p-eqp", "d-eqp", "设备主管", "M2", "p-pd", ["equipment_manager", "employee"]),
    p("p-pur", "d-pur", "采购经理", "M2", "p-ceo", ["purchasing_manager", "employee"]),
    p("p-buyer", "d-pur", "采购员", "P2", "p-pur", ["buyer", "employee"]),
    p("p-wms", "d-wms", "仓库主管", "M2", "p-pd", ["warehouse_manager", "employee"]),
    p("p-rd", "d-rd", "研发工程师", "P4", "p-pd", ["engineer", "lowcode_developer", "employee"]),
    p("p-sd", "d-sales", "销售总监", "M4", "p-ceo", ["sales_director", "employee"]),
    p("p-se", "d-sales-e", "华东销售经理", "M2", "p-sd", ["sales_manager", "employee"]),
    p("p-rep", "d-sales-e", "销售代表", "P2", "p-se", ["sales_rep", "employee"]),
    p("p-rep-s", "d-sales-s", "华南销售主管", "M1", "p-sd", ["sales_manager", "employee"]),
    p("p-mkt", "d-mkt", "市场经理", "M2", "p-sd", ["marketing_manager", "employee"]),
    p("p-ecom", "d-ecom", "电商运营", "P3", "p-sd", ["ecommerce_operator", "employee"]),
    p("p-svc", "d-svc", "售后经理", "M2", "p-sd", ["service_manager", "employee"]),
    p("p-eng", "d-svc", "服务工程师", "P2", "p-svc", ["service_engineer", "employee"]),
    p("p-trd-fin", "d-sales", "商贸公司财务负责人", "M3", "p-sd", ["finance_director", "employee"]),
    p("p-sz", "d-sz-prod", "苏州厂长", "M3", "p-pd", ["production_director", "warehouse_manager", "employee"]),
    p("p-qm", "d-qm-ops", "运营负责人", "M3", null, ["platform_admin", "executive", "employee"]),
  ];
  const colors = ["#3E63DD", "#0E9F6E", "#D97706", "#DB2777", "#7C3AED", "#0891B2", "#DC2626", "#65A30D", "#475569"];
  const people: Array<[string, string, string, string]> = [
    ["u-ceo", "周衡", "总经理", "p-ceo"], ["u-admin", "林知远", "信息化负责人", "p-cio"], ["u-sec", "苏珩", "安全管理员", "p-secadm"],
    ["u-it", "邓凯", "运维工程师", "p-ops"], ["u-cfo", "沈清", "财务总监", "p-cfo"], ["u-gl", "何静", "总账会计", "p-gl"],
    ["u-ar", "罗敏", "应收会计", "p-ar"], ["u-ap", "许晴", "应付会计", "p-ap"], ["u-cashier", "宋雨", "出纳", "p-cashier"],
    ["u-hrd", "韩梅", "人力资源总监", "p-hrd"], ["u-hrbp", "白露", "招聘与培训专员", "p-hrbp"], ["u-payroll", "魏然", "薪酬专员", "p-payroll"],
    ["u-adm", "程远", "行政主管", "p-adm"], ["u-pmo", "陆鸣", "项目总监", "p-pmo"], ["u-pm", "钱程", "项目经理", "p-pm"],
    ["u-aud", "秦正", "内审经理", "p-aud"], ["u-pd", "高峰", "生产总监", "p-pd"], ["u-w1", "孙强", "一车间主任", "p-w1"],
    ["u-op1", "刘洋", "生产操作工", "p-op"], ["u-op2", "陈默", "生产操作工", "p-op"], ["u-w2", "赵磊", "二车间主任", "p-w2"],
    ["u-plan", "朱丹", "生产计划员", "p-plan"], ["u-qa", "吴倩", "质量经理", "p-qa"], ["u-qc", "郑琳", "检验员", "p-qc"],
    ["u-eqp", "冯涛", "设备主管", "p-eqp"], ["u-pur", "陈晨", "采购经理", "p-pur"], ["u-buyer", "杨帆", "采购员", "p-buyer"],
    ["u-wms", "黄鹤", "仓库主管", "p-wms"], ["u-rd", "马骁", "研发工程师", "p-rd"], ["u-sd", "王磊", "销售总监", "p-sd"],
    ["u-se", "李娜", "华东销售经理", "p-se"], ["u-rep", "张伟", "销售代表", "p-rep"], ["u-rep2", "周婷", "华南销售主管", "p-rep-s"],
    ["u-mkt", "蒋悦", "市场经理", "p-mkt"], ["u-ecom", "卢可", "电商运营", "p-ecom"], ["u-svc", "曹宁", "售后经理", "p-svc"],
    ["u-eng", "方舟", "服务工程师", "p-eng"], ["u-sz", "田野", "苏州厂长", "p-sz"], ["u-qm", "欧阳澈", "运营负责人", "p-qm"],
  ];
  const users: User[] = people.map(([id, name, title, pos], i) => {
    const position = positions.find((x) => x.id === pos)!;
    return {
      id, tenant_id: position.tenant_id, name, title, email: `${id.slice(2)}@${position.tenant_id === TENANT_ID ? "hengyuan" : "qiming"}.example`,
      employee_no: `${position.tenant_id === TENANT_ID ? "HY" : "QM"}${String(1001 + i)}`, status: "active", color: colors[i % colors.length],
      sso_subject: `oidc|${id}`, phone: `13${String(800000000 + i * 7919).slice(0, 9)}`, joined_at: `20${18 + (i % 7)}-0${1 + (i % 9)}-15`,
    };
  });
  const assignments: Assignment[] = people.map(([user_id, , , pos], i) => {
    const position = positions.find((x) => x.id === pos)!;
    return { id: `as-${i + 1}`, tenant_id: position.tenant_id, user_id, position_id: pos, company_id: position.company_id, dept_id: position.dept_id, kind: "primary", start: "2024-01-01", end: null, status: "active" };
  });
  // Concurrent and temporary positions across companies.
  const extra = (user_id: string, position_id: string, kind: Assignment["kind"], start: string, end: string | null, reason: string) => {
    const position = positions.find((x) => x.id === position_id)!;
    assignments.push({ id: `as-${assignments.length + 1}`, tenant_id: TENANT_ID, user_id, position_id, company_id: position.company_id, dept_id: position.dept_id, kind, start, end, status: "active", reason });
  };
  extra("u-cfo", "p-trd-fin", "concurrent", "2025-03-01", null, "兼任商贸公司财务负责人");
  extra("u-sz", "p-pd-deputy", "concurrent", "2025-06-01", null, "兼任生产副总监（跨公司）");
  extra("u-pm", "p-plan", "temporary", "2026-10-01", "2026-12-31", "临时支援计划部排产（借调）");
  extra("u-se", "p-sd", "acting", "2026-11-01", "2026-11-30", "销售总监休假期间代理");
  const teams: Team[] = [
    { id: "tm-ky", tenant_id: TENANT_ID, name: "华东大客户攻坚组", kind: "cross_functional", lead_user_id: "u-sd", members: [{ user_id: "u-sd", role: "负责人" }, { user_id: "u-se", role: "客户经理" }, { user_id: "u-rep", role: "销售代表" }, { user_id: "u-plan", role: "交付计划" }, { user_id: "u-ar", role: "信用与回款" }, { user_id: "u-qa", role: "质量承诺" }], company_ids: ["c-trd", "c-mfg", "c-hq"], dept_ids: ["d-sales-e", "d-plan", "d-fin-arap", "d-qa"], purpose: "跨公司协同重点客户的报价、交付与回款", valid_to: null },
    { id: "tm-mes", tenant_id: TENANT_ID, name: "MES 二期实施项目组", kind: "project", lead_user_id: "u-pm", members: [{ user_id: "u-pm", role: "项目经理" }, { user_id: "u-it", role: "实施工程师" }, { user_id: "u-w1", role: "车间关键用户" }, { user_id: "u-qc", role: "质量关键用户" }, { user_id: "u-rd", role: "工艺顾问" }], company_ids: ["c-hq", "c-mfg"], dept_ids: ["d-pmo", "d-it", "d-prod-w1", "d-qa", "d-rd"], project_code: "PRJ-2026-0003", purpose: "车间数据采集与质量追溯上线", valid_to: "2027-03-31" },
  ];
  const bindings: RoleBinding[] = [
    { id: "rb-1", tenant_id: TENANT_ID, user_id: "u-aud", role_id: "auditor", company_id: null, dept_id: null, source: "direct", source_id: null, valid_from: "2025-01-01", valid_to: null, revoked_at: null, granted_by: "u-sec", reason: "集团审计全域只读" },
    { id: "rb-2", tenant_id: TENANT_ID, user_id: "u-ceo", role_id: "executive", company_id: null, dept_id: null, source: "direct", source_id: null, valid_from: "2024-01-01", valid_to: null, revoked_at: null, granted_by: "u-sec", reason: "集团经营总览" },
    { id: "rb-3", tenant_id: TENANT_ID, user_id: "u-rd", role_id: "lowcode_developer", company_id: "c-hq", dept_id: null, source: "direct", source_id: null, valid_from: "2026-09-01", valid_to: "2026-12-31", revoked_at: null, granted_by: "u-admin", reason: "参与低代码表单建设（到期自动失效）" },
  ];
  const delegations: Delegation[] = [
    { id: "dg-1", tenant_id: TENANT_ID, from_user_id: "u-cfo", to_user_id: "u-gl", permissions: ["fin.voucher:approve", "fin.expense:approve"], company_id: "c-hq", start: "2026-11-10", end: "2026-11-20", reason: "财务总监出差期间，凭证与费用审批委托", created_at: "2026-11-09T09:00:00+08:00", revoked_at: null },
  ];
  return { tenants, companies, departments, positions, users, assignments, teams, bindings, delegations };
}

/** Sign-in cards never need the transactional business fixture or its test engine. */
export function activePersonas(org: OrgData) {
  return org.users.filter(u => u.status === "active")
    .map(u => ({ id: u.id, name: u.name, title: u.title, tenant: u.tenant_id, color: u.color }));
}

export function createOrg(): OrgData {
  return seedOrg();
}

export class OrgIndex {
  constructor(public data: OrgData) {}
  user(id: string) { return this.data.users.find((u) => u.id === id); }
  dept(id: string) { return this.data.departments.find((d) => d.id === id); }
  company(id: string) { return this.data.companies.find((c) => c.id === id); }
  position(id: string) { return this.data.positions.find((p) => p.id === id); }
  userName(id: string | null | undefined) { return (id && this.user(id)?.name) || id || "—"; }
  deptName(id: string | null | undefined) { return (id && this.dept(id)?.name) || id || "—"; }
  companyName(id: string | null | undefined) { return (id && this.company(id)?.short) || id || "—"; }
  /** Department and every descendant. */
  deptTree(id: string): string[] {
    const out = [id];
    for (let i = 0; i < out.length; i++) for (const d of this.data.departments) if (d.parent_id === out[i]) out.push(d.id);
    return out;
  }
  /** Company and its subsidiaries/branches. */
  companyTree(id: string): string[] {
    const out = [id];
    for (let i = 0; i < out.length; i++) for (const c of this.data.companies) if (c.parent_id === out[i]) out.push(c.id);
    return out;
  }
  activeAssignments(userId: string, today: string): Assignment[] {
    return this.data.assignments.filter((a) => a.user_id === userId && a.status !== "ended" && a.start <= today && (!a.end || a.end >= today));
  }
  /** Reporting manager via position reporting lines (first active holder). */
  manager(userId: string, positionId: string, today: string): string | null {
    let pos = this.position(positionId);
    while (pos?.reports_to) {
      const holder = this.data.assignments.find((a) => a.position_id === pos!.reports_to && a.status !== "ended" && a.start <= today && (!a.end || a.end >= today) && a.user_id !== userId);
      if (holder) return holder.user_id;
      pos = this.position(pos.reports_to);
    }
    return null;
  }
  deptHead(deptId: string): string | null {
    let dept = this.dept(deptId);
    while (dept) {
      if (dept.head_user_id) return dept.head_user_id;
      dept = dept.parent_id ? this.dept(dept.parent_id) : undefined;
    }
    return null;
  }
  usersWithRole(roleId: string, companyId: string | null, today: string): string[] {
    const out = new Set<string>();
    for (const a of this.data.assignments) {
      if (a.status === "ended" || a.start > today || (a.end && a.end < today)) continue;
      const pos = this.position(a.position_id);
      if (pos?.roles.includes(roleId) && (!companyId || a.company_id === companyId || this.companyTree(a.company_id).includes(companyId))) out.add(a.user_id);
    }
    for (const b of this.data.bindings) if (b.role_id === roleId && !b.revoked_at && b.valid_from <= today && (!b.valid_to || b.valid_to >= today) && (!companyId || !b.company_id || b.company_id === companyId)) out.add(b.user_id);
    return [...out].filter((id) => this.user(id)?.status === "active");
  }
  teamsOf(userId: string): Team[] {
    return this.data.teams.filter((t) => t.members.some((m) => m.user_id === userId));
  }
}
