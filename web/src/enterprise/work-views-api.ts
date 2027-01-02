import { RequestError } from "./api";
import type { WorkIdentity } from "./work-views-model";
export class WorkViewsError extends RequestError {code:string;constructor(message:string,status:number,code:string){super(message,status);this.code=code;}}
export async function workViewsRequest(path:string,identity:WorkIdentity,options:RequestInit={}):Promise<unknown>{
 const headers=new Headers(options.headers);headers.set("Content-Type","application/json");headers.set("X-Work-User-Id",identity.user_id);headers.set("X-Work-Tenant-Id",identity.tenant_id);if(identity.identity_version!==undefined)headers.set("X-Work-Identity-Version",String(identity.identity_version));
 const response=await fetch(`/api/enterprise${path}`,{credentials:"same-origin",...options,cache:"no-store",headers});
 const value=await response.json().catch(()=>null);
 if(!response.ok){const detail=value&&typeof value==="object"?value.detail:null;const code=detail&&typeof detail==="object"&&!Array.isArray(detail)&&typeof detail.code==="string"?detail.code:"request_failed";
  const message=typeof detail==="string"?detail:detail&&typeof detail.message==="string"?detail.message:Array.isArray(detail)?detail.map(v=>v.msg||"输入有误").join("；"):`个人事项请求失败（HTTP ${response.status}）`;
  throw new WorkViewsError(message,response.status,code);
 }
 if(!value||typeof value!=="object")throw new WorkViewsError("响应不完整；写入结果仍待核对，请保留原请求。",response.status,"invalid_response");
 return value;
}
