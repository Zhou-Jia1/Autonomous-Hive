import { RequestError } from "./api";

export type WorkSource = "process" | "fulfillment" | "reconciliation" | "task";
export type WorkState = "open" | "closed";
export interface WorkSchedule { due_at:string|null; timezone:string; remind_before_minutes:number; repeat_minutes:number; schedule_version:number; reason:string|null; escalate_after_minutes:number|null; escalate_user_ids:string[]; escalation_supported:boolean }
export interface WorkItem {
  id:string; version:number; state:WorkState; closed_reason:string|null; source:WorkSource;
  source_id:string; source_version:number; source_owner_id:string; record_id:string|null; task_id:string|null;
  title:string; source_status:string; due_at:string|null; timezone:string; actions:string[];
  action_endpoint:string|null; href:string; source_updated_at:string; schedule:WorkSchedule|null;
  can_schedule:boolean; created_at:string; updated_at:string; completion_authority:"source_api"; recipient_id:string;recipient_role:"responsible"|"escalation"|"owner_tracking";
  responsible_user_ids?:string[];
}
export interface WorkNotification { id:string; item_id:string; phase:"assigned"|"due_soon"|"overdue"|"escalated"|"tracking"; read_at:string|null; version:number; created_at:string; item:WorkItem; delivery:"internal_inbox" }
export interface WorkPage<T> { items:T[]; next_cursor:string|null; has_more:boolean; count_is_total:false }
const obj=(v:unknown):v is Record<string,unknown>=>!!v&&typeof v==="object"&&!Array.isArray(v);
const id=(v:unknown):v is string=>typeof v==="string"&&v.length>0&&v.length<=160&&!/\s/.test(v);
const integer=(v:unknown,min=1,max=Number.MAX_SAFE_INTEGER):v is number=>typeof v==="number"&&Number.isSafeInteger(v)&&v>=min&&v<=max;
const text=(v:unknown):v is string=>typeof v==="string";
const nullable=(v:unknown)=>v===null||id(v);
const stamp=(v:unknown):v is string=>typeof v==="string"&&/(?:Z|[+-]\d{2}:\d{2})$/.test(v)&&Number.isFinite(Date.parse(v));
const maybeStamp=(v:unknown)=>v===null||stamp(v);
const error=()=>new Error("事项响应不完整，请重新核验当前权限与来源。");
export const sourceLabels:Record<WorkSource,string>={process:"人工审批",fulfillment:"履约办理",reconciliation:"对账核查",task:"任务与提案交接"};
export const actionLabels:Record<string,string>={approve:"批准",reject:"退回",transfer:"转交",start:"开始处理",submit:"提交办理",cancel:"取消",resume:"继续",comment:"补充说明",assign:"分配处理人",resolve:"核查处理"};
export const phaseLabels={assigned:"新分配",due_soon:"即将到期",overdue:"已逾期",escalated:"超时升级知会",tracking:"我发起的流程跟踪"};

