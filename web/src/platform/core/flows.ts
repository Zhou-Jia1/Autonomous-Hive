// Cross-system business flows: who does what at each hand-off, which
// permission is required, what data moves, which states change, and how
// exceptions are handled. Rendered in the UI and the handoff docs.
export interface FlowStep { label: string; entity: string; action: string; dept: string; role: string; permission: string; transfers: string; state: string; exceptions: string[] }
export interface BusinessFlow { id: string; name: string; systems: string[]; summary: string; steps: FlowStep[]; demo: string[]; tests: string[]; gaps: string[] }

export const FLOWS: BusinessFlow[] = [
  {
    id: "o2c", name: "商机 → 报价 → 合同 → 销售订单 → 履约发货 → 开票 → 回款", systems: ["CRM", "ERP", "财务"],
    summary: "销售部门推进商机并报价；合同经 AI 风险预审与并行会签；订单校验信用并预留库存，缺货转计划部；仓库（制造公司）发运扣减库存并生成保修；应收组开票过账并核销收款、释放信用。",
    steps: [
      { label: "商机推进", entity: "crm.opportunity", action: "advance / win", dept: "销售部（商贸公司）", role: "sales_rep", permission: "crm.opportunity:advance", transfers: "客户（主数据引用）、预计金额、竞争对手", state: "初步接洽→需求确认→方案报价→商务谈判→赢单/输单", exceptions: ["进入方案报价需填写金额", "输单必须填写原因并计入竞争对手统计"] },
      { label: "报价与折扣审批", entity: "crm.quote", action: "submit → send → accept", dept: "销售部", role: "sales_rep → sales_manager/sales_director", permission: "crm.quote:submit / accept", transfers: "报价明细、折扣、税率", state: "草稿→审批中→已批准→已发送→客户接受", exceptions: ["行折扣 >15% 销售经理审批，>25% 再经销售总监", "过期报价不能发送或接受"] },
      { label: "合同评审与签署", entity: "crm.contract", action: "submit → sign → to_order", dept: "销售部 + 财务共享中心 + 计划部（会签）", role: "sales_manager / ar_accountant / planner / executive", permission: "crm.contract:submit / sign / to_order", transfers: "合同明细、付款条件、特殊条款", state: "草稿→评审中（AI 预审→经理→并行会签→大额总经理子流程）→已批准→已签署", exceptions: ["AI 只给风险建议不做审批", "金额 >100 万或 AI 高风险追加总经理签批", "终止合同关闭未发货订单"] },
      { label: "销售订单（信用+预留）", entity: "erp.sales_order", action: "submit → approve", dept: "销售部 → 应收组（信用）", role: "sales_rep → ar_accountant", permission: "erp.sales_order:submit", transfers: "客户、产品、交期、汇率锁定", state: "草稿→审批中→已批准（占用信用、预留库存）", exceptions: ["超信用或 >20 万进入应收信用审批", "缺货部分自动交接计划部并发出缺货事件"] },
      { label: "发货出库", entity: "erp.delivery", action: "pick → ship → deliver", dept: "仓储物流部（制造公司）", role: "warehouse_manager", permission: "erp.delivery:create / ship", transfers: "发货明细、批次、承运商、运单号", state: "待拣货→已拣货→已发运（扣减预留/可用库存、成本凭证、生成保修档案）→已签收（生成回访）", exceptions: ["可用+预留不足不能拣货，支持分批", "订单冻结/关闭时不能拣货", "跨法人发货的内部交易定价为待确认业务规则"] },
      { label: "开票", entity: "fin.ar_invoice", action: "issue", dept: "财务共享中心·应收组", role: "ar_accountant", permission: "fin.ar_invoice:create / issue", transfers: "已发货未开票数量、单价、税率", state: "草稿→已开具（应收/收入/销项凭证）", exceptions: ["开票数量不能超过已发货未开票数量", "已收款的发票不能红冲", "税控号由电子发票平台回写（外部依赖）"] },
      { label: "收款与核销", entity: "fin.receipt", action: "confirm", dept: "应收组 / 资金组", role: "ar_accountant", permission: "fin.receipt:confirm", transfers: "银行流水号、核销明细", state: "待确认→已确认（发票部分/全部收清、订单回款、释放信用、银行凭证）", exceptions: ["银行流水号唯一，防止重复入账", "核销超额被拒绝；未核销部分记预收，可退款"] },
    ],
    demo: ["以 张伟（销售代表）登录 → CRM / 报价单 新建 → 提交（折扣 ≤15% 自动通过）→ 发送 → 客户接受", "打开生成的合同 → 提交评审 → 以 李娜/罗敏/朱丹 在待办中批准 → 签署 → 生成销售订单", "以 黄鹤（仓库）在订单上“生成发货单”→ 拣货 → 发运", "以 罗敏（应收）在订单上“生成销售发票”→ 开具 → 新建收款单核销"],
    tests: ["tc-o2c"], gaps: ["内部交易（商贸公司销售制造公司库存）的转移定价与抵销分录需财务确认", "电子发票开具与税控回写需外部平台"],
  },
  {
    id: "p2p", name: "采购申请 → 审批 → 采购订单 → 收货 → 来料检验 → 入库 → 发票三单匹配 → 付款", systems: ["ERP", "MES/质量", "财务"],
    summary: "申请部门提交请购，按金额分级审批；采购部按供应商拆单（供应商须准入生效）；仓库收货进入待检库存；质量部判定后合格入可用、不合格隔离并生成 NCR；应付组三单匹配，出纳在职责分离下执行付款，银行回调确认。",
    steps: [
      { label: "采购申请", entity: "erp.purchase_request", action: "submit → to_order", dept: "需求部门 / 采购部", role: "buyer → dept_head/purchasing_manager/finance_director", permission: "erp.purchase_request:submit", transfers: "物料、数量、预估价、建议供应商", state: "草稿→审批中→已批准→已完成（全部下单）", exceptions: [">5 万采购经理、>20 万财务总监审批", "缺供应商的明细不能转单"] },
      { label: "采购订单", entity: "erp.purchase_order", action: "submit → confirm → receive", dept: "采购部", role: "buyer → purchasing_manager", permission: "erp.purchase_order:submit / erp.receipt:create", transfers: "供应商、价格、交期、收货仓", state: "草稿→审批中→已批准→供应商已确认→部分到货/已到货", exceptions: ["冻结/未准入供应商不能下单", "已收货订单不能作废，只能短收关闭"] },
      { label: "收货", entity: "erp.receipt", action: "post", dept: "仓储物流部", role: "warehouse_manager", permission: "erp.receipt:post", transfers: "实收数量、批次、破损", state: "草稿→已过账（待检库存、暂估凭证、生成来料检验）", exceptions: ["超收 >2% 拒绝", "已检验的收货不能冲销，改走采购退货"] },
      { label: "来料检验", entity: "mes.inspection", action: "start → record / concession", dept: "质量部", role: "inspector / quality_manager", permission: "mes.inspection:record", transfers: "合格/不合格数量、缺陷", state: "待检→检验中→已判定（合格放行到可用、不合格隔离、生成 NCR）", exceptions: ["合格+不合格必须等于送检数", "让步接收需质量经理与生产总监审批"] },
      { label: "采购发票三单匹配", entity: "fin.ap_invoice", action: "check → match / submit", dept: "应付组", role: "ap_accountant", permission: "fin.ap_invoice:check", transfers: "发票号、开票数量与单价", state: "草稿→（匹配通过）已确认应付 / （差异）差异审批", exceptions: ["数量 ≤ 检验合格未开票数", "单价差异 >2% 需审批", "同供应商发票号不可重复"] },
      { label: "付款", entity: "fin.payment", action: "submit → execute", dept: "应付组 → 财务总监 → 出纳", role: "ap_accountant → finance_director(/executive) → cashier", permission: "fin.payment:execute（制单人不可执行）", transfers: "收款账户（加密/脱敏）、付款明细", state: "草稿→审批中→待支付→支付处理中→（银行签名回调）已支付→已对账", exceptions: [">50 万需“大额付款”权限并经总经理", "付款合计必须等于明细", "银行回调验签、按流水号去重，失败进入重试/死信", "AI 不得执行付款"] },
    ],
    demo: ["以 杨帆（采购员）新建采购申请 → 提交 → 以 陈晨 审批 → 生成采购订单 → 提交审批 → 供应商确认", "以 黄鹤 在订单上生成收货单 → 过账", "以 郑琳（检验员）在待办交接中打开来料检验 → 开始 → 录入合格/不合格 → 提交判定", "以 许晴（应付）在订单上登记采购发票 → 三单匹配 → 确认应付 → 生成付款申请 → 提交", "以 沈清 审批后，以 宋雨（出纳）执行支付，约 2 秒后银行回调确认"],
    tests: ["tc-sod"], gaps: ["银企直连需银行开通与证书（外部依赖）", "价格差异的成本调整科目需财务确认"],
  },
  {
    id: "mto", name: "销售需求 → 生产计划（MRP）→ 物料需求 → 工单 → 领料 → 报工 → 完工检验 → 成品入库", systems: ["ERP", "MES", "质量"],
    summary: "缺货订单交接计划部；MRP 计算净需求与 BOM 展开并给出不可行交期；下达生成工单（锁定 BOM 版本快照）与缺料请购；工单齐套预留后发料、报工；完工检验合格入成品库并自动为缺货订单补预留。",
    steps: [
      { label: "MRP 运算", entity: "mes.plan", action: "run_mrp", dept: "计划部", role: "planner", permission: "mes.plan:run_mrp", transfers: "需求、可用库存、在制工单、安全库存、BOM、提前期", state: "草稿→已运算（净需求、缺料建议、不可行说明）", exceptions: ["缺少已发布 BOM 的产品报告不可行", "提前期不足给出最早可交付日期"] },
      { label: "下达", entity: "mes.plan", action: "release", dept: "计划部 → 采购部", role: "planner → purchasing_manager", permission: "mes.plan:release", transfers: "工单（产品/数量/BOM/工艺/车间）、缺料请购", state: "已运算→已下达", exceptions: ["计划数量为 0 时拒绝"] },
      { label: "工单下达（齐套）", entity: "mes.work_order", action: "release", dept: "计划部 → 仓库/车间", role: "planner", permission: "mes.work_order:release", transfers: "BOM 快照、成品批次号、物料预留", state: "已计划→已下达", exceptions: ["齐套不足默认拒绝；确认部分齐套后可下达"] },
      { label: "领料", entity: "mes.issue", action: "post", dept: "仓储物流部", role: "warehouse_manager", permission: "mes.issue:post", transfers: "物料、批次（先进先出）", state: "草稿→已发料（批次谱系、生产成本凭证）", exceptions: ["超定额 5% 需填写原因", "已有报工消耗的发料不能整单退料"] },
      { label: "报工", entity: "mes.report", action: "post", dept: "生产车间", role: "workshop_supervisor / operator", permission: "mes.report:post", transfers: "良品/报废/返工、工时、设备", state: "草稿→已确认（工单进度、生成完工检验/返工 NCR）", exceptions: ["累计报工不能超过已领料套数", "超计划 10% 拒绝", "报废需原因"] },
      { label: "完工检验与入库", entity: "mes.inspection", action: "record", dept: "质量部 → 仓库", role: "inspector", permission: "mes.inspection:record", transfers: "合格数、批次", state: "待检→已判定（成品入库、库存商品凭证、缺货订单补预留）", exceptions: ["不合格入不良品库并生成 NCR（返工/报废）"] },
    ],
    demo: ["以 朱丹（计划员）在“生产计划”中查看 MRP 结果与不可行说明", "打开工单 → 下达（勾选部分齐套）→ 以 黄鹤 生成领料单并过账", "以 孙强（车间主任）开工 → 生成报工单 → 确认报工", "以 郑琳 完成完工检验 → 在“MES / 生产追溯”中按成品批次查看谱系"],
    tests: [], gaps: ["有限产能排程（设备/工时负荷优化）未实现，仅提前期倒推", "PLC/设备数据采集需现场网关（外部依赖）"],
  },
  {
    id: "svc", name: "售后请求 → 服务工单 → 诊断（保修判定）→ 预约 → 维修 → 备件出库 → 结算 → 客户评价/回访", systems: ["售后", "ERP", "财务", "CRM"],
    summary: "售后经理分派工单并计算 SLA；工程师诊断时按序列号/批次与发货保修档案判定保内外；预约检查工程师冲突；维修领用备件扣减库存；保外收费生成应收发票草稿；无评价时自动安排 CRM 回访。",
    steps: [
      { label: "受理与分派", entity: "svc.ticket", action: "triage", dept: "售后服务部", role: "service_manager", permission: "svc.ticket:triage", transfers: "客户、产品、序列号、优先级", state: "新建→已分派（SLA 截止时间）", exceptions: ["未指定工程师不能分派", "SLA 超时由定时任务升级"] },
      { label: "诊断", entity: "svc.ticket", action: "diagnose", dept: "售后服务部", role: "service_engineer", permission: "svc.ticket:diagnose", transfers: "诊断结论、故障代码", state: "已分派→诊断中（保内/保外/待核实）", exceptions: ["序列号无保修档案时为“待核实”"] },
      { label: "预约上门", entity: "svc.appointment", action: "schedule", dept: "售后服务部", role: "service_engineer", permission: "svc.ticket:schedule", transfers: "时间段、地址、坐标", state: "诊断中→已预约", exceptions: ["工程师时间冲突拒绝并给出冲突预约"] },
      { label: "维修与备件", entity: "svc.repair", action: "issue_parts → complete", dept: "售后服务部 → 备件仓", role: "service_engineer", permission: "svc.repair:issue_parts", transfers: "备件、数量、保内标记", state: "草稿→备件已领用（扣减库存、售后成本凭证）→已完工", exceptions: ["备件库存不足拒绝领用", "维修单未完工不能结单"] },
      { label: "结算与评价", entity: "svc.ticket", action: "settle → close", dept: "售后服务部 → 应收组 → 销售", role: "service_manager", permission: "svc.ticket:settle", transfers: "收费明细（保外）", state: "已解决→已结算（生成应收发票草稿）→已关闭（无评价则生成回访）", exceptions: ["保内维修不收费"] },
    ],
    demo: ["以 曹宁（售后经理）新建服务工单 → 指定工程师 → 分派", "以 方舟（工程师）填写诊断 → 开始诊断 → 预约上门 → 开始维修 → 在维修单中添加备件并领用 → 完工 → 维修完成", "以 曹宁 结算 → 关闭"], tests: [], gaps: ["远程协助音视频需第三方 RTC（外部依赖）"],
  },
  {
    id: "h2r", name: "入职 → 组织任职 → 账号开通 → 考勤 → 薪资 → 离职与权限回收", systems: ["HR", "组织/权限", "财务"],
    summary: "人事从候选人生成入职单，审批后建档并开通平台账号、按岗位授予默认角色；考勤与请假影响排班与薪资；薪资按城市社保政策核算，经人力与财务审批后生成凭证与付款；离职回收任职、角色、委托，转交待办与单据，停用账号并保留历史。",
    steps: [
      { label: "录用与入职审批", entity: "hr.onboarding", action: "submit", dept: "人力资源部 + 用人部门", role: "hr_specialist → dept_head → hr_director", permission: "hr.onboarding:submit", transfers: "身份信息（加密/脱敏）、岗位、薪资（受限）", state: "草稿→审批中→已批准", exceptions: ["Offer 需面试评分 ≥3 并经人力总监审批"] },
      { label: "建档与开通账号", entity: "hr.onboarding", action: "provision", dept: "人力资源部 → 信息技术部（身份同步）", role: "hr_specialist", permission: "hr.onboarding:provision", transfers: "员工档案、平台账号、主岗任职（默认角色）", state: "已批准→账号已开通（幂等，重复执行不重复建号）", exceptions: ["工作邮箱已被占用拒绝", "岗位必须属于所选部门", "IdP 同步事件进入集成队列"] },
      { label: "考勤与请假", entity: "hr.leave", action: "submit", dept: "员工 → 直属上级 →（>3 天）部门负责人", role: "employee", permission: "hr.leave:submit", transfers: "假别、日期", state: "草稿→审批中→已批准（排班标记请假）", exceptions: ["移动打卡超出范围记异常", "撤销已批准请假恢复排班"] },
      { label: "薪资核算与发放", entity: "hr.payroll_run", action: "calculate → submit → pay", dept: "薪酬组 → 人力总监 → 财务总监 → 资金组", role: "payroll_specialist", permission: "hr.payroll_run:calculate / pay", transfers: "工资条（受限字段）、凭证、代发付款", state: "草稿→已核算→审批中→已批准→已发放", exceptions: ["同期已有审批中批次拒绝重复核算", "社保政策缺失拒绝", "核算人不能审批"] },
      { label: "调动/借调", entity: "hr.transfer", action: "submit", dept: "人力资源部", role: "hr_specialist", permission: "hr.transfer:submit", transfers: "目标岗位、生效/结束日期", state: "审批通过后结束原主岗、建立新任职（临时/兼岗带结束日期），权限按新岗位重新计算", exceptions: ["借调/代理必须有结束日期"] },
      { label: "离职与权限回收", entity: "hr.offboarding", action: "revoke → finish", dept: "人力资源部 → 安全/IT", role: "hr_specialist", permission: "hr.offboarding:revoke", transfers: "交接人", state: "已批准→权限已回收（结束任职、撤销角色与委托、转交待办与单据、停用账号）→完成", exceptions: ["交接人不能是本人", "历史单据与审计保留原操作人"] },
    ],
    demo: ["以 白露（人事）在“入职办理”中提交待审批的入职单 → 以 韩梅 审批 → 建档并开通账号", "退出后在身份列表中可看到新员工；登录后菜单按岗位默认角色显示", "以 白露 打开离职单（刘洋同事）→ 提交 → 审批 → 回收权限，查看回收结果"], tests: ["tc-perm-payroll"], gaps: ["个税累计预扣法与专项附加扣除需后端实现并按地区配置", "企业 IdP（OIDC/SAML）尚未提供"],
  },
  {
    id: "prj", name: "项目立项 → 计划（WBS/里程碑）→ 资源分配 → 执行（工时/任务）→ 费用归集 → 验收 → 财务结算", systems: ["项目", "人力", "财务"],
    summary: "项目经理立项并经项目总监（大额加财务总监）批准；WBS 任务与前置依赖、资源投入比例；工时审批按成本费率计入项目成本，项目费用报销审批后归集；任务全部完成方可提请验收；验收后结算生成剩余合同金额的应收发票并结转成本。",
    steps: [
      { label: "立项", entity: "pm.project", action: "submit", dept: "项目管理部", role: "project_manager → pmo_director(/finance_director)", permission: "pm.project:submit", transfers: "预算、客户、合同", state: "立项草稿→立项审批→已立项", exceptions: ["结束日期不能早于开始日期", "预算 >100 万需财务总监"] },
      { label: "计划与资源", entity: "pm.task", action: "start", dept: "项目管理部 + 资源部门", role: "project_manager", permission: "pm.task:start", transfers: "WBS、前置任务、投入比例与成本费率（财务字段）", state: "待开始→进行中", exceptions: ["前置任务未完成不能开始", "没有任务不能启动项目"] },
      { label: "工时与费用", entity: "pm.timesheet", action: "submit", dept: "项目成员 → 项目经理；财务", role: "employee / project_manager", permission: "pm.timesheet:submit", transfers: "工时、费用", state: "工时批准后计入实际工时与成本；报销完成后归集项目成本", exceptions: ["同日工时合计 >24 小时拒绝", "预算不足的报销被拒绝"] },
      { label: "验收", entity: "pm.project", action: "request_acceptance → accept", dept: "项目管理部 + 客户", role: "project_manager → pmo_director", permission: "pm.project:accept", transfers: "里程碑验收", state: "执行中→验收中→已验收", exceptions: ["存在未完成任务不能提请验收"] },
      { label: "财务结算", entity: "pm.project", action: "settle", dept: "项目管理部 → 财务", role: "project_manager", permission: "pm.project:settle", transfers: "合同未开票金额、项目成本", state: "已验收→已结算（应收发票草稿、成本结转凭证）→关闭", exceptions: ["未关联合同时只结转成本"] },
    ],
    demo: ["以 钱程（项目经理）打开“MES 二期实施”→ 甘特图查看进度与前置依赖", "以 邓凯 填报工时并提交 → 以 钱程 在待办中审批 → 项目实际成本增加", "完成剩余任务 → 提请验收 → 以 陆鸣 验收 → 结算"], tests: [], gaps: ["资源能力/技能匹配优化未实现，仅冲突检测"],
  },
];
