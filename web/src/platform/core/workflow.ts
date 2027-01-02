// Workflow engine. Definitions are versioned; instances pin the version they
// started under. Supports exclusive gateways (conditions with default edge),
// parallel fork/join, subprocesses, advisory AI review nodes, notifications,
// any/all/sequential approvals, delegation, reassignment, reminders,
// timeouts with escalation, withdrawal, cancellation and controlled migration.
import { test, validateExpression } from "./expr.ts";

export interface AssigneeSpec {
  kind: "user" | "role" | "position" | "dept_head" | "manager" | "initiator" | "field";
  value?: string;
  /** For "manager": 1 = direct manager, 2 = skip level. */
  levels?: number;
}

export type NodeType = "start" | "approval" | "condition" | "parallel" | "join" | "subprocess" | "ai" | "notify" | "end";

export interface WfNode {
  id: string;
  type: NodeType;
  name: string;
  assignee?: AssigneeSpec;
  mode?: "any" | "all" | "sequential";
  timeoutHours?: number;
  escalateTo?: AssigneeSpec;
  remindHours?: number;
  rejectTo?: string;
  subprocess?: string;
  goal?: string;
  outcome?: "approved" | "rejected";
  x?: number;
  y?: number;
}

export interface WfEdge { id: string; from: string; to: string; condition?: string; isDefault?: boolean; label?: string }

export interface WfDefinition {
  key: string;
  name: string;
  entity: string | null;
  version: number;
  status: "draft" | "published" | "deprecated";
  nodes: WfNode[];
  edges: WfEdge[];
  updated_at: string;
  updated_by: string;
  published_at?: string | null;
  changelog?: string;
}

export interface WfEvent {
  at: string;
  type: "start" | "enter" | "task" | "approve" | "reject" | "reassign" | "escalate" | "remind" | "route" | "join" | "subprocess" | "ai" | "notify" | "end" | "error" | "cancel" | "migrate" | "withdraw" | "skip";
  node?: string;
  actor?: string;
  on_behalf_of?: string | null;
  detail?: string;
  evidence?: string;
}

export interface WfInstance {
  id: string;
  tenant_id: string;
  company_id: string;
  key: string;
  version: number;
  name: string;
  entity: string;
  record_id: string;
  record_code: string;
  state: "running" | "approved" | "rejected" | "cancelled" | "error";
  active: string[];
  joins: Record<string, number>;
  vars: Record<string, unknown>;
  started_by: string;
  started_at: string;
  ended_at?: string | null;
  error?: string | null;
  parent?: { instance_id: string; node_id: string } | null;
  history: WfEvent[];
}

export interface WfTask {
  id: string;
  tenant_id: string;
  instance_id: string;
  node_id: string;
  node_name: string;
  entity: string;
  record_id: string;
  record_code: string;
  assignee_id: string;
  on_behalf_of: string | null;
  state: "open" | "waiting" | "approved" | "rejected" | "reassigned" | "cancelled";
  created_at: string;
  due_at: string | null;
  decided_at?: string | null;
  comment?: string | null;
  escalated?: boolean;
  reminders: number;
  order?: number;
}

export interface WfHost {
  now(): string;
  id(prefix: string): string;
  definitions: WfDefinition[];
  instances: WfInstance[];
  tasks: WfTask[];
  record(entity: string, id: string): Record<string, unknown> | undefined;
  resolve(spec: AssigneeSpec, instance: WfInstance, record: Record<string, unknown>): string[];
  delegate(userId: string, entity: string, companyId: string): { to: string } | null;
  onEnd(instance: WfInstance, outcome: "approved" | "rejected", actor: string, comment: string): void;
  notify(userIds: string[], message: { title: string; body: string; dedupe: string; link?: string; kind: string }): void;
  aiReview(instance: WfInstance, node: WfNode, record: Record<string, unknown>): { summary: string; risk: "low" | "medium" | "high"; sources: string[] };
}

export class WorkflowError extends Error {
  constructor(message: string, public code = "WORKFLOW_ERROR") {
    super(message);
  }
}

const MAX_STEPS = 500;

