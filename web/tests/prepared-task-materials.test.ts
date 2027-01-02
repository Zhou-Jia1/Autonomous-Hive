import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { existsSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { RequestError } from "../src/enterprise/api";

let model: typeof import("../src/enterprise/prepared-task-materials-model");
let view: typeof import("../src/enterprise/PreparedTaskMaterials");
beforeAll(async () => {
  if (existsSync(new URL("../src/enterprise/prepared-task-materials-model.ts", import.meta.url))) model = await import("../src/enterprise/prepared-task-materials-model");
  if (existsSync(new URL("../src/enterprise/PreparedTaskMaterials.tsx", import.meta.url))) view = await import("../src/enterprise/PreparedTaskMaterials");
});
afterEach(() => { model?.clearTaskMaterialAttempts(); vi.unstubAllGlobals(); });
const owner = "tenant:owner", root = "actual-root";
const sha = "a".repeat(64);
const row = { id: "material-one", task_id: root, name: "实际提案原件.txt", bytes: 12, sha256: sha };

describe("任务材料强合同与原件边界", () => {
  it("只投影实际材料字段，核同Root并拒绝重复ID/不精确字节/SHA", () => {
    expect(model).toBeDefined();
    expect(model.parseTaskMaterials([{ ...row, tenant_id: "hidden", execution_origin: { private: true }, file_id: "internal" }], root)).toEqual([row]);
    for (const value of [[{ ...row, task_id: "other-root" }], [row, row], [{ ...row, bytes: true }], [{ ...row, bytes: 1.5 }], [{ ...row, bytes: -1 }], [{ ...row, sha256: "not-a-digest" }], { items: [row] }]) expect(() => model.parseTaskMaterials(value, root)).toThrow();
  });
  it("本地文件需非空并遵守服务器100MB与Windows文件名合同", () => {
    for (const file of [{ name: "empty.txt", size: 0 }, { name: "huge.txt", size: 100_000_001 }, { name: "../escape", size: 1 }, { name: "CON.txt", size: 1 }, { name: "file. ", size: 1 }]) expect(() => model.validateTaskMaterialFile(file)).toThrow();
    expect(() => model.validateTaskMaterialFile({ name: "原件.txt", size: 100_000_000 })).not.toThrow();
  });
  it("文件SHA来自实际字节而非用户填写", async () => {
    expect(await model.taskMaterialDigest(new Blob(["abc"])) ).toBe("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  });
  it("上传响应不能冒用同任务旧材料或不同文件/字节/SHA", () => {
    const attempt = model.beginTaskMaterialAttempt(owner, root, { name: row.name, size: row.bytes }, sha, []);
    expect(model.confirmTaskMaterialUpload(attempt, row)).toEqual(row);
    for (const altered of [{ ...row, bytes: 13 }, { ...row, name: "other.txt" }, { ...row, sha256: "b".repeat(64) }, { ...row, task_id: "another" }]) expect(() => model.confirmTaskMaterialUpload(attempt, altered)).toThrow();
    model.clearTaskMaterialAttempts();
    const old = model.beginTaskMaterialAttempt(owner, root, { name: row.name, size: row.bytes }, sha, [row]);
    expect(() => model.confirmTaskMaterialUpload(old, row)).toThrow();
  });
});

describe("上传失联的当前身份/Root内存核对", () => {
  const start = (before = [] as typeof row[]) => model.beginTaskMaterialAttempt(owner, root, { name: row.name, size: row.bytes }, sha, before);
  it("未知结果锁住同Root的新上传；另一身份/Root不拿到原请求", () => {
    const attempt = start(); expect(model.pendingTaskMaterialAttempt(owner, root)).toEqual(attempt);
    expect(() => start()).toThrow();
    expect(model.pendingTaskMaterialAttempt("tenant:other", root)).toBeNull();
    expect(model.pendingTaskMaterialAttempt(owner, "other-root")).toBeNull();
    expect(model.finishTaskMaterialAttempt({ ...attempt, serial: "stale" })).toBe(false);
    expect(model.pendingTaskMaterialAttempt(owner, root)).toEqual(attempt);
  });
  it("只有唯一新增同名/字节/SHA材料确认成功，既有相同材料不能充当回执", () => {
    const before = { ...row, id: "before-upload" }, attempt = start([before]);
    expect(model.reconcileTaskMaterialAttempt(attempt, [before])).toEqual({ status: "not_found" });
    expect(model.reconcileTaskMaterialAttempt(attempt, [before, row])).toEqual({ status: "confirmed", material: row });
    expect(model.reconcileTaskMaterialAttempt(attempt, [before, row, { ...row, id: "another-new" }])).toEqual({ status: "ambiguous" });
  });
  it("一次空GET或不匹配GET不能解除未知锁；成功核对才显式完成", () => {
    const attempt = start();
    expect(model.reconcileTaskMaterialAttempt(attempt, [])).toEqual({ status: "not_found" });
    expect(model.pendingTaskMaterialAttempt(owner, root)).toEqual(attempt);
    expect(model.reconcileTaskMaterialAttempt(attempt, [{ ...row, bytes: 13 }])).toEqual({ status: "not_found" });
    expect(model.finishTaskMaterialAttempt(attempt)).toBe(true); expect(model.pendingTaskMaterialAttempt(owner, root)).toBeNull();
  });
  it("明确校验拒绝可重选；401/403/5xx/断网/破损200仍需核对", () => {
    for (const status of [400, 404, 409, 413, 415, 422]) expect(model.definitiveTaskMaterialFailure(new RequestError("rejected", status))).toBe(true);
    for (const cause of [new TypeError("disconnect"), new RequestError("denied", 401), new RequestError("denied", 403), new RequestError("server", 500), new RequestError("broken", 200)]) expect(model.definitiveTaskMaterialFailure(cause)).toBe(false);
  });
});

describe("GET权限代际与实际multipart请求", () => {
  it("首个403立即清旧列表，慢200晚归无效且内存未知上传不丢", async () => {
    const attempt = model.beginTaskMaterialAttempt(owner, root, { name: row.name, size: row.bytes }, sha, []);
    let cleared = 0; const gate = model.createTaskMaterialReadGate(() => cleared++), slow = gate.begin("list"), denied = gate.begin("download");
    let resolve!: (v: unknown) => void; const late = new Promise(resolveValue => { resolve = resolveValue; });
    const old = gate.watch(slow, late);
    await expect(gate.watch(denied, Promise.reject(new RequestError("forbidden", 403)))).rejects.toThrow();
    expect(cleared).toBe(1); expect(slow.isCurrent()).toBe(false); expect(model.pendingTaskMaterialAttempt(owner, root)).toEqual(attempt);
    resolve([row]); await old; expect(slow.isCurrent()).toBe(false);
  });
  it("Root切换/清理使旧GET失效，不删除其他身份待核验上传", () => {
    let cleared = 0; const gate = model.createTaskMaterialReadGate(() => cleared++), read = gate.begin("list");
    model.beginTaskMaterialAttempt(owner, root, { name: row.name, size: row.bytes }, sha, []);
    gate.clear(); expect(read.signal.aborted).toBe(true); expect(read.isCurrent()).toBe(false); expect(cleared).toBe(1);
    expect(model.pendingTaskMaterialAttempt(owner, root)).not.toBeNull();
  });
  it("multipart不发JSON Content-Type或自造幂等键，读取实际服务端回执", async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(row), { status: 200 })); vi.stubGlobal("fetch", fetcher);
    const file = new File(["actual"], "original.txt", { type: "text/plain" });
    expect(await model.uploadTaskMaterial(root, file)).toEqual(row);
    const [url, init] = fetcher.mock.calls[0]; expect(url).toBe("/api/tasks/actual-root/materials"); expect(init.method).toBe("POST"); expect(init.credentials).toBe("same-origin");
    expect(init.headers).toBeUndefined(); expect(init.signal).toBeUndefined(); expect(init.body).toBeInstanceOf(FormData);
    expect([...init.body.keys()]).toEqual(["file"]); expect(init.body.get("file").name).toBe("original.txt");
  });
  it("下载请求保当前权限且验证真实字节，不把非JSON失败当成功", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("abc", { status: 200 })));
    await expect(model.downloadTaskMaterial({ ...row, bytes: 3, sha256: "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad" })).resolves.toBeInstanceOf(Blob);
    await expect(model.downloadTaskMaterial(row)).rejects.toThrow();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("denied", { status: 403 })));
    await expect(model.fetchTaskMaterials(root)).rejects.toMatchObject({ status: 403 });
  });
});

