import { useEffect, useRef, useState } from "react";
import type { ComponentProps } from "react";
import { WorkCenter } from "./WorkCenter";
import { workViewsRequest, WorkViewsError } from "./work-views-api";
import { parseSettings, parseOptions, parseQueryPage, scopeKey, validateQueryReceipt } from "./work-views-model";
import type { WorkViewSettings, WorkViewOptions, WorkIdentity, WorkViewSession } from "./work-views-model";
import { WorkViewsControls, WorkQueryColumns } from "./WorkViewsControls";

type Props=Omit<ComponentProps<typeof WorkCenter>,"viewSession">&{identity:{tenant_id:string;user_id:string}};
export function WorkViewsEntry(props:Props){
 const [frame,setFrame]=useState<{owner:string;settings:WorkViewSettings;options:WorkViewOptions}|null>(null);
 const [error,setError]=useState(""),[refresh,setRefresh]=useState(0);
 const generation=useRef(0),owner=useRef(props.owner),expected=useRef<number|undefined>(undefined);
 owner.current=props.owner;
 useEffect(()=>{
  const epoch=++generation.current,controller=new AbortController(),identity=props.owner;
  async function read(){
   try{
    const principal:WorkIdentity={...props.identity,identity_version:expected.current};
    const settings=parseSettings(await workViewsRequest("/work-views",principal,{signal:controller.signal}));
    const options=parseOptions(await workViewsRequest("/work-view-options",{...principal,identity_version:settings.identity_version},{signal:controller.signal}),settings.identity_version);
    if(generation.current!==epoch||owner.current!==identity||controller.signal.aborted)return;
    expected.current=settings.identity_version;setFrame({owner:identity,settings,options});setError("");
   }catch(cause){
    if(generation.current!==epoch||controller.signal.aborted||owner.current!==identity)return;
    setFrame(null);setError((cause as Error).message);if(cause instanceof WorkViewsError&&cause.status===401)props.onSessionLost?.();
   }
  }
  void read();return()=>{controller.abort();generation.current++;};
 },[props.owner,props.revision,refresh]);
 if(!frame||frame.owner!==props.owner)return <section className="wc-empty" aria-label="验证个人事项身份"><h2>个人事项与查询</h2><p>{error||"正在核验当前身份与个人视图，尚未显示旧正文。"}</p><button className="ent-button" type="button" onClick={()=>{expected.current=undefined;setRefresh(v=>v+1);}}>重新验证身份</button></section>;
 const identity=scopeKey(frame.owner,frame.settings.identity_version);
 const principal={...props.identity,identity_version:frame.settings.identity_version};
 const reload=()=>setRefresh(v=>v+1);
 const invalidate=(cause:unknown)=>{generation.current++;setFrame(null);setError("当前身份或来源权限已变化，旧查询与个人设置已隐藏。原提交保留在原身份下等待核对。");if(cause instanceof WorkViewsError&&cause.status===401)props.onSessionLost?.();};
 const session:WorkViewSession={settings:frame.settings,options:frame.options,identity:principal,reload,invalidate,
  query:async(request,signal)=>{let value:unknown;try{value=await workViewsRequest("/work-item-queries",principal,{method:"POST",body:JSON.stringify({...request,limit:30}),signal});}catch(cause){if(cause instanceof WorkViewsError&&cause.status===404&&cause.code==="not_found"&&request.view_id){reload();throw new WorkViewsError("所选个人视图已不存在，旧查询已隐藏；请调整个人视图后明确应用。",409,"view_not_found");}throw cause;}const page=parseQueryPage(value,principal.identity_version);const options=parseOptions(await workViewsRequest("/work-view-options",principal,{signal}),principal.identity_version);if(!signal.aborted&&owner.current===frame.owner)setFrame(current=>current?.owner===frame.owner&&current.settings.identity_version===principal.identity_version?{...current,options}:current);return page;},
  page:async(id,cursor,signal)=>parseQueryPage(await workViewsRequest(`/work-item-queries/${encodeURIComponent(id)}?cursor=${encodeURIComponent(cursor)}`,principal,{signal}),principal.identity_version),
  validate:async(id,signal)=>validateQueryReceipt(await workViewsRequest(`/work-item-queries/${encodeURIComponent(id)}/validate`,principal,{signal}),id,principal.identity_version),
  renderControls:controls=><WorkViewsControls {...controls} scope={identity} session={session}/>,
  renderColumns:items=><WorkQueryColumns items={items} names={new Map(frame.options.responsible_users.map(p=>[p.user_id,p.name]))}/>,
 };
 return <WorkCenter {...props} key={identity} owner={identity} viewSession={session}/>;
}