export function validateDefinition(def: WfDefinition, known: WfDefinition[] = [], fields: string[] = []): { errors: string[]; warnings: string[] } {
  const errors: string[] = [];
  const warnings: string[] = [];
  const ids = new Set(def.nodes.map((n) => n.id));
  if (ids.size !== def.nodes.length) errors.push("节点 ID 重复");
  const starts = def.nodes.filter((n) => n.type === "start");
  if (starts.length !== 1) errors.push("必须且只能有一个开始节点");
  if (!def.nodes.some((n) => n.type === "end")) errors.push("至少需要一个结束节点");
  for (const e of def.edges) if (!ids.has(e.from) || !ids.has(e.to)) errors.push(`连线 ${e.id} 指向不存在的节点`);
  const out = (id: string) => def.edges.filter((e) => e.from === id);
  const incoming = (id: string) => def.edges.filter((e) => e.to === id);
  for (const n of def.nodes) {
    const o = out(n.id);
    if (n.type !== "end" && !o.length) errors.push(`“${n.name}”没有后续连线`);
    if (n.type === "end" && o.length) errors.push(`结束节点“${n.name}”不能有后续连线`);
    if (n.type !== "start" && !incoming(n.id).length) errors.push(`“${n.name}”不可达`);
    if (n.type === "approval" && !n.assignee) errors.push(`审批节点“${n.name}”未配置审批人`);
    if (n.type === "approval" && n.assignee?.kind === "user" && !n.assignee.value) errors.push(`审批节点“${n.name}”未选择人员`);
    if (n.type === "approval" && !n.timeoutHours) warnings.push(`审批节点“${n.name}”未设置超时，可能长期停留`);
    if (n.type === "condition") {
      if (o.length < 2) errors.push(`条件网关“${n.name}”至少需要两条分支`);
      if (!o.some((e) => e.isDefault)) errors.push(`条件网关“${n.name}”缺少默认分支（所有条件都不满足时的去向）`);
      for (const e of o.filter((x) => !x.isDefault)) {
        if (!e.condition) errors.push(`条件网关“${n.name}”的分支“${e.label ?? e.to}”缺少条件`);
        else {
          const check = validateExpression(e.condition, fields.length ? [...fields, "lines", "ai", "initiator"] : undefined);
          if (!check.ok) errors.push(`分支“${e.label ?? e.to}”条件错误：${check.error}`);
        }
      }
    }
    if (n.type === "parallel" && o.length < 2) errors.push(`并行网关“${n.name}”至少需要两条分支`);
    if (n.type === "join" && incoming(n.id).length < 2) errors.push(`汇聚网关“${n.name}”至少需要两条入线`);
    if (n.type === "subprocess") {
      if (!n.subprocess) errors.push(`子流程节点“${n.name}”未选择子流程`);
      else if (n.subprocess === def.key) errors.push(`子流程“${n.name}”不能调用自身`);
      else if (known.length && !known.some((d) => d.key === n.subprocess && d.status === "published")) errors.push(`子流程“${n.subprocess}”不存在或未发布`);
      else if (known.length && callsBack(n.subprocess, def.key, known, new Set())) errors.push(`子流程“${n.subprocess}”存在循环调用`);
    }
    if (n.rejectTo && !ids.has(n.rejectTo)) errors.push(`“${n.name}”的驳回目标不存在`);
  }
  // Parallel forks must reach a join before an end, otherwise tokens leak.
  for (const fork of def.nodes.filter((n) => n.type === "parallel")) {
    const reached = new Set<string>();
    const stack = out(fork.id).map((e) => e.to);
    let reachesJoin = false;
    while (stack.length) {
      const id = stack.pop()!;
      if (reached.has(id)) continue;
      reached.add(id);
      const node = def.nodes.find((n) => n.id === id);
      if (node?.type === "join") { reachesJoin = true; continue; }
      if (node?.type === "end") { errors.push(`并行分支从“${fork.name}”直接到达结束节点，需先汇聚`); continue; }
      stack.push(...out(id).map((e) => e.to));
    }
    if (!reachesJoin) errors.push(`并行网关“${fork.name}”缺少对应的汇聚网关`);
  }
  // Cycles are allowed only through rejectTo (explicit rework), not edges.
  const visiting = new Set<string>();
  const done = new Set<string>();
  const dfs = (id: string): boolean => {
    if (visiting.has(id)) return true;
    if (done.has(id)) return false;
    visiting.add(id);
    const cyclic = out(id).some((e) => dfs(e.to));
    visiting.delete(id);
    done.add(id);
    return cyclic;
  };
  if (starts[0] && dfs(starts[0].id)) errors.push("流程连线存在环路；返工请使用“驳回退回到”设置");
  return { errors, warnings };
}

