import { afterEach, describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { readFileSync } from "node:fs";
import { HandoverAcceptancePanel, HandoverAcceptanceResult } from "../src/enterprise/HandoverAcceptancePanel";
import { clearHandover, handoverCommand, parseHandoverView, pendingHandover, saveHandover } from "../src/enterprise/handover-acceptance-model";

const owner = "tenant:user", taskId = "actual-task";
// Protocol-only synthetic DTO, not a claim that these IDs represent domain facts.
const raw = { task_id: taskId, task_version: 8, task_status: "waiting_proposal", proposal_state: "approved_handover", control_epoch: 2,
  available: true, accepted: false, status: "approved_handover", domain_application_proven: false, basis_digest: "a".repeat(64),
  proposal_version: 4, parent_version: 3, proposal_id: "proposal", parent_process_id: "parent", source_id: "source", source_version: 5,
  review_process_id: "review", review_version: 6, publication_id: "publication", material: { id: "material", name: "合成协议示例.txt", sha256: "b".repeat(64), bytes: 132, version: 1 } };
afterEach(() => { const command = pendingHandover(owner, taskId); if (command) clearHandover(command); });
describe("本人批准提案的交接验收", () => {
  it.each(["sqlite", "postgres"])("消费实际%s认证HTTP验收和Parent推进后的DTO", backend => {
    const fixture = JSON.parse(readFileSync(new URL(`./fixtures/handover/${backend}-hybrid.json`, import.meta.url), "utf8"));
    expect(fixture.synthetic_authenticated_http).toBe(true);
    const view = parseHandoverView(fixture.preview, fixture.task_id);
    const command = handoverCommand(fixture.owner, view, fixture.command.reason, true, fixture.command.idempotency_key);
    expect(JSON.parse(command.body)).toEqual(fixture.command);
    for (const raw of [fixture.accepted, fixture.after_parent]) {
      const accepted = parseHandoverView(raw, fixture.task_id);
      expect(accepted.accepted).toBe(true); expect(accepted.available).toBe(false); expect(accepted.domain_application_proven).toBe(false);
      expect(renderToStaticMarkup(createElement(HandoverAcceptanceResult, { view: accepted }))).toContain("不证明领域事实已应用");
    }
  });
  it("完整当前DTO可用于显式交接，服务端额外正文不会进入客户端快照", () => {
    const view = parseHandoverView({ ...raw, output: "RAW_SECRET", actor_id: "untrusted" }, taskId);
    expect(view).toEqual(raw); expect(view).not.toHaveProperty("output"); expect(view).not.toHaveProperty("actor_id");
    expect(() => handoverCommand(owner, view, "本人已核对", false, "key")).toThrow();
    expect(() => handoverCommand(owner, view, " ", true, "key")).toThrow();
    const command = handoverCommand(owner, view, " 本人只验收提案交接 ", true, "original");
    expect(JSON.parse(command.body)).toEqual({ task_version: 8, proposal_version: 4, parent_version: 3, control_epoch: 2,
      basis_digest: raw.basis_digest, acceptance: "approved_proposal_handover", reason: "本人只验收提案交接", idempotency_key: "original" });
    expect(command.body).not.toContain('"apply"'); expect(command.body).not.toContain('"output"');
  });
  it("未知回应保持原正文和键，版本或停止代际变化不能替换，身份和任务隔离", () => {
    const view = parseHandoverView(raw, taskId), original = handoverCommand(owner, view, "明确交接", true, "original");
    saveHandover(original);
    expect(() => handoverCommand(owner, { ...view, task_version: 9, control_epoch: 3 }, "新原因", true, "new")).toThrow();
    expect(() => saveHandover({ ...original, body: original.body.replace("original", "new") })).toThrow();
    expect(pendingHandover(owner, taskId)).toBe(original);
    expect(pendingHandover("tenant:other", taskId)).toBeNull(); expect(pendingHandover(owner, "other-task")).toBeNull();
    clearHandover({ ...original, body: "different" }); expect(pendingHandover(owner, taskId)).toBe(original);
  });
  it("跨任务、损坏材料、伪生效或不一致状态不能作为交接依据", () => {
    for (const value of [{ ...raw, task_id: "other" }, { ...raw, domain_application_proven: true }, { ...raw, task_version: true },
      { ...raw, control_epoch: -1 }, { ...raw, material: { ...raw.material, bytes: 0 } }, { ...raw, accepted: true }, { ...raw, task_status: "paused" }]) expect(() => parseHandoverView(value, taskId)).toThrow();
    const unavailable = parseHandoverView({ ...raw, available: false, status: "not_available", output: "PRIVATE" }, taskId);
    expect(unavailable.material).toBeUndefined(); expect(unavailable.basis_digest).toBeUndefined();
    expect(() => handoverCommand(owner, unavailable, "本人交接", true, "key")).toThrow();
  });
  it("已验收交接不显示为领域已生效，界面无嵌套表单或自动验收", () => {
    const accepted = parseHandoverView({ ...raw, available: false, accepted: true, status: "accepted_handover", task_status: "completed", acceptance_id: "acceptance" }, taskId);
    const result = renderToStaticMarkup(createElement(HandoverAcceptanceResult, { view: accepted }));
    expect(result).toContain("不证明领域事实已应用"); expect(result).toContain("acceptance");
    const panel = renderToStaticMarkup(createElement(HandoverAcceptancePanel, { owner, taskId, disabled: false, onChanged() {} }));
    expect(panel).not.toContain("<form"); expect(panel).toContain("核对可交接提案"); expect(panel).not.toContain("明确验收提案交接");
  });
});
