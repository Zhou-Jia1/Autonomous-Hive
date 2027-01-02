import {afterEach,describe,expect,it} from "vitest";
import {readFileSync} from "node:fs";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {RequestError} from "../src/enterprise/api";
import {createWorkReadGate,createWorkSourceFence,notifyWorkSourceAccess,dueState,localWorkTime,mergeWorkRows,parseNotification,parseWorkItem,parseWorkPage,zonedWorkTime} from "../src/enterprise/work-center-model";
import {checkWorkResult,clearWorkCommands,finishWorkCommand,notificationCommand,pendingWorkCommands,saveWorkCommand,scheduleCommand,workCommandBusy} from "../src/enterprise/work-center-commands";
import {WorkCenterDetail,WorkCenterNotificationRows,WorkCenterRows} from "../src/enterprise/WorkCenterViews";
import {WorkCenterSchedule,WorkCenterScheduleForm} from "../src/enterprise/WorkCenterSchedule";

const fixtures=[1,2].flatMap(version=>["sqlite","postgres"].map(kind=>({...JSON.parse(readFileSync(new URL(`./fixtures/work-center-${kind}-v${version}.json`,import.meta.url),"utf8")),consumer_fixture_version:version})));
const actual=fixtures[0].work_items.items[0];
const row=()=>parseWorkItem(structuredClone(actual));
const draft={enabled:true,local:"2026-11-12T18:30",timezone:"Asia/Shanghai",before:"60",repeat:"1440",reason:"本人设置本站提醒，不修改原业务到期"};
afterEach(()=>clearWorkCommands());

