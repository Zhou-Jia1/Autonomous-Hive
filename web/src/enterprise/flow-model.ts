export type NodeKind = "approval" | "ai" | "end";
export interface FlowNodeDraft {
  id: string;
  type: NodeKind;
  title: string;
  assigneeIds: string[];
  approval: "any" | "all";
  goal: string;
  outputSchema: string;
  mode: "orchestrated" | "hybrid" | "hive" | "colony";
  outcome: "approved" | "rejected";
}

export function newFlowNode(type: NodeKind, assigneeId = ""): FlowNodeDraft {
  return {
    id: `step_${crypto.randomUUID().replaceAll("-", "").slice(0, 12)}`,
    type,
    title:
      type === "approval"
        ? "人工审批"
        : type === "ai"
          ? "工蜂任务"
          : "流程结束",
    assigneeIds: assigneeId ? [assigneeId] : [],
    approval: "any",
    goal: "",
    outputSchema: JSON.stringify({ type: "object" }, null, 2),
    mode: "hybrid",
    outcome: "approved",
  };
}

export function compileSequentialNodes(
  nodes: FlowNodeDraft[],
): Array<Record<string, unknown>> {
  if (nodes.length < 2)
    throw new Error("请至少添加一个审批或AI步骤，再连接结束节点。");
  if (
    nodes.at(-1)?.type !== "end" ||
    nodes.slice(0, -1).some((node) => node.type === "end")
  )
    throw new Error("顺序流程须仅在最后保留一个结束节点。");
  if (new Set(nodes.map((node) => node.id)).size !== nodes.length)
    throw new Error("节点编号不能重复。");
  return nodes.map((node, index) => {
    const result: Record<string, unknown> = {
      id: node.id,
      type: node.type,
      title: node.title.trim() || `步骤 ${index + 1}`,
    };
    if (node.type === "end") return { ...result, outcome: node.outcome };
    result.next = nodes[index + 1].id;
    if (node.type === "approval") {
      if (!node.assigneeIds.length)
        throw new Error(`请为第 ${index + 1} 步选择审批人。`);
      result.assignee_ids = node.assigneeIds;
      result.approval = node.approval;
    } else {
      if (!node.goal.trim())
        throw new Error(`请填写第 ${index + 1} 步的AI执行目标。`);
      let schema: unknown;
      try {
        schema = JSON.parse(node.outputSchema);
      } catch {
        throw new Error(`第 ${index + 1} 步的输出契约需要有效JSON。`);
      }
      if (!schema || typeof schema !== "object" || Array.isArray(schema))
        throw new Error(`第 ${index + 1} 步的输出契约需要JSON对象。`);
      result.goal = node.goal.trim();
      result.output_schema = schema;
      result.mode = node.mode;
    }
    return result;
  });
}

export function parseAdvancedNodes(
  text: string,
): Array<Record<string, unknown>> {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error("流程节点需要有效JSON。");
  }
  if (
    !Array.isArray(parsed) ||
    !parsed.length ||
    parsed.some(
      (node) => !node || typeof node !== "object" || Array.isArray(node),
    )
  )
    throw new Error("流程节点需要是非空JSON对象数组。");
  return parsed as Array<Record<string, unknown>>;
}

export function draftsFromAdvanced(text: string): FlowNodeDraft[] {
  const nodes = parseAdvancedNodes(text);
  const drafts = nodes.map((node, index) => {
    if (
      !["approval", "ai", "end"].includes(String(node.type)) ||
      node.reject_next ||
      node.condition ||
      (node.next && node.next !== nodes[index + 1]?.id)
    )
      throw new Error(
        "此流程包含分支，请继续使用高级JSON编辑，避免丢失分支设置。",
      );
    const allowed = new Set([
      "id",
      "type",
      "title",
      "assignee_ids",
      "approval",
      "goal",
      "output_schema",
      "mode",
      "outcome",
      "next",
    ]);
    if (Object.keys(node).some((key) => !allowed.has(key)))
      throw new Error("此流程包含顺序设计暂不支持的属性，请保留高级JSON编辑。");
    const type = node.type as NodeKind;
    return {
      id: String(node.id || ""),
      type,
      title: String(node.title || ""),
      assigneeIds: Array.isArray(node.assignee_ids)
        ? node.assignee_ids.map(String)
        : [],
      approval: node.approval === "all" ? "all" : "any",
      goal: String(node.goal || ""),
      outputSchema: JSON.stringify(
        node.output_schema || { type: "object" },
        null,
        2,
      ),
      mode: ["orchestrated", "hybrid", "hive", "colony"].includes(
        String(node.mode),
      )
        ? node.mode
        : "hybrid",
      outcome: node.outcome === "rejected" ? "rejected" : "approved",
    } as FlowNodeDraft;
  });
  compileSequentialNodes(drafts);
  return drafts;
}
