// Production Entry/component regression with a deterministic network scheduler.
// It exercises real revision updates; not a browser or live service test.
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
let queryNumber=0,invalidated=false,denied=false,failCode='query_invalidated',visibleCount=215,validationDeferred;const sessions=new Map();
const template=fixture.query_result.items[0],items=Array.from({length:215},(_,i)=>{const id='row-'+String(i).padStart(3,'0');return {...structuredClone(template),id,title:'Actual current row '+i,source_id:'process-'+id,record_id:'record-'+id,action_endpoint:'/api/enterprise/processes/process-'+id+'/actions',href:'/legacy/enterprise.html?record=record-'+id};});
const response=(value,status=200)=>new Response(JSON.stringify(value),{status});
function page(id,offset){const query=sessions.get(id),next=offset+30;return {...structuredClone(fixture.query_result),session_id:id,query,items:items.slice(offset,Math.min(next,visibleCount)),next_cursor:next<visibleCount?'cursor-'+next:null,has_more:next<visibleCount};}
let hiddenIndex=null,emptyPrefix=false,repeatCursor=false,heldPage=null;
const noticeTemplate=JSON.parse(fs.readFileSync(path.join(root,'web/tests/fixtures/work-center-sqlite-v2.json'),'utf8')).notifications.items[0];
const notices=items.map((item,i)=>({...structuredClone(noticeTemplate),id:'notice-'+String(i).padStart(3,'0'),item_id:item.id,item}));
async function fetcher(url,options={}){
 const route=String(url).replace('/api/enterprise',''),headers=new Headers(options.headers),body=options.body?JSON.parse(options.body):null;
 requests.push({route,method:options.method??'GET',body,signal:options.signal,identity:[headers.get('X-Work-Tenant-Id'),headers.get('X-Work-User-Id'),headers.get('X-Work-Identity-Version')]});
 if(route==='/work-views')return response(fixture.settings);if(route==='/work-view-options')return response(fixture.options);
 if(route==='/work-item-queries'){const id='query-'+(++queryNumber);sessions.set(id,body.query??fixture.settings.default_query);return response(page(id,0));}
 if(route.startsWith('/work-notifications?')){
  if(denied)return response({detail:'Notification current ACL denied'},403);
  const params=new URL(route,'https://test.invalid').searchParams,after=params.get('after_id'),offset=after?Number(after.slice('notice-cursor-'.length)):0;
  if(heldPage&&offset===30){const hold=heldPage;heldPage=null;return hold.promise;}
  if(repeatCursor)return response({items:[],next_cursor:'notice-cursor-30',has_more:true,count_is_total:false});
  const rows=emptyPrefix&&offset===0?[]:notices.slice(offset,offset+30).filter(n=>n.item_id!==items[hiddenIndex]?.id);
  return response({items:rows,next_cursor:offset+30<notices.length?'notice-cursor-'+(offset+30):null,has_more:offset+30<notices.length,count_is_total:false});
 }
 if(route.startsWith('/work-items/')){const item=items.find(i=>i.id===route.split('/')[2]);assert.ok(item);return item.id===items[hiddenIndex]?.id?response({detail:'Source ACL revoked'},403):response(item);}
 throw new Error('Unexpected network route '+route);
}
const api={RequestError,enterprise:async(route,options)=>{const res=await fetcher('/api/enterprise'+route,options),value=await res.json();if(!res.ok)throw new RequestError('denied',res.status);return value;}};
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
function rows(){return all().find(n=>n.type?.displayName==='WorkCenterRows')?.props.items??[];}
async function settle(){for(let i=0;i<45;i++){await new Promise(setImmediate);if(dirty)render();}if(dirty)render();}
async function click(label){button(label).props.onClick();if(dirty)render();await settle();}
const evidence={mechanism:'Actual formal WorkViewsEntry→WorkCenter/Controls + real model/commands; minimal hooks and deterministic HTTP scheduler; actual revision prop updates; not browser',paid_calls:0,observations:[]};
(async()=>{
 const notificationRows=()=>all().find(n=>n.type?.displayName==='WorkCenterNotificationRows')?.props.items??[];
 render();await settle();await click('站内通知');assert.equal(notificationRows().length,30);await click('继续加载可读记录');assert.equal(notificationRows().length,60);
 const posts=queryNumber;props={...props,revision:1};render();await settle();const observation={before_loaded:60,after_loaded:notificationRows().length,query_posts:queryNumber};
 const evidence={mechanism:'Actual formal Entry and notification component path; real revision props, deterministic current-ACL keyset pages; not browser/live service',paid_calls:0,observation,modules:[...cache.keys()].map(file=>({file,sha256:createHash('sha256').update(fs.readFileSync(file)).digest('hex')}))};
 fs.writeFileSync(output,JSON.stringify(evidence,null,2),{flag:'wx'});
 assert.equal(notificationRows().length,60,'Periodic notification refresh collapsed the current loaded window');assert.equal(queryNumber,posts,'Notification refresh must not create an item query');
 // The already cached second-page source is now unreadable. Replace only with
 // freshly authorized pages, never merge the old cache to preserve its title.
 hiddenIndex=45;props={...props,revision:2};render();await settle();assert.ok(notificationRows().length>=60);assert.ok(!notificationRows().some(n=>n.item_id===items[45].id));
 // An in-flight large refresh survives a newer periodic tick in the same scope.
 let release;heldPage={promise:new Promise(done=>{release=done;})};props={...props,revision:3};render();await settle();const currentPage=requests.filter(r=>r.route.includes('after_id=notice-cursor-30')).at(-1);assert.ok(currentPage&&!currentPage.signal.aborted);const beforeTick=requests.filter(r=>r.route.startsWith('/work-notifications?')).length;props={...props,revision:4};render();await settle();assert.equal(currentPage.signal.aborted,false);assert.equal(requests.filter(r=>r.route.startsWith('/work-notifications?')).length,beforeTick);
 release(response({items:notices.slice(30,60).filter(n=>n.item_id!==items[45].id),next_cursor:'notice-cursor-60',has_more:true,count_is_total:false}));await settle();assert.ok(notificationRows().length>=60);assert.ok(!notificationRows().some(n=>n.item_id===items[45].id));
 // Empty but advancing current pages are not a hidden total/end marker.
 emptyPrefix=true;props={...props,revision:5};render();await settle();assert.ok(notificationRows().length>=60);assert.ok(notificationRows().every(n=>n.item_id!==items[45].id));
 repeatCursor=true;props={...props,revision:6};render();await settle();assert.equal(notificationRows().length,0);assert.ok(!all().some(n=>n.type==='button'&&text(n)==='继续加载可读记录'));
 repeatCursor=false;emptyPrefix=false;await click('重新核验');assert.equal(notificationRows().length,30);await click('继续加载可读记录');assert.equal(notificationRows().length,59);denied=true;props={...props,revision:7};render();await settle();assert.equal(notificationRows().length,0);assert.ok(!text(tree).includes('HTTP实际保存'));assert.ok(!text(tree).includes('Actual current row'));
 Object.assign(evidence,{periodic_preserves_loaded_window:true,second_page_acl_revocation_drops_cache:true,periodic_tick_does_not_cancel_active_refresh:true,empty_page_cursor_continues:true,repeated_cursor_fail_closed:true,current_deny_clears_settings_body:true,requests:requests.map(({signal,...r})=>r)});fs.writeFileSync(output,JSON.stringify(evidence,null,2));console.log('PASS current notification window refresh '+output);
})().catch(error=>{console.error(error);process.exitCode=1;});
