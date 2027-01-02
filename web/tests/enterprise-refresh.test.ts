import { afterEach, describe, expect, it, vi } from "vitest";
import { createAccessReadGuard, createSnapshotReadScope, currentRecordUpdate, readCurrentBusinessRecord, readEnterpriseSnapshot } from "../src/enterprise/enterprise-refresh";
import { RequestError } from "../src/enterprise/api";
import type { BusinessRecord } from "../src/enterprise/api";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { BusinessRecordHeading } from "../src/enterprise/BusinessRecordHeading";

afterEach(() => vi.unstubAllGlobals());

describe("工作台背景读取的取消范围", () => {
  it("单路真实403立即清除旧详情与列表，不等另一慢GET，先发生的500也不能遮蔽撤权",async()=>{
    let release!:()=>void,settled=false,visible=['旧来源标题和金额'];const scope=createSnapshotReadScope(),ticket=scope.begin(),onDenied=vi.fn(()=>{scope.invalidate();visible=[];});
    const guard=createAccessReadGuard(ticket.isCurrent,onDenied);
    const slow=guard.watch(new Promise<void>(resolve=>{release=resolve;}));
    const work=Promise.allSettled([guard.watch(Promise.reject(new RequestError('普通读取失败',500))),slow,guard.watch(Promise.reject(new RequestError('真实撤权',403))),guard.watch(Promise.reject(new RequestError('另一403',403)))]).then(()=>{settled=true;});
    await Promise.resolve();await Promise.resolve();expect(onDenied).toHaveBeenCalledOnce();expect(visible).toEqual([]);expect(settled).toBe(false);expect(ticket.signal.aborted).toBe(true);
    release();await work;expect(onDenied).toHaveBeenCalledOnce();expect(visible).toEqual([]);
  });
  it("背景单路401立即退出旧主体，不等十路GET；普通资源403不清除其他已授权页面",async()=>{
    const releases:Array<()=>void>=[];vi.stubGlobal('fetch',vi.fn((path:string)=>path==='/api/enterprise/catalog'?Promise.resolve(new Response(JSON.stringify({detail:'Session ended'}),{status:401,headers:{'Content-Type':'application/json'}})):new Promise<Response>(resolve=>releases.push(()=>resolve(new Response('{}',{headers:{'Content-Type':'application/json'}}))))));
    const scope=createSnapshotReadScope(),ticket=scope.begin(),lost=vi.fn(()=>scope.invalidate());let finished=false;
    const work=readEnterpriseSnapshot(0,'','',ticket.signal,lost).then(()=>{finished=true;});
    for(let turn=0;turn<12;turn++)await Promise.resolve();expect(lost).toHaveBeenCalledOnce();expect(finished).toBe(false);expect(ticket.signal.aborted).toBe(true);
    releases.forEach(release=>release());await work;
    const permitted=vi.fn(),guard=createAccessReadGuard(()=>true,permitted,[401]);await guard.watch(Promise.reject(new RequestError('Provider forbidden',403))).catch(()=>undefined);expect(permitted).not.toHaveBeenCalled();
  });
  it("审批后从旧v3列表打开仍GET真实approved v4，迟到旧v3不能回写或重开另一个来源",async()=>{
    const old={id:'actual-source',version:3,title:'实际更正来源',object_key:'purchase_purpose_correction_source',status:'processing',values:{}} as BusinessRecord;
    const approved={...old,version:4,status:'approved'};
    const fetch=vi.fn((path:string)=>{expect(path).toBe('/api/enterprise/records/actual-source');return Promise.resolve(new Response(JSON.stringify(approved),{headers:{'Content-Type':'application/json'}}));});vi.stubGlobal('fetch',fetch);
    const scope=createSnapshotReadScope(),ticket=scope.begin();let selected:BusinessRecord|null=null;
    const current=await readCurrentBusinessRecord(old.id,ticket.signal);if(ticket.isCurrent())selected=current;
    const detail=()=>renderToStaticMarkup(createElement(BusinessRecordHeading,{record:selected!,objectName:'付款用途更正来源'}));
    expect(detail()).toContain('记录版本 4');expect(detail()).toContain('已批准');expect(detail()).not.toContain('审批中');expect(fetch).toHaveBeenCalledOnce();
    selected=currentRecordUpdate(selected,old);expect(detail()).toContain('记录版本 4');
    expect(currentRecordUpdate(selected,{...approved,id:'old-navigation'})).toBe(selected);
    scope.invalidate();selected=null;expect(ticket.isCurrent()).toBe(false);
    if(ticket.isCurrent())selected=current;expect(selected).toBeNull();
  });
  it("真实撤权使已排队旧GET失效，迟到的敏感记录不能覆盖立即清空后的列表",async()=>{
    const releases:Array<()=>void>=[];
    vi.stubGlobal("fetch",vi.fn((path:string)=>new Promise<Response>(resolve=>releases.push(()=>resolve(new Response(JSON.stringify(path.startsWith('/api/enterprise/records?')?[{id:'revoked-source',title:'旧财务金额25'}]:{}),{headers:{'Content-Type':'application/json','X-Total-Count':'1'}}))))));
    const scope=createSnapshotReadScope(),ticket=scope.begin();
    let visible:Array<{id:string;title:string}>=[{id:'revoked-source',title:'旧财务金额25'}];
    const oldRead=readEnterpriseSnapshot(0,'','',ticket.signal).then(results=>{if(ticket.isCurrent()&&results[2].status==='fulfilled')visible=(results[2].value as {items:typeof visible}).items;});
    scope.invalidate();visible=[];
    expect(ticket.signal.aborted).toBe(true);
    releases.forEach(release=>release());await oldRead;
    expect(visible).toEqual([]);expect(ticket.isCurrent()).toBe(false);
    const current=scope.begin();expect(current.isCurrent()).toBe(true);
  });
  it("普通定时刷新只换GET取消范围，不清除当前已获准展示的数据",()=>{
    const scope=createSnapshotReadScope(),first=scope.begin();const visible=[{id:'still-permitted',title:'当前获准业务'}];
    const next=scope.begin();expect(first.signal.aborted).toBe(true);expect(next.isCurrent()).toBe(true);expect(visible).toEqual([{id:'still-permitted',title:'当前获准业务'}]);
  });
  it("切换页面会中止整批十路GET，包含分页记录，不留下仍在等待的旧请求", async () => {
    const signals: AbortSignal[] = [], paths: string[] = [];
    vi.stubGlobal("fetch", vi.fn((path: string, options: RequestInit) => {
      paths.push(path);
      expect(options.method || "GET").toBe("GET");
      expect(options.credentials).toBe("same-origin");
      const signal = options.signal as AbortSignal; signals.push(signal);
      return new Promise((_resolve, reject) => signal.addEventListener("abort", () => reject(new DOMException("Snapshot superseded", "AbortError")), { once: true }));
    }));
    const controller = new AbortController();
    const work = readEnterpriseSnapshot(100, "purchase_invoice_source", "真实来源", controller.signal);
    expect(paths).toHaveLength(10);
    expect(paths.some((path) => path.startsWith("/api/enterprise/records?"))).toBe(true);
    expect(signals.every((signal) => signal === controller.signal)).toBe(true);
    controller.abort();
    const results = await work;
    expect(results).toHaveLength(10);
    expect(results.every((result) => result.status === "rejected" && result.reason.name === "AbortError")).toBe(true);
  });

  it("正常背景读取仍保留分页的真实总数，不改变业务请求结果契约", async () => {
    vi.stubGlobal("fetch", vi.fn((path: string) => Promise.resolve(new Response(JSON.stringify(path.startsWith("/api/enterprise/records?") ? [{ id: "actual-source", version: 5 }] : {}), { headers: { "Content-Type": "application/json", "X-Total-Count": "253" } }))));
    const results = await readEnterpriseSnapshot(100, "purchase_invoice_source", "", new AbortController().signal);
    expect(results[2]).toEqual({ status: "fulfilled", value: { items: [{ id: "actual-source", version: 5 }], total: 253 } });
    expect(results.every((result) => result.status === "fulfilled")).toBe(true);
  });
});
