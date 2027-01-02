// Actual WorkCenter send/read concurrency. Synthetic scheduler, not Browser/HTTP.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const {createRequire}=require('node:module'),{parseArgs}=require('node:util'),{createHash,webcrypto}=require('node:crypto');
const {values}=parseArgs({options:{source:{type:'string'},output:{type:'string'},typescript:{type:'string'}}});
assert.ok(values.source&&values.output,'--source and fresh --output are required');
const source=path.resolve(values.source),output=path.resolve(values.output),component=path.join(source,'web/src/enterprise/WorkCenter.tsx');
assert.ok(!fs.existsSync(output),'Do not overwrite prior evidence');
const sourceRequire=createRequire(path.join(source,'web/package.json'));
const tsPath=values.typescript?path.resolve(values.typescript):sourceRequire.resolve('typescript'),ts=require(tsPath);
const hash=body=>createHash('sha256').update(body).digest('hex');
const cache=new Map(),slots=[];let position=0,effects=[],tree;
const sameDeps=(a,b)=>a&&b&&a.length===b.length&&a.every((value,index)=>Object.is(value,b[index]));
const react={
 createElement(type,props,...children){return{type,props:{...props,children}};},
 useState(initial){const i=position++;if(!slots[i])slots[i]={value:typeof initial==='function'?initial():initial};return[slots[i].value,value=>{slots[i].value=typeof value==='function'?value(slots[i].value):value;}];},
 useRef(initial){const i=position++;if(!slots[i])slots[i]={current:initial};return slots[i];},
 useEffect(fn,deps){const i=position++;if(!slots[i]||!sameDeps(slots[i].deps,deps)){const prior=slots[i];slots[i]={deps};effects.push(()=>{prior?.cleanup?.();slots[i].cleanup=fn();});}},
};
class RequestError extends Error{constructor(message,status){super(message);this.status=status;}}
const fixturePath=path.join(source,'web/tests/fixtures/work-center-sqlite-v2.json');
const fixture=JSON.parse(fs.readFileSync(fixturePath,'utf8'));
const item=(id,title)=>({...structuredClone(fixture.work_items.items[0]),id,source:'process',source_id:'process-'+id,
 record_id:'record-'+id,title,href:'/legacy/enterprise.html?record=record-'+id,
 action_endpoint:'/api/enterprise/processes/process-'+id+'/actions'});
