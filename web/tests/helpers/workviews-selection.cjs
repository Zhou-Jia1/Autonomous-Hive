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
  queryNumber++;if(body.view_id&&!liveSettings.views.some(v=>v.id===body.view_id))return response({detail:{code:'not_found',message:'个人视图不存在。'}},404);if(queryFailure){const fail=queryFailure;queryFailure=null;return response({detail:{code:fail===403?'access_denied':'query_invalidated',message:'current denied'}},fail);}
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
 render();await settle();assert.equal(rows().length,2);automaticSettings=true;
 const removed=liveSettings.views[0].id;field('已保存个人视图').props.onChange({target:{value:removed}});render();
 field('视图名称','input').props.onChange({target:{value:'尚未保存的草稿'}});field('排序依据').props.onChange({target:{value:'personal_priority'}});render();await click('刷新个人设置');assert.equal(field('已保存个人视图').props.value,removed);assert.equal(field('视图名称','input').props.value,'尚未保存的草稿');assert.equal(field('排序依据').props.value,'personal_priority');
 await click('删除所选视图');assert.equal(liveSettings.views.length,0);
 const afterDelete={selected_state:field('已保存个人视图').props.value,server_views:liveSettings.views.map(v=>v.id)};
 await click('应用所选视图');
 const stale=requests.filter(r=>r.route==='/work-item-queries'&&r.body?.view_id===removed);
 const afterApply={stale_id_posts:stale.length,controls_present:all().some(n=>n.type==='section'&&n.props['aria-label']==='个人筛选与保存视图'),body_count:rows().length};
 const evidence={mechanism:'Actual formal Entry/Controls/Center delete→GET settings→apply; minimal hooks/deterministic HTTP, not browser',paid_calls:0,afterDelete,afterApply,modules:[...cache.keys()].map(file=>({file,sha256:createHash('sha256').update(fs.readFileSync(file)).digest('hex')}))};
 fs.writeFileSync(output,JSON.stringify(evidence,null,2),{flag:'wx'});
 assert.equal(afterDelete.selected_state,'','Deleted selection retained invalid internal ID although native select displays empty');assert.equal(stale.length,0,'Known deleted view ID was posted');assert.equal(afterApply.controls_present,true,'Known deleted view hid adjustment controls');
 // Another page may remove a currently selected ID after local selection. A genuine
 // query 404 must clear old source bytes but retain an adjustment/settings path.
 liveSettings.views.push({...structuredClone(fixture.settings.views[0]),id:'remote-view',name:'Other page view'});liveSettings.version++;await click('刷新个人设置');
 field('已保存个人视图').props.onChange({target:{value:'remote-view'}});render();liveSettings.views=[];liveSettings.version++;
 await click('应用所选视图');assert.equal(rows().length,0,'Actual missing-view 404 must hide old sources');assert.ok(all().some(n=>n.type==='section'&&n.props['aria-label']==='个人筛选与保存视图'),'Missing view is not an identity-wide loss');assert.equal(field('已保存个人视图').props.value,'');
 await click('应用所选视图');assert.equal(rows().length,2,'Explicit current default selection must recover');
 evidence.deleted_known_id_never_posted=true;evidence.actual_remote_404_keeps_adjustment_controls=true;evidence.explicit_apply_recovers=true;fs.writeFileSync(output,JSON.stringify(evidence,null,2));console.log('PASS saved-view selection deletion and remote404 adjustment '+output);
})().catch(error=>{console.error(error);process.exitCode=1;});
