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
async function fetcher(url,options={}){
 const route=String(url).replace('/api/enterprise',''),headers=new Headers(options.headers),body=options.body?JSON.parse(options.body):null;
 requests.push({route,method:options.method??'GET',body,signal:options.signal,identity:[headers.get('X-Work-Tenant-Id'),headers.get('X-Work-User-Id'),headers.get('X-Work-Identity-Version')]});
 if(route==='/work-views')return response(fixture.settings);if(route==='/work-view-options')return response(fixture.options);
 if(route==='/work-item-queries'){const id='query-'+(++queryNumber);sessions.set(id,body.query??fixture.settings.default_query);return response(page(id,0));}
 if(route.startsWith('/work-item-queries/')){
  if(route.includes('/validate')&&validationDeferred){const hold=validationDeferred;validationDeferred=null;return hold.promise;}
  if(denied)return response({detail:{code:'access_denied',message:'current ACL lost'}},403);
  if(invalidated)return response({detail:{code:failCode,message:'source changed or expired'}},409);
  const parsed=new URL(route,'https://test.invalid'),id=parsed.pathname.split('/')[2];
  if(parsed.pathname.endsWith('/validate'))return response({session_id:id,identity_version:fixture.settings.identity_version,expires_at:fixture.query_result.expires_at,valid:true});
  const cursor=parsed.searchParams.get('cursor');assert.ok(cursor&&cursor.startsWith('cursor-'),'No client-created cursor permitted');return response(page(id,Number(cursor.slice(7))));
 }
 if(route.startsWith('/work-items/')){if(denied)return response({detail:'current item ACL lost'},403);const item=items.find(i=>i.id===route.split('/')[2]);assert.ok(item);return response(item);}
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
 render();await settle();assert.equal(rows().length,30);await click('继续加载可读记录');assert.equal(rows().length,60);
 all().find(n=>n.type?.displayName==='WorkCenterRows').props.onSelect(items[45].id);render();await settle();const initialSession=requests.filter(r=>r.route==='/work-item-queries').at(-1);const initialCursor=all().find(n=>n.type==='button'&&text(n)==='继续加载可读记录');assert.ok(initialCursor);
 const posts=queryNumber,at=requests.length;props={...props,revision:1};render();await settle();const first={loaded:rows().length,query_posts:queryNumber,selected:all().find(n=>n.type?.displayName==='WorkCenterDetail')?.props.item.id,requests:requests.slice(at).map(r=>r.route)};evidence.observations.push(first);
 // Persist the observed before/after even when the fixed commonV1 reproduces red.
 fs.writeFileSync(output,JSON.stringify({...evidence,initial_loaded:60,initial_session:initialSession.route,source_modules:[...cache.keys()].map(file=>({file,sha256:createHash('sha256').update(fs.readFileSync(file)).digest('hex')}))},null,2),{flag:'wx'});
 assert.equal(first.loaded,60,'Periodic revision collapsed loaded second page');assert.equal(queryNumber,posts,'Periodic revision silently created another query session');assert.equal(first.selected,items[45].id,'Periodic validation lost current detail');
 for(let revision=2;revision<=4;revision++){props={...props,revision};render();await settle();assert.equal(rows().length,60);assert.equal(queryNumber,posts);}
 await click('继续加载可读记录');assert.equal(rows().length,90,'Periodic validation changed the saved next cursor or advanced a page');
 // Genuine source mutation and TTL errors clear the old window/cursor, requiring explicit rebuild.
 invalidated=true;props={...props,revision:5};render();await settle();assert.equal(rows().length,0);assert.equal(queryNumber,posts);assert.ok(text(tree).includes('查询快照已变化或过期'));assert.ok(!all().some(n=>n.type==='button'&&text(n)==='继续加载可读记录'));
 invalidated=false;await click('按当前条件重建查询');assert.equal(rows().length,30);assert.equal(queryNumber,posts+1);await click('继续加载可读记录');assert.equal(rows().length,60);
 failCode='query_expired';invalidated=true;props={...props,revision:6};render();await settle();assert.equal(rows().length,0);invalidated=false;await click('按当前条件重建查询');assert.equal(rows().length,30);
 // Manual rebuild remains explicit. Valid source denial during periodic reads still clears all old bytes.
 const beforeManual=queryNumber;await click('重新核验');assert.equal(queryNumber,beforeManual+1);await click('继续加载可读记录');assert.equal(rows().length,60);denied=true;props={...props,revision:7};render();await settle();assert.equal(rows().length,0);assert.ok(!text(tree).includes('Actual current row'));assert.ok(!text(tree).includes('HTTP实际保存'));
 // Empty and single-page results have no page cursor but use the same validator.
 denied=false;visibleCount=0;await click('重新验证身份');assert.equal(rows().length,0);let singlePosts=queryNumber;const emptyAt=requests.length;props={...props,revision:8};render();await settle();assert.equal(queryNumber,singlePosts);assert.ok(requests.slice(emptyAt).some(r=>r.route.endsWith('/validate')));
 visibleCount=8;await click('重新核验');assert.equal(rows().length,8);singlePosts=queryNumber;props={...props,revision:9};render();await settle();assert.equal(rows().length,8);assert.equal(queryNumber,singlePosts);
 // A validator from a superseded query cannot deny a newer explicit rebuild.
 let resolveValidation;validationDeferred={promise:new Promise(done=>{resolveValidation=done;})};props={...props,revision:10};render();await settle();const delayed=requests.filter(r=>r.route.endsWith('/validate')).at(-1);assert.ok(delayed);await click('重新核验');assert.ok(delayed.signal.aborted);resolveValidation(response({detail:{code:'access_denied',message:'old query denied'}},403));await settle();assert.equal(rows().length,8);assert.ok(text(tree).includes('HTTP实际保存'));
 evidence.periodic_keeps_window_session_cursor=true;evidence.revision_count=10;evidence.invalidated_and_expired_clear_without_new_post=true;evidence.explicit_rebuild_allowed=true;evidence.current_denied_clears_body_settings=true;evidence.empty_single_page_same_validator=true;evidence.old_validator_cannot_clear_new_query=true;evidence.requests=requests.map(({signal,...r})=>r);evidence.modules=[...cache.keys()].map(file=>({file,sha256:createHash('sha256').update(fs.readFileSync(file)).digest('hex')}));fs.writeFileSync(output,JSON.stringify(evidence,null,2));console.log('PASS periodic revision validates current snapshot without shrinking loaded window '+output);
})().catch(error=>{console.error(error);process.exitCode=1;});
