// Hire-to-retire: candidate → onboarding (org assignment + account
// provisioning) → attendance/scheduling → payroll → transfer → offboarding
// (access revocation, ownership hand-over). Sensitive fields are classified.
import { documentLifecycle, entity, F, flow, step } from "../meta.ts";

export const PEOPLE = [
  entity({
    key: "hr.employee", system: "hr", module: "hr", name: "员工档案", icon: "IdCard", path: "/hr/employees", master: true, scope: "company", owners: ["HR"],
    titleField: "name", codeField: "code", numbering: "EMP", features: ["HR-01", "HR-08", "MO-04"], seed: 0, importable: true, views: ["table", "cards"],
    relations: [{ entity: "hr.transfer", field: "employee", label: "调动记录" }, { entity: "hr.leave", field: "employee", label: "请假" }, { entity: "hr.review", field: "employee", label: "绩效" }, { entity: "hr.relation", field: "employee", label: "员工关系" }],
    fields: [
      F.code("code", "工号"), F.text("name", "姓名", { required: true, list: true }), F.enum("gender", "性别", "m:男|f:女", { list: true }), F.text("id_no", "身份证号", { sensitive: "pii", unique: true, pattern: "^\\d{17}[\\dX]$", patternMsg: "身份证号格式不正确" }),
      F.phone("phone", "手机"), F.email("email", "工作邮箱", { list: true }), F.date("birth_date", "出生日期", { sensitive: "pii" }), F.dept("dept", "部门", { required: true, list: true, filter: true }), F.text("position_name", "岗位", { system: true, list: true }),
      F.user("manager", "直属上级", { system: true }), F.date("hire_date", "入职日期", { required: true, list: true }), F.date("probation_end", "转正日期"), F.enum("employment_type", "用工类型", "full_time:全职|part_time:兼职|intern:实习|outsourced:外包", { list: true, filter: true, default: "full_time" }),
      F.date("contract_end", "合同到期", { list: true }), F.money("base_salary", "基本工资", { sensitive: "payroll" }), F.enum("social_city", "社保缴纳地", "shanghai:上海|hangzhou:杭州|wuxi:无锡|suzhou:苏州|shenzhen:深圳", { default: "shanghai" }),
      F.text("bank_account", "工资卡号", { sensitive: "credential" }), F.text("user_id", "平台账号", { system: true }),
    ],
    lifecycle: flow("onboarding", "onboarding:入职中:info:e|active:在职:success:e|leaving:离职中:warning|left:已离职:muted:t|suspended:停薪留职:warning", [step("activate", "确认入职", ["onboarding"], "active", { internal: true }), step("suspend", "停薪留职", ["active"], "suspended", { reason: true, sensitive: true }), step("resume", "复职", ["suspended"], "active")]),
    dedupe: [["id_no"]],
  }),
  entity({
    key: "hr.job", system: "hr", module: "hr", name: "职位体系", icon: "Briefcase", path: "/hr/jobs", master: true, scope: "tenant", owners: ["HR"],
    titleField: "name", codeField: "code", features: ["HR-09"], seed: 8,
    fields: [F.text("code", "职位编码", { required: true, unique: true, list: true }), F.text("name", "职位名称", { required: true, list: true }), F.enum("family", "职族", "mgmt:管理|tech:技术|prod:生产|sales:营销|func:职能", { list: true, filter: true }), F.enum("level", "职级", "P1|P2|P3|P4|M1|M2|M3|M4|M5", { list: true }), F.int("headcount", "编制", { min: 0, list: true }), F.int("filled", "在编", { system: true, list: true }), F.area("requirements", "任职要求")],
  }),
  entity({
    key: "hr.candidate", system: "hr", module: "hr", name: "招聘候选人", icon: "UserSearch", path: "/hr/candidates", scope: "company", owners: ["HR-REC"],
    titleField: "name", features: ["HR-02"], seed: 0, views: ["table", "board"], boardField: "state",
    fields: [F.text("name", "姓名", { required: true, list: true }), F.ref("job", "应聘职位", "hr.job", { required: true, list: true }), F.dept("dept", "用人部门", { required: true, list: true }), F.phone("phone", "电话"), F.email("email", "邮箱", { sensitive: "pii" }), F.enum("source", "渠道", "boss:招聘网站|referral:内推|campus:校招|headhunter:猎头", { list: true, filter: true }), F.rating("score", "面试评分", { list: true }), F.money("expected_salary", "期望薪资", { sensitive: "confidential" }), F.text("resume", "简历附件"), F.ref("onboarding", "入职单", "hr.onboarding", { system: true })],
    lifecycle: flow("applied", "applied:已投递:info:e|screening:筛选:info:e|interview:面试中:progress:e|offer:已发 Offer:progress|hired:已录用:success:t|rejected:未通过:muted:t|withdrawn:候选人放弃:muted:t", [
      step("advance", "推进", ["applied", "screening"], "@next", { tone: "primary" }), step("offer", "发放 Offer", ["interview"], "offer", { workflow: "offer", guard: "score >= 3", guardMsg: "面试评分需不低于 3 分" }),
      step("approve", "Offer 批准", ["offer"], "offer", { internal: true }), step("hire", "接受 Offer→创建入职", ["offer"], "hired", { tone: "primary", effect: "candidate.hire" }),
      step("reject", "不予录用", ["applied", "screening", "interview", "offer"], "rejected", { reason: true }), step("withdraw", "候选人放弃", ["offer", "interview"], "withdrawn", { reason: true }),
    ]),
  }),
  entity({
    key: "hr.onboarding", system: "hr", module: "hr", name: "入职办理", icon: "UserPlus", path: "/hr/onboardings", scope: "company", owners: ["HR"],
    titleField: "name", codeField: "code", numbering: "ONB", features: ["HR-01", "CORE-01", "CORE-02"], seed: 0,
    fields: [
      F.code("code", "入职单号"), F.text("name", "姓名", { required: true, list: true }), F.ref("candidate", "候选人", "hr.candidate"), F.company("company", "入职公司", { required: true, list: true }), F.dept("dept", "部门", { required: true, list: true }),
      F.text("position_id", "岗位（组织架构）", { required: true, help: "决定默认角色与数据范围" }), F.date("start_date", "入职日期", { required: true, list: true }), F.money("base_salary", "基本工资", { sensitive: "payroll" }), F.text("id_no", "身份证号", { sensitive: "pii", required: true, pattern: "^\\d{17}[\\dX]$", patternMsg: "身份证号格式不正确" }),
      F.email("email", "工作邮箱", { required: true }), F.json("checklist", "入职清单", { system: true }), F.ref("employee", "员工档案", "hr.employee", { system: true, list: true }), F.text("user_id", "平台账号", { system: true, list: true }),
    ],
    lifecycle: documentLifecycle({ workflow: "onboarding", complete: true, extraStates: { provisioned: { label: "账号已开通", tone: "info", locked: true } }, extra: [step("provision", "建档并开通账号", ["approved"], "provisioned", { tone: "primary", effect: "hr.provision", sensitive: true }), step("finish", "完成入职", ["provisioned"], "completed", { effect: "hr.onboard_complete" })] }),
  }),
  entity({
    key: "hr.transfer", system: "hr", module: "hr", name: "调动与借调", icon: "Shuffle", path: "/hr/transfers", scope: "company", owners: ["HR"],
    titleField: "code", codeField: "code", numbering: "TRF", features: ["HR-09", "CORE-02", "AC-06"], seed: 0,
    fields: [F.code("code", "调动单号"), F.ref("employee", "员工", "hr.employee", { required: true, list: true }), F.enum("type", "类型", "transfer:调岗|promotion:晋升|temporary:临时借调|concurrent:兼任|acting:代理", { required: true, list: true, filter: true }), F.text("from_position", "原岗位", { system: true, list: true }), F.text("to_position_id", "目标岗位", { required: true }), F.date("effective_date", "生效日期", { required: true, list: true }), F.date("end_date", "结束日期", { requiredIf: "type == 'temporary' || type == 'acting'" }), F.area("reason", "原因", { required: true })],
    lifecycle: documentLifecycle({ workflow: "transfer", approveEffect: "hr.transfer" }),
  }),
  entity({
    key: "hr.offboarding", system: "hr", module: "hr", name: "离职办理", icon: "UserMinus", path: "/hr/offboardings", scope: "company", owners: ["HR"],
    titleField: "code", codeField: "code", numbering: "OFB", features: ["HR-11", "CORE-01", "AC-10"], seed: 0,
    fields: [F.code("code", "离职单号"), F.ref("employee", "员工", "hr.employee", { required: true, list: true }), F.enum("type", "离职类型", "resign:主动离职|terminate:解除|retire:退休|contract_end:合同到期", { required: true, list: true }), F.date("last_day", "最后工作日", { required: true, list: true }), F.user("handover_to", "工作交接人", { required: true, list: true }), F.money("final_pay", "离职结算", { sensitive: "payroll" }), F.json("revocation", "权限回收结果", { system: true }), F.area("reason", "原因")],
    lifecycle: documentLifecycle({ workflow: "offboarding", complete: true, extraStates: { revoked: { label: "权限已回收", tone: "info", locked: true } }, extra: [step("revoke", "回收权限并交接", ["approved"], "revoked", { tone: "primary", effect: "hr.revoke", sensitive: true, confirm: "将结束岗位任职、回收角色/委托、转交其待办与单据负责人，并停用账号。" }), step("finish", "完成离职", ["revoked"], "completed", { effect: "hr.offboard_complete" })] }),
  }),
  entity({
    key: "hr.leave", system: "hr", module: "hr", name: "请假", icon: "Plane", path: "/hr/leaves", scope: "department", owners: ["HR"],
    titleField: "code", codeField: "code", numbering: "LV", features: ["HR-07", "MO-08", "SCH-06"], seed: 0, views: ["table", "calendar"], dateField: "start",
    fields: [F.code("code", "请假单号"), F.user("employee", "员工", { required: true, list: true, defaultExpr: "$user.id" }), F.enum("type", "假别", "annual:年假|sick:病假|personal:事假|marriage:婚假|maternity:产假|comp:调休", { required: true, list: true, filter: true }), F.date("start", "开始日期", { required: true, list: true }), F.date("end", "结束日期", { required: true, list: true }), F.num("days", "天数", { formula: "DATEDIFF(end, start) + 1", list: true }), F.area("reason", "事由", { required: true })],
    lifecycle: documentLifecycle({ workflow: "leave", approveEffect: "leave.approve", cancelEffect: "leave.cancel" }),
  }),
  entity({
    key: "hr.attendance", system: "hr", module: "hr", name: "考勤打卡", icon: "Fingerprint", path: "/hr/attendance", scope: "department", owners: ["HR-PAY"],
    titleField: "date", features: ["HR-07", "MO-02", "MO-08", "SCH-06", "XD-10"], seed: 0, attachments: false,
    fields: [F.user("user", "员工", { required: true, list: true }), F.date("date", "日期", { required: true, list: true }), F.time("check_in", "上班打卡", { list: true }), F.time("check_out", "下班打卡", { list: true }), F.enum("source", "来源", "mobile:移动打卡|kiosk:考勤机|manual:补卡", { list: true }), F.geo("geo", "打卡位置"), F.num("distance_m", "距办公点（米）", { system: true }), F.enum("status", "结果", "normal:正常:success|late:迟到:warning|early:早退:warning|absent:缺勤:danger|leave:请假:info|out_of_range:范围外:danger", { system: true, list: true, filter: true }), F.num("work_hours", "工时", { system: true, list: true }), F.num("overtime_hours", "加班", { system: true })],
  }),
  entity({
    key: "hr.payroll_run", system: "hr", module: "hr", name: "薪资核算批次", icon: "Calculator", path: "/hr/payroll-runs", scope: "company", owners: ["HR-PAY", "FIN"],
    titleField: "period", codeField: "code", numbering: "PAYR", features: ["HR-05", "HR-06", "FIN-01"], seed: 0,
    lines: { key: "lines", label: "工资条", min: 0, fields: [F.text("employee", "员工"), F.money("base", "基本工资", { sensitive: "payroll" }), F.money("overtime", "加班费", { sensitive: "payroll" }), F.money("deduction", "缺勤扣款", { sensitive: "payroll" }), F.money("social_ee", "社保个人", { sensitive: "payroll" }), F.money("housing_ee", "公积金个人", { sensitive: "payroll" }), F.money("tax", "个税", { sensitive: "payroll" }), F.money("net", "实发", { sensitive: "payroll" }), F.money("employer_cost", "企业成本", { sensitive: "payroll" })] },
    fields: [F.code("code", "批次号"), F.text("period", "薪资期间", { required: true, list: true, pattern: "^\\d{4}-\\d{2}$", patternMsg: "格式 YYYY-MM" }), F.int("headcount", "人数", { system: true, list: true }), F.money("total_net", "实发合计", { system: true, list: true, sensitive: "payroll" }), F.money("total_cost", "人工成本", { system: true, sensitive: "payroll" }), F.user("calculated_by", "核算人", { system: true }), F.text("rule_version", "计算规则版本", { system: true })],
    lifecycle: flow("draft", "draft:草稿:muted:e|calculated:已核算:info|pending_approval:审批中:progress|approved:已批准:success:l|paid:已发放:success:t|rejected:已驳回:danger:e", [
      step("calculate", "核算", ["draft", "calculated", "rejected"], "calculated", { tone: "primary", effect: "payroll.calculate" }),
      step("submit", "提交审批", ["calculated"], "pending_approval", { workflow: "payroll" }),
      step("approve", "批准", ["pending_approval"], "approved", { internal: true, sod: "submitter" }), step("reject", "驳回", ["pending_approval"], "rejected", { internal: true, reason: true }),
      step("pay", "发放（生成付款与凭证）", ["approved"], "paid", { tone: "primary", sensitive: true, effect: "payroll.pay" }),
    ]),
  }),
  entity({
    key: "hr.insurance", system: "hr", module: "hr", name: "社保公积金政策", icon: "ShieldCheck", path: "/hr/insurance-policies", scope: "tenant", owners: ["HR-PAY"],
    titleField: "city", features: ["HR-06"], seed: 0,
    fields: [F.enum("city", "城市", "shanghai:上海|hangzhou:杭州|wuxi:无锡|suzhou:苏州|shenzhen:深圳", { required: true, list: true }), F.date("effective_from", "生效日期", { required: true, list: true }), F.money("base_min", "缴费基数下限", { list: true }), F.money("base_max", "缴费基数上限", { list: true }), F.pct("pension_ee", "养老个人%"), F.pct("medical_ee", "医疗个人%"), F.pct("unemployment_ee", "失业个人%"), F.pct("housing_ee", "公积金个人%"), F.pct("employer_total", "单位合计%", { list: true })],
    dedupe: [["city", "effective_from"]],
  }),
  entity({
    key: "hr.training", system: "hr", module: "hr", name: "培训", icon: "GraduationCap", path: "/hr/trainings", scope: "company", owners: ["HR-REC"],
    titleField: "name", features: ["HR-03"], seed: 5, views: ["table", "calendar"], dateField: "start",
    fields: [F.text("name", "课程", { required: true, list: true }), F.enum("type", "类型", "induction:入职|safety:安全|skill:技能|mgmt:管理|compliance:合规", { list: true, filter: true }), F.user("trainer", "讲师", { list: true }), F.date("start", "开始", { required: true, list: true }), F.num("hours", "学时", { min: 0, list: true }), F.money("cost", "费用"), F.tags("participants", "参训人员"), F.rating("evaluation", "评估", { list: true })],
    lifecycle: flow("planned", "planned:计划:info:e|ongoing:进行中:progress:e|completed:已完成:success:l|cancelled:已取消:muted:t", [step("start", "开课", ["planned"], "ongoing"), step("complete", "结课", ["ongoing"], "completed", { tone: "primary" }), step("cancel", "取消", ["planned"], "cancelled", { reason: true })]),
  }),
  entity({
    key: "hr.review", system: "hr", module: "hr", name: "绩效考核", icon: "Award", path: "/hr/reviews", scope: "department", owners: ["HR"],
    titleField: "period", features: ["HR-04"], seed: 0,
    fields: [F.ref("employee", "员工", "hr.employee", { required: true, list: true }), F.text("period", "考核周期", { required: true, list: true }), F.num("self_score", "自评", { min: 0, max: 100 }), F.num("manager_score", "上级评分", { min: 0, max: 100, list: true }), F.enum("rating", "等级", "S:S 卓越|A:A 优秀|B:B 达标|C:C 待改进|D:D 不合格", { list: true, filter: true }), F.area("comments", "评语")],
    lifecycle: flow("self_review", "self_review:自评:info:e|manager_review:上级评估:progress:e|calibrated:校准完成:success:l|closed:已归档:neutral:t", [step("submit_self", "提交自评", ["self_review"], "manager_review", { tone: "primary" }), step("submit_manager", "提交评估", ["manager_review"], "calibrated", { guard: "manager_score != null && rating != null", guardMsg: "请填写上级评分与等级" }), step("close", "归档", ["calibrated"], "closed")]),
  }),
  entity({
    key: "hr.relation", system: "hr", module: "hr", name: "员工关系", icon: "HeartHandshake", path: "/hr/relations", scope: "company", owners: ["HR"],
    titleField: "subject", features: ["HR-08"], seed: 0,
    fields: [F.ref("employee", "员工", "hr.employee", { required: true, list: true }), F.enum("type", "类型", "contract:劳动合同|renewal:续签|dispute:劳动争议|care:员工关怀|reward:奖励|penalty:处分", { required: true, list: true, filter: true }), F.text("subject", "事项", { required: true, list: true }), F.date("date", "日期", { required: true, list: true }), F.area("content", "内容", { sensitive: "confidential" })],
    lifecycle: documentLifecycle({ workflow: "generic_approval", complete: true }),
  }),
  entity({
    key: "hr.succession", system: "hr", module: "hr", name: "人才梯队", icon: "Layers", path: "/hr/succession", scope: "company", owners: ["HR"],
    titleField: "position", features: ["HR-10"], seed: 0,
    fields: [F.text("position", "关键岗位", { required: true, list: true }), F.user("incumbent", "现任", { list: true }), F.user("successor", "继任者", { required: true, list: true }), F.enum("readiness", "准备度", "now:随时可接任:success|1_2y:1-2 年:info|3y:3 年以上:warning", { list: true, filter: true }), F.enum("risk", "流失风险", "low:低|medium:中|high:高", { list: true }), F.area("plan", "发展计划", { sensitive: "confidential" })],
  }),
  entity({
    key: "sched.shift", system: "sched", module: "sched", name: "班次", icon: "Clock", path: "/sched/shifts", master: true, scope: "company", owners: ["HR-PAY", "PROD"],
    titleField: "name", codeField: "code", features: ["SCH-02"], seed: 0,
    fields: [F.text("code", "班次代码", { required: true, unique: true, list: true }), F.text("name", "名称", { required: true, list: true }), F.time("start", "上班", { required: true, list: true }), F.time("end", "下班", { required: true, list: true }), F.int("break_minutes", "休息（分钟）", { min: 0, default: 60 }), F.bool("overnight", "跨天", { list: true }), F.num("hours", "工时", { list: true, system: true }), F.color("color", "颜色"), F.int("min_staff", "最少在岗", { min: 0, list: true })],
  }),
  entity({
    key: "sched.roster", system: "sched", module: "sched", name: "排班记录", icon: "CalendarDays", path: "/sched/rosters", scope: "department", owners: ["PROD", "HR-PAY"],
    titleField: "date", features: ["SCH-03", "SCH-01", "SCH-09"], seed: 0, attachments: false,
    fields: [F.user("user", "员工", { required: true, list: true }), F.date("date", "日期", { required: true, list: true }), F.ref("shift", "班次", "sched.shift", { required: true, list: true }), F.enum("source", "来源", "auto:自动排班|manual:手工|swap:换班|template:模板", { list: true }), F.bool("locked", "锁定（不被自动排班覆盖）"), F.text("note", "备注")],
    dedupe: [["user", "date"]],
  }),
  entity({
    key: "sched.holiday", system: "sched", module: "sched", name: "节假日", icon: "PartyPopper", path: "/sched/holidays", scope: "tenant", owners: ["HR"],
    titleField: "name", features: ["SCH-04"], seed: 0,
    fields: [F.date("date", "日期", { required: true, unique: true, list: true }), F.text("name", "名称", { required: true, list: true }), F.enum("type", "类型", "holiday:法定假日|workday:调休上班|company:公司假日", { required: true, list: true }), F.enum("region", "适用地区", "cn:全国|shanghai:上海|suzhou:苏州", { default: "cn" })],
  }),
  entity({
    key: "sched.swap", system: "sched", module: "sched", name: "换班申请", icon: "Repeat", path: "/sched/swaps", scope: "department", owners: ["PROD"],
    titleField: "code", codeField: "code", numbering: "SW", features: ["SCH-05"], seed: 0,
    fields: [F.code("code", "申请号"), F.user("requester", "申请人", { required: true, list: true, defaultExpr: "$user.id" }), F.user("counterpart", "换班对象", { required: true, list: true }), F.date("date", "原班日期", { required: true, list: true }), F.date("counter_date", "对方班日期", { required: true, list: true }), F.area("reason", "原因", { required: true })],
    lifecycle: documentLifecycle({ workflow: "shift_swap", approveEffect: "swap.apply" }),
  }),
  entity({
    key: "sched.template", system: "sched", module: "sched", name: "排班模板", icon: "LayoutTemplate", path: "/sched/templates", scope: "company", owners: ["PROD", "HR-PAY"],
    titleField: "name", features: ["SCH-10"], seed: 0,
    fields: [F.text("name", "模板名称", { required: true, list: true }), F.dept("dept", "适用部门", { list: true }), F.enum("pattern", "轮转模式", "fixed_day:固定白班|two_shift:两班倒|three_shift:三班倒|four_three:四班三运转", { required: true, list: true }), F.json("coverage", "每班最少人数", { help: "如 {\"D\":3,\"N\":2}" }), F.int("max_consecutive", "最多连续上班天数", { default: 6, min: 1 }), F.int("min_rest_hours", "班间最短休息（小时）", { default: 11, min: 0 })],
  }),
];