describe("材料只读显示及独立嵌入", () => {
  it("显示真实ID/字节/SHA和可核下载，不输出内部元数据或官方认证断言", () => {
    const html = renderToStaticMarkup(createElement(view.TaskMaterialList, { materials: [row], disabled: false }));
    expect(html).toContain(row.name); expect(html).toContain(row.id); expect(html).toContain(sha); expect(html).toContain("12 字节");
    expect(html).toContain("下载核对原件"); expect(html).not.toContain("file_id"); expect(html).not.toContain("官方认证"); expect(html).not.toMatch(/<form\b/); expect(html).not.toMatch(/<button(?![^>]*type="button")/);
    expect(html).toContain("overflow-wrap:anywhere");
  });
  it("初始即阻止在列表未核验时上传，没有嵌套form/浏览器存储/自动采用动作", () => {
    const html = renderToStaticMarkup(createElement(view.PreparedTaskMaterials, { owner, taskId: root, disabled: false }));
    expect(html).toContain("核验任务附件"); expect(html).toContain("不代表官方证明"); expect(html).toMatch(/type="file"[^>]*disabled/); expect(html).not.toContain(row.name); expect(html).not.toMatch(/<form\b/);
  });
  it("未知上传提示如实区分办理窗口与浏览器内存，不在未核验视图泄出文件名/SHA", () => {
    model.beginTaskMaterialAttempt(owner, root, { name: row.name, size: row.bytes }, sha, []);
    const html = renderToStaticMarkup(createElement(view.PreparedTaskMaterials, { owner, taskId: root, disabled: false }));
    expect(html).toContain("关闭此办理窗口可保留"); expect(html).toContain("刷新或关闭浏览器会丢失本地核对标记");
    expect(html).not.toContain(row.name); expect(html).not.toContain(sha); expect(html).toMatch(/type="file"[^>]*disabled/);
  });
});

