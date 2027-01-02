import { parseWorkItem, zonedWorkTime } from "./work-center-model";
import type { WorkItem, WorkSource } from "./work-center-model";
import type { ReactNode } from "react";

export const sorts={station_due:"按本站 SLA 截止升序",source_due:"按原业务截止升序",personal_priority:"按个人优先级"} as const;
export const priorities={none:"未标记",low:"低",normal:"普通",high:"高",urgent:"紧急"} as const;
export type PersonalPriority=keyof typeof priorities;
export interface WorkQuery {sources:WorkSource[];state:"open"|"closed"|"all";responsible_user_ids:string[];due_from:string|null;due_before:string|null;due_field:"station_due"|"source_due";undated:"include"|"exclude"|"only";sort:keyof typeof sorts;timezone:string}
export interface WorkView {id:string;name:string;query:WorkQuery;responsible_identity_versions:Record<string,number>;needs_adjustment?:boolean}
export interface WorkViewSettings {views:WorkView[];default_view_id:string|null;version:number;default_query:WorkQuery;identity_version:number}
export interface WorkViewOptions {responsible_users:{user_id:string;name:string}[];sources:WorkSource[];sorts:(keyof typeof sorts)[];default_sort:"station_due";undated_position:"last";priority_scope:"personal_item_stage";identity_version:number}
export interface QueryItem extends WorkItem {responsible_user_ids:string[];personal_priority:PersonalPriority;personal_priority_version:number;source_due_at:string|null;source_timezone:string;station_due_at:string|null;station_timezone:string}
export interface QueryPage {session_id:string;query:WorkQuery;items:QueryItem[];next_cursor:string|null;has_more:boolean;count_is_total:false;expires_at:string;consistency:"full_authorized_projection_revalidation";undated_position:"last";identity_version:number}
export type QueryRequest={query?:WorkQuery;view_id?:string};
export interface WorkIdentity {tenant_id:string;user_id:string;identity_version?:number}
export interface WorkViewSession {
 settings:WorkViewSettings;options:WorkViewOptions;identity:WorkIdentity;reload:()=>void;invalidate:(cause:unknown)=>void;
 query:(request:QueryRequest,signal:AbortSignal)=>Promise<QueryPage>;
 page:(session:string,cursor:string,signal:AbortSignal)=>Promise<QueryPage>;
 validate:(session:string,signal:AbortSignal)=>Promise<void>;
 renderControls:(props:{applied:WorkQuery;onApply:(request:QueryRequest)=>void;onChanged:()=>void;onDenied:(cause:unknown,itemId?:string)=>void;priorityItem?:QueryItem})=>ReactNode;
 renderColumns:(items:QueryItem[])=>ReactNode;
}
export const baseQuery:WorkQuery={sources:[],state:"open",responsible_user_ids:[],due_from:null,due_before:null,due_field:"station_due",undated:"include",sort:"station_due",timezone:"Asia/Shanghai"};
const object=(v:unknown):v is Record<string,unknown>=>!!v&&typeof v==="object"&&!Array.isArray(v);
const id=(v:unknown):v is string=>typeof v==="string"&&v.length>0&&v.length<=160&&!/\s/.test(v);
const integer=(v:unknown):v is number=>typeof v==="number"&&Number.isSafeInteger(v)&&v>=0;
const instant=(v:unknown)=>typeof v==="string"&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)$/.test(v)&&Number.isFinite(Date.parse(v));
const sourceNames=["process","fulfillment","reconciliation","task"];
function ids(value:unknown,max=100):string[]{if(!Array.isArray(value)||value.length>max||value.some(v=>!id(v))||new Set(value).size!==value.length)throw invalid();return [...value] as string[];}
export const invalid=()=>new Error("个人事项视图响应不完整，旧查询与设置已隐藏，请重新核验。");
export function parseQuery(value:unknown):WorkQuery {
 if(!object(value)||!Object.keys(baseQuery).every(key=>Object.hasOwn(value,key))||Object.keys(value).some(key=>!Object.hasOwn(baseQuery,key)))throw invalid();
 const sources=ids(value.sources,4);if(sources.some(s=>!sourceNames.includes(s)))throw invalid();
 const responsible=ids(value.responsible_user_ids);
 if(!["open","closed","all"].includes(String(value.state))||!["station_due","source_due"].includes(String(value.due_field))||!["include","exclude","only"].includes(String(value.undated))||!Object.hasOwn(sorts,String(value.sort)))throw invalid();
 if(value.due_from!==null&&!instant(value.due_from)||value.due_before!==null&&!instant(value.due_before)||typeof value.timezone!=="string")throw invalid();
 try{new Intl.DateTimeFormat("zh-CN",{timeZone:value.timezone});}catch{throw invalid();}
 if(value.due_from&&value.due_before&&Date.parse(value.due_from as string)>=Date.parse(value.due_before as string)||value.undated==="only"&&(value.due_from||value.due_before))throw invalid();
 return {...value,sources,responsible_user_ids:responsible} as unknown as WorkQuery;
}
export function parseView(value:unknown,requireAdjustment=false):WorkView {
 if(!object(value)||!id(value.id)||typeof value.name!=="string"||!value.name.trim()||value.name!==value.name.trim()||value.name.length>100||!object(value.responsible_identity_versions))throw invalid();
 const query=parseQuery(value.query),epochs=value.responsible_identity_versions;
 if(Object.keys(epochs).some(key=>!id(key)||!integer(epochs[key]))||query.responsible_user_ids.some(key=>!integer(epochs[key])))throw invalid();
 if(requireAdjustment&&typeof value.needs_adjustment!=="boolean")throw invalid();
 return {id:value.id,name:value.name,query,responsible_identity_versions:{...epochs} as Record<string,number>,...(typeof value.needs_adjustment==="boolean"?{needs_adjustment:value.needs_adjustment}:{})};
}
export function parseSettings(value:unknown):WorkViewSettings {
 if(!object(value)||!integer(value.version)||!integer(value.identity_version)||!Array.isArray(value.views)||value.default_view_id!==null&&!id(value.default_view_id))throw invalid();
 const views=value.views.map(v=>parseView(v,true));if(new Set(views.map(v=>v.id)).size!==views.length||value.default_view_id!==null&&!views.some(v=>v.id===value.default_view_id))throw invalid();
 return {views,version:value.version,identity_version:value.identity_version,default_view_id:value.default_view_id as string|null,default_query:parseQuery(value.default_query)};
}
export function parseOptions(value:unknown,epoch:number):WorkViewOptions {
 if(!object(value)||value.identity_version!==epoch||!Array.isArray(value.responsible_users)||value.default_sort!=="station_due"||value.undated_position!=="last"||value.priority_scope!=="personal_item_stage")throw invalid();
 const people=value.responsible_users.map(p=>{if(!object(p)||!id(p.user_id)||typeof p.name!=="string")throw invalid();return {user_id:p.user_id,name:p.name};});
 if(new Set(people.map(p=>p.user_id)).size!==people.length)throw invalid();
 const sources=ids(value.sources,4),sort=ids(value.sorts,3);if(sources.some(s=>!sourceNames.includes(s))||sort.some(s=>!Object.hasOwn(sorts,s)))throw invalid();
 return {responsible_users:people,sources:sources as WorkSource[],sorts:sort as (keyof typeof sorts)[],default_sort:"station_due",undated_position:"last",priority_scope:"personal_item_stage",identity_version:epoch};
}
export function parseQueryItem(value:unknown):QueryItem {
 const item=parseWorkItem(value);if(!object(value)||!Object.hasOwn(priorities,String(value.personal_priority))||!integer(value.personal_priority_version)||typeof value.source_timezone!=="string"||typeof value.station_timezone!=="string")throw invalid();
 for(const key of ["source_due_at","station_due_at"])if(value[key]!==null&&(typeof value[key]!=="string"||!Number.isFinite(Date.parse(value[key] as string))||!/(?:Z|[+-]\d\d:\d\d)$/.test(value[key] as string)))throw invalid();
 return {...item,responsible_user_ids:ids(value.responsible_user_ids),personal_priority:value.personal_priority as PersonalPriority,personal_priority_version:value.personal_priority_version,source_due_at:value.source_due_at as string|null,station_due_at:value.station_due_at as string|null,source_timezone:value.source_timezone,station_timezone:value.station_timezone};
}
export function parseQueryPage(value:unknown,epoch:number):QueryPage {
 if(!object(value)||!id(value.session_id)||value.identity_version!==epoch||!Array.isArray(value.items)||value.count_is_total!==false||typeof value.has_more!=="boolean"||value.next_cursor!==null&&!id(value.next_cursor)||value.has_more!==!!value.next_cursor||!instant(value.expires_at)||value.consistency!=="full_authorized_projection_revalidation"||value.undated_position!=="last")throw invalid();
 return {session_id:value.session_id,query:parseQuery(value.query),items:value.items.map(parseQueryItem),next_cursor:value.next_cursor as string|null,has_more:value.has_more,count_is_total:false,expires_at:value.expires_at as string,consistency:"full_authorized_projection_revalidation",undated_position:"last",identity_version:epoch};
}
export function validateQueryReceipt(value:unknown,session:string,epoch:number):void {
 if(!object(value)||Object.keys(value).length!==4||value.session_id!==session||value.identity_version!==epoch||value.valid!==true||!instant(value.expires_at))throw invalid();
}
export function deadlineLabel(value:string|null,zone:string){if(!value)return `未设置（${zone}）`;try{const offset=new Intl.DateTimeFormat("zh-CN",{timeZone:zone,timeZoneName:"shortOffset"}).formatToParts(new Date(value)).find(p=>p.type==="timeZoneName")?.value;return `${new Intl.DateTimeFormat("zh-CN",{dateStyle:"medium",timeStyle:"short",timeZone:zone}).format(new Date(value))}（${zone} · ${offset}）`;}catch{return "时间或时区需重新核验";}}
export function scopeKey(owner:string,epoch:number){if(!integer(epoch))throw invalid();return JSON.stringify([owner,epoch]);}
export function queryFromForm(query:WorkQuery,from:string,before:string):WorkQuery {
 return parseQuery({...query,due_from:from?zonedWorkTime(from,query.timezone):null,due_before:before?zonedWorkTime(before,query.timezone):null});
}
