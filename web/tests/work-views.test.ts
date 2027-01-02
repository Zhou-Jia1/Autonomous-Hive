import {afterEach,describe,expect,it,vi} from "vitest";
import {readFileSync} from "node:fs";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {baseQuery,parseOptions,parseQuery,parseQueryItem,parseQueryPage,parseSettings,queryFromForm,scopeKey,validateQueryReceipt} from "../src/enterprise/work-views-model";
import {clearViewCommands,pendingViews,priorityCommand,retainViewCommand,settingsCommand,verifyViewReceipt} from "../src/enterprise/work-views-commands";
import {workViewsRequest} from "../src/enterprise/work-views-api";
import {WorkQueryColumns,WorkViewsControls} from "../src/enterprise/WorkViewsControls";
import type {WorkViewSession} from "../src/enterprise/work-views-model";

const fixtures=["sqlite","postgres"].map(db=>JSON.parse(readFileSync(new URL(`./fixtures/work-views-v1/${db}.json`,import.meta.url),"utf8")));
afterEach(()=>{clearViewCommands();vi.unstubAllGlobals();});
describe("真实认证SQL/PG HTTP脱敏合同（非浏览器）",()=>{
 for(const fixture of fixtures)it(`${fixture.backend} settings/options/query精确消费`,()=>{
  const settings=parseSettings(fixture.settings),options=parseOptions(fixture.options,settings.identity_version),page=parseQueryPage(fixture.query_result,settings.identity_version);
  expect(options.priority_scope).toBe("personal_item_stage");expect(page.items[0].responsible_user_ids).toEqual(fixture.query_result.items[0].responsible_user_ids);expect(page.items[0].responsible_user_ids).not.toContain(page.items[0].source_owner_id);expect(page.undated_position).toBe("last");expect(page.count_is_total).toBe(false);
 });
 it("正式查询不能退回缺责任人/优先级的旧合同，也不猜owner为责任人",()=>{
  for(const key of ["responsible_user_ids","personal_priority_version","station_due_at"]){const item={...fixtures[0].query_result.items[0]};delete item[key];expect(()=>parseQueryItem(item)).toThrow();}
 });
 it("未知查询字段、重复ID、隐性总数、错误身份epoch拒绝",()=>{
  expect(()=>parseQuery({...baseQuery,sql:"order by secret"})).toThrow();expect(()=>parseQuery({...baseQuery,responsible_user_ids:["a","a"]})).toThrow();
  expect(()=>parseQueryPage({...fixtures[0].query_result,count_is_total:true},0)).toThrow();expect(()=>parseQueryPage(fixtures[0].query_result,2)).toThrow();
 });
 it("周期查询校验仅接受当前session/epoch四字段证明，不接受正文或假valid",()=>{
  const proof={session_id:"original-session",identity_version:0,expires_at:fixtures[0].query_result.expires_at,valid:true};
  expect(()=>validateQueryReceipt(proof,"original-session",0)).not.toThrow();
  for(const patch of [{session_id:"another"},{identity_version:2},{valid:false},{valid:"true"},{expires_at:"invalid"},{items:fixtures[0].query_result.items}])expect(()=>validateQueryReceipt({...proof,...patch},"original-session",0)).toThrow();
 });
 it("期限显式时区、终点不包含，拒绝DST缺口/重叠及反向区间",()=>{
  expect(queryFromForm(baseQuery,"2026-11-12T18:30","2026-11-12T19:30")).toMatchObject({due_from:"2026-11-12T10:30:00.000Z",due_before:"2026-11-12T11:30:00.000Z"});
  for(const local of ["2026-03-08T02:30","2026-11-01T01:30"])expect(()=>queryFromForm({...baseQuery,timezone:"America/New_York"},local,"")).toThrow();
  expect(()=>queryFromForm(baseQuery,"2026-11-12T19:30","2026-11-12T18:30")).toThrow();expect(()=>parseQuery({...baseQuery,undated:"only",due_from:"2026-11-12T10:30:00Z"})).toThrow();
 });
 it("显示原期限/本站SLA分别保留实际时区，不能以个人标记改任务调度",()=>{
  const item=parseQueryItem({...fixtures[0].query_result.items[0],source_timezone:"America/New_York",source_due_at:"2026-11-12T14:00:00Z",station_due_at:"2026-11-13T01:00:00Z"});
  const html=renderToStaticMarkup(createElement(WorkQueryColumns,{items:[item],names:new Map([[item.responsible_user_ids[0],"实际责任人"]])}));expect(html).toContain("原业务截止");expect(html).toContain("本站 SLA");expect(html).toContain("实际责任人");
 });
});
describe("独立个人命令、CAS与原键恢复",()=>{
 const settings=()=>parseSettings(fixtures[0].settings);
 it("保存/改名/条件/删除/默认/恢复严格路径，不附任意业务字段",()=>{
  const s=settings(),id=s.views[0].id;
  expect(JSON.parse(settingsCommand("owner",s,"create","k",{name:"本周",query:baseQuery}).body)).toEqual({version:s.version,idempotency_key:"k",name:"本周",query:baseQuery});
  expect(settingsCommand("owner",s,"edit","k",{id,name:"改名"}).method).toBe("PATCH");expect(settingsCommand("owner",s,"delete","k",{id}).method).toBe("DELETE");
  expect(JSON.parse(settingsCommand("owner",s,"default","k",{view_id:id}).body).view_id).toBe(id);expect(settingsCommand("owner",s,"reset","k").path).toBe("/work-views/reset");
 });
 it("未知原请求不能换键，换owner/epoch不可见",()=>{
  const c=retainViewCommand(settingsCommand(scopeKey("tenant:owner",0),settings(),"create","original",{name:"原名",query:baseQuery}));
  expect(pendingViews(scopeKey("tenant:owner",2))).toEqual([]);expect(pendingViews(scopeKey("tenant:other",0))).toEqual([]);
  expect(()=>retainViewCommand({...c,body:c.body.replace("original","new")})).toThrow();expect(pendingViews(c.scope)[0].body).toBe(c.body);
 });
 it("当前阶段priority独立槽位；回执须原目标/原值/原代际/原CAS",()=>{
  const c=retainViewCommand(priorityCommand("scope",0,"item-stage-a",3,"urgent","pk"));retainViewCommand(settingsCommand("scope",settings(),"reset","rk"));expect(pendingViews("scope")).toHaveLength(2);
  const valid={item_id:c.target,personal_priority:"urgent",version:4,action:"priority",idempotency_key:c.key,identity_version:0};expect(()=>verifyViewReceipt(c,valid)).not.toThrow();
  for(const patch of [{item_id:"next-stage"},{identity_version:2},{version:5},{personal_priority:"low"}])expect(()=>verifyViewReceipt(c,{...valid,...patch})).toThrow();
 });
 it("历史settings回执不等于GET当前settings，缺当前read字段不能merge",()=>{
  const s=settings(),c=settingsCommand("scope",s,"reset","k"),receipt={views:s.views.map(({needs_adjustment,...v})=>v),default_view_id:null,version:s.version+1,view_id:null,action:"reset",idempotency_key:"k",identity_version:0};
  expect(()=>verifyViewReceipt(c,receipt)).not.toThrow();expect(()=>parseSettings(receipt)).toThrow();
 });
});
describe("实际fetch读取边界",()=>{
 it("三头不可被caller覆盖且no-store；server expected身份非授权",async()=>{
  const fake=vi.fn().mockResolvedValue(new Response(JSON.stringify({ok:true}),{status:200}));vi.stubGlobal("fetch",fake);
  await workViewsRequest("/work-views",{tenant_id:"tenant",user_id:"me",identity_version:2},{cache:"force-cache",headers:{"X-Work-Identity-Version":"0"}});
  const options=fake.mock.calls[0][1];expect(options.cache).toBe("no-store");expect(options.headers.get("X-Work-Identity-Version")).toBe("2");expect(options.headers.get("X-Work-User-Id")).toBe("me");expect(options.headers.get("X-Work-Tenant-Id")).toBe("tenant");
 });
 it("HTML403保留HTTP状态；typed409保留需要重建的code",async()=>{
  vi.stubGlobal("fetch",vi.fn().mockResolvedValueOnce(new Response("forbidden",{status:403})).mockResolvedValueOnce(new Response(JSON.stringify({detail:{code:"query_invalidated",message:"重建"}}),{status:409})));
  await expect(workViewsRequest("/work-views",{tenant_id:"t",user_id:"u"})).rejects.toMatchObject({status:403});await expect(workViewsRequest("/work-views",{tenant_id:"t",user_id:"u"})).rejects.toMatchObject({status:409,code:"query_invalidated"});
 });
 it("当前设置失效责任人必须明确调整；390可用控件非只有菜单",()=>{
  const s=parseSettings(fixtures[0].settings),options=parseOptions(fixtures[0].options,0);s.views[0].needs_adjustment=true;
  const session={settings:s,options,identity:{tenant_id:"t",user_id:"u",identity_version:0},reload:()=>{}} as WorkViewSession;
  const html=renderToStaticMarkup(createElement(WorkViewsControls,{scope:"s",session,applied:baseQuery,onApply:()=>{},onChanged:()=>{},onDenied:()=>{}}));
  for(const label of ["按原业务截止升序","恢复系统默认","重命名所选视图","更新所选视图条件","删除所选视图","原业务当前责任人"])expect(html).toContain(label);
 });
});
