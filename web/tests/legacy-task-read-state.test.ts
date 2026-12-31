import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { existsSync } from "node:fs";
import * as api from "../src/api";

let model: any;
beforeAll(async () => {
  if (existsSync(new URL("../src/pages/legacy-task-read-state.ts", import.meta.url))) model = await import("../src/pages/legacy-task-read-state");
});
afterEach(() => { model?.clearLegacyControlAttempts(); vi.unstubAllGlobals(); });

const owner="tenant:owner", task="original-root";
const detail={id:task,version:7,status:"running",title:"PRIVATE TITLE",goal:"PRIVATE GOAL",artifacts:[{output:"PRIVATE REPORT"}]};
const failure=(status:number)=>Object.assign(new Error("server refused"),{status});

describe("Legacy task read generation and access",()=>{
  it.each([401,403,404])("Root HTTP %i removes all content and invalidates a late 200",async status=>{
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
  it("A file 404 affects just the file while 401 and 403 clear the root",async()=>{
    const clears:number[]=[],gate=model.createLegacyTaskReadGate((cause:Error&{status:number})=>clears.push(cause.status));
    let token=gate.begin("preview");
    await expect(gate.watch(token,Promise.reject(failure(404)))).rejects.toThrow();
    expect(token.isCurrent()).toBe(true);expect(clears).toEqual([]);
    token.finish();token=gate.begin("preview");
    await expect(gate.watch(token,Promise.reject(failure(403)))).rejects.toThrow();expect(clears).toEqual([403]);
  });
  it("Reading the same path again or changing the account or root drops late reads but keeps control actions",async()=>{
    const gate=model.createLegacyTaskReadGate(()=>{}), old=gate.begin("task"), current=gate.begin("task");
    expect(old.signal.aborted).toBe(true);expect(old.isCurrent()).toBe(false);expect(current.isCurrent()).toBe(true);
    const attempt=model.beginLegacyControl(owner,task,{action:"pause"});gate.invalidate();
    expect(current.signal.aborted).toBe(true);expect(model.pendingLegacyControls(owner,task)).toEqual([attempt]);
    expect(model.pendingLegacyControls("other-owner",task)).toEqual([]);expect(model.pendingLegacyControls(owner,"other-root")).toEqual([]);
  });
  it("A delayed React update is rejected after a newer read",()=>{
    const gate=model.createLegacyTaskReadGate(()=>{}), old=gate.begin("task");old.finish();
    expect(old.isCurrent()).toBe(true);gate.begin("task");expect(old.isCurrent()).toBe(false);
  });
  it("A refresh preserves readable snapshots until access is denied",async()=>{
    const gate=model.createLegacyTaskReadGate(()=>{}), first=gate.begin("task"), epoch=gate.generation;
    first.finish();const next=gate.begin("task");expect(gate.generation).toBe(epoch);
    await expect(gate.watch(next,Promise.reject(new api.ApiRequestError("Malformed 200 body",200)))).rejects.toThrow();
    expect(gate.generation).toBeGreaterThan(epoch);
    const fresh=gate.begin("task");expect(await gate.watch(fresh,Promise.resolve(detail))).toBe(detail);expect(fresh.isCurrent()).toBe(true);
  });
  it("The snapshot must include the current root and its body. Metadata alone is insufficient",()=>{
    expect(model.readableLegacyTask(detail,task)).toBe(detail);
    for(const value of [{...detail,id:"other"},{id:task,status:"paused",version:8},{...detail,can_read:false},null,[]])expect(()=>model.readableLegacyTask(value,task)).toThrow();
  });
});

describe("Control replies and unconfirmed requests",()=>{
  it("Returns only approved metadata without goals, reports, artifacts, tools or error bodies",()=>{
    const metadata=model.legacyControlMetadata({...detail,mode:"hybrid",error:"HIDDEN ERROR",enterprise_proposal_control_epoch:3},task);
    expect(metadata).toEqual({id:task,version:7,status:"running",mode:"hybrid",enterprise_proposal_control_epoch:3});
    expect(JSON.stringify(metadata)).not.toMatch(/PRIVATE|HIDDEN|artifacts/);
    expect(()=>model.legacyControlMetadata({...detail,id:"another"},task)).toThrow();
  });
  it("Retains unconfirmed controls across read resets and matches late replies to their original records",()=>{
    const old=model.beginLegacyControl(owner,task,{action:"resume"}), stop=model.beginLegacyControl(owner,task,{action:"cancel"});
    expect(old.body).toBe(JSON.stringify({action:"resume"}));
    model.finishLegacyControl(old);
    expect(model.pendingLegacyControls(owner,task)).toEqual([stop]);
    expect(model.pendingLegacyControls("other-owner",task)).toEqual([]);
    expect(model.finishLegacyControl({...stop,serial:"forged"})).toBe(false);
    expect(model.pendingLegacyControls(owner,task)).toEqual([stop]);
  });
});

describe("Fetch errors preserve HTTP status",()=>{
  it.each([401,403,404])("HTTP %i errors retain their message and status",async status=>{
    vi.stubGlobal("fetch",vi.fn(async()=>new Response(JSON.stringify({detail:"Insufficient permissions"}),{status,headers:{"Content-Type":"application/json"}})));
    const cause=await api.api("/tasks/root").catch(error=>error);
    expect(cause).toBeInstanceOf(Error);expect(cause.message).toBe("Insufficient permissions");expect(cause.status).toBe(status);
  });
  it("Keeps HTTP status for a non-JSON proxy 403",async()=>{
    vi.stubGlobal("fetch",vi.fn(async()=>new Response("<html>permission denied</html>",{status:403,headers:{"Content-Type":"text/html"}})));
    const cause=await api.api("/tasks/root").catch(error=>error);
    expect(cause).toBeInstanceOf(api.ApiRequestError);expect(cause.status).toBe(403);expect(cause.message).toContain("403");
  });
  it("GET defaults to no-store while preserving FormData and JSON requests",async()=>{
    const fetch=vi.fn(async()=>new Response("{}",{status:200,headers:{"Content-Type":"application/json"}}));vi.stubGlobal("fetch",fetch);
    await api.api("/tasks/root",{cache:"force-cache"});expect(fetch.mock.calls[0][1]).toMatchObject({cache:"no-store",credentials:"same-origin"});
    const form=new FormData();form.append("file",new Blob(["test"]),"input.txt");
    await api.api("/tasks/root/materials",{method:"POST",body:form});
    expect(fetch.mock.calls[1][1].body).toBe(form);expect(fetch.mock.calls[1][1].headers).not.toHaveProperty("Content-Type");
    await api.post("/tasks/root/control",{action:"pause"});expect(fetch.mock.calls[2][1].body).toBe('{"action":"pause"}');
  });
});