function callsBack(key: string, target: string, known: WfDefinition[], seen: Set<string>): boolean {
  if (seen.has(key)) return false;
  seen.add(key);
  const def = latestPublished(known, key);
  if (!def) return false;
  return def.nodes.some((n) => n.type === "subprocess" && (n.subprocess === target || callsBack(n.subprocess!, target, known, seen)));
}

export function latestPublished(definitions: WfDefinition[], key: string): WfDefinition | undefined {
  return definitions.filter((d) => d.key === key && d.status === "published").sort((a, b) => b.version - a.version)[0];
}

export class WorkflowEngine {
  constructor(private host: WfHost) {}

  private def(instance: WfInstance): WfDefinition {
    const def = this.host.definitions.find((d) => d.key === instance.key && d.version === instance.version);
    if (!def) throw new WorkflowError(`流程定义 ${instance.key} v${instance.version} 不存在`);
    return def;
  }

  private log(instance: WfInstance, event: Omit<WfEvent, "at">) {
    instance.history.push({ at: this.host.now(), ...event });
  }

  publish(key: string, by: string, changelog = ""): WfDefinition {
    const draft = this.host.definitions.find((d) => d.key === key && d.status === "draft");
    if (!draft) throw new WorkflowError("没有可发布的草稿");
    const { errors } = validateDefinition(draft, this.host.definitions);
    if (errors.length) throw new WorkflowError(`流程校验未通过：${errors.join("；")}`, "WORKFLOW_INVALID");
    const version = Math.max(0, ...this.host.definitions.filter((d) => d.key === key).map((d) => d.version)) + 1;
    for (const d of this.host.definitions) if (d.key === key && d.status === "published") d.status = "deprecated";
    const published: WfDefinition = { ...structuredClone(draft), version, status: "published", published_at: this.host.now(), updated_by: by, changelog };
    this.host.definitions.push(published);
    const index = this.host.definitions.indexOf(draft);
    this.host.definitions.splice(index, 1);
    return published;
  }

  rollback(key: string, toVersion: number, by: string): WfDefinition {
    const source = this.host.definitions.find((d) => d.key === key && d.version === toVersion);
    if (!source) throw new WorkflowError("目标版本不存在");
    for (const d of this.host.definitions.filter((x) => x.key === key && x.status === "draft")) this.host.definitions.splice(this.host.definitions.indexOf(d), 1);
    this.host.definitions.push({ ...structuredClone(source), status: "draft", updated_at: this.host.now(), updated_by: by });
    return this.publish(key, by, `回滚至 v${toVersion}`);
  }

  start(key: string, entity: string, record: Record<string, unknown>, by: string, parent: WfInstance["parent"] = null): WfInstance {
    const def = latestPublished(this.host.definitions, key);
    if (!def) throw new WorkflowError(`流程 ${key} 尚未发布`, "WORKFLOW_NOT_PUBLISHED");
    const running = this.host.instances.find((i) => i.entity === entity && i.record_id === record.id && i.state === "running" && !i.parent && !parent);
    if (running) throw new WorkflowError("该单据已有进行中的审批流程", "WORKFLOW_ALREADY_RUNNING");
    const instance: WfInstance = {
      id: this.host.id("wf"), tenant_id: String(record.tenant_id), company_id: String(record.company_id), key, version: def.version, name: def.name,
      entity, record_id: String(record.id), record_code: String(record.code ?? record.id), state: "running", active: [], joins: {}, vars: {},
      started_by: by, started_at: this.host.now(), parent, history: [],
    };
    this.host.instances.push(instance);
    this.log(instance, { type: "start", actor: by, detail: `${def.name} v${def.version}`, evidence: fingerprint(record) });
    const start = def.nodes.find((n) => n.type === "start")!;
    this.run(instance, start.id, by);
    return instance;
  }

