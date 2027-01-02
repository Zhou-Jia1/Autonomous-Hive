import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemberStatusPanel } from "../src/enterprise/MemberStatusPanel";
import { activeMemberOptions, memberEnabled, memberStatusRequest } from "../src/enterprise/member-status-model";
import { transferCandidates } from "../src/enterprise/process-transfer";
import type { Member, ProcessInstance, User } from "../src/enterprise/api";

const admin: User = { user_id: "admin", tenant_id: "tenant", name: "管理员", email: "admin@example.test", role: "admin" };
const members: Member[] = [admin, { user_id: "active", name: "有效成员", enabled: true, status_version: 2 },
  { user_id: "disabled", name: "停用成员", enabled: false, status_version: 3 }];

describe("member account status", () => {
  it("treats legacy members as enabled while excluding explicitly disabled recipients", () => {
    expect(memberEnabled(admin)).toBe(true);
    expect(activeMemberOptions(members).map((member) => member.user_id)).toEqual(["admin", "active"]);
    const process = { status: "waiting_approval", assignee_ids: ["admin"] } as ProcessInstance;
    expect(transferCandidates(process, members, "admin").map((member) => member.user_id)).toEqual(["active"]);
  });
  it("submits current state versions and requires a concrete reason", () => {
    expect(memberStatusRequest(members[1], false, "  人员离岗  ")).toEqual({ enabled: false, version: 2, reason: "人员离岗" });
    expect(memberStatusRequest(members[2], true, "恢复工作")).toEqual({ enabled: true, version: 3, reason: "恢复工作" });
    expect(memberStatusRequest(admin, false, "状态迁移").version).toBe(0);
    expect(() => memberStatusRequest(members[1], false, "  ")).toThrow("原因");
    expect(() => memberStatusRequest(members[1], true, "启用")).toThrow("状态已变化");
  });
  it("renders distinct stop and resume actions and prevents disabling the signed-in admin", () => {
    const html = renderToStaticMarkup(createElement(MemberStatusPanel, { members, user: admin, onChanged: () => {} }));
    expect(html).toContain("已停用");
    expect(html).toContain("停用账号访问");
    expect(html).toContain("启用账号访问");
    expect(html).toContain("不能停用本人");
    expect(html).not.toContain('aria-label="管理员账号状态变更原因"');
    expect(html).toContain("职责交接与最终移除");
  });
  it("keeps the last effective administrator protected even when the operator is a different account", () => {
    const viewer = { ...admin, user_id: "other-admin" };
    const html = renderToStaticMarkup(createElement(MemberStatusPanel, { members: [admin], user: viewer, onChanged: () => {} }));
    expect(html).toContain("至少需要保留一位有效管理员");
    expect(html).not.toContain("确认停用");
  });
});
