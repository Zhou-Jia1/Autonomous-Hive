// Actual production entry, controls and query component. Minimal hooks/network scheduler;
// no browser, Python, provider or live service. Every source module is transpiled as loaded.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const {createRequire}=require('node:module'),{webcrypto,createHash}=require('node:crypto');
const {values}=require('node:util').parseArgs({options:{source:{type:'string'},output:{type:'string'},typescript:{type:'string'}}});
const root=path.resolve(values.source),output=path.resolve(values.output);assert.ok(!fs.existsSync(output));
const localRequire=createRequire(path.join(root,'web/package.json')),ts=require(values.typescript||localRequire.resolve('typescript'));
const fixture=JSON.parse(fs.readFileSync(path.join(root,'web/tests/fixtures/work-views-v1/sqlite.json'),'utf8'));
const slots=new Map(),cache=new Map(),requests=[];let current,position,dirty=false,effects=[],visited,tree;
const same=(a,b)=>a&&b&&a.length===b.length&&a.every((v,i)=>Object.is(v,b[i]));
const marker=name=>Object.assign(()=>null,{displayName:name,marker:true});
const react={Fragment:Symbol('Fragment'),createElement(type,props,...children){return {type,props:{...props,...(children.length?{children}:{} )}};},
 useState(initial){const state=current,at=position++;if(!state[at])state[at]={value:typeof initial==='function'?initial():initial};return [state[at].value,value=>{const next=typeof value==='function'?value(state[at].value):value;if(!Object.is(next,state[at].value)){state[at].value=next;dirty=true;}}];},
 useRef(initial){const at=position++;if(!current[at])current[at]={current:initial};return current[at];},
 useEffect(fn,deps){const state=current,at=position++;if(!state[at]||!same(state[at].deps,deps)){const previous=state[at];state[at]={deps};effects.push(()=>{previous?.cleanup?.();state[at].cleanup=fn();});}},
};
class RequestError extends Error{constructor(message,status){super(message);this.status=status;}}
let props={owner:'tenant:user-a',identity:{tenant_id:'tenant',user_id:'user-a'},revision:0,members:[],onOpenRecord:()=>{},renderProcess:()=>null};
let currentEpoch=0,queryNumber=0,pageDeferred,queryDeferred,settingDeferred,priorityDeferred,noticeDeferred,pageFailure,queryFailure,denyA=false;
let automaticSettings=false,loseNextSetting=false,conflictNextSetting=false,liveSettings=structuredClone(fixture.settings),settingCounter=0;const receipts=new Map();
const deferred=()=>{let resolve;return {promise:new Promise(done=>{resolve=done;}),resolve:v=>resolve(v)};};
const item=(id,title)=>({...structuredClone(fixture.query_result.items[0]),id,title,source_id:'process-'+id,record_id:'record-'+id,action_endpoint:'/api/enterprise/processes/process-'+id+'/actions',href:'/legacy/enterprise.html?record=record-'+id});
const a=item('a','A current body'),b=item('b','B current body');
const page=(items,query=fixture.settings.default_query,cursor=null)=>({...structuredClone(fixture.query_result),session_id:'query-'+queryNumber,items,query,next_cursor:cursor,has_more:!!cursor,identity_version:currentEpoch});
const response=(value,status=200)=>new Response(JSON.stringify(value),{status});
async function fetcher(url,options={}){
 const route=String(url).replace('/api/enterprise',''),headers=new Headers(options.headers),body=options.body?JSON.parse(options.body):null;
 requests.push({route,method:options.method??'GET',body,signal:options.signal,identity:[headers.get('X-Work-Tenant-Id'),headers.get('X-Work-User-Id'),headers.get('X-Work-Identity-Version')]});
 if(headers.has('X-Work-Identity-Version')&&Number(headers.get('X-Work-Identity-Version'))!==currentEpoch)return response({detail:{code:'identity_changed',message:'current epoch changed'}},409);
 if(route==='/work-views'&&!options.method)return response({...liveSettings,identity_version:currentEpoch});
 if(route==='/work-view-options')return response({...fixture.options,identity_version:currentEpoch});
 if(route==='/work-item-queries'){
  queryNumber++;if(queryFailure){const fail=queryFailure;queryFailure=null;return response({detail:{code:fail===403?'access_denied':'query_invalidated',message:'current denied'}},fail);}
  if(queryDeferred){const hold=queryDeferred;queryDeferred=null;return hold.promise;}
  return response(page([a,b],body.query??(body.view_id?liveSettings.views.find(v=>v.id===body.view_id)?.query:null)??liveSettings.default_query,'cursor-1'));
 }
 if(route.startsWith('/work-item-queries/')){
  if(pageFailure){const fail=pageFailure;pageFailure=null;return response({detail:{code:'query_invalidated',message:'source changed'}},fail);}
  if(pageDeferred){const hold=pageDeferred;pageDeferred=null;return hold.promise;}
  return response(page([item('c','C later page')]));
 }
 if(automaticSettings&&route.startsWith('/work-views')&&options.method){
  if(receipts.has(body.idempotency_key))return response(receipts.get(body.idempotency_key));
  if(conflictNextSetting){conflictNextSetting=false;liveSettings.version++;return response({detail:{code:'version_conflict',message:'concurrent update'}},409);}
  assert.equal(body.version,liveSettings.version,'Component reused stale settings CAS');let action,target=null;
  if(route==='/work-views'){action='create';target='created-'+(++settingCounter);liveSettings.views.push({id:target,name:body.name,query:body.query,responsible_identity_versions:{},needs_adjustment:false});}
  else if(route==='/work-views/default'){action='default';target=body.view_id;liveSettings.default_view_id=target;}
  else if(route==='/work-views/reset'){action='reset';liveSettings.default_view_id=null;}
  else{target=route.split('/').at(-1);const view=liveSettings.views.find(v=>v.id===target);assert.ok(view);if(options.method==='DELETE'){action='delete';liveSettings.views=liveSettings.views.filter(v=>v.id!==target);if(liveSettings.default_view_id===target)liveSettings.default_view_id=null;}else{action='edit';if(body.name!==undefined)view.name=body.name;if(body.query!==undefined)view.query=body.query;}}
  liveSettings.version++;liveSettings.default_query=liveSettings.views.find(v=>v.id===liveSettings.default_view_id)?.query??fixture.settings.default_query;
  const receipt={views:liveSettings.views.map(({needs_adjustment,...v})=>structuredClone(v)),default_view_id:liveSettings.default_view_id,version:liveSettings.version,view_id:target,action,idempotency_key:body.idempotency_key,identity_version:currentEpoch};receipts.set(body.idempotency_key,receipt);
  if(loseNextSetting){loseNextSetting=false;throw new TypeError('Simulated lost reply after server commit');}return response(receipt);
 }
 if(route==='/work-views'&&options.method==='POST'){
  assert.ok(settingDeferred,'setting response must be explicitly scheduled');const hold=settingDeferred;settingDeferred=null;return hold.promise;
 }
 if(route==='/work-items/a/personal-priority'){assert.ok(priorityDeferred);const hold=priorityDeferred;priorityDeferred=null;return hold.promise;}
 if(route.startsWith('/work-notifications?')){const notice=structuredClone(JSON.parse(fs.readFileSync(path.join(root,'web/tests/fixtures/work-center-sqlite-v2.json'),'utf8')).notifications.items[0]);return response({items:[{...notice,id:'notice-a',item_id:'a',item:a}],next_cursor:null,has_more:false,count_is_total:false});}
 if(route==='/work-notifications/notice-a/read'){assert.ok(noticeDeferred);const hold=noticeDeferred;noticeDeferred=null;return hold.promise;}
 if(route==='/work-items/a')return denyA?response({detail:'A denied'},403):response(a);if(route==='/work-items/b')return response(b);
 throw new Error('Unexpected network route '+route);
}
const api={RequestError,enterprise:async(route,options)=>{const res=await fetcher('/api/enterprise'+route,options);const value=await res.json();if(!res.ok)throw new RequestError('denied',res.status);return value;}};
function load(file){const absolute=path.join(root,'web/src/enterprise',file);if(cache.has(absolute))return cache.get(absolute).exports;const module={exports:{}};cache.set(absolute,module);
 const code=ts.transpileModule(fs.readFileSync(absolute,'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.React}}).outputText;
 const require=name=>{if(name==='react')return react;if(name==='./api')return api;if(name==='lucide-react')return Object.fromEntries(['Bell','CheckCheck','RefreshCw'].map(n=>[n,marker(n)]));if(name==='./WorkCenterViews')return Object.fromEntries(['WorkCenterRows','WorkCenterDetail','WorkCenterNotificationRows'].map(n=>[n,marker(n)]));if(name==='./WorkCenterSchedule')return {WorkCenterSchedule:marker('WorkCenterSchedule')};if(name.endsWith('.css'))return {};if(name.startsWith('./')){const relative=name.slice(2);return load(fs.existsSync(path.join(root,'web/src/enterprise',relative+'.ts'))?relative+'.ts':relative+'.tsx');}throw new Error('Unexpected import '+name);};
 vm.runInNewContext(code,{require,exports:module.exports,module,React:react,fetch:fetcher,Headers,Response,AbortController,URL,URLSearchParams,Intl,Date,Map,Set,Object,Number,Promise,console,crypto:webcrypto,window:{confirm:()=>true,open:()=>{}}},{filename:absolute});return module.exports;
}
const {WorkViewsEntry}=load('WorkViewsEntry.tsx');
function visit(node,at){if(Array.isArray(node))return node.map((v,i)=>visit(v,at+':'+i));if(!node||typeof node!=='object')return node;
 if(typeof node.type==='function'&&!node.type.marker){const id=at+':'+node.type.name+':'+(node.props.key??'');visited.add(id);if(!slots.has(id))slots.set(id,[]);current=slots.get(id);position=0;return visit(node.type(node.props),id);}
 return {...node,props:{...node.props,children:visit(node.props.children??[],at+':children')}};
}
function render(){dirty=false;effects=[];visited=new Set();tree=visit(react.createElement(WorkViewsEntry,{...props,key:props.owner}),'root');for(const [id,state]of slots)if(!visited.has(id)){for(const slot of state)slot?.cleanup?.();slots.delete(id);}for(const effect of effects)effect();return tree;}
function all(node,result=[]){if(arguments.length===0)node=tree;if(Array.isArray(node)){node.forEach(n=>all(n,result));return result;}if(node&&typeof node==='object'){result.push(node);all(node.props?.children??[],result);}return result;}
const text=node=>Array.isArray(node)?node.map(text).join(''):node&&typeof node==='object'?text(node.props.children??[]):String(node??'');
function button(label){const found=all().find(n=>n.type==='button'&&text(n)===label);assert.ok(found,'Missing button '+label);return found;}
function field(label,type='select'){const parent=all().find(n=>n.type==='label'&&text(n).startsWith(label));assert.ok(parent,'Missing label '+label);return all(parent,[]).find(n=>n.type===type);}
function rows(){return all().find(n=>n.type?.displayName==='WorkCenterRows')?.props.items??[];}
async function settle(){for(let i=0;i<40;i++){await new Promise(setImmediate);if(dirty)render();}if(dirty)render();}
async function click(label){button(label).props.onClick();if(dirty)render();await settle();}
(async()=>{
 render();await settle();assert.equal(rows().length,2,JSON.stringify({text:text(tree),requests:requests.map(r=>r.route)}));assert.equal(requests.some(r=>r.route.startsWith('/work-items?')),false,'Production entry silently used old list');
 const initial=requests.find(r=>r.route==='/work-item-queries');assert.deepEqual(initial.identity,['tenant','user-a','0']);assert.equal(initial.body.limit,30);assert.equal(JSON.stringify(rows()[0].responsible_user_ids),JSON.stringify(a.responsible_user_ids));
 pageDeferred=deferred();const oldPage=pageDeferred;await click('继续加载可读记录');const oldPageRequest=requests.at(-1);assert.ok(!oldPageRequest.signal.aborted);
 field('排序依据').props.onChange({target:{value:'source_due'}});render();const form=all().find(n=>n.type==='form');form.props.onSubmit({preventDefault(){}});render();await settle();assert.equal(oldPageRequest.signal.aborted,true,'Condition change must cancel old page');
 oldPage.resolve(response(page([item('old-page','MUST-NOT-RETURN')])));await settle();assert.ok(!rows().some(i=>i.id==='old-page'));assert.equal(requests.filter(r=>r.route==='/work-item-queries').at(-1).body.query.sort,'source_due');
 pageFailure=409;await click('继续加载可读记录');assert.equal(rows().length,0);assert.ok(text(tree).includes('查询快照已变化或过期'));assert.ok(!all().some(n=>n.type==='button'&&text(n)==='继续加载可读记录'));
 await click('按当前条件重建查询');assert.equal(rows().length,2);
 // New priority commands obey the same target fence as the original notification command.
 all().find(n=>n.type?.displayName==='WorkCenterRows').props.onSelect('a');render();await settle();
 field('个人标记').props.onChange({target:{value:'urgent'}});render();priorityDeferred=deferred();const oldPriority=priorityDeferred;await click('保存个人标记');
 all().find(n=>n.type?.displayName==='WorkCenterRows').props.onSelect('b');render();await settle();queryDeferred=deferred();const afterPriority=queryDeferred;await click('重新核验');const priorityList=requests.filter(r=>r.route==='/work-item-queries').at(-1);
 denyA=true;oldPriority.resolve(response({detail:{code:'access_denied',message:'A revoked'}},403));await settle();const prioritySurvived=!priorityList.signal.aborted;assert.equal(priorityList.signal.aborted,false,'Old A priority denial aborted newer B query');assert.ok(text(tree).includes('正在核验'));
 afterPriority.resolve(response(page([a,item('b','Fresh B after priority denial')])));await settle();assert.equal(JSON.stringify(rows().map(i=>i.id)),'["b"]');assert.ok(rows()[0].title.includes('Fresh B'));
 denyA=false;await click('重新核验');assert.equal(rows().length,2,'Current authorized full GET must restore A after denial');
 // Actual original notification command under production Entry/session, not legacy fallback.
 await click('站内通知');const notifications=all().find(n=>n.type?.displayName==='WorkCenterNotificationRows');notifications.props.onSelect('a');render();await settle();noticeDeferred=deferred();const oldNotice=noticeDeferred;notifications.props.onRead(notifications.props.items[0]);render();await settle();
 await click('我的事项');all().find(n=>n.type?.displayName==='WorkCenterRows').props.onSelect('b');render();await settle();queryDeferred=deferred();const afterNotice=queryDeferred;await click('重新核验');const noticeList=requests.filter(r=>r.route==='/work-item-queries').at(-1);
 denyA=true;oldNotice.resolve(response({detail:'A source revoked'},403));await settle();const noticeSurvived=!noticeList.signal.aborted;assert.equal(noticeList.signal.aborted,false,'Old notification A denial cancelled new B query');assert.ok(text(tree).includes('正在核验'));
 afterNotice.resolve(response(page([a,item('b','Fresh B after notification denial')])));await settle();assert.equal(JSON.stringify(rows().map(i=>i.id)),'["b"]');denyA=false;await click('重新核验');assert.equal(rows().length,2);
 // Unknown personal mutation survives unmount under the original namespace/body/key.
 field('视图名称','input').props.onChange({target:{value:'原用户视图'}});render();settingDeferred=deferred();const oldSetting=settingDeferred;await click('将当前条件保存为新视图');const original=requests.filter(r=>r.route==='/work-views'&&r.method==='POST').at(-1);assert.equal(original.identity[1],'user-a');assert.ok(original.body.idempotency_key);
 props={...props,owner:'tenant:user-b',identity:{tenant_id:'tenant',user_id:'user-b'}};render();await settle();assert.equal(rows().length,2);
 oldSetting.resolve(response({detail:{code:'access_denied',message:'old A denied'}},403));await settle();assert.equal(rows().length,2,'Old settings 403 cleared new owner body');assert.ok(!text(tree).includes('原用户视图'));
 const commandModule=load('work-views-commands.ts');assert.equal(commandModule.pendingViews(JSON.stringify(['tenant:user-a',0])).find(c=>c.action==='create').body,JSON.stringify(original.body));assert.equal(commandModule.pendingViews(JSON.stringify(['tenant:user-b',0])).length,0);
 // Current identity denial hides full query and settings, then a newer epoch bootstraps afresh.
 queryFailure=403;await click('重新核验');assert.equal(rows().length,0);assert.ok(!text(tree).includes('B current body'));assert.ok(!text(tree).includes('HTTP实际保存'));
 currentEpoch=2;await click('重新验证身份');assert.equal(rows().length,2);assert.deepEqual(requests.filter(r=>r.route==='/work-item-queries').at(-1).identity,['tenant','user-b','2']);
 // Exercise every actual control with current settings rereads. A lost response replays
 // the same serialized body/key; its historical receipt must not replace newer settings.
 automaticSettings=true;loseNextSetting=true;field('视图名称','input').props.onChange({target:{value:'本周急办'}});render();await click('将当前条件保存为新视图');
 const lost=requests.filter(r=>r.route==='/work-views'&&r.method==='POST').at(-1);assert.equal(commandModule.pendingViews(JSON.stringify(['tenant:user-b',2])).length,1);assert.equal(liveSettings.views.filter(v=>v.name==='本周急办').length,1);
 liveSettings.version++;liveSettings.views[0].name='另外页面新名称';await click('按原键核对个人设置');
 const replay=requests.filter(r=>r.route==='/work-views'&&r.method==='POST').at(-1);assert.equal(JSON.stringify(replay.body),JSON.stringify(lost.body));assert.equal(commandModule.pendingViews(JSON.stringify(['tenant:user-b',2])).length,0);assert.ok(text(tree).includes('另外页面新名称'));assert.ok(text(tree).includes('个人设置版本 '+liveSettings.version));
 field('已保存个人视图').props.onChange({target:{value:'created-1'}});render();field('视图名称','input').props.onChange({target:{value:'明确改名'}});render();await click('重命名所选视图');assert.equal(liveSettings.views.find(v=>v.id==='created-1').name,'明确改名');
 field('排序依据').props.onChange({target:{value:'personal_priority'}});render();await click('更新所选视图条件');assert.equal(liveSettings.views.find(v=>v.id==='created-1').query.sort,'personal_priority');
 await click('设为默认');assert.equal(liveSettings.default_view_id,'created-1');await click('应用所选视图');assert.equal(requests.filter(r=>r.route==='/work-item-queries').at(-1).body.view_id,'created-1');
 await click('恢复系统默认');assert.equal(liveSettings.default_view_id,null);assert.ok(liveSettings.views.some(v=>v.id==='created-1'));await click('删除所选视图');assert.ok(!liveSettings.views.some(v=>v.id==='created-1'));await click('应用所选视图');
 conflictNextSetting=true;field('视图名称','input').props.onChange({target:{value:'冲突不覆盖'}});render();await click('将当前条件保存为新视图');assert.ok(!liveSettings.views.some(v=>v.name==='冲突不覆盖'));assert.equal(commandModule.pendingViews(JSON.stringify(['tenant:user-b',2])).length,0);assert.ok(text(tree).includes('当前版本已被其他页面修改'));assert.ok(text(tree).includes('个人设置版本 '+liveSettings.version));
 // Same owner, new server epoch. This is not an ordinary CAS/query conflict.
 loseNextSetting=true;field('视图名称','input').props.onChange({target:{value:'旧代际未知原请求'}});render();await click('将当前条件保存为新视图');const oldEpochCommand=commandModule.pendingViews(JSON.stringify(['tenant:user-b',2]))[0];assert.ok(oldEpochCommand);
 currentEpoch=4;await click('重新核验');assert.equal(rows().length,0);assert.ok(!text(tree).includes('另外页面新名称'));assert.ok(!text(tree).includes('个人设置版本'));assert.ok(!text(tree).includes('B current body'));
 await click('重新验证身份');assert.equal(rows().length,2);assert.equal(commandModule.pendingViews(JSON.stringify(['tenant:user-b',2]))[0].body,oldEpochCommand.body);assert.equal(commandModule.pendingViews(JSON.stringify(['tenant:user-b',4])).length,0);assert.ok(!text(tree).includes('原请求待核对'));
 const beforeIdentityReject=liveSettings.version;currentEpoch=6;await click('恢复系统默认');assert.equal(rows().length,0);assert.ok(!text(tree).includes('个人设置版本'));assert.equal(liveSettings.version,beforeIdentityReject,'identity_changed must not change settings');await click('重新验证身份');assert.equal(rows().length,2);assert.deepEqual(requests.filter(r=>r.route==='/work-item-queries').at(-1).identity,['tenant','user-b','6']);
 const evidence={mechanism:'Actual WorkViewsEntry→WorkCenter→WorkViewsControls render/effects, production session injection and minimal hooks; no browser or live backend',paid_calls:0,old_page_aborted:oldPageRequest.signal.aborted,stale_page_hidden:!rows().some(i=>i.id==='old-page'),new_owner_survived_old_403:true,current_denied_cleared:true,old_unknown_body_preserved:true,production_no_legacy_list:true,old_priority_403_keeps_new_query:prioritySurvived,old_notification_403_keeps_new_query:noticeSurvived,all_saved_view_controls_executed:true,unknown_same_body_key_replay:true,current_settings_not_replaced_by_historical_receipt:true,cas_conflict_no_overwrite:true,same_owner_identity_409_clears_body_settings:true,identity_epoch_pending_partition:true,requests:requests.map(({signal,...r})=>r),modules:[...cache.keys()].map(file=>({file,sha256:createHash('sha256').update(fs.readFileSync(file)).digest('hex')}))};
 fs.writeFileSync(output,JSON.stringify(evidence,null,2),{flag:'wx'});console.log('PASS actual production component sequence '+output);
})().catch(error=>{console.error(error);process.exitCode=1;});