const a=item('a','Original A'),b=item('b','Original B'),freshB=item('b','Fresh B from newer list'),restoredA=item('a','Restored A from current full read');
const notice=value=>({...structuredClone(fixture.notifications.items[0]),id:'notice-'+value.id,item_id:value.id,item:value,read_at:null});
const noticeA=notice(a),noticeB=notice(b),page=items=>({items,next_cursor:null,has_more:false,count_is_total:false});
let deferList=false,sourceDeniedA=false,sourceDeniedB=false,readAttemptsA=0,listSignal,resolveList,rejectRetriedRead,holdAFullRead=false,resolveAFullRead;
let fullReadsAfterA403=0;const requests=[],aBodies=[];
const api={RequestError,enterprise(route,options={}){
 const method=options.method??'GET';
 requests.push({method,route,...(options.body?{body_sha256:hash(options.body)}:{})});
 if(method==='POST'){
  assert.ok(!options.signal,'Mutation must not share a read AbortController');
  if(route==='/work-notifications/notice-a/read'){
   aBodies.push(options.body);readAttemptsA++;
   if(readAttemptsA===1)return Promise.reject(new Error('Synthetic lost reply after simulated server commit'));
   assert.equal(options.body,aBodies[0],'Unknown A retry must retain exact original JSON/key');
   sourceDeniedA=true;return new Promise((resolve,reject)=>{rejectRetriedRead=reject;});
  }
  if(route==='/work-notifications/notice-b/read'){sourceDeniedB=true;return Promise.reject(new RequestError('Current B denied',403));}
  throw new Error('Unexpected mutation '+route);
 }
 assert.equal(method,'GET');
 if(route.startsWith('/work-items?')){
  if(deferList){listSignal=options.signal;return new Promise(resolve=>{resolveList=resolve;});}
  return Promise.resolve(page(readAttemptsA>=2?[a,freshB]:[a,b]));
 }
 if(route.startsWith('/work-notifications?'))return Promise.resolve(page([noticeA,noticeB]));
 if(route==='/work-items/a'){
  if(readAttemptsA>=2)fullReadsAfterA403++;
  if(holdAFullRead&&!sourceDeniedA)return new Promise(resolve=>{resolveAFullRead=resolve;});
  return sourceDeniedA?Promise.reject(new RequestError('A full source is currently denied',403)):Promise.resolve(readAttemptsA>=2?restoredA:a);
 }
 if(route==='/work-items/b')return sourceDeniedB?Promise.reject(new RequestError('B full source is currently denied',403)):Promise.resolve(b);
 throw new Error('Unexpected GET '+route);
}};
const marker=name=>Object.assign(()=>null,{displayName:name});
const views=Object.fromEntries(['WorkCenterDetail','WorkCenterNotificationRows','WorkCenterRows'].map(name=>[name,marker(name)]));
function load(filename){
 const full=path.join(source,'web/src/enterprise',filename);if(cache.has(full))return cache.get(full).exports;
 const module={exports:{}};cache.set(full,module);
 const code=ts.transpileModule(fs.readFileSync(full,'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.React}}).outputText;
 const customRequire=name=>{
  if(name==='react')return react;if(name==='./api')return api;
  if(name==='lucide-react')return{Bell:marker('Bell'),CheckCheck:marker('CheckCheck'),RefreshCw:marker('RefreshCw')};
  if(name==='./WorkCenterViews')return views;if(name==='./WorkCenterSchedule')return{WorkCenterSchedule:marker('WorkCenterSchedule')};
  if(name.endsWith('.css'))return{};if(name.startsWith('./'))return load(name.slice(2)+'.ts');
  throw new Error('Unexpected module '+name);
 };
 vm.runInNewContext(code,{require:customRequire,exports:module.exports,module,React:react,URL,URLSearchParams,AbortController,
  Intl,Date,Map,Set,Object,Number,Promise,console,crypto:webcrypto},{filename:full});return module.exports;
}
const{WorkCenter}=load('WorkCenter.tsx');
const commands=()=>load('work-center-commands.ts').pendingWorkCommands('tenant:owner');
function render(){position=0;effects=[];tree=WorkCenter({owner:'tenant:owner',revision:0,members:[],onOpenRecord:()=>{},renderProcess:()=>null});for(const effect of effects)effect();}
function all(node,result=[]){if(!node||typeof node!=='object')return result;if(node.type)result.push(node);for(const child of node.props?.children??[])if(Array.isArray(child))child.forEach(value=>all(value,result));else all(child,result);return result;}
function text(node){if(Array.isArray(node))return node.map(text).join('');if(typeof node==='string'||typeof node==='number')return String(node);return node&&typeof node==='object'?text(node.props?.children??[]):'';}
const find=name=>all(tree).find(value=>value.type?.displayName===name);
const button=label=>all(tree).find(value=>value.type==='button'&&text(value)===label);
async function settle(){for(let i=0;i<24;i++)await Promise.resolve();render();}
const frame=()=>({detail:find('WorkCenterDetail')?.props.item.id??null,rows:find('WorkCenterRows')?.props.items.map(row=>({id:row.id,title:row.title}))??[],
 listAborted:listSignal?.aborted??false,loading:text(tree).includes('正在核验…'),unknownA:commands().filter(c=>c.targetId==='notice-a').length});
(async()=>{
 render();await settle();button('站内通知').props.onClick();render();await settle();
 find('WorkCenterNotificationRows').props.onSelect('a');await settle();
 find('WorkCenterNotificationRows').props.onRead(noticeA);await settle();
 assert.equal(commands().length,1);assert.equal(commands()[0].inFlight,false);
 const originalBody=commands()[0].body;
 button('我的事项').props.onClick();render();await settle();find('WorkCenterRows').props.onSelect('b');await settle();
 button('按原请求核对').props.onClick();render();await settle();assert.ok(rejectRetriedRead);
 deferList=true;button('重新核验').props.onClick();render();await settle();
 assert.ok(listSignal&&!listSignal.aborted&&resolveList);
 const before=frame();rejectRetriedRead(new RequestError('Delayed A original read retry POST403',403));await settle();
 const afterOldRead403=frame();
 resolveList(page([a,freshB]));await settle();const afterNewList=frame(),readsAfterDenied=fullReadsAfterA403;
 // A later denial must also fence a full-read 200 prepared before that denial.
 sourceDeniedA=false;deferList=false;holdAFullRead=true;button('重新核验').props.onClick();render();await settle();
 if(resolveAFullRead){
  button('按原请求核对').props.onClick();render();await settle();rejectRetriedRead(new RequestError('Newer A denial while full read held',403));await settle();
  resolveAFullRead(restoredA);await settle();
 }
 const afterNewerDenial=frame();
 // Restoration needs another current full read, never a permanent blacklist.
 holdAFullRead=false;sourceDeniedA=false;button('重新核验').props.onClick();render();await settle();const afterRestoration=frame();
 const originalRetained=commands().find(c=>c.targetId==='notice-a')?.body===originalBody&&aBodies.every(body=>body===originalBody);
 button('站内通知').props.onClick();render();await settle();find('WorkCenterNotificationRows').props.onSelect('b');await settle();
 find('WorkCenterNotificationRows').props.onRead(noticeB);await settle();
 const afterCurrentRead403={detailPresent:!!find('WorkCenterDetail'),notifications:find('WorkCenterNotificationRows').props.items.length,
  unknownA:commands().filter(c=>c.targetId==='notice-a').length,unknownB:commands().filter(c=>c.targetId==='notice-b').length};
 const evidence={mechanism:'Actual WorkCenter send() and real command/model modules; minimal hooks and deterministic GET/POST scheduler; not browser or actual HTTP',
  source:component,source_sha256:hash(fs.readFileSync(component)),typescript:tsPath,fixture:fixturePath,modules:[...cache.keys()],
  sequence:['read A simulated committed response lost','select B','retry original A JSON/key','start newer list GET','deliver A POST403','resolve newer list with stale A/fresh B','current full A read denies','hold restored full A200 then newer A403','reject prior full A200','restore A with new current full read','current B read POST403 clears'],
  before,afterOldRead403,afterNewList,afterNewerDenial,afterRestoration,afterCurrentRead403,fullReadsAfterA403,readsAfterDenied,originalRetained,requests,
  provider_calls:0,real_network_calls:0,simulated_post_count:requests.filter(row=>row.method==='POST').length};
 fs.writeFileSync(output,JSON.stringify(evidence,null,2),{flag:'wx'});
 assert.equal(afterOldRead403.detail,'b');assert.equal(afterOldRead403.listAborted,false,'Old A read403 must not cancel B newer GET');
 assert.equal(afterOldRead403.loading,true,'Old A read403 must not reset B loading');
 assert.deepEqual(afterOldRead403.rows.map(row=>row.id),['b'],'Known denied A must be removed without clearing B');
 assert.equal(afterNewList.rows.find(row=>row.id==='b')?.title,'Fresh B from newer list');
 assert.ok(!afterNewList.rows.some(row=>row.id==='a'),'Queued list must not rehydrate denied A');
 assert.ok(readsAfterDenied>=1,'Incoming denied target requires current full ACL read');
 assert.ok(!afterNewerDenial.rows.some(row=>row.id==='a'),'Newer denial must fence an older queued full-read 200');
 assert.equal(afterRestoration.rows.find(row=>row.id==='a')?.title,'Restored A from current full read');
 assert.ok(fullReadsAfterA403>=2);assert.equal(originalRetained,true,'Original unknown command/key must survive');
 assert.equal(afterCurrentRead403.detailPresent,false);assert.equal(afterCurrentRead403.notifications,0);
 assert.equal(afterCurrentRead403.unknownA,1);assert.equal(afterCurrentRead403.unknownB,1);
 console.log('PASS actual stale read command isolation, current ACL recheck, restoration and current denial: '+output);
})().catch(error=>{console.error(error);process.exitCode=1;});