  private run(instance: WfInstance, nodeId: string, actor: string, budget = { steps: 0 }): void {
    if (++budget.steps > MAX_STEPS) return this.fail(instance, "流程执行步数超限（疑似环路）");
    if (instance.state !== "running") return;
    const def = this.def(instance);
    const node = def.nodes.find((n) => n.id === nodeId);
    if (!node) return this.fail(instance, `节点 ${nodeId} 不存在`);
    const record = this.host.record(instance.entity, instance.record_id) ?? {};
    const scope = { ...record, ai: instance.vars.ai ?? {}, initiator: { id: instance.started_by } };
    const outs = def.edges.filter((e) => e.from === node.id);
    const next = (edges: typeof outs) => edges.forEach((e) => this.run(instance, e.to, actor, budget));
    this.log(instance, { type: "enter", node: node.id, detail: node.name });
    switch (node.type) {
      case "start":
      case "notify":
        if (node.type === "notify" && node.assignee) {
          const users = this.host.resolve(node.assignee, instance, record);
          this.host.notify(users, { kind: "workflow_cc", title: `${instance.name}：${node.name}`, body: `单据 ${instance.record_code} 抄送给你`, dedupe: `cc:${instance.id}:${node.id}`, link: `${instance.entity}/${instance.record_id}` });
          this.log(instance, { type: "notify", node: node.id, detail: `抄送 ${users.length} 人` });
        }
        return next(outs);
      case "condition": {
        const chosen = outs.find((e) => !e.isDefault && e.condition && test(e.condition, scope)) ?? outs.find((e) => e.isDefault);
        if (!chosen) return this.fail(instance, `条件网关“${node.name}”没有匹配的分支`);
        this.log(instance, { type: "route", node: node.id, detail: `走向：${chosen.label ?? chosen.to}${chosen.condition ? `（${chosen.condition}）` : "（默认）"}` });
        return next([chosen]);
      }
      case "parallel":
        this.log(instance, { type: "route", node: node.id, detail: `并行 ${outs.length} 条分支` });
        return next(outs);
      case "join": {
        const expected = def.edges.filter((e) => e.to === node.id).length;
        instance.joins[node.id] = (instance.joins[node.id] ?? 0) + 1;
        if (instance.joins[node.id] < expected) {
          if (!instance.active.includes(node.id)) instance.active.push(node.id);
          this.log(instance, { type: "join", node: node.id, detail: `已到达 ${instance.joins[node.id]}/${expected}` });
          return;
        }
        instance.joins[node.id] = 0;
        instance.active = instance.active.filter((id) => id !== node.id);
        this.log(instance, { type: "join", node: node.id, detail: "全部分支已完成" });
        return next(outs);
      }
      case "ai": {
        const review = this.host.aiReview(instance, node, record);
        instance.vars.ai = { risk: review.risk };
        this.log(instance, { type: "ai", node: node.id, actor: "ai", detail: `AI 风险评估（建议，不代替审批）：${review.risk}｜${review.summary}`, evidence: review.sources.join("；") });
        return next(outs);
      }
      case "subprocess": {
        instance.active.push(node.id);
        const child = this.start(node.subprocess!, instance.entity, record, actor, { instance_id: instance.id, node_id: node.id });
        this.log(instance, { type: "subprocess", node: node.id, detail: `启动子流程 ${child.name} v${child.version}` });
        return;
      }
      case "approval":
        return this.openTasks(instance, node, record);
      case "end":
        return this.finish(instance, node.outcome ?? "approved", actor, "");
    }
  }

