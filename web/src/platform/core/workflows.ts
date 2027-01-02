// Seeded, published workflow definitions referenced by entity lifecycles.
import type { AssigneeSpec, WfDefinition, WfEdge, WfNode } from "./workflow.ts";

interface Step { name: string; assignee: AssigneeSpec; when?: string; whenLabel?: string; mode?: WfNode["mode"]; timeout?: number; escalate?: AssigneeSpec }

const role = (value: string): AssigneeSpec => ({ kind: "role", value });
const manager = (levels = 1): AssigneeSpec => ({ kind: "manager", levels });
const deptHead: AssigneeSpec = { kind: "dept_head" };
const STAMP = "2026-10-01T09:00:00+08:00";

function chain(key: string, name: string, entity: string | null, steps: Step[], cc?: AssigneeSpec): WfDefinition {
  const nodes: WfNode[] = [{ id: "start", type: "start", name: "提交" }];
  const edges: WfEdge[] = [];
  let entry = "end";
  if (cc) {
    nodes.push({ id: "cc", type: "notify", name: "抄送", assignee: cc });
    edges.push({ id: "e-cc", from: "cc", to: "end" });
    entry = "cc";
  }
  for (let i = steps.length - 1; i >= 0; i--) {
    const s = steps[i];
    const aid = `a${i + 1}`;
    nodes.push({ id: aid, type: "approval", name: s.name, assignee: s.assignee, mode: s.mode ?? "any", timeoutHours: s.timeout ?? 48, remindHours: 24, escalateTo: s.escalate ?? manager(2) });
    edges.push({ id: `e-${aid}`, from: aid, to: entry });
    if (s.when) {
      const cid = `c${i + 1}`;
      nodes.push({ id: cid, type: "condition", name: s.whenLabel ?? "条件判断" });
      edges.push({ id: `e-${cid}-y`, from: cid, to: aid, condition: s.when, label: "需要" }, { id: `e-${cid}-n`, from: cid, to: entry, isDefault: true, label: "跳过" });
      entry = cid;
    } else entry = aid;
  }
  edges.push({ id: "e-start", from: "start", to: entry });
  nodes.push({ id: "end", type: "end", name: "通过", outcome: "approved" });
  return { key, name, entity, version: 1, status: "published", nodes, edges, updated_at: STAMP, updated_by: "u-admin", published_at: STAMP, changelog: "初始版本" };
}

const contractReview: WfDefinition = {
  key: "contract_review", name: "销售合同评审", entity: "crm.contract", version: 1, status: "published", updated_at: STAMP, updated_by: "u-admin", published_at: STAMP, changelog: "含 AI 风险预审、并行会签与大额子流程",
  nodes: [
    { id: "start", type: "start", name: "提交", x: 0, y: 160 },
    { id: "ai", type: "ai", name: "AI 条款风险预审", goal: "识别付款条件、交期、违约责任中的异常条款，输出风险等级与依据", x: 180, y: 160 },
    { id: "mgr", type: "approval", name: "销售经理审核", assignee: manager(1), mode: "any", timeoutHours: 24, remindHours: 8, escalateTo: role("sales_director"), x: 380, y: 160 },
    { id: "fork", type: "parallel", name: "并行会签", x: 580, y: 160 },
    { id: "fin", type: "approval", name: "财务信用与付款条件", assignee: role("ar_accountant"), mode: "any", timeoutHours: 24, escalateTo: role("finance_director"), x: 780, y: 60 },
    { id: "ops", type: "approval", name: "交付可行性（计划部）", assignee: role("planner"), mode: "any", timeoutHours: 24, escalateTo: role("production_director"), x: 780, y: 260 },
    { id: "join", type: "join", name: "会签汇聚", x: 980, y: 160 },
    { id: "big", type: "condition", name: "金额 / AI 风险判断", x: 1160, y: 160 },
    { id: "exec", type: "subprocess", name: "总经理签批（子流程）", subprocess: "executive_signoff", x: 1360, y: 60 },
    { id: "end", type: "end", name: "评审通过", outcome: "approved", x: 1560, y: 160 },
  ],
  edges: [
    { id: "e1", from: "start", to: "ai" }, { id: "e2", from: "ai", to: "mgr" }, { id: "e3", from: "mgr", to: "fork" },
    { id: "e4", from: "fork", to: "fin" }, { id: "e5", from: "fork", to: "ops" }, { id: "e6", from: "fin", to: "join" }, { id: "e7", from: "ops", to: "join" }, { id: "e8", from: "join", to: "big" },
    { id: "e9", from: "big", to: "exec", condition: "total > 1000000 || ai.risk == 'high'", label: "大额或高风险" }, { id: "e10", from: "big", to: "end", isDefault: true, label: "常规" }, { id: "e11", from: "exec", to: "end" },
  ],
};

