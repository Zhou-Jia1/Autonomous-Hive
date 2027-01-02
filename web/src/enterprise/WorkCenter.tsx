import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Bell, CheckCheck, RefreshCw } from "lucide-react";
import { enterprise, RequestError } from "./api";
import type { ProcessInstance } from "./api";
import { createWorkReadGate, createWorkSourceFence, mergeWorkRows, parseNotification, parseWorkItem, parseWorkPage, sourceLabels } from "./work-center-model";
import type { WorkItem, WorkNotification, WorkSource } from "./work-center-model";
import { checkWorkResult, finishWorkCommand, notificationCommand, pendingWorkCommands, saveWorkCommand, scheduleCommand, subscribeWorkCommands, workCommandBusy } from "./work-center-commands";
import type { WorkCommand, ScheduleDraft } from "./work-center-commands";
import { WorkCenterDetail, WorkCenterNotificationRows, WorkCenterRows } from "./WorkCenterViews";
import { WorkCenterSchedule } from "./WorkCenterSchedule";
import type { WorkMember } from "./WorkCenterSchedule";
import type { WorkViewSession, WorkQuery, QueryRequest, QueryItem } from "./work-views-model";
import "./work-center.css";

type SourceFrame={value:ProcessInstance;onAccessLost:(cause:unknown)=>void};
type WorkReadTicket={signal:AbortSignal;isCurrent:()=>boolean};
export function WorkCenter({owner,revision,members,onOpenRecord,renderProcess,onSessionLost,viewSession}:{owner:string;revision:number;members:WorkMember[];onOpenRecord:(id:string)=>void;renderProcess:(process:ProcessInstance,onAccessLost:(cause:unknown)=>void)=>ReactNode;onSessionLost?:()=>void;viewSession?:WorkViewSession}){
 const [tab,setTab]=useState<"items"|"notifications">("items"),[state,setState]=useState("open"),[source,setSource]=useState("");
 const [items,setItems]=useState<WorkItem[]>([]),[notifications,setNotifications]=useState<WorkNotification[]>([]),[cursor,setCursor]=useState<string|null>(null);
 const [selected,setSelected]=useState(""),[detail,setDetail]=useState<WorkItem|null>(null),[process,setProcess]=useState<SourceFrame|null>(null);
 const [loading,setLoading]=useState(false),[detailLoading,setDetailLoading]=useState(false),[error,setError]=useState(""),[notice,setNotice]=useState(""),[localRevision,setLocalRevision]=useState(0),[,setCommandsRevision]=useState(0);
 const [queryRequest,setQueryRequest]=useState<QueryRequest>({}),[appliedQuery,setAppliedQuery]=useState<WorkQuery|undefined>(viewSession?.settings.default_query),[querySession,setQuerySession]=useState<string|null>(null),[needsRebuild,setNeedsRebuild]=useState(false);
 const mounted=useRef(true),ownerRef=useRef(owner),selection=useRef(selected);ownerRef.current=owner;selection.current=selected;
 const processRef=useRef<SourceFrame|null>(null);
 const notificationRead=useRef<WorkReadTicket|null>(null);
 const deniedItems=useRef(new Map<string,{epoch:number;blocked:boolean}>());
 const denied=(id:string)=>deniedItems.current.get(id)?.blocked===true;
 const readEpoch=(id:string)=>deniedItems.current.get(id)?.epoch??0;
 function denyItem(id:string){deniedItems.current.set(id,{epoch:readEpoch(id)+1,blocked:true});}
 function acceptItemRead(id:string,epoch:number){if(readEpoch(id)!==epoch)return false;const entry=deniedItems.current.get(id);if(entry)deniedItems.current.set(id,{...entry,blocked:false});return true;}
 function clearSource(){reads.cancel("source");sourceFence.invalidate();processRef.current=null;setProcess(null);}
 function hideRead(message:string){selection.current="";clearSource();setItems([]);setNotifications([]);setDetail(null);setSelected("");setCursor(null);setQuerySession(null);setLoading(false);setDetailLoading(false);setError(message);}
 const [reads]=useState(()=>createWorkReadGate(cause=>{hideRead("当前身份或来源权限已变化，旧事项、通知与正文已隐藏。原提交请求保留待核对。");viewSession?.invalidate(cause);if(cause.status===401)onSessionLost?.();}));
 const [sourceFence]=useState(()=>createWorkSourceFence(cause=>{if(!mounted.current)return;reads.invalidate();hideRead("原业务办理权限已变化，旧事项、通知及审批正文已隐藏。原在途提交继续核对。");viewSession?.invalidate(cause);if(cause instanceof RequestError&&cause.status===401)onSessionLost?.();}));
 const pending=pendingWorkCommands(owner),busy=pending.some(c=>c.inFlight);
 useEffect(()=>subscribeWorkCommands(()=>setCommandsRevision(n=>n+1)),[]);
 useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;reads.invalidate();sourceFence.invalidate();};},[reads,sourceFence]);
 const current=()=>mounted.current&&ownerRef.current===owner;
 const refresh=()=>setLocalRevision(n=>n+1);
 async function readDetail(id:string){
  const ticket=reads.begin("detail"),epoch=readEpoch(id);setDetailLoading(true);
  try{const item=parseWorkItem(await reads.watch(ticket,enterprise(`/work-items/${encodeURIComponent(id)}`,{signal:ticket.signal})),id);if(current()&&ticket.isCurrent()&&selection.current===id&&acceptItemRead(id,epoch)){if(processRef.current&&processRef.current.value.version!==item.source_version)clearSource();setDetail(item);}}
  catch(cause){if(current()&&ticket.isCurrent()){reads.invalidate();hideRead((cause as Error).message);}}
  finally{if(current()&&ticket.isCurrent())setDetailLoading(false);}
 }
 async function recheckDeniedItem(item:WorkItem,ticket:WorkReadTicket):Promise<WorkItem|null>{
  if(!denied(item.id))return item;
  const epoch=readEpoch(item.id);
  try{
   const proof=parseWorkItem(await enterprise(`/work-items/${encodeURIComponent(item.id)}`,{signal:ticket.signal}),item.id);
   if(!current()||!ticket.isCurrent()||proof.source!==item.source||proof.source_id!==item.source_id||!acceptItemRead(item.id,epoch))return null;
   if(viewSession&&item.version!==proof.version)throw new Error("事项当前版本已变化，请重建服务器查询。");
   return viewSession?{...item,...proof}:proof;
  }catch(cause){
   if(current()&&ticket.isCurrent()&&cause instanceof RequestError&&(cause.status===401||[403,404].includes(cause.status)&&selection.current===item.id)){
    reads.invalidate();hideRead("当前身份或所选来源不可读取，旧正文已隐藏；原提交请求保留待核对。");viewSession?.invalidate(cause);if(cause.status===401)onSessionLost?.();
   }
   return null;
  }
 }
 async function load(append=false,periodic=false){
  if(periodic&&tab==="notifications"&&notificationRead.current?.isCurrent())return;
  if(!append)reads.cancel("validation");
  const ticket=reads.begin("list"),after=append?cursor:null;setLoading(true);setError("");
  if(tab==="notifications")notificationRead.current=ticket;
  const params=new URLSearchParams({limit:"30"});if(after)params.set("after_id",after);if(tab==="items"){params.set("state",state);if(source)params.set("source",source);}
  try{
   if(tab==="notifications"&&!append){
    const target=Math.max(30,notifications.length),seen=new Set<string>(),checks=new Map<string,Promise<WorkItem|null>>();
    let next:string|null=null,fresh:WorkNotification[]=[];
    do{
     const windowParams=new URLSearchParams({limit:"30"});if(next)windowParams.set("after_id",next);
     const raw=await reads.watch(ticket,enterprise(`/work-notifications?${windowParams}`,{signal:ticket.signal}));
     if(!current()||!ticket.isCurrent())return;
     const page=parseWorkPage(raw,parseNotification),verified=await Promise.all(page.items.map(async notice=>{let check=checks.get(notice.item_id);if(!check){check=recheckDeniedItem(notice.item,ticket);checks.set(notice.item_id,check);}const item=await check;return item?{...notice,item}:null;}));
     if(!current()||!ticket.isCurrent())return;
     const allowed=verified.filter((notice):notice is WorkNotification=>!!notice&&!denied(notice.item_id));
     fresh=mergeWorkRows(fresh.filter(notice=>!denied(notice.item_id)),allowed);next=page.next_cursor;
     if(next){if(seen.has(next))throw new Error("通知分页游标重复，旧读取已隐藏，请重新核验。");seen.add(next);}
    }while(next&&fresh.length<target);
    if(current()&&ticket.isCurrent()){setNotifications(fresh.filter(notice=>!denied(notice.item_id)));setCursor(next);}
    return;
   }
   if(append&&viewSession&&tab==="items"&&(!querySession||!after))return;
   if(!append&&viewSession&&tab==="items"&&queryRequest.view_id&&!viewSession.settings.views.some(v=>v.id===queryRequest.view_id))throw new RequestError("原选个人视图已不存在，请在上方明确选择当前条件或其他可用视图后应用。",409);
   const formal=viewSession&&tab==="items"?await reads.watch(ticket,append?viewSession.page(querySession!,after!,ticket.signal):viewSession.query(queryRequest,ticket.signal)):null;
   const raw=formal??await reads.watch(ticket,enterprise(`/${tab==="items"?"work-items":"work-notifications"}?${params}`,{signal:ticket.signal}));
   if(!current()||!ticket.isCurrent())return;
   const checks=new Map<string,Promise<WorkItem|null>>();
   const checked=(item:WorkItem)=>{let proof=checks.get(item.id);if(!proof){proof=recheckDeniedItem(item,ticket);checks.set(item.id,proof);}return proof;};
   if(tab==="items"){
    const page=formal??parseWorkPage(raw,parseWorkItem),verified=await Promise.all(page.items.map(checked));
    if(!current()||!ticket.isCurrent())return;
    setItems(old=>{const incoming=verified.filter((item):item is WorkItem=>!!item&&!denied(item.id));return append?mergeWorkRows(old.filter(item=>!denied(item.id)),incoming):incoming;});setCursor(page.next_cursor);
    if(formal){setAppliedQuery(formal.query);setQuerySession(formal.session_id);setNeedsRebuild(false);}
   }else{
    const page=parseWorkPage(raw,parseNotification),verified=await Promise.all(page.items.map(async notice=>{const item=await checked(notice.item);return item?{...notice,item}:null;}));
    if(!current()||!ticket.isCurrent())return;
    setNotifications(old=>{const incoming=verified.filter((notice):notice is WorkNotification=>!!notice&&!denied(notice.item_id));return append?mergeWorkRows(old.filter(notice=>!denied(notice.item_id)),incoming):incoming;});setCursor(page.next_cursor);
   }
  }catch(cause){if(current()&&ticket.isCurrent()){reads.invalidate();hideRead((cause as Error).message);if(cause instanceof RequestError&&cause.status===409){setNeedsRebuild(true);if((cause as RequestError&{code?:string}).code==="identity_changed")viewSession?.invalidate(cause);}}}
  finally{if(notificationRead.current===ticket)notificationRead.current=null;if(current()&&ticket.isCurrent())setLoading(false);}
 }
 async function validateSnapshot(){
  if(!viewSession||!querySession)return;
  const ticket=reads.begin("validation");
  try{await reads.watch(ticket,viewSession.validate(querySession,ticket.signal));}
  catch(cause){if(current()&&ticket.isCurrent()){reads.invalidate();hideRead((cause as Error).message);if(cause instanceof RequestError&&cause.status===409){setNeedsRebuild(true);if((cause as RequestError&{code?:string}).code==="identity_changed")viewSession.invalidate(cause);}}}
 }
 const previousFilter=useRef("");
 const previousRefresh=useRef(-1);
 const queryKey=JSON.stringify(queryRequest);
 useEffect(()=>{const filter=JSON.stringify([tab,state,source,queryKey]),changed=previousFilter.current!==filter,explicit=previousRefresh.current!==localRevision;previousRefresh.current=localRevision;if(changed){previousFilter.current=filter;reads.invalidate();selection.current="";clearSource();setItems([]);setNotifications([]);setCursor(null);setQuerySession(null);setSelected("");setDetail(null);}if(!viewSession||tab!=="items"||changed||explicit)void load(false,!changed&&!explicit);else void validateSnapshot();if(selection.current)void readDetail(selection.current);},[tab,state,source,revision,localRevision,queryKey]);
 function select(id:string){setSelected(id);selection.current=id;setDetail(null);clearSource();setError("");void readDetail(id);}
 function personalDenied(cause:unknown,itemId?:string){
  const code=(cause as {code?:string})?.code,status=(cause as {status?:number})?.status;
  if(itemId&&status!==401&&code!=="identity_changed"&&selection.current!==itemId){denyItem(itemId);setItems(rows=>rows.filter(row=>row.id!==itemId));setNotifications(rows=>rows.filter(row=>row.item_id!==itemId));setError("原个人标记的事项当前不可读，已隐藏该事项；原请求保留，新选中事项继续核验。");return;}
  reads.invalidate();hideRead("当前个人事项权限已变化，旧内容已隐藏。");viewSession?.invalidate(cause);
 }
 async function send(command:WorkCommand){
  let original:WorkCommand;try{original=saveWorkCommand(command);}catch(cause){setError((cause as Error).message);return;}if(original.inFlight)return;workCommandBusy(original,true);setError("");setNotice("");
  try{
   const result=await enterprise(original.path,{method:"POST",body:original.body});checkWorkResult(original,result);finishWorkCommand(original);
   if(!current())return;setNotice(original.kind==="read"?"通知已标为已读。业务没有因此完成，请按原来源继续办理。":"本站提醒策略已保存，原业务到期日未被改写。");refresh();
  }catch(cause){
   if(cause instanceof RequestError&&[400,409,413,422].includes(cause.status))finishWorkCommand(original);
   if(!current())return;
   if(cause instanceof RequestError&&[401,403,404].includes(cause.status)){
    denyItem(original.itemId);
    if(cause.status===401||selection.current===original.itemId){reads.invalidate();hideRead("当前权限已变化，旧正文已隐藏；原请求保留，恢复合法读取后可按原请求核对。");viewSession?.invalidate(cause);}
    else{setItems(rows=>rows.filter(row=>row.id!==original.itemId));setNotifications(rows=>rows.filter(row=>row.item_id!==original.itemId));setError("原请求的事项当前不可读取，相关旧列表内容已隐藏；原请求保留待核对。");}
    if(cause.status===401)onSessionLost?.();
   }
   else setError(cause instanceof RequestError&&cause.status===409?"事项、来源或通知版本已变化。本次请求被拒绝，请重新核验当前版本再明确提交。":`${(cause as Error).message} ${pendingWorkCommands(owner).includes(original)?"提交结果待核对，请使用原请求重试，不要重复创建。":"请修正输入后重试。"}`);
  }finally{workCommandBusy(original,false);}
 }
 function save(item:WorkItem,draft:ScheduleDraft){try{void send(scheduleCommand(owner,item,draft,crypto.randomUUID()));}catch(cause){setError((cause as Error).message);}}
 async function openSource(item:WorkItem){
  if(item.source==="task"){window.open(item.href,"_blank","noopener,noreferrer");return;}
  if(item.source!=="process"){onOpenRecord(item.record_id!);return;}
  clearSource();const ticket=reads.begin("source"),fenced=sourceFence.begin(owner,item.id,item.source_id);
  const onAccessLost=(cause:unknown)=>{if(!current())return;fenced(cause);};setDetailLoading(true);
  try{const value=await reads.watch(ticket,enterprise<ProcessInstance>(`/processes/${encodeURIComponent(item.source_id)}`,{signal:ticket.signal}));if(value.id!==item.source_id||!Number.isSafeInteger(value.version)||value.version<1||value.restricted)throw new Error("当前流程不可完整读取，请重新核验。");if(current()&&ticket.isCurrent()&&selection.current===item.id){const frame={value,onAccessLost};processRef.current=frame;setProcess(frame);}}
  catch(cause){if(current()&&ticket.isCurrent()){reads.invalidate();hideRead((cause as Error).message);}}
  finally{if(current()&&ticket.isCurrent())setDetailLoading(false);}
 }
 const rows=tab==="items"?items.length:notifications.length;
 return <section className="wc-center" aria-label="事项与站内通知"><header className="wc-heading"><div><p className="wc-kicker">来源权威 · 当前责任 · 站内提醒</p><h2>把需要处理的事放在一起</h2><p>事项回到原业务办理；通知已读只表示你看过。</p></div><button className="ent-button" type="button" onClick={refresh}><RefreshCw size={15}/>重新核验</button></header>
  <div className="wc-tabs" role="tablist" aria-label="事项与通知分类"><button type="button" role="tab" aria-selected={tab==="items"} onClick={()=>setTab("items")}><CheckCheck size={16}/>我的事项</button><button type="button" role="tab" aria-selected={tab==="notifications"} onClick={()=>setTab("notifications")}><Bell size={16}/>站内通知</button></div>
  {pending.length>0&&<section className="wc-pending" aria-label="待核对的事项请求"><strong>有 {pending.length} 个原请求正在提交或等待核对</strong><p>原正文与原键保留在当前身份的内存中。核对会重试相同请求，不生成另一份；读取失败不会取消提交。</p>{pending.map(c=><div key={`${c.kind}:${c.targetId}`}><span>{c.kind==="read"?"通知已读":"期限与提醒设置"} · {c.inFlight?"正在提交":"结果待核对"}</span><button className="ent-button" type="button" disabled={c.inFlight} onClick={()=>void send(c)}>按原请求核对</button></div>)}</section>}
  {notice&&<p className="wc-success" role="status">{notice}</p>}{error&&<p className="ent-error" role="alert">{error}</p>}
  {tab==="items"&&viewSession&&appliedQuery&&viewSession.renderControls({applied:appliedQuery,onApply:request=>{setQueryRequest(request);refresh();},onChanged:refresh,onDenied:personalDenied,priorityItem:items.find(item=>item.id===selected) as QueryItem|undefined})}
  {needsRebuild&&<p role="alert">查询快照已变化或过期，旧结果和游标已清除。{queryRequest.view_id&&viewSession&&!viewSession.settings.views.some(v=>v.id===queryRequest.view_id)?"请在上方明确选择当前条件或其他可用视图后应用。":<button className="ent-button" type="button" onClick={refresh}>按当前条件重建查询</button>}</p>}
  <div className="wc-layout"><div><div className="wc-toolbar">{tab==="items"&&!viewSession&&<><label>事项阶段<select value={state} onChange={e=>setState(e.target.value)}><option value="open">当前待处理</option><option value="closed">历史阶段</option><option value="all">全部可读阶段</option></select></label><label>业务来源<select value={source} onChange={e=>setSource(e.target.value)}><option value="">全部来源</option>{Object.entries(sourceLabels).map(([key,label])=><option value={key} key={key}>{label}</option>)}</select></label></>}<span className="wc-muted">已加载 {rows} 条{loading?" · 正在核验…":""}{viewSession&&tab==="items"?" · 服务器全授权查询，无期限最后":""}</span></div>
  {tab==="items"&&viewSession&&viewSession.renderColumns(items as QueryItem[])}
  {tab==="items"?<WorkCenterRows items={items} onSelect={select} selectedId={selected}/>:<WorkCenterNotificationRows items={notifications} onSelect={select} onRead={n=>void send(notificationCommand(owner,n,crypto.randomUUID()))} pendingIds={pending.filter(c=>c.kind==="read").map(c=>c.targetId)}/>}
  {!loading&&!rows&&<div className="wc-empty">当前没有可显示的{tab==="items"?"事项":"站内通知"}。列表仅含当前有权读取的来源，不提供隐藏总数。</div>}
  {cursor&&<button className="ent-button wc-more" type="button" disabled={loading} onClick={()=>void load(true)}>继续加载可读记录</button>}
  </div><aside className="wc-detail-column" aria-busy={detailLoading}>{detail?<><WorkCenterDetail item={detail} onOpen={item=>void openSource(item)}/>{process&&<section aria-label="原正式审批办理" className="wc-source"><h3>原正式审批办理</h3>{renderProcess(process.value,process.onAccessLost)}</section>}</>:<div className="wc-empty">{detailLoading?"正在核验当前事项与来源…":"选择事项，查看当前责任、来源资料与提醒策略。"}</div>}<WorkCenterSchedule item={detail} members={members} busy={busy||pending.some(c=>c.itemId===detail?.id)} onSave={save}/></aside></div>
 </section>;
}