  private openTasks(instance: WfInstance, node: WfNode, record: Record<string, unknown>): void {
    let users = this.host.resolve(node.assignee!, instance, record).filter((u) => u !== instance.started_by);
    if (!users.length && node.escalateTo) users = this.host.resolve(node.escalateTo, instance, record).filter((u) => u !== instance.started_by);
    if (!users.length) {
      // Separation of duties: the initiator never approves their own request.
      const fallback = this.host.resolve({ kind: "manager", levels: 1 }, instance, record).filter((u) => u !== instance.started_by);
      if (!fallback.length) return this.fail(instance, `审批节点“${node.name}”找不到可用审批人（发起人不能审批自己的申请）`);
      users = fallback;
      this.log(instance, { type: "skip", node: node.id, detail: "原审批人即发起人，按职责分离转交上级" });
    }
    instance.active.push(node.id);
    const now = this.host.now();
    const due = node.timeoutHours ? new Date(Date.parse(now) + node.timeoutHours * 3600000).toISOString() : null;
    const live = this.host.record(instance.entity, instance.record_id);
    users.forEach((user, order) => {
      const delegation = this.host.delegate(user, instance.entity, instance.company_id);
      const assignee = delegation?.to ?? user;
      // Approvers may read the record for the duration of the workflow (controlled collaboration).
      if (live) live.participants = [...new Set([...((live.participants as string[]) ?? []), assignee])];
      const sequentialWaiting = node.mode === "sequential" && order > 0;
      this.host.tasks.push({
        id: this.host.id("task"), tenant_id: instance.tenant_id, instance_id: instance.id, node_id: node.id, node_name: node.name, entity: instance.entity,
        record_id: instance.record_id, record_code: instance.record_code, assignee_id: assignee, on_behalf_of: delegation ? user : null,
        state: sequentialWaiting ? "waiting" : "open", created_at: now, due_at: due, reminders: 0, order,
      });
      if (!sequentialWaiting) this.host.notify([assignee], { kind: "approval", title: `待审批：${instance.name}`, body: `${instance.record_code} 等待你在“${node.name}”审批${delegation ? `（代 ${user}）` : ""}`, dedupe: `task:${instance.id}:${node.id}:${assignee}`, link: `${instance.entity}/${instance.record_id}` });
    });
    this.log(instance, { type: "task", node: node.id, detail: `生成 ${users.length} 个审批任务（${node.mode ?? "any"}）` });
  }

  decide(taskId: string, actor: string, decision: "approve" | "reject", comment: string) {
    const task = this.host.tasks.find((t) => t.id === taskId);
    if (!task) throw new WorkflowError("审批任务不存在", "NOT_FOUND");
    if (task.state !== "open") throw new WorkflowError("该任务已处理或不在可处理状态", "TASK_CLOSED");
    if (task.assignee_id !== actor) throw new WorkflowError("只有当前处理人可以审批此任务", "FORBIDDEN");
    if (decision === "reject" && !comment.trim()) throw new WorkflowError("驳回必须填写原因", "VALIDATION");
    const instance = this.host.instances.find((i) => i.id === task.instance_id)!;
    if (instance.state !== "running") throw new WorkflowError("流程已结束", "INSTANCE_CLOSED");
    const def = this.def(instance);
    const node = def.nodes.find((n) => n.id === task.node_id)!;
    const record = this.host.record(instance.entity, instance.record_id) ?? {};
    task.state = decision === "approve" ? "approved" : "rejected";
    task.decided_at = this.host.now();
    task.comment = comment;
    this.log(instance, { type: decision, node: node.id, actor, on_behalf_of: task.on_behalf_of, detail: comment || (decision === "approve" ? "同意" : "驳回"), evidence: fingerprint(record) });
    const siblings = this.host.tasks.filter((t) => t.instance_id === instance.id && t.node_id === node.id && (t.state === "open" || t.state === "waiting"));
    if (decision === "reject") {
      siblings.forEach((t) => (t.state = "cancelled"));
      instance.active = instance.active.filter((id) => id !== node.id);
      if (node.rejectTo) {
        this.log(instance, { type: "route", node: node.id, detail: `驳回退回至 ${node.rejectTo}` });
        return this.run(instance, node.rejectTo, actor);
      }
      return this.finish(instance, "rejected", actor, comment);
    }
    const mode = node.mode ?? "any";
    if (mode === "sequential") {
      const nextTask = siblings.filter((t) => t.state === "waiting").sort((a, b) => (a.order ?? 0) - (b.order ?? 0))[0];
      if (nextTask) {
        nextTask.state = "open";
        this.host.notify([nextTask.assignee_id], { kind: "approval", title: `待审批：${instance.name}`, body: `${instance.record_code} 轮到你审批`, dedupe: `task:${instance.id}:${node.id}:${nextTask.assignee_id}`, link: `${instance.entity}/${instance.record_id}` });
        return;
      }
    } else if (mode === "all" && siblings.length) {
      return;
    } else {
      siblings.forEach((t) => (t.state = "cancelled"));
    }
    instance.active = instance.active.filter((id) => id !== node.id);
    const outs = def.edges.filter((e) => e.from === node.id);
    outs.forEach((e) => this.run(instance, e.to, actor));
  }