describe("实际匿名SQL/PG HTTP合同消费者（不是浏览器实测）",()=>{
 for(const fixture of fixtures)it(`消费实际${fixture.backend}阶段${fixture.consumer_fixture_version}事项与通知分页`,()=>{
  const items=parseWorkPage(fixture.work_items,parseWorkItem);expect(items.items[0].title).toBe("唯一工作业务标题");expect(items.count_is_total).toBe(false);
  const notifications=parseWorkPage(fixture.notifications,parseNotification);expect(notifications.items[0].delivery).toBe("internal_inbox");
 });
 it("多个实际行不把Array.map索引误作expectedId",()=>{const second={...actual,id:"second-actual-item"};expect(parseWorkPage({items:[actual,second],next_cursor:null,has_more:false,count_is_total:false},parseWorkItem).items).toHaveLength(2);});
 it("可见当前页为0仍可继续，不能伪称隐藏总量",()=>{expect(parseWorkPage({items:[],next_cursor:"actual-cursor",has_more:true,count_is_total:false},parseWorkItem).has_more).toBe(true);expect(()=>parseWorkPage({items:[],next_cursor:null,has_more:false,count_is_total:true},parseWorkItem)).toThrow();});
 it("丢弃未声明私人正文及原键，不信任任意办理endpoint/href",()=>{
  const item=parseWorkItem({...actual,raw_private:"DO-NOT-RENDER",idempotency_key:"DO-NOT-RENDER"});expect(item).not.toHaveProperty("raw_private");
  for(const patch of [{href:"javascript:alert(1)"},{href:"https://untrusted.invalid"},{action_endpoint:"/api/arbitrary/execute"},{source_version:true},{version:"1"}])expect(()=>parseWorkItem({...actual,...patch})).toThrow();
 });
 it("相同id较老列表响应不能降级当前版本",()=>{const item=row();expect(mergeWorkRows([{...item,version:5}],[{...item,version:3}])[0].version).toBe(5);});
});
describe("截止时间与本站升级语义",()=>{
 it("按明确IANA转换，不使用宿主当前时区",()=>{expect(zonedWorkTime("2026-11-12T18:30","Asia/Shanghai")).toBe("2026-11-12T10:30:00.000Z");expect(localWorkTime("2026-11-12T10:30:00Z","Asia/Shanghai")).toBe("2026-11-12T18:30");});
 it("拒绝无效日期、DST不存在和重复时刻，不静默选一个",()=>{for(const [time,zone]of [["2026-02-30T10:00","Asia/Shanghai"],["2026-03-08T02:30","America/New_York"],["2026-11-01T01:30","America/New_York"],["2026-11-12T10:00","Not/AZone"]])expect(()=>zonedWorkTime(time,zone)).toThrow();});
 it("双CAS使用实际item/source版次，写入不含业务完成字段",()=>{const item=row(),command=scheduleCommand("tenant:owner",{...item,can_schedule:true},draft,"same-original-key");expect(JSON.parse(command.body)).toMatchObject({version:item.version,source_version:item.source_version,due_at:"2026-11-12T10:30:00.000Z"});expect(command.body).not.toContain("completed");expect(()=>scheduleCommand("owner",{...item,can_schedule:false},draft,"key")).toThrow();});
 it("升级必须明确期限、分钟和成员；不能自动填目标或低于15分钟重复",()=>{
  const item=row();item.schedule={...item.schedule!,escalation_supported:true,escalate_after_minutes:null,escalate_user_ids:[]};item.can_schedule=true;
  expect(()=>scheduleCommand("owner",item,{...draft,repeat:"14"},"key")).toThrow();expect(()=>scheduleCommand("owner",item,{...draft,escalateEnabled:true,targets:[]},"key")).toThrow();
  const body=JSON.parse(scheduleCommand("owner",item,{...draft,escalateEnabled:true,escalateAfter:"30",targets:["actual-member"]},"key").body);expect(body.escalate_user_ids).toEqual(["actual-member"]);expect(body.escalate_after_minutes).toBe(30);
 });
 it("无期限和历史关闭不能被null转换为已逾期或已完成业务",()=>{expect(dueState({...row(),due_at:null,schedule:null})).toBe("none");expect(dueState({...row(),state:"closed"})).toBe("closed");});
});
describe("真实副作用未知时的原请求和读取隔离",()=>{
 it("同身份/目标原body逐字保留，换身份不可见且不能另key重复",()=>{
  const command=scheduleCommand("tenant:owner",{...row(),can_schedule:true},draft,"original-key");saveWorkCommand(command);
  expect(pendingWorkCommands("other")).toEqual([]);expect(()=>saveWorkCommand({...command,body:command.body.replace("original-key","another-key")})).toThrow();
  workCommandBusy(command,true);expect(pendingWorkCommands(command.owner)[0].body).toBe(command.body);workCommandBusy(command,false);finishWorkCommand(command);expect(pendingWorkCommands(command.owner)).toEqual([]);
 });
 it("首个403立即清整个读取域，慢200不能复活，POST原body未动",async()=>{
  const command=saveWorkCommand(scheduleCommand("owner",{...row(),can_schedule:true},draft,"original-key"));let view:string|null="旧事项和通知";let resolve!:(s:string)=>void;
  const reads=createWorkReadGate(()=>{view=null;}),slow=reads.begin("list"),other=reads.begin("detail");
  const late=reads.watch(slow,new Promise<string>(done=>{resolve=done;})).then(v=>{if(slow.isCurrent())view=v;});
  await expect(reads.watch(other,Promise.reject(new RequestError("实际失权",403)))).rejects.toThrow();expect(view).toBeNull();expect(slow.signal.aborted).toBe(true);
  resolve("迟到旧200");await late;expect(view).toBeNull();expect(pendingWorkCommands("owner")[0].body).toBe(command.body);
 });
 it.each([401,404])("%s同样使旧scope无效",async status=>{let cleared=0;const reads=createWorkReadGate(()=>cleared++),ticket=reads.begin("detail");await expect(reads.watch(ticket,Promise.reject(new RequestError("不可读",status)))).rejects.toThrow();expect(cleared).toBe(1);expect(ticket.isCurrent()).toBe(false);});
 it("相同槽位重读和owner卸载只失效读取，不取消独立提交",()=>{const reads=createWorkReadGate(()=>{}),old=reads.begin("detail");reads.begin("detail");expect(old.isCurrent()).toBe(false);const command=saveWorkCommand(scheduleCommand("owner",{...row(),can_schedule:true},draft,"original"));reads.invalidate();expect(pendingWorkCommands("owner")[0]).toBe(command);});
 it("读通知回执必须明确business_completed=false，不能用read_at当业务完成",()=>{
  const n=parseNotification(fixtures[0].notifications.items[0]),command=notificationCommand("owner",n,"read-original");
  expect(checkWorkResult(command,{notification:{id:n.id,version:n.version+1,read_at:"2026-11-12T01:00:00Z"},replayed:false,business_completed:false})).toBeNull();
  expect(()=>checkWorkResult(command,{notification:{id:n.id,version:2,read_at:"2026-11-12T01:00:00Z"},replayed:true,business_completed:true})).toThrow();
 });
});
describe("中文只读/办理入口呈现",()=>{
 it("不同事项首帧不渲染旧期限草稿原因或升级对象",()=>{const props={item:{...row(),can_schedule:true},draft:{...draft,reason:"PREVIOUS-PRIVATE-DRAFT",targets:["previous-private-target"]},frameItemId:"old-item",members:[],busy:false,stale:true,change:()=>{},onRebase:()=>{},onSave:()=>{}};expect(renderToStaticMarkup(createElement(WorkCenterScheduleForm,props))).toBe("");const current=renderToStaticMarkup(createElement(WorkCenterScheduleForm,{...props,frameItemId:props.item.id}));expect(current).toContain("本站期限与提醒");expect(current).toContain("PREVIOUS-PRIVATE-DRAFT");});
 it("流程发起跟踪不能被写成当前审批责任，通知语义独立",()=>{const item=parseWorkItem({...actual,recipient_role:"owner_tracking",actions:[]});const html=renderToStaticMarkup(createElement(WorkCenterDetail,{item,onOpen:()=>{}}));expect(html).toContain("不授予审批代理权");const n=parseNotification({...fixtures[0].notifications.items[0],phase:"tracking",item});expect(n.phase).toBe("tracking");});
 it("通知已读仍明确来源办理，拒渲染未知payload和原键",()=>{const n=parseNotification({...fixtures[0].notifications.items[0],secret:"DO-NOT-RENDER"});const html=renderToStaticMarkup(createElement(WorkCenterNotificationRows,{items:[n],onSelect:()=>{},onRead:()=>{}}));expect(html).toContain("原事项仍待来源办理");expect(html).toContain("标为已读");expect(html).not.toContain("DO-NOT-RENDER");expect(html).not.toContain("手工完成");});
 it("历史阶段不宣称整个业务已完成，始终给真实资料入口",()=>{const html=renderToStaticMarkup(createElement(WorkCenterDetail,{item:{...row(),state:"closed",actions:[]},onOpen:()=>{}}));expect(html).toContain("该阶段事项已关闭");expect(html).toContain("查看来源资料");expect(html).toContain("不会完成业务");expect(html).not.toContain("去正式办理");});
 it("升级知会不是新审批人，标题为React纯文本且不raw dump",()=>{const item={...row(),title:"<img onerror=alert(1)>",recipient_role:"escalation" as const};const html=renderToStaticMarkup(createElement(WorkCenterDetail,{item,onOpen:()=>{}}));expect(html).toContain("不会使你成为原审批人");expect(html).toContain("&lt;img");expect(html).not.toContain("<img");});
 it("列表保留完整长标题，纯SSR不冒充真实交互",()=>{const title="完整业务说明".repeat(35);const html=renderToStaticMarkup(createElement(WorkCenterRows,{items:[{...row(),title}],onSelect:()=>{}}));expect(html).toContain(title);expect(html).not.toContain("text-overflow");});
 it("不能设置期限的普通收件人不显示可写表单",()=>{expect(renderToStaticMarkup(createElement(WorkCenterSchedule,{item:{...row(),can_schedule:false},busy:false,members:[],onSave:()=>{}}))).toBe("");});
});