export const WORKFLOWS: WfDefinition[] = [
  chain("generic_approval", "通用审批", null, [{ name: "直属上级审批", assignee: manager(1) }]),
  chain("executive_signoff", "总经理签批", null, [{ name: "总经理签批", assignee: role("executive"), timeout: 72 }]),
  chain("quote_discount", "报价折扣审批", "crm.quote", [
    { name: "销售经理审批", assignee: role("sales_manager"), when: "max_discount > 15", whenLabel: "折扣 > 15%？" },
    { name: "销售总监审批", assignee: role("sales_director"), when: "max_discount > 25", whenLabel: "折扣 > 25%？" },
  ]),
  contractReview,
  chain("sales_order_credit", "销售订单信用审批", "erp.sales_order", [{ name: "应收信用审核", assignee: role("ar_accountant"), when: "credit_hold == true || total > 200000", whenLabel: "超信用或大额？", escalate: role("finance_director") }]),
  chain("purchase_request", "采购申请审批", "erp.purchase_request", [
    { name: "部门负责人审批", assignee: deptHead },
    { name: "采购经理审批", assignee: role("purchasing_manager"), when: "total > 50000", whenLabel: "金额 > 5 万？" },
    { name: "财务总监审批", assignee: role("finance_director"), when: "total > 200000", whenLabel: "金额 > 20 万？" },
  ]),
  chain("purchase_order", "采购订单审批", "erp.purchase_order", [{ name: "采购经理审批", assignee: role("purchasing_manager") }, { name: "财务总监审批", assignee: role("finance_director"), when: "total > 300000", whenLabel: "金额 > 30 万？" }]),
  chain("supplier_admission", "供应商准入", "mdm.supplier", [{ name: "采购经理评估", assignee: role("purchasing_manager") }, { name: "质量资质审核", assignee: role("quality_manager") }]),
  chain("engineering_change", "工程变更（BOM/工艺）", null, [{ name: "生产总监审核", assignee: role("production_director") }, { name: "质量会签", assignee: role("quality_manager") }]),
  chain("qc_concession", "让步接收审批", "mes.inspection", [{ name: "质量经理审批", assignee: role("quality_manager") }, { name: "生产总监确认", assignee: role("production_director") }]),
  chain("payment", "付款审批", "fin.payment", [{ name: "财务总监审批", assignee: role("finance_director"), timeout: 24 }, { name: "总经理审批", assignee: role("executive"), when: "amount_base > 500000", whenLabel: "超过 50 万？" }]),
  chain("expense", "费用报销审批", "fin.expense", [{ name: "直属上级审批", assignee: manager(1) }, { name: "应付会计审核", assignee: role("ap_accountant") }, { name: "财务总监审批", assignee: role("finance_director"), when: "amount > 5000", whenLabel: "超过 5000 元？" }]),
  chain("leave", "请假审批", "hr.leave", [{ name: "直属上级审批", assignee: manager(1), timeout: 24 }, { name: "部门负责人审批", assignee: deptHead, when: "days > 3", whenLabel: "超过 3 天？" }, { name: "人力资源备案审批", assignee: role("hr_specialist"), when: "days > 10", whenLabel: "超过 10 天？" }], role("hr_specialist")),
  chain("transfer", "调动审批", "hr.transfer", [{ name: "原上级审批", assignee: manager(1) }, { name: "人力资源审核", assignee: role("hr_specialist") }, { name: "人力资源总监审批", assignee: role("hr_director"), when: "type == 'promotion' || type == 'concurrent'", whenLabel: "晋升/兼任？" }]),
  chain("onboarding", "入职审批", "hr.onboarding", [{ name: "用人部门负责人", assignee: deptHead }, { name: "人力资源总监", assignee: role("hr_director") }]),
  chain("offboarding", "离职审批", "hr.offboarding", [{ name: "直属上级确认交接", assignee: manager(1) }, { name: "人力资源审核", assignee: role("hr_specialist") }]),
  chain("offer", "Offer 审批", "hr.candidate", [{ name: "人力资源总监", assignee: role("hr_director") }]),
  chain("payroll", "薪资发放审批", "hr.payroll_run", [{ name: "人力资源总监审批", assignee: role("hr_director") }, { name: "财务总监审批", assignee: role("finance_director") }]),
  chain("shift_swap", "换班审批", "sched.swap", [{ name: "换班对象同意", assignee: { kind: "field", value: "counterpart" }, timeout: 12 }, { name: "班组长审批", assignee: manager(1) }]),
  chain("timesheet", "工时审批", "pm.timesheet", [{ name: "项目经理审批", assignee: { kind: "role", value: "project_manager" } }]),
  chain("project_initiation", "项目立项", "pm.project", [{ name: "项目总监审批", assignee: role("pmo_director") }, { name: "财务总监审批", assignee: role("finance_director"), when: "budget > 1000000", whenLabel: "预算 > 100 万？" }]),
  chain("project_acceptance", "项目验收", "pm.project", [{ name: "项目总监确认", assignee: role("pmo_director") }]),
  chain("official_document", "公文审批", "oa.document", [{ name: "部门负责人核稿", assignee: deptHead }, { name: "行政部审核", assignee: role("admin_officer") }, { name: "总经理签发", assignee: role("executive"), when: "security == 'confidential' || doc_type == 'decision'", whenLabel: "机密或决定？" }]),
  chain("seal", "用印审批", "oa.seal_request", [{ name: "部门负责人审批", assignee: deptHead }, { name: "行政主管审批", assignee: role("admin_officer") }]),
];