export function workHref(item:Pick<WorkItem,"source"|"source_id"|"record_id"|"task_id">) {
  return item.source==="task" ? `/legacy/?task=${encodeURIComponent(item.source_id)}` : `/legacy/enterprise.html?record=${encodeURIComponent(item.record_id!)}`;
}
export function parseWorkItem(value:unknown,expectedId?:string):WorkItem {
  if(!obj(value)||!id(value.id)||expectedId&&value.id!==expectedId||!integer(value.version)||!["open","closed"].includes(String(value.state))||!Object.hasOwn(sourceLabels,String(value.source)))throw error();
  for(const k of ["source_id","source_owner_id","recipient_id"])if(!id(value[k]))throw error();
  if(!integer(value.source_version)||!nullable(value.record_id)||!nullable(value.task_id)||!text(value.title)||!value.title.trim()||!text(value.source_status)||!text(value.timezone)||!maybeStamp(value.due_at))throw error();
  for(const k of ["created_at","updated_at","source_updated_at"])if(!stamp(value[k]))throw error();
  if(!Array.isArray(value.actions)||value.actions.some(x=>!text(x))||typeof value.can_schedule!=="boolean"||value.completion_authority!=="source_api"||value.closed_reason!==null&&!text(value.closed_reason))throw error();
  const source=value.source as WorkSource;
  if(source!=="task"&&!id(value.record_id)||source==="task"&&value.task_id!==value.source_id)throw error();
  const endpoints={process:`/api/enterprise/processes/${value.source_id}/actions`,fulfillment:`/api/enterprise/fulfillment/plans/${value.source_id}/actions`,reconciliation:`/api/enterprise/reconciliation/cases/${value.source_id}/actions`,task:null};
  if(value.action_endpoint!==endpoints[source])throw error();
  let schedule:WorkSchedule|null=null;
  if(value.schedule!==null){const s=value.schedule;if(!obj(s)||!maybeStamp(s.due_at)||!text(s.timezone)||!integer(s.remind_before_minutes,0,525600)||!integer(s.repeat_minutes,15,525600)||!integer(s.schedule_version,0)||s.reason!==null&&!text(s.reason))throw error();const supported="escalate_after_minutes"in s&&"escalate_user_ids"in s;const after=supported?s.escalate_after_minutes:null,targets=supported?s.escalate_user_ids:[];if(after!==null&&!integer(after,0,525600)||!Array.isArray(targets)||targets.length>100||targets.some(x=>!id(x))||new Set(targets).size!==targets.length||(after===null)!==(targets.length===0))throw error();schedule={due_at:s.due_at as string|null,timezone:s.timezone,remind_before_minutes:s.remind_before_minutes,repeat_minutes:s.repeat_minutes,schedule_version:s.schedule_version,reason:s.reason as string|null,escalate_after_minutes:after as number|null,escalate_user_ids:[...targets] as string[],escalation_supported:supported};}
  if(value.recipient_role!==undefined&&!['responsible','escalation','owner_tracking'].includes(String(value.recipient_role)))throw error();
  const row:WorkItem={id:value.id,version:value.version,state:value.state as WorkState,closed_reason:value.closed_reason as string|null,source,source_id:value.source_id as string,source_version:value.source_version,source_owner_id:value.source_owner_id as string,record_id:value.record_id as string|null,task_id:value.task_id as string|null,title:value.title,source_status:value.source_status,due_at:value.due_at as string|null,timezone:value.timezone,actions:[...value.actions] as string[],action_endpoint:value.action_endpoint as string|null,href:"",source_updated_at:value.source_updated_at as string,schedule,can_schedule:value.can_schedule,created_at:value.created_at as string,updated_at:value.updated_at as string,completion_authority:"source_api",recipient_id:value.recipient_id as string,recipient_role:value.recipient_role as WorkItem['recipient_role']??'responsible'};
  const safe=workHref(row);if(!text(value.href))throw error();
  if(value.responsible_user_ids!==undefined){const people=value.responsible_user_ids;if(!Array.isArray(people)||people.some(v=>!id(v))||new Set(people).size!==people.length)throw error();row.responsible_user_ids=[...people] as string[];}
  const supplied=new URL(value.href,"https://work.invalid"),generated=new URL(safe,"https://work.invalid");
  if(supplied.href!==generated.href)throw error();row.href=safe;return row;
}
export function parseNotification(value:unknown):WorkNotification {
  if(!obj(value)||!id(value.id)||!id(value.item_id)||!integer(value.version)||!Object.hasOwn(phaseLabels,String(value.phase))||!maybeStamp(value.read_at)||!stamp(value.created_at)||value.delivery!=="internal_inbox")throw error();
  const item=parseWorkItem(value.item,value.item_id);
  return {id:value.id,item_id:value.item_id,phase:value.phase as WorkNotification["phase"],read_at:value.read_at as string|null,version:value.version,created_at:value.created_at,item,delivery:"internal_inbox"};
}
export function parseWorkPage<T>(value:unknown,parse:(v:unknown)=>T):WorkPage<T> {
  if(!obj(value)||!Array.isArray(value.items)||value.count_is_total!==false||typeof value.has_more!=="boolean"||!nullable(value.next_cursor)||value.has_more!==!!value.next_cursor)throw error();
  return {items:value.items.map(item=>parse(item)),has_more:value.has_more,next_cursor:value.next_cursor as string|null,count_is_total:false};
}
export function mergeWorkRows<T extends {id:string;version:number}>(old:T[],incoming:T[]) {const rows=new Map(old.map(x=>[x.id,x]));for(const row of incoming){const prior=rows.get(row.id);if(!prior||row.version>=prior.version)rows.set(row.id,row);}return [...rows.values()];}
export function workTime(value:string|null,zone="Asia/Shanghai") {if(!value)return "未设置";try{return new Intl.DateTimeFormat("zh-CN",{dateStyle:"medium",timeStyle:"short",timeZone:zone}).format(new Date(value));}catch{return "时间或时区需重新核验";}}
export function dueState(item:WorkItem,now=Date.now()) {const deadline=item.schedule?.due_at;if(item.state==="closed")return "closed";if(!deadline)return "none";const remaining=Date.parse(deadline)-now;return remaining<=0?"overdue":remaining<=(item.schedule?.remind_before_minutes??0)*60000?"soon":"scheduled";}

