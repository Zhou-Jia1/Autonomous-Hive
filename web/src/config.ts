import {
  BookOpen,
  Boxes,
  Command,
  KeyRound,
  LayoutDashboard,
  Radio,
  Settings2,
  ShieldCheck,
  Users,
  Workflow,
  Network,
  Plug,
  FileStack,
  Layers3,
} from "lucide-react";

export type Page =
  | "overview"
  | "tasks"
  | "goals"
  | "workflows"
  | "memories"
  | "capabilities"
  | "grants"
  | "credentials"
  | "settings"
  | "observability"
  | "mcp"
  | "knowledge"
  | "templates"
  | "team";

export const modes = { orchestrated: "编排", hybrid: "混合", hive: "蜂巢", colony: "蜂群" };

export const statuses: Record<string, string> = {
  queued: "等待执行",
  running: "执行中",
  sleeping: "休眠",
  waiting_children: "等待子任务",
  waiting_external: "编码引擎执行中",
  waiting_dependencies: "等待依赖",
  awaiting_parent: "等待父任务重规划",
  blocked: "需要关注",
  paused: "已暂停",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  active: "已启用",
  candidate: "待验证",
  revoked: "已撤销",
  verified: "已验证",
  schema_validated: "待验收",
  rejected: "未通过",
  recorded: "已记录",
  applied: "已执行",
  started: "执行中",
  unknown: "结果待核对",
};

export const navigation = [
  { id: "overview", label: "工作空间", icon: LayoutDashboard },
  { id: "tasks", label: "全部任务", icon: Boxes },
  { id: "observability", label: "蜂巢观测", icon: Network },
  { id: "goals", label: "长期目标", icon: Radio },
  { id: "workflows", label: "执行流程", icon: Workflow },
  { id: "memories", label: "经验与演化", icon: BookOpen },
  { id: "capabilities", label: "能力工具库", icon: Command },
  { id: "knowledge", label: "知识资料", icon: FileStack },
  { id: "templates", label: "任务模板", icon: Layers3 },
  { id: "mcp", label: "MCP 设置", icon: Plug },
  { id: "grants", label: "长期授权", icon: ShieldCheck },
  { id: "credentials", label: "服务凭据", icon: KeyRound },
  { id: "team", label: "团队成员", icon: Users },
  { id: "settings", label: "模型连接", icon: Settings2 },
] as const;
