import type { WorkItem, WorkNotification } from "./work-center-model";
import { zonedWorkTime, parseWorkItem } from "./work-center-model";
export interface WorkCommand {owner:string;kind:"schedule"|"read";targetId:string;itemId:string;path:string;body:string;inFlight:boolean}
export interface ScheduleDraft {enabled:boolean;local:string;timezone:string;before:string;repeat:string;reason:string;escalateEnabled?:boolean;escalateAfter?:string;targets?:string[]}
const commands=new Map<string,WorkCommand>(),listeners=new Set<()=>void>();
const slot=(c:Pick<WorkCommand,"owner"|"kind"|"targetId">)=>JSON.stringify([c.owner,c.kind,c.targetId]);
const announce=()=>listeners.forEach(fn=>fn());
export const subscribeWorkCommands=(fn:()=>void)=>{listeners.add(fn);return()=>{listeners.delete(fn);};};
export const pendingWorkCommands=(owner:string)=>[...commands.values()].filter(c=>c.owner===owner);
export function saveWorkCommand(command:WorkCommand){const key=slot(command),old=commands.get(key);if(old&&old.body!==command.body)throw new Error("原请求仍待核对，请勿生成新的重复请求。");if(!old){commands.set(key,command);announce();}return old??command;}
export function finishWorkCommand(command:WorkCommand){if(commands.get(slot(command))===command){commands.delete(slot(command));announce();}}
export function workCommandBusy(command:WorkCommand,busy:boolean){if(commands.get(slot(command))===command){command.inFlight=busy;announce();}}
export function clearWorkCommands(owner?:string){for(const [key,c]of commands)if(!owner||c.owner===owner)commands.delete(key);announce();}
function key(value:string){if(!value||value.length>160||/\s/.test(value))throw new Error("请求标识无效。");return value;}
export function scheduleCommand(owner:string,item:WorkItem,draft:ScheduleDraft,requestKey:string):WorkCommand {
 if(!item.can_schedule||item.state!=="open")throw new Error("当前不能修改此事项期限。");
 if(!/^\d+$/.test(draft.before)||!/^\d+$/.test(draft.repeat)||+draft.before>525600||+draft.repeat<15||+draft.repeat>525600)throw new Error("提前分钟须为0至525600，重复间隔须为15至525600分钟。");
 if(!draft.reason.trim()||draft.reason.length>2000)throw new Error("请填写不超过2000字的期限设置原因。");
 try{new Intl.DateTimeFormat("zh-CN",{timeZone:draft.timezone});}catch{throw new Error("IANA 时区无效。");}
 const due_at=draft.enabled?zonedWorkTime(draft.local,draft.timezone):null;
 const targets=draft.escalateEnabled?draft.targets??[]:[];
 if(draft.escalateEnabled&&(!item.schedule?.escalation_supported||!draft.enabled||!/^\d+$/.test(draft.escalateAfter??'')||+(draft.escalateAfter??'')>525600||!targets.length||targets.length>100||targets.some(x=>!x||/\s/.test(x)||x.length>160)||new Set(targets).size!==targets.length))throw new Error("升级知会须有明确期限、超时分钟和实际选中的成员。");
 const escalation=item.schedule?.escalation_supported?{escalate_after_minutes:draft.escalateEnabled?+(draft.escalateAfter??'0'):null,escalate_user_ids:targets}:{};
 const body=JSON.stringify({version:item.version,source_version:item.source_version,idempotency_key:key(requestKey),due_at,timezone:draft.timezone,remind_before_minutes:+draft.before,repeat_minutes:+draft.repeat,reason:draft.reason,...escalation});
 return {owner,kind:"schedule",targetId:item.id,itemId:item.id,path:`/work-items/${encodeURIComponent(item.id)}/schedule`,body,inFlight:false};
}
export function notificationCommand(owner:string,notification:WorkNotification,requestKey:string):WorkCommand {return {owner,kind:"read",targetId:notification.id,itemId:notification.item_id,path:`/work-notifications/${encodeURIComponent(notification.id)}/read`,body:JSON.stringify({version:notification.version,idempotency_key:key(requestKey)}),inFlight:false};}
export function checkWorkResult(command:WorkCommand,value:unknown){
 if(!value||typeof value!=="object"||Array.isArray(value))throw new Error("回执不完整，原请求保留待核对。");
 const row=value as Record<string,unknown>;
 if(typeof row.replayed!=="boolean")throw new Error("回执协议不完整，原请求保留待核对。");
 if(command.kind==="schedule")return parseWorkItem(row.item,command.itemId);
 const n=row.notification as Record<string,unknown>|undefined;
 if(row.business_completed!==false||!n||n.id!==command.targetId||typeof n.version!=="number"||!Number.isSafeInteger(n.version)||n.version<1||typeof n.read_at!=="string"||!Number.isFinite(Date.parse(n.read_at)))throw new Error("已读回执不完整，不能视为业务完成；原请求保留。");
 return null;
}
