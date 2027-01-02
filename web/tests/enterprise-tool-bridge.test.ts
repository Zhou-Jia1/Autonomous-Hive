import { afterEach, describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { BridgeExecutionButtons } from "../src/enterprise/ToolBridgePanel";
import { archiveSupersededCommands, blockingBridgeCommand, canResumeTask, clearBridgeCommand, closedBridgeCommands, completedControl, constrainDraft, draftFrom, emptyBindings, emptyDraft, pendingBridgeCommand, pendingBridgeCommands, saveBridgeCommand, supersededReason, taskControlCommand, taskState } from "../src/enterprise/tool-bridge-model";
import type { BridgeOptions, BusinessTask, PendingBridgeCommand } from "../src/enterprise/tool-bridge-model";

const task: BusinessTask = { id: "root-a", version: 2, mode: "hybrid", status: "paused", can_read: true };
const options: BridgeOptions = { task, grant_active: true, tools: [{ name: "enterprise.supplier.options", title: "可选资料", summary: "按本次委托查询" }], operations: ["registration", "category_define"],
  resources: { suppliers: [{ id: "supplier-a", title: "已授权供应商" }], purchases: [{ id: "purchase-a" }], scopes: [{ id: "policy-a", scope_key: "scope-a" }], units: [{ id: "unit-a" }], sources: [{ id: "source-a" }] }, review_definitions: [] };

afterEach(() => clearBridgeCommand());
describe("明确业务委托与失权后的编辑快照", () => {
  it("不会默选所有工具或从空范围推断整个供应商", () => {
    const draft = draftFrom(options);
    expect(draft.tool_names).toEqual([]);
    expect(draft.resource_bindings).toEqual(emptyBindings());
    expect(draft.allow_descendants).toBe(false);
  });
  it("当前快照撤回资源后立即移除旧选择，组织选择也不隐含组织管理权限", () => {
    const draft = { ...emptyDraft(), tool_names: ["enterprise.supplier.options", "gone-tool"], supplier_operations: ["registration"],
      resource_bindings: { supplier_ids: ["supplier-a", "supplier-b"], purchase_ids: ["purchase-b"], scope_keys: ["scope-a", "scope-b"], source_ids: ["source-b"], unit_ids: ["unit-a"], unit_root_operations: ["category_define"] } };
    const current = constrainDraft(draft, options);
    expect(current.resource_bindings).toEqual({ supplier_ids: ["supplier-a"], purchase_ids: [], scope_keys: ["scope-a"], source_ids: [], unit_ids: ["unit-a"], unit_root_operations: [] });
    expect(current.tool_names).toEqual(["enterprise.supplier.options"]);
    expect(draft.resource_bindings.scope_keys).toEqual(["scope-a", "scope-b"]);
  });
  it("固定审批定义从实际server binding读取，等待审批不渲染为故障", () => {
    const draft = draftFrom({ ...options, task: { ...task, delegation: { id: "delegation-a", version: 3, authority_epoch: 2, revoked: false, expires_at: null, tool_names: ["enterprise.review.submit"], supplier_operations: ["registration"], source_scope: "team", allow_descendants: false, resource_bindings: emptyBindings(), review_binding: { id: "fixed-review" } } } });
    expect(draft.review_definition_id).toBe("fixed-review");
    expect(taskState("waiting_review")).toBe("等待业务审批");
  });
});

describe("准备任务的未知控制结果须核对实际停止代际", () => {
  const prepared = { ...task, enterprise_proposal_prepare_protocol: "enterprise_proposal_preparation_v1", enterprise_proposal_control_epoch: 0 };
  const command = (action: "pause" | "resume", observed = 0): PendingBridgeCommand => ({ owner: "tenant:prepared-owner", path: "/enterprise/tool-bridge/tasks/root-a/actions", method: "POST", kind: "control", taskId: "root-a", label: "原控制请求", body: JSON.stringify({ action, version: 2 }), observedProposalControlEpoch: observed });
  it("未来AI仍暂停或采用仅推进version，不能把未知保持暂停冒称已执行", () => {
    const pause = command("pause");
    expect(completedControl(pause, { ...prepared, version: 9 })).toBe(false);
    expect(completedControl(pause, { ...prepared, version: 9, enterprise_proposal_control_epoch: 1 })).toBe(true);
    expect(completedControl(pause, { ...prepared, status: "running", enterprise_proposal_control_epoch: 1 })).toBe(false);
  });
  it("未知继续不能被采用的version变化覆盖，实际新停止代际才可归档", () => {
    const resume = command("resume"); saveBridgeCommand(resume);
    expect(supersededReason(resume, { ...prepared, version: 10 })).toBeNull();
    expect(archiveSupersededCommands(resume.owner, { ...prepared, version: 10 })).toBe(0);
    expect(pendingBridgeCommands(resume.owner)[0]).toEqual(resume);
    expect(archiveSupersededCommands(resume.owner, { ...prepared, version: 11, enterprise_proposal_control_epoch: 1 })).toBe(1);
    expect(closedBridgeCommands(resume.owner)[0].command.body).toBe(resume.body);
  });
  it("后来新停止再继续的活跃状态不能确认旧继续，保留原body并标明被覆盖", () => {
    const resume = command("resume"); saveBridgeCommand(resume);
    for (const status of ["queued", "running", "waiting_review", "completed"]) {
      const later = { ...prepared, version: 20, status, enterprise_proposal_control_epoch: 1 };
      expect(completedControl(resume, later)).toBe(false);
      expect(supersededReason(resume, later)).toContain("停止");
      expect(supersededReason(resume, later)).not.toContain("当前已暂停");
    }
    expect(archiveSupersededCommands(resume.owner, { ...prepared, status: "queued", enterprise_proposal_control_epoch: 1 })).toBe(1);
    expect(closedBridgeCommands(resume.owner)[0].command).toEqual(resume);
    expect(closedBridgeCommands(resume.owner)[0].resolution).toContain("未确认");
  });
  it("委托已撤销但状态尚活跃时也不能先确认prepared旧继续", () => {
    const resume = command("resume");
    const current: BusinessTask = { ...prepared, status: "queued", delegation: { id: "d", version: 2, authority_epoch: 2, revoked: true, expires_at: null, tool_names: [], supplier_operations: [], source_scope: "private", allow_descendants: false } };
    expect(completedControl(resume, current)).toBe(false);
    expect(supersededReason(resume, current)).toContain("撤销");
  });
  it("缺失原观察值或响应降级时不猜0，不靠version核销prepared原请求", () => {
    const missing = { ...command("pause"), observedProposalControlEpoch: undefined };
    expect(completedControl(missing, { ...prepared, version: 100, enterprise_proposal_control_epoch: 5 })).toBe(false);
    expect(completedControl(command("pause"), { ...task, version: 100 })).toBe(false);
    expect(supersededReason(command("resume"), { ...task, version: 100 })).toBeNull();
  });
  it.each([null, "1", true, -1, 0.5, Infinity, 9007199254740992])("错误停止计数%s不得宽松转换为确认", epoch => {
    const bad = { ...prepared, version: 100, enterprise_proposal_control_epoch: epoch } as unknown as BusinessTask;
    expect(completedControl(command("pause"), bad)).toBe(false);
    expect(supersededReason(command("resume"), bad)).toBeNull();
  });
  it("终态取消与真实委托撤销保留覆盖语义，普通任务仍按原规则", () => {
    const resume = command("resume");
    expect(supersededReason(resume, { ...prepared, status: "cancelled" })).toContain("取消");
    expect(supersededReason(resume, { ...prepared, delegation: { id: "d", version: 2, authority_epoch: 2, revoked: true, expires_at: null, tool_names: [], supplier_operations: [], source_scope: "private", allow_descendants: false } })).toContain("撤销");
    const ordinary = { ...resume, observedProposalControlEpoch: undefined };
    expect(supersededReason(ordinary, { ...task, version: 3 })).toContain("后续停止");
    expect(completedControl({ ...ordinary, body: JSON.stringify({ action: "pause", version: 2 }) }, task)).toBe(true);
  });
});

describe("准备任务控制按钮与原请求观察值", () => {
  const delegated: BusinessTask = { ...task, delegation: { id: "delegation-control", version: 3, authority_epoch: 2, revoked: false, expires_at: null, tool_names: [], supplier_operations: [], source_scope: "private", allow_descendants: false } };
  const prepared: BusinessTask = { ...delegated, enterprise_proposal_prepare_protocol: "enterprise_proposal_preparation_v1" };
  const buttons = (current: BusinessTask, locked = false, busy = false) => renderToStaticMarkup(createElement(BridgeExecutionButtons, { task: current, locked, busy, onControl: () => { throw new Error("渲染不得发送控制请求"); } })).match(/<button\b[^>]*>[\s\S]*?<\/button>/g) ?? [];

  it("只在本地捕获实际停止代际，缺省0，API只发送原action与version", () => {
    const owner = "tenant:control-owner";
    const initial = taskControlCommand(owner, prepared, "pause");
    expect(initial.observedProposalControlEpoch).toBe(0);
    expect(JSON.parse(initial.body)).toEqual({ action: "pause", version: 2 });
    expect(initial.label).toBe("保持暂停");
    const changed = { ...prepared, version: 7, enterprise_proposal_control_epoch: 3, can_resume: true };
    const resume = taskControlCommand(owner, changed, "resume"); saveBridgeCommand(resume);
    changed.version = 8; changed.enterprise_proposal_control_epoch = 4;
    expect(pendingBridgeCommand(owner)).toEqual({ ...resume, observedProposalControlEpoch: 3 });
    expect(JSON.parse(pendingBridgeCommand(owner)!.body)).toEqual({ action: "resume", version: 7 });
    expect(resume.body).not.toContain("Epoch");
    expect(taskControlCommand(owner, delegated, "pause")).not.toHaveProperty("observedProposalControlEpoch");
    expect(taskControlCommand(owner, changed, "cancel")).not.toHaveProperty("observedProposalControlEpoch");
  });

  it("未采用或非当前AI节点不提前继续，只有明确can_resume与可读有效委托才可继续", () => {
    expect(canResumeTask(prepared)).toBe(false);
    expect(canResumeTask({ ...prepared, can_resume: false })).toBe(false);
    const ready = { ...prepared, can_resume: true };
    expect(canResumeTask(ready)).toBe(true);
    expect(canResumeTask({ ...ready, can_read: false })).toBe(false);
    expect(canResumeTask({ ...ready, status: "running" })).toBe(false);
    expect(canResumeTask({ ...ready, delegation: undefined })).toBe(false);
    expect(canResumeTask({ ...ready, delegation: { ...ready.delegation!, revoked: true } })).toBe(false);
    expect(canResumeTask({ ...ready, enterprise_proposal_prepare_protocol: "unknown_future_protocol" })).toBe(false);
    expect(canResumeTask(delegated)).toBe(true);
  });

  it("当前prepared blocked节点只依实际can_resume继续，不从blocked推断执行权", () => {
    const blocked = { ...prepared, status: "blocked" };
    expect(canResumeTask({ ...blocked, can_resume: true })).toBe(true);
    expect(buttons({ ...blocked, can_resume: true })[0]).not.toContain("disabled");
    expect(canResumeTask(blocked)).toBe(false);
    expect(canResumeTask({ ...blocked, can_resume: false })).toBe(false);
    expect(canResumeTask({ ...delegated, status: "blocked", can_resume: true })).toBe(false);
  });

  it("已暂停prepared保持暂停仍可点，未知继续锁只禁继续而不禁独立停止", () => {
    const owner = "tenant:stopping-owner";
    const resume = taskControlCommand(owner, { ...prepared, can_resume: true }, "resume"); saveBridgeCommand(resume);
    const pause = taskControlCommand(owner, prepared, "pause");
    expect(blockingBridgeCommand(pause)).toBeUndefined();
    expect(blockingBridgeCommand(taskControlCommand(owner, prepared, "cancel"))).toBeUndefined();
    expect(blockingBridgeCommand(resume)).toEqual(resume);
    const html = buttons(prepared, true);
    expect(html).toHaveLength(3);
    expect(html[0]).toContain("disabled");
    expect(html[1]).toContain("保持暂停"); expect(html[1]).not.toContain("disabled");
    expect(html[2]).not.toContain("disabled");
    expect(pendingBridgeCommand(owner)?.body).toBe(resume.body);
    expect(pendingBridgeCommand(owner)?.observedProposalControlEpoch).toBe(0);
    expect(html.join("")).not.toContain("enterprise_proposal"); expect(html.join("")).not.toContain(task.id);
  });

  it("仅metadata可见时仍可停止，发送中防重复；普通已暂停与终态行为不变", () => {
    const hidden = buttons({ ...prepared, can_read: false, delegation: undefined });
    expect(hidden[0]).toContain("disabled"); expect(hidden[1]).not.toContain("disabled");
    expect(buttons(prepared, true, true).every(button => button.includes("disabled"))).toBe(true);
    const ordinary = buttons(delegated);
    expect(ordinary[0]).not.toContain("disabled"); expect(ordinary[1]).toContain("disabled"); expect(ordinary[1]).toContain("暂停任务");
    for (const status of ["completed", "cancelled", "failed"]) expect(buttons({ ...prepared, status })).toEqual([]);
  });

  it("prepared继续恢复仍须同根真实活跃状态，暂停不因can_resume或version变动冒称完成", () => {
    const original = taskControlCommand("tenant:resume-owner", { ...prepared, can_resume: true }, "resume");
    for (const status of ["queued", "running", "waiting_review", "waiting_children", "completed"]) expect(completedControl(original, { ...prepared, status, version: 3 })).toBe(true);
    expect(completedControl(original, { ...prepared, version: 12, can_resume: true })).toBe(false);
    expect(completedControl(original, { ...prepared, id: "other-root", status: "running" })).toBe(false);
    expect(completedControl(original, { ...prepared, status: "waiting_dependencies" })).toBe(false);
    const malformed = taskControlCommand("tenant:resume-owner", { ...prepared, enterprise_proposal_control_epoch: -1 }, "pause");
    expect(malformed).not.toHaveProperty("observedProposalControlEpoch");
    expect(completedControl(malformed, { ...prepared, enterprise_proposal_control_epoch: 10 })).toBe(false);
  });
});

describe("prepared业务阶段继续的未知结果恢复", () => {
  const original: PendingBridgeCommand = { owner: "tenant:business-resume", taskId: task.id, kind: "control", method: "POST", path: "/actual-resume", label: "继续原任务", body: JSON.stringify({ action: "resume", version: 5 }), observedProposalControlEpoch: 2 };
  const prepared: BusinessTask = { ...task, version: 6, enterprise_proposal_prepare_protocol: "enterprise_proposal_preparation_v1", enterprise_proposal_control_epoch: 2 };
  const states = ["queued", "running", "waiting_review", "waiting_children", "completed", "waiting_proposal", "waiting_input"];

  it("同停止代际且实际版本推进才能核对包括业务等待状态的原继续", () => {
    saveBridgeCommand(original);
    for (const status of states) expect(completedControl(original, { ...prepared, status })).toBe(true);
    expect(pendingBridgeCommand(original.owner)?.body).toBe(original.body);
    const ordinary = { ...original, observedProposalControlEpoch: undefined };
    expect(completedControl(ordinary, { ...task, status: "waiting_proposal", version: 6 })).toBe(false);
    expect(completedControl(ordinary, { ...task, status: "waiting_input", version: 6 })).toBe(false);
  });

  it("原body v5不能被当前同代际v4或v5活跃快照冒称已经执行", () => {
    for (const status of states) for (const version of [4, 5]) expect(completedControl(original, { ...prepared, status, version })).toBe(false);
  });

  it("版本比较不宽松转换；业务等待也不能绕停止代际或撤销边界", () => {
    for (const version of [true, "6", 6.5, Infinity, 9007199254740992, 0, -1]) {
      expect(completedControl(original, { ...prepared, status: "queued", version } as unknown as BusinessTask)).toBe(false);
      expect(completedControl({ ...original, body: JSON.stringify({ action: "resume", version }) }, { ...prepared, status: "queued" })).toBe(false);
    }
    for (const status of ["waiting_proposal", "waiting_input"]) {
      expect(completedControl(original, { ...prepared, status, enterprise_proposal_control_epoch: 3 })).toBe(false);
      expect(completedControl(original, { ...prepared, status, delegation: { id: "revoked", version: 2, authority_epoch: 2, revoked: true, expires_at: null, tool_names: [], supplier_operations: [], source_scope: "private", allow_descendants: false } })).toBe(false);
    }
  });
});

describe("结果未知的请求与独立撤销", () => {
  const command = (kind: PendingBridgeCommand["kind"], body: unknown): PendingBridgeCommand => ({ owner: "tenant:user-a", path: "/original-command", method: "POST", body: JSON.stringify(body), kind, taskId: "root-a", label: "原请求" });
  it("保留精确原body，其他身份不继承；单独撤销不能覆盖未知写请求", () => {
    const original = command("bind", { idempotency_key: "original-key", resource_bindings: { scope_keys: ["scope-a"] } });
    const revoke = { ...command("revoke", { version: 3, reason: "本人撤销" }), path: "/revoke" };
    saveBridgeCommand(original); saveBridgeCommand(revoke); saveBridgeCommand(revoke);
    expect(pendingBridgeCommands(original.owner)).toHaveLength(2);
    expect(pendingBridgeCommand("tenant:user-b")).toBeNull();
    clearBridgeCommand(original.owner, revoke);
    expect(pendingBridgeCommand(original.owner)).toEqual(original);
    expect(JSON.parse(pendingBridgeCommand(original.owner)!.body).idempotency_key).toBe("original-key");
  });
  it("完成状态仅核对同一个主任务，不能借相邻任务宣称原请求完成", () => {
    const pause = command("control", { action: "pause", version: 2 });
    expect(completedControl(pause, task)).toBe(true);
    expect(completedControl(pause, { ...task, id: "root-b" })).toBe(false);
    expect(completedControl(pause, { ...task, status: "running" })).toBe(false);
  });
  it("收窄必须核对完整同一新版本的资源集合，撤权后不可凭旧表单确认", () => {
    const body = { version: 2, tool_names: ["enterprise.supplier.options"], supplier_operations: ["registration"], allow_descendants: false, expires_at: null, resource_bindings: { ...emptyBindings(), scope_keys: ["scope-a"] } };
    const narrow = command("narrow", body);
    const current: BusinessTask = { ...task, delegation: { ...body, id: "delegation-a", version: 3, authority_epoch: 2, revoked: false, source_scope: "private" } };
    expect(completedControl(narrow, current)).toBe(true);
    expect(completedControl(narrow, { ...current, can_read: false })).toBe(false);
    expect(completedControl(narrow, { ...current, delegation: { ...current.delegation!, resource_bindings: emptyBindings() } })).toBe(false);
  });
  it("继续请求未知时独立暂停和取消仍能通过，同根普通写阻止、相邻根可继续", () => {
    const resume = command("control", { action: "resume", version: 2 });
    saveBridgeCommand(resume);
    expect(blockingBridgeCommand(command("control", { action: "pause", version: 3 }))).toBeUndefined();
    expect(blockingBridgeCommand(command("control", { action: "cancel", version: 3 }))).toBeUndefined();
    expect(blockingBridgeCommand(command("narrow", { version: 3 }))).toEqual(resume);
    expect(blockingBridgeCommand({ ...command("narrow", { version: 3 }), taskId: "root-b" })).toBeUndefined();
    expect(blockingBridgeCommand({ ...command("task", { idempotency_key: "new-root" }), taskId: undefined })).toBeUndefined();
  });
  it("后续取消覆盖未知继续时释放待核对锁，但保留原body并明确不证明原请求成功", () => {
    const resume = command("control", { action: "resume", version: 2 });
    saveBridgeCommand(resume);
    const cancelled = { ...task, version: 5, status: "cancelled" };
    expect(completedControl(resume, cancelled)).toBe(false);
    expect(archiveSupersededCommands(resume.owner, cancelled)).toBe(1);
    expect(pendingBridgeCommand(resume.owner)).toBeNull();
    expect(closedBridgeCommands(resume.owner)[0].command.body).toBe(resume.body);
    expect(closedBridgeCommands(resume.owner)[0].resolution).toContain("原请求结果未确认");
    clearBridgeCommand(resume.owner);
    expect(closedBridgeCommands(resume.owner)).toEqual([]);
  });
  it("映射发布未知只限制同一配置家族，独立撤销和其他业务主任务可继续", () => {
    const publish = { ...command("mapping_publish", { idempotency_key: "published-once", revision: 2 }), taskId: "mapping-family:family-a" };
    saveBridgeCommand(publish);
    expect(blockingBridgeCommand({ ...publish, body: JSON.stringify({ revision: 3 }) })).toEqual(publish);
    expect(blockingBridgeCommand({ ...publish, taskId: "mapping-family:family-b" })).toBeUndefined();
    expect(blockingBridgeCommand(command("narrow", { version: 3 }))).toBeUndefined();
    expect(blockingBridgeCommand({ ...publish, kind: "mapping_revoke" })).toBeUndefined();
    expect(completedControl(publish, { ...task, id: publish.taskId })).toBe(false);
    expect(pendingBridgeCommands(publish.owner)[0].body).toBe(publish.body);
  });
  it("退出清理同一身份的任务与映射未知原请求，不保留到下一身份", () => {
    const publish = { ...command("mapping_publish", { idempotency_key: "mapping-once" }), taskId: "mapping-family:family-a" };
    saveBridgeCommand(publish); saveBridgeCommand(command("bind", { idempotency_key: "task-once" }));
    clearBridgeCommand(publish.owner);
    expect(pendingBridgeCommands(publish.owner)).toEqual([]);
    expect(pendingBridgeCommand("tenant:another-user")).toBeNull();
  });
});