  reassign(taskId: string, actor: string, to: string, reason: string, admin = false) {
    const task = this.host.tasks.find((t) => t.id === taskId);
    if (!task || task.state !== "open") throw new WorkflowError("任务不可转交", "TASK_CLOSED");
    if (!admin && task.assignee_id !== actor) throw new WorkflowError("只有当前处理人或流程管理员可以转交", "FORBIDDEN");
    const instance = this.host.instances.find((i) => i.id === task.instance_id)!;
    if (to === instance.started_by) throw new WorkflowError("不能转交给发起人审批（职责分离）", "SOD_VIOLATION");
    task.state = "reassigned";
    task.decided_at = this.host.now();
    task.comment = reason;
    const copy: WfTask = { ...task, id: this.host.id("task"), assignee_id: to, on_behalf_of: null, state: "open", created_at: this.host.now(), decided_at: null, comment: null, reminders: 0 };
    this.host.tasks.push(copy);
    const live = this.host.record(instance.entity, instance.record_id);
    if (live) live.participants = [...new Set([...((live.participants as string[]) ?? []), to])];
    this.log(instance, { type: "reassign", node: task.node_id, actor, detail: `转交给 ${to}：${reason}` });
    this.host.notify([to], { kind: "approval", title: `转交待审批：${instance.name}`, body: `${instance.record_code}：${reason}`, dedupe: `task:${instance.id}:${task.node_id}:${to}`, link: `${instance.entity}/${instance.record_id}` });
    return copy;
  }

  /** Initiator withdraws (or admin cancels) a running instance. */
  cancel(instanceId: string, actor: string, reason: string, kind: "withdraw" | "cancel" = "withdraw") {
    const instance = this.host.instances.find((i) => i.id === instanceId);
    if (!instance || instance.state !== "running") throw new WorkflowError("流程不在进行中", "INSTANCE_CLOSED");
    if (kind === "withdraw" && instance.started_by !== actor) throw new WorkflowError("只有发起人可以撤回", "FORBIDDEN");
    for (const t of this.host.tasks) if (t.instance_id === instance.id && (t.state === "open" || t.state === "waiting")) t.state = "cancelled";
    for (const child of this.host.instances.filter((i) => i.parent?.instance_id === instance.id && i.state === "running")) this.cancel(child.id, actor, reason, "cancel");
    instance.state = "cancelled";
    instance.ended_at = this.host.now();
    instance.active = [];
    this.log(instance, { type: kind, actor, detail: reason });
  }

  private finish(instance: WfInstance, outcome: "approved" | "rejected", actor: string, comment: string): void {
    if (instance.state !== "running") return;
    for (const t of this.host.tasks) if (t.instance_id === instance.id && (t.state === "open" || t.state === "waiting")) t.state = "cancelled";
    instance.state = outcome;
    instance.ended_at = this.host.now();
    instance.active = [];
    this.log(instance, { type: "end", actor, detail: outcome === "approved" ? "审批通过" : "审批未通过" });
    if (instance.parent) {
      const parent = this.host.instances.find((i) => i.id === instance.parent!.instance_id);
      if (!parent || parent.state !== "running") return;
      parent.active = parent.active.filter((id) => id !== instance.parent!.node_id);
      this.log(parent, { type: "subprocess", node: instance.parent.node_id, detail: `子流程结束：${outcome === "approved" ? "通过" : "未通过"}` });
      if (outcome === "rejected") return this.finish(parent, "rejected", actor, comment || "子流程未通过");
      const def = this.def(parent);
      def.edges.filter((e) => e.from === instance.parent!.node_id).forEach((e) => this.run(parent, e.to, actor));
      return;
    }
    this.host.onEnd(instance, outcome, actor, comment);
  }