// Pinned actual synthetic HTTP material responses.
const actualHttpMaterials = [{"synthetic_authenticated_http":true,"backend":"sqlite","root":"aad4da966d9f45df867cf787376810d362fdde405a2910348e64f977ebdc5f0b","initial":[],"uploaded":{"id":"645407a500444be5b3bb767666fd0edb","task_id":"aad4da966d9f45df867cf787376810d362fdde405a2910348e64f977ebdc5f0b","name":"合成原件.txt","bytes":76,"sha256":"7ce54af88a31c724fbb38454afacc9fa92df8c48261a670eef739622be0f3056"},"listed":[{"id":"645407a500444be5b3bb767666fd0edb","task_id":"aad4da966d9f45df867cf787376810d362fdde405a2910348e64f977ebdc5f0b","name":"合成原件.txt","bytes":76,"sha256":"7ce54af88a31c724fbb38454afacc9fa92df8c48261a670eef739622be0f3056"}],"downloaded_bytes":76,"downloaded_sha256":"7ce54af88a31c724fbb38454afacc9fa92df8c48261a670eef739622be0f3056","validation_failure_status":422,"after_revocation_statuses":{"list":403,"download":403,"upload":403},"prepared_root_still_paused":true,"material_count_after_denial":1,"model_provider_request_forbidden":true},{"synthetic_authenticated_http":true,"backend":"postgres","root":"40a7c643b7afcf3a08e7ee4178270fd4d4b9a74a83caf4e410193b2b2ca6fcd8","initial":[],"uploaded":{"id":"6297c60cac074cbfa80b1818dfafd33c","task_id":"40a7c643b7afcf3a08e7ee4178270fd4d4b9a74a83caf4e410193b2b2ca6fcd8","name":"合成原件.txt","bytes":76,"sha256":"7ce54af88a31c724fbb38454afacc9fa92df8c48261a670eef739622be0f3056"},"listed":[{"id":"6297c60cac074cbfa80b1818dfafd33c","task_id":"40a7c643b7afcf3a08e7ee4178270fd4d4b9a74a83caf4e410193b2b2ca6fcd8","name":"合成原件.txt","bytes":76,"sha256":"7ce54af88a31c724fbb38454afacc9fa92df8c48261a670eef739622be0f3056"}],"downloaded_bytes":76,"downloaded_sha256":"7ce54af88a31c724fbb38454afacc9fa92df8c48261a670eef739622be0f3056","validation_failure_status":422,"after_revocation_statuses":{"list":403,"download":403,"upload":403},"prepared_root_still_paused":true,"material_count_after_denial":1,"model_provider_request_forbidden":true}];

describe("实际双库HTTP合同消费者（不是浏览器验收）", () => {
  it.each(actualHttpMaterials)("$backend实际服务器材料回执/列表/下载SHA可消费", fixture => {
    const rows = model.parseTaskMaterials(fixture.listed, fixture.root);
    expect(model.parseTaskMaterials(fixture.initial, fixture.root)).toEqual([]);
    const attempt = model.beginTaskMaterialAttempt(owner, fixture.root, { name: fixture.uploaded.name, size: fixture.uploaded.bytes }, fixture.uploaded.sha256, []);
    expect(model.confirmTaskMaterialUpload(attempt, fixture.uploaded)).toEqual(rows[0]);
    expect(model.reconcileTaskMaterialAttempt(attempt, rows)).toEqual({ status: "confirmed", material: rows[0] });
    expect(rows[0].bytes).toBe(fixture.downloaded_bytes); expect(rows[0].sha256).toBe(fixture.downloaded_sha256);
    expect(fixture.after_revocation_statuses).toEqual({ list: 403, download: 403, upload: 403 });
    expect(fixture.prepared_root_still_paused).toBe(true);
    const html = renderToStaticMarkup(createElement(view.TaskMaterialList, { materials: rows, disabled: false }));
    expect(html).toContain(fixture.uploaded.id); expect(html).toContain(fixture.uploaded.sha256);
  });
});
