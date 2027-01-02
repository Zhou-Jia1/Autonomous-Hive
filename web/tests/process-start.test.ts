import { afterEach, describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { clearProcessStart, confirmProcessStart, ownsProcessStart, pendingProcessStart, processStartCommand, sameProcessStartContext, saveProcessStart } from "../src/enterprise/process-start-model";
import { ProcessSnapshot } from "../src/enterprise/SupplierProcessSnapshot";
import { StartProcess } from "../src/enterprise/StartProcess";
import { carryPreparationIntent, updatePreparedTaskSelection } from "../src/enterprise/proposal-execution-model";
import type { BusinessRecord } from "../src/enterprise/api";

const identity = { owner: "tenant:user", recordId: "record", recordVersion: 2, definitionId: "definition", definitionVersion: 1, grantId: "grant", providerId: "provider" };
const ready = { busy: false, pending: false, incomplete: false };
afterEach(() => { const command = pendingProcessStart(identity); if (command) clearProcessStart(command); });
describe("业务流程发起与准备任务集成", () => {
  it("普通流程保持原请求字段，只有实际选中的任务进入采用映射", () => {
    const legacy = JSON.parse(processStartCommand(identity, {}, ready, "old").body);
    expect(legacy).toEqual({ definition_id: "definition", record_id: "record", grant_id: "grant", provider_id: "provider", idempotency_key: "old" });
    const tasks = JSON.parse('{"z":"task-z","__proto__":"task-proto","constructor":"task-constructor"}');
    expect(JSON.parse(processStartCommand(identity, tasks, ready, "prepared").body).prepared_ai_tasks).toEqual(tasks);
    expect(Object.keys(JSON.parse(processStartCommand(identity, tasks, ready, "prepared").body).prepared_ai_tasks)).toEqual(["__proto__", "constructor", "z"]);
  });
  it.each(["busy", "pending", "incomplete"] as const)("准备%s不能静默退回普通AI启动", key => {
    expect(() => processStartCommand(identity, {}, { ...ready, [key]: true }, "blocked")).toThrow();
    expect(() => processStartCommand(identity, { draft: "actual-task" }, { ...ready, [key]: true }, "blocked")).toThrow();
  });
  it("断网后的原正文/键锁定同一记录，换模板或业务版本不能造新键，其他用户隔离", () => {
    const original = processStartCommand(identity, { draft: "actual-task" }, ready, "original"); saveProcessStart(original);
    const next = { ...identity, recordVersion: 3, definitionId: "another" };
    expect(pendingProcessStart(next)).toBe(original); expect(sameProcessStartContext(original, next)).toBe(false);
    expect(ownsProcessStart(original, next)).toBe(true);
    expect(ownsProcessStart(original, { ...identity, owner: "tenant:another" })).toBe(false);
    expect(ownsProcessStart(original, { ...identity, recordId: "another" })).toBe(false);
    expect(() => processStartCommand(next, {}, ready, "new")).toThrow();
    expect(() => saveProcessStart({ ...original, body: original.body.replace("original", "new") })).toThrow();
    expect(pendingProcessStart({ ...identity, owner: "tenant:another" })).toBeNull();
    expect(pendingProcessStart({ ...identity, recordId: "other-record" })).toBeNull();
    expect(pendingProcessStart(identity)?.body).toBe(original.body);
    clearProcessStart({ ...original, body: "different" }); expect(pendingProcessStart(identity)).toBe(original);
    clearProcessStart(original); expect(pendingProcessStart(identity)).toBeNull();
  });
  it("不把跨记录响应或不完整响应当成真实发起成功", () => {
    const command = processStartCommand(identity, {}, ready, "key");
    const response = { id: "actual-process", version: 1, record_id: identity.recordId, definition_id: identity.definitionId };
    expect(confirmProcessStart(response, command).id).toBe("actual-process");
    for (const item of [null, {}, { ...response, record_id: "other" }, { ...response, definition_id: "other" }, { ...response, version: 0 }]) expect(() => confirmProcessStart(item, command)).toThrow();
  });
  it("同一业务记录的版本或授权变化保留逐节点准备意图，换身份不携带", () => {
    const chosen = updatePreparedTaskSelection({}, "constructor", "actual-task");
    const states = new Map([["incomplete", { ...ready, incomplete: true }], ["pending", { ...ready, pending: true }], ["ordinary", ready]]);
    const lost = carryPreparationIntent("tenant:user:record", "tenant:user:record", chosen, states, new Set(["old-node"]));
    expect([...lost].sort()).toEqual(["constructor", "incomplete", "old-node", "pending"]);
    expect([...carryPreparationIntent("tenant:user:record", "tenant:other:record", chosen, states, lost)]).toEqual([]);
    expect([...carryPreparationIntent("tenant:user:record", "tenant:user:other-record", chosen, states, lost)]).toEqual([]);
  });
  it("发起表单嵌入真实准备面板而无嵌套form，撤权流程即使带旧字段也不渲染正文", () => {
    const record = { id: "record", version: 2, scope: "private", owner_id: "user", title: "实际业务", object_key: "supplier" } as BusinessRecord;
    const html = renderToStaticMarkup(createElement(StartProcess, { owner: identity.owner, record, definitions: [{ id: "definition", version: 1, name: "业务流程", nodes: [{ id: "draft", type: "ai" }] }], grants: [], providers: [], onStarted() {}, onClose() {} }));
    expect(html).toContain("按当前业务记录准备 AI 节点"); expect(html.match(/<form/g)).toHaveLength(1);
    const restricted = renderToStaticMarkup(createElement(ProcessSnapshot, { process: { id: "process", version: 1, status: "blocked", definition_id: "definition", record_id: "record", restricted: true, snapshot: { leaked: "SECRET_OLD_CACHE" }, history: [{ comment: "SECRET_OLD_CACHE" }] }, members: [] }));
    expect(restricted).toContain("旧正文和快照保持隐藏"); expect(restricted).not.toContain("SECRET_OLD_CACHE");
  });
});
