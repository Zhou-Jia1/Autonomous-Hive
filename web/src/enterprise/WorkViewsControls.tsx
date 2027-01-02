import { useEffect, useRef, useState } from "react";
import { localWorkTime, sourceLabels } from "./work-center-model";
import { deadlineLabel, priorities, queryFromForm, sorts } from "./work-views-model";
import type { PersonalPriority, QueryItem, WorkQuery, WorkViewSession, QueryRequest } from "./work-views-model";
import { completeViewCommand, pendingViews, priorityCommand, retainViewCommand, settingsCommand, subscribeViews, verifyViewReceipt, viewCommandBusy } from "./work-views-commands";
import type { ViewCommand } from "./work-views-commands";
import { workViewsRequest, WorkViewsError } from "./work-views-api";
import "./work-views.css";

export function WorkViewsControls({scope,session,applied,onApply,onChanged,onDenied,priorityItem}:{scope:string;session:WorkViewSession;applied:WorkQuery;onApply:(request:QueryRequest)=>void;onChanged:()=>void;onDenied:(cause:unknown,itemId?:string)=>void;priorityItem?:QueryItem}){
 const {settings,options}=session;
 const [draft,setDraft]=useState<WorkQuery>(applied),[from,setFrom]=useState(localWorkTime(applied.due_from,applied.timezone)),[before,setBefore]=useState(localWorkTime(applied.due_before,applied.timezone));
 const [viewId,setViewId]=useState(settings.default_view_id??""),[name,setName]=useState(""),[error,setError]=useState(""),[notice,setNotice]=useState(""),[,setTick]=useState(0);
 const active=useRef(true),currentScope=useRef(scope);currentScope.current=scope;
 useEffect(()=>{active.current=true;return()=>{active.current=false;};},[]);
 useEffect(()=>{setDraft(applied);setFrom(localWorkTime(applied.due_from,applied.timezone));setBefore(localWorkTime(applied.due_before,applied.timezone));},[JSON.stringify(applied)]);
 useEffect(()=>subscribeViews(()=>setTick(v=>v+1)),[]);
 const pending=pendingViews(scope),busy=pending.some(c=>c.busy),settingsBusy=pending.some(c=>c.action!=="priority");
 const selected=settings.views.find(v=>v.id===viewId),available=new Set(options.responsible_users.map(p=>p.user_id));
 useEffect(()=>{if(viewId&&!settings.views.some(v=>v.id===viewId)){setViewId("");setError("原选个人视图已被删除，已清除失效选择；草稿保留且未自动应用，请明确选择当前条件或其他可用视图。");}},[viewId,settings.version,settings.views]);
 const unavailable=draft.responsible_user_ids.filter(id=>!available.has(id));
 const update=(query:WorkQuery)=>{setDraft(query);setFrom(localWorkTime(query.due_from,query.timezone));setBefore(localWorkTime(query.due_before,query.timezone));};
 const resolve=()=>{if(unavailable.length)throw new Error("责任人条件已不可用，请明确移除后再应用或更新。");return queryFromForm(draft,from,before);};
 async function send(input:ViewCommand){
  let command:ViewCommand;try{command=retainViewCommand(input);}catch(cause){setError((cause as Error).message);return;}
  if(command.busy)return;viewCommandBusy(command,true);setError("");setNotice("");
  try{
   const receipt=await workViewsRequest(command.path,{...session.identity,identity_version:command.epoch},{method:command.method,body:command.body});verifyViewReceipt(command,receipt);completeViewCommand(command);
   if(!active.current||currentScope.current!==scope)return;
   setNotice("原操作已核验。以下通过独立读取显示当前设置，历史回执不会覆盖新版本。");session.reload();if(command.action==="priority")onChanged();
  }catch(cause){
   if(cause instanceof WorkViewsError&&[400,409,413,422].includes(cause.status))completeViewCommand(command);
   if(!active.current||currentScope.current!==scope)return;
   if(cause instanceof WorkViewsError&&([401,403,404].includes(cause.status)||cause.code==="identity_changed"))onDenied(cause,command.action==="priority"?command.target:undefined);
   else {setError(cause instanceof WorkViewsError&&cause.code==="duplicate_name"?"已有同名视图，请明确使用其他名称。":cause instanceof WorkViewsError&&cause.code==="version_conflict"?"当前版本已被其他页面修改；旧请求未覆盖，已重新读取设置，请核对后明确提交。":`${(cause as Error).message}${pendingViews(scope).includes(command)?"；原请求结果待核对，请按原键核对。":""}`);if(cause instanceof WorkViewsError&&cause.code==="version_conflict")session.reload();}
  }finally{viewCommandBusy(command,false);}
 }
 function mutate(action:"create"|"edit"|"delete"|"default"|"reset",mode?:"name"|"query"){
  try{
   if(["create","edit"].includes(action)&&mode!=="query"&&(!name.trim()||name!==name.trim()||name.length>100))throw new Error("视图名称须为1～100字且首尾无空格。");
   const extra=action==="create"?{name,query:resolve()}:action==="edit"?{id:viewId,...(mode==="query"?{query:resolve()}:{name})}:action==="delete"?{id:viewId}:action==="default"?{view_id:viewId||null}:{};
   void send(settingsCommand(scope,settings,action,crypto.randomUUID(),extra));
  }catch(cause){setError((cause as Error).message);}
 }
 return <section className="wv-controls" aria-label="个人筛选与保存视图">
  <header><h3>个人查询与排序</h3><p>服务器对全部有权事项建立查询快照；无期限固定在最后。个人标记不改变任务调度或团队承诺。</p></header>
  {pending.length>0&&<div className="wc-pending" aria-label="个人设置原请求"><strong>个人设置有 {pending.length} 个原请求待核对</strong>{pending.map(c=><div key={`${c.action}:${c.target}`}><span>{c.action==="priority"?"个人优先级":"个人视图设置"} · {c.busy?"提交中":"结果待核对"}</span><button type="button" className="ent-button" disabled={c.busy} onClick={()=>void send(c)}>按原键核对个人设置</button></div>)}</div>}
  {error&&<p role="alert" className="ent-error">{error}</p>}{notice&&<p role="status">{notice}</p>}
  <div className="wv-saved"><label>已保存个人视图<select value={selected?viewId:""} onChange={e=>{const id=e.target.value;setViewId(id);const v=settings.views.find(v=>v.id===id);setName(v?.name??"");update(v?.query??settings.default_query);}}><option value="">{settings.default_view_id?"当前默认查询":"系统默认查询"}</option>{settings.views.map(v=><option key={v.id} value={v.id}>{v.name}{settings.default_view_id===v.id?"（默认）":""}{v.needs_adjustment?"（条件需调整）":""}</option>)}</select></label>
   <button className="ent-button" type="button" disabled={!!selected?.needs_adjustment} onClick={()=>{if(viewId&&!selected){setViewId("");setError("原选视图已不存在，请重新明确选择后应用。");return;}setError("");onApply(viewId?{view_id:viewId}:{query:settings.default_query});}}>应用所选视图</button>
   <button className="ent-button" type="button" disabled={settingsBusy||!!selected?.needs_adjustment} onClick={()=>mutate("default")}>设为默认</button>
   <button className="ent-button" type="button" disabled={settingsBusy} onClick={()=>mutate("reset")}>恢复系统默认</button>
   <button className="ent-button" type="button" disabled={busy} onClick={session.reload}>刷新个人设置</button>
  </div>
  {selected?.needs_adjustment&&<p role="alert">此视图条件已失效。请明确调整责任人或期限，再点击“更新所选视图条件”；不会静默扩大查询。</p>}
  <form onSubmit={event=>{event.preventDefault();try{const query=resolve();setError("");onApply({query});}catch(cause){setError((cause as Error).message);}}}>
   <div className="wv-grid"><label>事项阶段<select value={draft.state} onChange={e=>setDraft({...draft,state:e.target.value as WorkQuery["state"]})}><option value="open">当前待处理</option><option value="closed">历史阶段</option><option value="all">全部可读阶段</option></select></label>
    <label>期限筛选依据<select value={draft.due_field} onChange={e=>setDraft({...draft,due_field:e.target.value as WorkQuery["due_field"]})}><option value="station_due">本站 SLA 截止</option><option value="source_due">原业务截止</option></select></label>
    <label>排序依据<select value={draft.sort} onChange={e=>setDraft({...draft,sort:e.target.value as WorkQuery["sort"]})}>{options.sorts.map(s=><option key={s} value={s}>{sorts[s]}</option>)}</select></label>
    <label>无期限处理<select value={draft.undated} onChange={e=>setDraft({...draft,undated:e.target.value as WorkQuery["undated"]})}><option value="include">包含，无期限最后</option><option value="exclude">不含无期限</option><option value="only">仅无期限</option></select></label>
    <label>期限起点（包含）<input type="datetime-local" value={from} disabled={draft.undated==="only"} onChange={e=>setFrom(e.target.value)}/></label><label>期限终点（不包含）<input type="datetime-local" value={before} disabled={draft.undated==="only"} onChange={e=>setBefore(e.target.value)}/></label>
    <label>IANA 业务时区<input value={draft.timezone} onChange={e=>setDraft({...draft,timezone:e.target.value})}/></label>
   </div>
   {draft.undated==="only"&&(from||before)&&<p role="alert">仅无期限不能同时带期限区间。<button type="button" onClick={()=>{setFrom("");setBefore("");}}>明确清空期限区间</button></p>}
   <fieldset><legend>来源类型（不选为全部有权来源）</legend><div className="wv-checks">{options.sources.map(s=><label key={s}><input type="checkbox" checked={draft.sources.includes(s)} onChange={e=>setDraft({...draft,sources:e.target.checked?[...draft.sources,s]:draft.sources.filter(v=>v!==s)})}/>{sourceLabels[s]}</label>)}</div></fieldset>
   <fieldset><legend>原业务当前责任人（不是来源所有者或知会接收人）</legend><div className="wv-checks">{options.responsible_users.map(p=><label key={p.user_id}><input type="checkbox" checked={draft.responsible_user_ids.includes(p.user_id)} onChange={e=>setDraft({...draft,responsible_user_ids:e.target.checked?[...draft.responsible_user_ids,p.user_id]:draft.responsible_user_ids.filter(id=>id!==p.user_id)})}/>{p.name}</label>)}</div>{unavailable.length>0&&<p role="alert">已有 {unavailable.length} 个原条件责任人当前不可用。<button type="button" onClick={()=>setDraft({...draft,responsible_user_ids:draft.responsible_user_ids.filter(id=>available.has(id))})}>明确移除不可用责任人条件</button></p>}</fieldset>
   <button className="ent-button primary" type="submit">应用当前条件并重建查询</button><p className="wc-muted">默认按本站 SLA 升序；切换时区后请核对本地期限。不存在或重复的 DST 时刻会拒绝猜测。</p>
  </form>
  <div className="wv-saved"><label>视图名称<input value={name} maxLength={100} onChange={e=>setName(e.target.value)}/></label><button type="button" className="ent-button" disabled={settingsBusy} onClick={()=>mutate("create")}>将当前条件保存为新视图</button><button type="button" className="ent-button" disabled={settingsBusy||!selected} onClick={()=>mutate("edit","name")}>重命名所选视图</button><button type="button" className="ent-button" disabled={settingsBusy||!selected} onClick={()=>mutate("edit","query")}>更新所选视图条件</button><button type="button" className="ent-button" disabled={settingsBusy||!selected} onClick={()=>{if(window.confirm("仅删除这个个人查询，不删除业务资料。是否继续？"))mutate("delete");}}>删除所选视图</button></div>
  <p className="wc-muted">默认设置用于重新进入；选择“应用”立即查看。个人设置版本 {settings.version}，当前身份代际 {settings.identity_version}。</p>
  {priorityItem&&<WorkPersonalPriority key={priorityItem.id} item={priorityItem} busy={pending.some(c=>c.action==="priority"&&c.target===priorityItem.id)} onSave={priority=>void send(priorityCommand(scope,settings.identity_version,priorityItem.id,priorityItem.personal_priority_version,priority,crypto.randomUUID()))}/>}
 </section>;
}
export function WorkPersonalPriority({item,busy,onSave}:{item:QueryItem;busy:boolean;onSave:(value:PersonalPriority)=>void}){
 const [value,setValue]=useState(item.personal_priority);useEffect(()=>setValue(item.personal_priority),[item.id,item.personal_priority_version]);
 return <div className="wv-priority"><h3>当前阶段个人优先级</h3><p>{item.title} · 仅个人标记，阶段关闭后不会自动继承到新阶段。</p><label>个人标记<select value={value} disabled={busy||item.state!=="open"} onChange={e=>setValue(e.target.value as PersonalPriority)}>{Object.entries(priorities).map(([id,name])=><option key={id} value={id}>{name}</option>)}</select></label><button className="ent-button" type="button" disabled={busy||item.state!=="open"} onClick={()=>onSave(value)}>保存个人标记</button></div>;
}
export function WorkQueryColumns({items,names}:{items:QueryItem[];names:Map<string,string>}){return <div className="wv-columns" aria-label="当前页真实责任与期限">{items.map(item=><div key={item.id}><strong>{item.title}</strong><span>原责任：{item.responsible_user_ids.map(id=>names.get(id)??"当前有权责任人").join("、")||"无当前责任人"}</span><span>原业务截止：{deadlineLabel(item.source_due_at,item.source_timezone)}</span><span>本站 SLA：{deadlineLabel(item.station_due_at,item.station_timezone)}</span><span>个人优先级：{priorities[item.personal_priority]}</span></div>)}</div>;}
