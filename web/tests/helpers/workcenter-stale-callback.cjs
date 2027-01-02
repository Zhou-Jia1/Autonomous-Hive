// Portable actual component regression. No provider imports or real network.
// Minimal hooks and GET-only network scheduler; this is not a browser test.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {createRequire} = require('node:module');
const {parseArgs} = require('node:util');
const {createHash,webcrypto} = require('node:crypto');
const {values} = parseArgs({options:{source:{type:'string'},output:{type:'string'},typescript:{type:'string'}}});
assert.ok(values.source&&values.output,'--source <repo root> --output <freshJSON> are required');
const source=path.resolve(values.source), output=path.resolve(values.output);
assert.ok(!fs.existsSync(output),'--output must be fresh to preserve existing evidence');
const component=path.join(source,'web/src/enterprise/WorkCenter.tsx');
assert.ok(fs.existsSync(component),'--source does not contain the WorkCenter source');
const sourceRequire=createRequire(path.join(source,'web/package.json'));
const typescriptPath=values.typescript?path.resolve(values.typescript):sourceRequire.resolve('typescript');
const ts=require(typescriptPath);
const cache=new Map(),slots=[];
let position=0,effects=[],tree,capturedCallback;
const sameDeps=(a,b)=>a&&b&&a.length===b.length&&a.every((x,i)=>Object.is(x,b[i]));
const react={
  createElement(type,props,...children){return {type,props:{...props,children}};},
  useState(initial){const i=position++;if(!slots[i])slots[i]={value:typeof initial==='function'?initial():initial};return [slots[i].value,value=>{slots[i].value=typeof value==='function'?value(slots[i].value):value;}];},
  useRef(initial){const i=position++;if(!slots[i])slots[i]={current:initial};return slots[i];},
  useEffect(fn,deps){const i=position++;if(!slots[i]||!sameDeps(slots[i].deps,deps)){const prior=slots[i];slots[i]={deps};effects.push(()=>{prior?.cleanup?.();slots[i].cleanup=fn();});}},
};
class RequestError extends Error{constructor(message,status){super(message);this.status=status;}}
const fixturePath=path.join(source,'web/tests/fixtures/work-center-sqlite-v2.json');
const fixture=JSON.parse(fs.readFileSync(fixturePath,'utf8')).work_items.items[0];
const item=(id,title)=>({...structuredClone(fixture),id,source:'process',source_id:'process-'+id,record_id:'record-'+id,
  title,href:'/legacy/enterprise.html?record=record-'+id,action_endpoint:'/api/enterprise/processes/process-'+id+'/actions'});
const a=item('a','Current readable A'),b=item('b','Current readable B'),freshB=item('b','Fresh current B');
let deferList=false,listSignal,resolveList;
const page=items=>({items,next_cursor:null,has_more:false,count_is_total:false});
const requested=[];
const api={RequestError,enterprise(route,options={}){
  assert.ok(!options.method||options.method==='GET','Only GET is permitted in this component closure probe');
  requested.push({method:options.method??'GET',route});
  if(route.startsWith('/work-items?')){
    if(deferList){listSignal=options.signal;return new Promise(resolve=>{resolveList=resolve;});}
    return Promise.resolve(page([a,b]));
  }
  if(route==='/work-items/a')return Promise.resolve(a);
  if(route==='/work-items/b')return Promise.resolve(b);
  if(route==='/processes/process-a')return Promise.resolve({id:'process-a',version:a.source_version,restricted:false});
  if(route==='/processes/process-b')return Promise.resolve({id:'process-b',version:b.source_version,restricted:false});
  throw new Error('Unplanned network route '+route);
}};
const marker=name=>Object.assign(()=>null,{displayName:name});
const views=Object.fromEntries(['WorkCenterDetail','WorkCenterNotificationRows','WorkCenterRows'].map(name=>[name,marker(name)]));
function load(filename){
  const full=path.join(source,'web/src/enterprise',filename);
  if(cache.has(full))return cache.get(full).exports;
  const module={exports:{}};cache.set(full,module);
  const content=fs.readFileSync(full,'utf8');
  const transpiled=ts.transpileModule(content,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.React}}).outputText;
  const customRequire=name=>{
    if(name==='react')return react;
    if(name==='lucide-react')return {Bell:marker('Bell'),CheckCheck:marker('CheckCheck'),RefreshCw:marker('RefreshCw')};
    if(name==='./api')return api;
    if(name==='./WorkCenterViews')return views;
    if(name==='./WorkCenterSchedule')return {WorkCenterSchedule:marker('WorkCenterSchedule')};
    if(name.endsWith('.css'))return {};
    if(name.startsWith('./'))return load(name.slice(2)+'.ts');
    throw new Error('Unplanned module '+name);
  };
  vm.runInNewContext(transpiled,{require:customRequire,exports:module.exports,module,React:react,URL,URLSearchParams,
    AbortController,Intl,Date,Map,Set,Object,Number,Promise,console,crypto:webcrypto},{filename:full});
  return module.exports;
}
const {WorkCenter}=load('WorkCenter.tsx');
function render(){position=0;effects=[];tree=WorkCenter({owner:'tenant:owner',revision:0,members:[],onOpenRecord:()=>{},
  renderProcess:(value,onAccessLost)=>{capturedCallback=onAccessLost;return {type:'ActualSourceFrame',props:{value}};}});for(const effect of effects)effect();return tree;}
