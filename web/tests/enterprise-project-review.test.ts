import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { BusinessRecord, User } from "../src/enterprise/api";
import { makeDomainCommand, restoreDomainCommand, domainStorageKey } from "../src/enterprise/domain-command";
import { ProjectReviewSourceValue } from "../src/enterprise/ProjectReviewSourceValue";
import { ProjectReviewForm } from "../src/enterprise/ProjectReviewForm";
import { ProjectExecutionWork } from "../src/enterprise/ProjectExecutionWork";
import { ProjectReviewHistory } from "../src/enterprise/ProjectReviewHistory";
import { pendingProjectReviews, reviewHistoryExecution, reviewPrefix, reviewResultValid, validateReviewProposal } from "../src/enterprise/project-review-model";
import type { ProjectReviewContext, ProjectReviewSummary, ReviewProposal } from "../src/enterprise/project-review-model";

const proposal: ReviewProposal = {
  scope_impact: "重开补做验收", cost_delta: "9007199254740993.01", currency: "CNY",
  due_date_before: "2026-11-10", due_date_after: "2026-11-13",
  work_dispositions: [{ work_id: "old-work", action: "redo", target_key: "new-work", reason: "明确重做" }],
  handoff_dispositions: [{ handoff_id: "old-handoff", action: "transfer", target_key: "new-work", assignee_id: "recipient", reason: "本人重新接收" }], issue_dispositions: [],
};
const user = { tenant_id: "tenant", user_id: "user" } as User;
describe("闭档复核完整请求恢复", () => {
  it.each([
    ["review_create", reviewPrefix, { project_id: "project", version: 8, from_closeout_id: "old-closeout", mode: "reopen", target_plan_record_id: "new-plan", proposal, reason: "原成果需复核" }],
    ["review_ack", `${reviewPrefix}/source/acknowledgements`, { version: 4, target_id: "handoff:old-handoff", evidence: "本人明确接收" }],
    ["review_apply", `${reviewPrefix}/source/apply`, { version: 4, project_version: 8, plan_version: 6 }],
  ])("%s刷新保留原始body、版本与key", (action, path, body) => {
    const command = makeDomainCommand(reviewPrefix, "project", action, path, body, "same-original-key");
    const restored = restoreDomainCommand(JSON.stringify(command), "project", reviewPrefix);
    expect(restored).toEqual(command);
    expect(restored?.body.idempotency_key).toBe("same-original-key");
    expect(restoreDomainCommand(JSON.stringify(command), "another-project", reviewPrefix)).toBeNull();
  });
  it("工作卡片转移后可从全局恢复栏发现，仅当前账号租户可见", () => {
    const command = makeDomainCommand(reviewPrefix, "project", "review_ack", `${reviewPrefix}/source/acknowledgements`, { version: 4, target_id: "work:old-work", evidence: "本人接收" }, "unknown-result");
    const entries = new Map([[domainStorageKey(user, "project-review", "project"), JSON.stringify(command)], ["hive:project-review:other:user:project", JSON.stringify(command)]]);
    const storage = { length: entries.size, key: (index: number) => [...entries.keys()][index], getItem: (key: string) => entries.get(key) || null };
    expect(pendingProjectReviews(storage, user)).toEqual([command]);
    expect(pendingProjectReviews(storage, { ...user, user_id: "another-user" })).toEqual([]);
  });
});
describe("失效原成果的授权历史只用于编制补救", () => {
  const context: ProjectReviewContext = {
    record_id: "project", project_id: "project", record_version: 8,
    head: { id: "head", current_plan_id: "old-plan", closeout_id: "old-closeout", state: "closed", version: 3 },
    plan: { id: "old-plan", source_record_id: "old-source", project_id: "project", title: "历史已批准计划", scope_statement: "原范围", timezone: "Asia/Shanghai", packages: [], version: 1 },
    work_items: [{ id: "old-work", key: "work", plan_id: "old-plan", project_id: "project", title: "真实完成的旧工作", state: "completed", assignee_id: "recipient", deliverable_id: "planned", actual_deliverable_id: "archived-actual", actual_material_id: "real-file", start_date: "2026-11-11", end_date: "2026-11-11", daily_hours: "2", predecessors: [], description: "原事实", evidence: "真实完成记录", version: 3, actions: { start: true, complete: true } }],
    governance: { issues: [], handoffs: [], closeouts: [{ id: "old-closeout", version: 2, state: "closed", effective_state: "needs_review", basis_valid: false, review_reason: "原实际成果来源已变化", summary: "原冻结结项", lessons: "原经验", actions: { close: true } }] },
    purpose: "仅用于编制批准补救的可读历史；不使原依据恢复有效，不允许执行旧工作。",
  };
  const facts: ProjectReviewSummary = { record_id: "project", project_id: "project", reviews: [], visibility: "full", boundary: "项目批准复核", context };
  it("普通执行头不可见时优先使用授权context，并剥离全部旧执行动作", () => {
    const history = reviewHistoryExecution(facts, { head: null } as never)!;
    expect(history.head?.current_plan_id).toBe("old-plan");
    expect(Object.values(history.work_items[0].actions).some(Boolean)).toBe(false);
    expect(Object.values(history.governance!.closeouts[0].actions!).some(Boolean)).toBe(false);
    expect(context.work_items[0].actions.start).toBe(true);
    const html = renderToStaticMarkup(createElement(ProjectReviewHistory, { history, purpose: context.purpose, members: [{ id: "recipient", name: "原成员" }], onOpen: () => {} }));
    expect(html).toContain("不使原依据恢复有效"); expect(html).toContain("原结项依据仍然失效"); expect(html).toContain("真实完成记录"); expect(html).toContain("real-file");
    expect(html).not.toContain("开始工作"); expect(html).not.toContain("记录工作完成"); expect(html).not.toContain("完成接收事项");
    const form = renderToStaticMarkup(createElement(ProjectReviewForm, { project: { id: "project", version: 8 } as BusinessRecord, summary: history, closeout: history.governance!.closeouts[0], members: [], disabled: false, onSubmit: () => {}, onError: () => {} }));
    expect(form).toContain("真实完成的旧工作"); expect(form).toContain("旧工作处置");
  });
  it("权限受限、明确无context或context_error时不从普通执行事实恢复创建入口", () => {
    const fallback = reviewHistoryExecution(facts)!;
    expect(reviewHistoryExecution({ ...facts, visibility: "restricted" }, fallback)).toBeNull();
    expect(reviewHistoryExecution({ ...facts, context: null }, fallback)).toBeNull();
    expect(reviewHistoryExecution({ ...facts, context: null, context_error: "原冻结来源已变化" }, fallback)).toBeNull();
  });
});
describe("按真实服务端shape确认命令已提交", () => {
  const review = { id: "source", source_record_id: "source", source_record_version: 4, state: "ready", mode: "reopen" };
  const acknowledgement = { id: "ack", version: 1, target_id: "work:old-work", assignee_id: "recipient", source_record_id: "source" };
  it("确认返回的review没有通用version；ack实体有version", () => {
    expect(reviewResultValid({ action: "review_ack" }, { acknowledgement, review })).toBe(true);
    expect(reviewResultValid({ action: "review_ack" }, { found: true, acknowledgement, review, replayed: true })).toBe(true);
    expect(reviewResultValid({ action: "review_ack" }, { acknowledgement: { id: "ack" }, review })).toBe(false);
    expect(reviewResultValid({ action: "review_ack", body: { target_id: "another-target" } }, { acknowledgement, review })).toBe(false);
  });
  it("200空对象、截断实体及错误模式的应用结果均保留未知", () => {
    for (const action of ["review_create", "review_ack", "review_apply"]) expect(reviewResultValid({ action }, {})).toBe(false);
    expect(reviewResultValid({ action: "review_apply" }, { review, closeout: { id: "closing", version: 1 } })).toBe(false);
    expect(reviewResultValid({ action: "review_apply" }, { review: { ...review, state: "applied" }, plan: { id: "new-plan", version: 1 } })).toBe(true);
    expect(reviewResultValid({ action: "review_apply" }, { review: { ...review, mode: "replace_closeout", state: "applied" }, closeout: { id: "new-closeout", version: 1 } })).toBe(true);
  });
});
describe("复核业务输入与批准来源", () => {
  it("费用保留精确十进制，所有工作与交接处置需要明确依据", () => {
    expect(validateReviewProposal(proposal, "reopen").cost_delta).toBe("9007199254740993.01");
    expect(() => validateReviewProposal({ ...proposal, cost_delta: "1e5" }, "reopen")).toThrow("十进制");
    expect(() => validateReviewProposal({ ...proposal, work_dispositions: [{ ...proposal.work_dispositions[0], target_key: undefined }] }, "reopen")).toThrow("工作包");
  });
  it("替代结项可以零验收，以明确剩余交接覆盖；本人确认由后端单独办理", () => {
    expect(validateReviewProposal({ ...proposal, work_dispositions: [], handoff_dispositions: [{ handoff_id: "old", action: "transfer", reason: "转入新closing剩余事项" }], closeout: { close_type: "handover", acceptance_ids: [], remaining: [{ kind: "work", id: "old-work", assignee_id: "recipient", description: "真实接收", due_date: "2026-11-13" }], lessons: "新经验", summary: "新结项" } }, "replace_closeout").closeout?.acceptance_ids).toEqual([]);
  });
  it("来源显示工作处置、接收人和新结项结构，不向用户展示裸JSON", () => {
    const html = renderToStaticMarkup(createElement(ProjectReviewSourceValue, { record: { object_key: "project_review", values: { proposal: JSON.stringify(proposal) } } as unknown as BusinessRecord, field: "proposal", members: [{ id: "recipient", name: "真实接收人" }] }));
    expect(html).toContain("重新执行"); expect(html).toContain("真实接收人"); expect(html).toContain("9007199254740993.01"); expect(html).not.toContain('"work_dispositions"');
  });
  it("草稿入口明确完整审批与生效边界，没有简单恢复按钮", () => {
    const html = renderToStaticMarkup(createElement(ProjectReviewForm, { project: { id: "project", version: 8 } as BusinessRecord, summary: { work_items: [], governance: { handoffs: [], issues: [] } } as never, closeout: { id: "old-closeout", version: 1 }, members: [], disabled: false, onSubmit: () => {}, onError: () => {} }));
    expect(html).toContain("批准后还须接收人确认"); expect(html).toContain("保存闭档复核草稿"); expect(html).not.toContain("恢复项目");
  });
  it("沿用已完成成果后，真实完成人与当前接管责任人分别显示", () => {
    const work = { id: "work", key: "work", title: "沿用真实成果", state: "completed", assignee_id: "recipient", completed_by: "original-worker", predecessors: [], deliverable_id: "delivery", daily_hours: "2", start_date: "2026-11-12", end_date: "2026-11-12", actions: {}, version: 1 };
    const html = renderToStaticMarkup(createElement(ProjectExecutionWork, { work: work as never, all: [work] as never, members: [{ id: "recipient", name: "新接管人" }, { id: "original-worker", name: "原实际完成人" }], disabled: true, onAction: () => {}, onOpenRecord: () => {} }));
    expect(html).toContain("当前责任人：新接管人"); expect(html).toContain("实际完成人：原实际完成人");
  });
});