describe("原正式审批/转交可选失权接缝",()=>{
 it("原无callback路径保持兼容，未知网络失败不冒充权限撤销",()=>{expect(notifyWorkSourceAccess(new RequestError("拒绝",403))).toBe(false);expect(notifyWorkSourceAccess({restricted:true})).toBe(false);let called=0;expect(notifyWorkSourceAccess(new Error("网络未知"),()=>called++)).toBe(false);expect(called).toBe(0);});
 it("当前审批POST403和源GET403均立即门控父读面，原body保持",async()=>{let body:string|null="当前事项/审批正文";const reads=createWorkReadGate(()=>{body=null;}),fence=createWorkSourceFence(()=>{reads.invalidate();body=null;});const lost=fence.begin("owner","item-a","process-a");const command=saveWorkCommand(scheduleCommand("owner",{...row(),can_schedule:true},draft,"kept-original"));expect(notifyWorkSourceAccess(new RequestError("POST403",403),lost)).toBe(true);expect(body).toBeNull();expect(pendingWorkCommands("owner")[0].body).toBe(command.body);body="重新合法读取后正文";const ticket=reads.begin("source");await expect(reads.watch(ticket,Promise.reject(new RequestError("GET403",403)))).rejects.toThrow();expect(body).toBeNull();});
 it("不同owner/selection的新frame不被旧action403清掉，当前restricted200仍清",()=>{let cleared=0;const fence=createWorkSourceFence(()=>cleared++),old=fence.begin("owner-a","item-a","source-a");const next=fence.begin("owner-b","item-b","source-b");notifyWorkSourceAccess(new RequestError("旧POST403",403),old);expect(cleared).toBe(0);notifyWorkSourceAccess({restricted:true},next);expect(cleared).toBe(1);fence.invalidate();notifyWorkSourceAccess(new RequestError("卸载迟403",403),next);expect(cleared).toBe(1);});
 it("选择新事项取消旧source槽位，旧GET403不能清新detail",async()=>{let cleared=0;const reads=createWorkReadGate(()=>cleared++),old=reads.begin("source");reads.cancel("source");const latest=reads.begin("detail");await expect(reads.watch(old,Promise.reject(new RequestError("旧源403",403)))).rejects.toThrow();expect(cleared).toBe(0);expect(latest.isCurrent()).toBe(true);});
});
