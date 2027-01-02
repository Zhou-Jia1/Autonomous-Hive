import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { existsSync } from "node:fs";
import * as api from "../../src/zh/api";

let model: any;
beforeAll(async () => {
  if (existsSync(new URL("../../src/zh/pages/legacy-task-read-state.ts", import.meta.url))) model = await import("../../src/zh/pages/legacy-task-read-state");
});
afterEach(() => { model?.clearLegacyControlAttempts(); vi.unstubAllGlobals(); });

const owner="tenant:owner", task="original-root";
const detail={id:task,version:7,status:"running",title:"PRIVATE TITLE",goal:"PRIVATE GOAL",artifacts:[{output:"PRIVATE REPORT"}]};
const failure=(status:number)=>Object.assign(new Error("server refused"),{status});

describe("Legacy任务读取代际与当前权限",()=>{
  it.each([401,403,404])("Root读取HTTP %i清所有正文并使慢200失效",async status=>{
    expect(model).toBeDefined();
    let clear=0;
    const gate=model.createLegacyTaskReadGate(()=>clear++), root=gate.begin("task"), files=gate.begin("workspace");
    let resolve!:(value:unknown)=>void;
    const slow=new Promise(done=>{resolve=done;});
    const pending=gate.watch(root,slow,{rootMissing:true});
    await expect(gate.watch(files,Promise.reject(failure(status)),{rootMissing:true})).rejects.toThrow();
    resolve(detail);await pending;
    expect(clear).toBe(1);expect(root.isCurrent()).toBe(false);expect(root.signal.aborted).toBe(true);
  });
  it("单文件404只报告文件不存在，401/403仍清整个Root",async()=>{
    const clears:number[]=[],gate=model.createLegacyTaskReadGate((cause:Error&{status:number})=>clears.push(cause.status));
    let token=gate.begin("preview");
    await expect(gate.watch(token,Promise.reject(failure(404)))).rejects.toThrow();
    expect(token.isCurrent()).toBe(true);expect(clears).toEqual([]);
    token.finish();token=gate.begin("preview");
    await expect(gate.watch(token,Promise.reject(failure(403)))).rejects.toThrow();expect(clears).toEqual([403]);
  });
  it("同路径新读取和身份/Root卸载会阻断旧成功，但不取消控制请求",async()=>{
    const gate=model.createLegacyTaskReadGate(()=>{}), old=gate.begin("task"), current=gate.begin("task");
    expect(old.signal.aborted).toBe(true);expect(old.isCurrent()).toBe(false);expect(current.isCurrent()).toBe(true);
    const attempt=model.beginLegacyControl(owner,task,{action:"pause"});gate.invalidate();
    expect(current.signal.aborted).toBe(true);expect(model.pendingLegacyControls(owner,task)).toEqual([attempt]);
    expect(model.pendingLegacyControls("other-owner",task)).toEqual([]);expect(model.pendingLegacyControls(owner,"other-root")).toEqual([]);
  });
  it("读完成后延迟React更新仍受新代际阻断",()=>{
    const gate=model.createLegacyTaskReadGate(()=>{}), old=gate.begin("task");old.finish();
    expect(old.isCurrent()).toBe(true);gate.begin("task");expect(old.isCurrent()).toBe(false);
  });
  it("普通刷新不撤销同身份Root的可读快照代际；真实拒绝才改变代际",async()=>{
    const gate=model.createLegacyTaskReadGate(()=>{}), first=gate.begin("task"), epoch=gate.generation;
    first.finish();const next=gate.begin("task");expect(gate.generation).toBe(epoch);
    await expect(gate.watch(next,Promise.reject(new api.ApiRequestError("破损200正文",200)))).rejects.toThrow();
    expect(gate.generation).toBeGreaterThan(epoch);
    const fresh=gate.begin("task");expect(await gate.watch(fresh,Promise.resolve(detail))).toBe(detail);expect(fresh.isCurrent()).toBe(true);
  });
  it("业务快照必须匹配当前Root且有正文，metadata不能当完整任务",()=>{
    expect(model.readableLegacyTask(detail,task)).toBe(detail);
    for(const value of [{...detail,id:"other"},{id:task,status:"paused",version:8},{...detail,can_read:false},null,[]])expect(()=>model.readableLegacyTask(value,task)).toThrow();
  });
});

describe("控制回包与未确认原请求",()=>{
  it("只接受白名单metadata，绝不带回goal/report/artifacts/工具/错误正文",()=>{
    const metadata=model.legacyControlMetadata({...detail,mode:"hybrid",error:"HIDDEN ERROR",enterprise_proposal_control_epoch:3},task);
    expect(metadata).toEqual({id:task,version:7,status:"running",mode:"hybrid",enterprise_proposal_control_epoch:3});
    expect(JSON.stringify(metadata)).not.toMatch(/PRIVATE|HIDDEN|artifacts/);
    expect(()=>model.legacyControlMetadata({...detail,id:"another"},task)).toThrow();
  });
  it("未知控制原body跨读取清空保留，迟到旧控制回包仅确认自己的记录",()=>{
    const old=model.beginLegacyControl(owner,task,{action:"resume"}), stop=model.beginLegacyControl(owner,task,{action:"cancel"});
    expect(old.body).toBe(JSON.stringify({action:"resume"}));
    model.finishLegacyControl(old);
    expect(model.pendingLegacyControls(owner,task)).toEqual([stop]);
    expect(model.pendingLegacyControls("other-owner",task)).toEqual([]);
    expect(model.finishLegacyControl({...stop,serial:"forged"})).toBe(false);
    expect(model.pendingLegacyControls(owner,task)).toEqual([stop]);
  });
});

describe("实际fetch读取错误保留HTTP状态",()=>{
  it.each([401,403,404])("现有api错误HTTP %i仍有message且带status",async status=>{
    vi.stubGlobal("fetch",vi.fn(async()=>new Response(JSON.stringify({detail:"当前权限不足"}),{status,headers:{"Content-Type":"application/json"}})));
    const cause=await api.api("/tasks/root").catch(error=>error);
    expect(cause).toBeInstanceOf(Error);expect(cause.message).toBe("当前权限不足");expect(cause.status).toBe(status);
  });
  it("反向代理非JSON403也保留真实HTTP状态",async()=>{
    vi.stubGlobal("fetch",vi.fn(async()=>new Response("<html>permission denied</html>",{status:403,headers:{"Content-Type":"text/html"}})));
    const cause=await api.api("/tasks/root").catch(error=>error);
    expect(cause).toBeInstanceOf(api.ApiRequestError);expect(cause.status).toBe(403);expect(cause.message).toContain("403");
  });
  it("GET默认no-store；FormData和原JSON请求语义保持",async()=>{
    const fetch=vi.fn(async()=>new Response("{}",{status:200,headers:{"Content-Type":"application/json"}}));vi.stubGlobal("fetch",fetch);
    await api.api("/tasks/root",{cache:"force-cache"});expect(fetch.mock.calls[0][1]).toMatchObject({cache:"no-store",credentials:"same-origin"});
    const form=new FormData();form.append("file",new Blob(["test"]),"input.txt");
    await api.api("/tasks/root/materials",{method:"POST",body:form});
    expect(fetch.mock.calls[1][1].body).toBe(form);expect(fetch.mock.calls[1][1].headers).not.toHaveProperty("Content-Type");
    await api.post("/tasks/root/control",{action:"pause"});expect(fetch.mock.calls[2][1].body).toBe('{"action":"pause"}');
  });
});