function zoneParts(ms:number,zone:string){const parts=new Intl.DateTimeFormat("en-CA",{timeZone:zone,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"}).formatToParts(ms);const p=Object.fromEntries(parts.map(x=>[x.type,x.value]));return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`;}
export function localWorkTime(value:string|null,zone:string){return value?zoneParts(Date.parse(value),zone):"";}
/** Resolve the explicitly named IANA zone; reject gaps/ambiguous DST rather than silently guessing. */
export function zonedWorkTime(local:string,zone:string){
 if(!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(local))throw new Error("请选择完整的截止日期和时间。");
 const base=Date.parse(local+":00Z");if(!Number.isFinite(base)||new Date(base).toISOString().slice(0,16)!==local)throw new Error("截止日期或时间无效。");
 const offsets=new Set<number>();try{for(const hours of [-36,-12,0,12,36]){const ms=base+hours*3600000;offsets.add(Date.parse(zoneParts(ms,zone)+":00Z")-ms);}}catch{throw new Error("请输入有效的 IANA 时区，例如 Asia/Shanghai。");}
 const candidates=[...offsets].map(offset=>base-offset).filter(ms=>zoneParts(ms,zone)===local);
 if(candidates.length!==1)throw new Error("该时区此时刻不存在或重复，请选择另一明确时刻。");
 return new Date(candidates[0]).toISOString();
}

export function createWorkReadGate(onDenied:(cause:RequestError)=>void){let epoch=0;const slots=new Map<string,AbortController>();return {
 begin(key:string){slots.get(key)?.abort();const controller=new AbortController(),generation=epoch;slots.set(key,controller);return {signal:controller.signal,isCurrent:()=>epoch===generation&&slots.get(key)===controller&&!controller.signal.aborted};},
 cancel(key:string){slots.get(key)?.abort();slots.delete(key);},
 invalidate(){epoch++;for(const c of slots.values())c.abort();slots.clear();},
 async watch<T>(ticket:{isCurrent:()=>boolean},read:Promise<T>){try{return await read;}catch(cause){if(ticket.isCurrent()&&cause instanceof RequestError&&[401,403,404].includes(cause.status)){epoch++;for(const c of slots.values())c.abort();slots.clear();onDenied(cause);}throw cause;}},
};}

/** Optional legacy seam: absence of the callback preserves the original action path. */
export function notifyWorkSourceAccess(value:unknown,onLost?:(cause:unknown)=>void){
 const denied=value instanceof RequestError&&[401,403,404].includes(value.status)||obj(value)&&value.restricted===true;
 if(denied&&onLost){onLost(value);return true;}return false;
}
/** A prior action is not allowed to clear a newer owner/selection/source frame. */
export function createWorkSourceFence(onLost:(cause:unknown)=>void){let generation=0;return {
 begin(_owner:string,_itemId:string,_sourceId:string){const current=++generation;return (cause:unknown)=>{if(current===generation)onLost(cause);};},
 invalidate(){generation++;},
};}