function all(node,result=[]){if(!node||typeof node!=='object')return result;if(node.type)result.push(node);for(const child of node.props?.children??[])if(Array.isArray(child))child.forEach(x=>all(x,result));else all(child,result);return result;}
function find(name){return all(tree).find(x=>x.type?.displayName===name);}
async function settle(){for(let i=0;i<12;i++)await Promise.resolve();render();}
(async()=>{
  render();await settle();assert.equal(find('WorkCenterRows').props.items.length,2);
  find('WorkCenterRows').props.onSelect('a');await settle();
  find('WorkCenterDetail').props.onOpen(a);await settle();
  const obsoleteCallback=capturedCallback;assert.equal(typeof obsoleteCallback,'function');
  find('WorkCenterRows').props.onSelect('b');await settle();
  assert.equal(find('WorkCenterDetail').props.item.id,'b');
  deferList=true;
  all(tree).find(x=>x.type==='button'&&x.props.children.includes('重新核验')).props.onClick();render();
  assert.ok(listSignal&&!listSignal.aborted&&resolveList);
  const before={detail:find('WorkCenterDetail').props.item.id,rows:find('WorkCenterRows').props.items.map(x=>x.id),newListAborted:listSignal.aborted};
  obsoleteCallback(new RequestError('Delayed old process A POST403',403));render();
  const afterOldCallback={detail:find('WorkCenterDetail')?.props.item.id??null,rows:find('WorkCenterRows').props.items.map(x=>x.id),newListAborted:listSignal.aborted};
  resolveList(page([a,freshB]));await settle();
  const afterFreshResponse={detail:find('WorkCenterDetail')?.props.item.id??null,rows:find('WorkCenterRows').props.items.map(x=>({id:x.id,title:x.title})),newListAborted:listSignal.aborted};
  // A fix must still hide old source data immediately for a current callback.
  if(find('WorkCenterDetail')){find('WorkCenterDetail').props.onOpen(b);await settle();capturedCallback(new RequestError('Current process B POST403',403));render();}
  const afterCurrentCallback={detailPresent:!!find('WorkCenterDetail'),rows:find('WorkCenterRows').props.items.map(x=>x.id)};
  const evidence={source:component,source_sha256:createHash('sha256').update(fs.readFileSync(component)).digest('hex'),
    typescript:typescriptPath,fixture:fixturePath,modules:[...cache.keys()],mechanism:'Actual specified WorkCenter function and real model/command modules; minimal hooks and GET scheduler; not browser',
    provider_hard_disabled:'No Python/provider import; GET-only stub; no real network',paid_calls:0,requested,
    sequence:['select A','open A process, capture actual onAccessLost','select B, invalidate A source fence','start newer list refresh','deliver obsolete A POST403 callback','resolve newer list 200','open B process, deliver current B POST403'],
    before,afterOldCallback,afterFreshResponse,afterCurrentCallback};
  fs.writeFileSync(output,JSON.stringify(evidence,null,2),{flag:'wx'});
  assert.equal(afterOldCallback.detail,'b','Obsolete response cleared current detail');
  assert.equal(afterOldCallback.newListAborted,false,'Obsolete callback aborted a newer list before its source fence checked generation');
  assert.equal(JSON.stringify(afterOldCallback.rows),'["a","b"]','Obsolete callback filtered the newer list');
  assert.equal(afterFreshResponse.rows.find(x=>x.id==='b')?.title,'Fresh current B','Fresh current list response was discarded');
  assert.equal(afterCurrentCallback.detailPresent,false,'Current denied source must clear detail');
  assert.equal(JSON.stringify(afterCurrentCallback.rows),'[]','Current denied source must clear the read surface');
  console.log('PASS: stale callback has no read effects; fresh list renders; current denied callback clears read surface. '+output);
})().catch(error=>{console.error(error);process.exitCode=1;});
