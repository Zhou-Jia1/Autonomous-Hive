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

export const modes = { orchestrated: "Orchestrated", hybrid: "Hybrid", hive: "Hive", colony: "Colony" };

export const statuses: Record<string, string> = {
  queued: "Waiting to run",
  running: "Running",
  sleeping: "Sleeping",
  waiting_children: "Waiting for subtasks",
  waiting_external: "Coding in progress",
  waiting_dependencies: "Waiting for dependencies",
  awaiting_parent: "Waiting for parent to replan",
  blocked: "Attention",
  paused: "Paused",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
  active: "Enabled",
  candidate: "Pending verification",
  revoked: "Revoked",
  verified: "Verified",
  schema_validated: "Pending review",
  rejected: "Rejected",
  recorded: "Recorded",
  applied: "Executed",
  started: "Running",
  unknown: "Check result",
};

export const navigation = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "tasks", label: "All tasks", icon: Boxes },
  { id: "observability", label: "Hive monitor", icon: Network },
  { id: "goals", label: "Standing goals", icon: Radio },
  { id: "workflows", label: "Workflows", icon: Workflow },
  { id: "memories", label: "Learning & memory", icon: BookOpen },
  { id: "capabilities", label: "Tool library", icon: Command },
  { id: "knowledge", label: "Knowledge", icon: FileStack },
  { id: "templates", label: "Templates", icon: Layers3 },
  { id: "mcp", label: "MCP settings", icon: Plug },
  { id: "grants", label: "Grants", icon: ShieldCheck },
  { id: "credentials", label: "Credentials", icon: KeyRound },
  { id: "team", label: "Team members", icon: Users },
  { id: "settings", label: "Model connections", icon: Settings2 },
] as const;
