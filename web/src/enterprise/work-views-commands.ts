import { invalid, parseView } from "./work-views-model";
import type { PersonalPriority, WorkQuery, WorkViewSettings } from "./work-views-model";
export type ViewAction="create"|"edit"|"delete"|"default"|"reset"|"priority";
export interface ViewCommand {scope:string;epoch:number;action:ViewAction;target:string;key:string;path:string;method:"POST"|"PATCH"|"DELETE"|"PUT";body:string;busy:boolean}
const commands=new Map<string,ViewCommand>(),listeners=new Set<()=>void>();
const slot=(command:ViewCommand)=>JSON.stringify([command.scope,command.action==="priority"?command.target:"settings"]);
const announce=()=>listeners.forEach(fn=>fn());
export const subscribeViews=(listener:()=>void)=>{listeners.add(listener);return()=>{listeners.delete(listener);};};
export const pendingViews=(scope:string)=>[...commands.values()].filter(c=>c.scope===scope);
export function retainViewCommand(command:ViewCommand){const previous=commands.get(slot(command));if(previous&&(previous.body!==command.body||previous.path!==command.path||previous.method!==command.method||previous.action!==command.action))throw new Error("原个人设置请求结果仍待核对，请先按原键核对。");if(!previous){commands.set(slot(command),command);announce();}return previous??command;}
export function viewCommandBusy(command:ViewCommand,busy:boolean){if(commands.get(slot(command))===command){command.busy=busy;announce();}}
export function completeViewCommand(command:ViewCommand){if(commands.get(slot(command))===command){commands.delete(slot(command));announce();}}
export function clearViewCommands(scope?:string){for(const [key,command]of commands)if(!scope||command.scope===scope)commands.delete(key);announce();}
export function settingsCommand(scope:string,settings:WorkViewSettings,action:Exclude<ViewAction,"priority">,key:string,extra:{id?:string;name?:string;query?:WorkQuery;view_id?:string|null}={}):ViewCommand {
 if(!key||/\s/.test(key)||key.length>160)throw invalid();
 const method=action==="edit"?"PATCH":action==="delete"?"DELETE":"POST";
 const path=action==="create"?"/work-views":action==="edit"||action==="delete"?`/work-views/${encodeURIComponent(extra.id??"")}`:`/work-views/${action}`;
 if((action==="edit"||action==="delete")&&!settings.views.some(v=>v.id===extra.id))throw invalid();
 const body={version:settings.version,idempotency_key:key,...(action==="create"?{name:extra.name,query:extra.query}:action==="edit"?{...(extra.name!==undefined?{name:extra.name}:{}),...(extra.query?{query:extra.query}:{})}:action==="default"?{view_id:extra.view_id??null}:{})};
 return {scope,epoch:settings.identity_version,action,target:extra.id??"",key,path,method,body:JSON.stringify(body),busy:false};
}
export function priorityCommand(scope:string,epoch:number,itemId:string,version:number,priority:PersonalPriority,key:string):ViewCommand{return {scope,epoch,action:"priority",target:itemId,key,path:`/work-items/${encodeURIComponent(itemId)}/personal-priority`,method:"PUT",body:JSON.stringify({version,idempotency_key:key,priority}),busy:false};}
export function verifyViewReceipt(command:ViewCommand,value:unknown){
 if(!value||typeof value!=="object"||Array.isArray(value))throw invalid();const row=value as Record<string,unknown>;
 if(row.identity_version!==command.epoch||row.action!==command.action||row.idempotency_key!==command.key||typeof row.version!=="number"||!Number.isSafeInteger(row.version)||row.version<1)throw invalid();
 const request=JSON.parse(command.body);if(row.version!==request.version+1)throw invalid();
 if(command.action==="priority"){if(row.item_id!==command.target||row.personal_priority!==request.priority)throw invalid();return;}
 if(!Array.isArray(row.views)||row.default_view_id!==null&&typeof row.default_view_id!=="string")throw invalid();
 const views=row.views.map(v=>parseView(v));if(row.default_view_id!==null&&!views.some(v=>v.id===row.default_view_id))throw invalid();
 if(new Set(views.map(v=>v.id)).size!==views.length)throw invalid();
 if(["edit","delete"].includes(command.action)&&row.view_id!==command.target)throw invalid();
 const target=views.find(v=>v.id===row.view_id);
 if(command.action==="create"&&(!target||target.name!==request.name||JSON.stringify(target.query)!==JSON.stringify(request.query)))throw invalid();
 if(command.action==="edit"&&(!target||request.name!==undefined&&target.name!==request.name||request.query!==undefined&&JSON.stringify(target.query)!==JSON.stringify(request.query)))throw invalid();
 if(command.action==="delete"&&target)throw invalid();
 if(command.action==="default"&&(row.view_id!==request.view_id||row.default_view_id!==request.view_id))throw invalid();
 if(command.action==="reset"&&(row.view_id!==null||row.default_view_id!==null))throw invalid();
}