  private fail(instance: WfInstance, message: string): void {
    instance.state = "error";
    instance.error = message;
    this.log(instance, { type: "error", detail: message });
    this.host.notify([instance.started_by], { kind: "workflow_error", title: "流程异常需处理", body: `${instance.record_code}：${message}`, dedupe: `wferr:${instance.id}`, link: `${instance.entity}/${instance.record_id}` });
  }

  /** Reminders and timeout escalation; call periodically (scheduled job). */
  tick(): { reminded: number; escalated: number } {
    const now = Date.parse(this.host.now());
    let reminded = 0;
    let escalated = 0;
    for (const task of this.host.tasks.filter((t) => t.state === "open")) {
      const instance = this.host.instances.find((i) => i.id === task.instance_id);
      if (!instance || instance.state !== "running") continue;
      const node = this.def(instance).nodes.find((n) => n.id === task.node_id);
      if (!node) continue;
      if (task.due_at && Date.parse(task.due_at) < now && !task.escalated) {
        task.escalated = true;
        const record = this.host.record(instance.entity, instance.record_id) ?? {};
        const targets = node.escalateTo ? this.host.resolve(node.escalateTo, instance, record).filter((u) => u !== instance.started_by && u !== task.assignee_id) : [];
        if (targets.length) {
          this.reassign(task.id, "system", targets[0], `超时 ${node.timeoutHours} 小时自动升级`, true);
          this.log(instance, { type: "escalate", node: node.id, detail: `升级至 ${targets[0]}` });
        } else {
          this.host.notify([task.assignee_id, instance.started_by], { kind: "overdue", title: "审批已超时", body: `${instance.record_code} 在“${node.name}”已超时`, dedupe: `overdue:${task.id}`, link: `${instance.entity}/${instance.record_id}` });
        }
        escalated++;
        continue;
      }
      const every = (node.remindHours ?? 24) * 3600000;
      const bucket = Math.floor((now - Date.parse(task.created_at)) / every);
      if (bucket > task.reminders) {
        task.reminders = bucket;
        this.host.notify([task.assignee_id], { kind: "reminder", title: "审批催办", body: `${instance.record_code} 等待你处理（第 ${bucket} 次提醒）`, dedupe: `remind:${task.id}:${bucket}`, link: `${instance.entity}/${instance.record_id}` });
        this.log(instance, { type: "remind", node: node.id, detail: `第 ${bucket} 次催办 ${task.assignee_id}` });
        reminded++;
      }
    }
    return { reminded, escalated };
  }

  /** Controlled migration: active nodes must map onto nodes of the target version. */
  migrate(instanceId: string, toVersion: number, nodeMap: Record<string, string>, actor: string) {
    const instance = this.host.instances.find((i) => i.id === instanceId);
    if (!instance || instance.state !== "running") throw new WorkflowError("只能迁移进行中的流程");
    const target = this.host.definitions.find((d) => d.key === instance.key && d.version === toVersion);
    if (!target || target.status === "draft") throw new WorkflowError("目标版本不存在或未发布");
    const unmapped = instance.active.filter((id) => !target.nodes.some((n) => n.id === (nodeMap[id] ?? id)));
    if (unmapped.length) throw new WorkflowError(`以下当前节点在目标版本中不存在，需提供映射：${unmapped.join("、")}`, "MIGRATION_UNMAPPED");
    const from = instance.version;
    instance.active = instance.active.map((id) => nodeMap[id] ?? id);
    for (const t of this.host.tasks) if (t.instance_id === instance.id && (t.state === "open" || t.state === "waiting")) t.node_id = nodeMap[t.node_id] ?? t.node_id;
    instance.version = toVersion;
    this.log(instance, { type: "migrate", actor, detail: `v${from} → v${toVersion}` });
  }
}

/** Stable short fingerprint of the record content an approver saw. */
export function fingerprint(value: unknown): string {
  const stable = (v: unknown): unknown => Array.isArray(v) ? v.map(stable) : v && typeof v === "object" ? Object.fromEntries(Object.keys(v as object).sort().map((k) => [k, stable((v as Record<string, unknown>)[k])])) : v;
  const text = JSON.stringify(stable(value));
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return `fp-${(h >>> 0).toString(16).padStart(8, "0")}`;
}
