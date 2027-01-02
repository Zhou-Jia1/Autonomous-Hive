import type { Caste } from '../../protocol/schema';

/** Synthetic demo content. Everything here is fictional placeholder text. */

export const OBJECTIVES = [
  "审查支付代码库中的依赖许可证",
  "汇总上季度故障复盘",
  "制定计费服务迁移方案",
  "排查检索服务 P95 延迟的根因",
  "处理夜间积压的支持工单",
  "更新新工程师入职指南",
  "比较目录 API 的三种缓存策略",
  "编写跨区域故障切换手册",
  "归类上一版本的移动端崩溃报告",
  "使用标准样本评估摘要模型",
  "梳理各服务的数据保留要求",
  "编写第一版搜索 API 的停用公告",
  "从试用账户运行数据中识别流失信号",
  "核对使用计量与账单总额",
  "使用内部查询对比向量模型性能",
  "审查分析数据仓库的访问策略",
] as const;

export const TASKS: Record<Exclude<Caste, 'orchestrator'>, readonly string[]> = {
  scout: [
    "调研既有工作与内部记录",
    "梳理相关数据来源",
    "收集约束与需求",
    "检查近期变更记录",
    "确认负责人及升级处理渠道",
    "收集可比较的性能基准",
  ],
  forager: [
    "查询运行指标库",
    "获取最近 24 小时日志",
    "检索文档索引",
    "调用工单接口",
    "执行测试分片",
    "获取依赖清单",
    "抽取 200 条样本记录",
    "导出仪表盘数据",
  ],
  builder: [
    "编写调查报告初稿",
    "综合形成建议",
    "编写修复提案",
    "整理事件时间线",
    "制作对照表",
    "拟定上线方案",
  ],
  guard: [
    "核验引用与来源",
    "检查策略合规性",
    "对初稿进行对抗审查",
    "交叉核验报告数据",
    "检查回归问题",
  ],
  keeper: [
    "检索相关历史经验",
    "为新成果建立索引",
    "压缩工作上下文",
    "将摘要写入长期记忆",
  ],
};

export const QUERIES: Record<Caste, readonly Caste[]> = {
  orchestrator: ['keeper'],
  scout: ['keeper', 'forager'],
  forager: ['scout', 'keeper'],
  builder: ['scout', 'keeper', 'forager'],
  guard: ['builder', 'scout'],
  keeper: ['scout'],
};

export const FAILURES = [
  "工具网关等待 30 秒后超时",
  "上游返回的 JSON 格式无效",
  "上下文超出限制，需要拆分任务",
  "来源文档不可用",
  "数据交叉核验未通过",
  "外部 API 正在限流",
];

export const LOGS: { level: 'info' | 'warn'; caste: Caste; text: string }[] = [
  { level: 'info', caste: 'orchestrator', text: "已向空闲工蜂重新分配排队工作" },
  { level: 'info', caste: 'keeper', text: "上下文已使用 71%，正在压缩历史记忆" },
  { level: 'warn', caste: 'forager', text: "工具网关接近速率限制，已使用 82%" },
  { level: 'info', caste: 'scout', text: "已命中历史调研缓存，跳过重复获取" },
  { level: 'warn', caste: 'guard', text: "低置信度结论已标记为待复核" },
  { level: 'info', caste: 'builder', text: "初稿已拆成 3 部分并行评审" },
];

export const MODELS: Record<Caste, readonly string[]> = {
  orchestrator: ['hx-large'],
  scout: ['hx-medium', 'hx-small'],
  forager: ['hx-small'],
  builder: ['hx-large', 'hx-medium'],
  guard: ['hx-medium'],
  keeper: ['hx-small'],
};

export const CASTE_PREFIX: Record<Caste, string> = {
  orchestrator: 'orc',
  scout: 'sct',
  forager: 'frg',
  builder: 'bld',
  guard: 'grd',
  keeper: 'kpr',
};

export const CASTE_NAME: Record<Caste, string> = {
  orchestrator: "协调蜂",
  scout: "侦察蜂",
  forager: "采集蜂",
  builder: "构建蜂",
  guard: "验证蜂",
  keeper: "记忆蜂",
};
