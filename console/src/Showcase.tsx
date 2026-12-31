import {useEffect, useState, useSyncExternalStore} from 'react';
import { App } from './App';
import type {Caste} from './protocol/schema';
import {useHub} from './state/hub';
import {useUi, useHive} from './state/stores';
import {HiveStage} from './ui/HiveStage';
import {BrandMark,CasteGlyph} from './ui/CasteGlyph';
import {CASTE_ORDER} from './ui/format';
import './styles/preview.css';

import { BRAND, PROJECT as project, RELEASE as desktop } from './config/brand';

const docs = project + '/blob/v' + BRAND.version + '/';
const guide = docs + 'README.zh-CN.md';
const labels: Record<Caste,string>={ orchestrator:'Orchestrator',scout:'Scout',forager:'Forager',builder:'Builder',guard:'Guard',keeper:'Keeper' };
const roles: Record<Caste,string>={ orchestrator:'Break down goals',scout:'Research',forager:'Gather evidence',builder:'Draft a result',guard:'Check the draft',keeper:'Capture lessons' };
const chinese: Record<Caste, string> = { orchestrator:'协调蜂', scout:'侦察蜂', forager:'采集蜂', builder:'构建蜂', guard:'验证蜂', keeper:'记忆蜂' };
const descriptions: Record<Caste, string> = { orchestrator:'拆解目标', scout:'问题调研', forager:'收集证据', builder:'起草结果', guard:'独立复核', keeper:'记录经验' };
const zero={left:0,right:0,bottom:0,top:0};
function watch(back:()=>void){ window.addEventListener('hashchange',back);return ()=>window.removeEventListener('hashchange',back) }
function locationState(){return location.hash==='#demo'}
const lang=new URLSearchParams(location.search).get('lang');
const wantsEnglish = lang !== 'zh';

function Arrow({go=false}:{go?:boolean}){
  return <svg className="hive-move" width="18" height="18" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d={go?'M3 12H21 M13 4L21 12L13 20':'M5 19L19 5M5 5H19V19'}/></svg>
}

function WorkerKeys({en}:{en:boolean}){
 const hive=useHive(s=>s.hive);
 const select=useUi(s=>s.select);
 return <nav className="hive-keys" aria-label={en?'Inspect an agent':'按分工查看工蜂'}>
  {CASTE_ORDER.map(c=>{
    const matches=hive.agentOrder.filter(id=>hive.agents[id]?.caste===c);
    const chosen=matches.find(id=>!!hive.agents[id].taskId)
      ??matches.find(id=>hive.agents[id].stats.done>0)
      ??matches[0];
    const name = en ? labels[c] : chinese[c];
    const desc = en ? roles[c] : descriptions[c];
    return <button key={c} className={'slot c-'+c} disabled={!chosen} onClick={()=>{ if(chosen)select(chosen) }}
        aria-label={en?'Inspect '+name:'查看'+name} title={desc}>
        <span className="token"><CasteGlyph caste={c} size={23}/></span>
        <span><b>{name}</b><small>{desc}</small></span>
        <Arrow/>
    </button>
  })}
 </nav>
}

function Preview({en,toggle}:{en:boolean;toggle:()=>void}){
 const hub=useHub();
 const paused=useUi(s=>s.simPaused), pause=useUi(s=>s.setSimPaused);
 const speed=useUi(s=>s.settings.simSpeed), workload=useUi(s=>s.settings.workload);
 useEffect(()=>hub.transport.setPaused?.(paused),[paused,hub]);
 useEffect(()=>hub.transport.setSpeed?.(speed),[speed,hub]);
 useEffect(()=>hub.transport.setWorkload?.(workload),[workload,hub]);
 useEffect(()=>useUi.subscribe((s,prev)=>{if(s.selected&&s.selected!==prev.selected) location.hash='demo'}),[]);
 return <main className={'hive-front '+(en?'english':'chinese')} lang={en?'en':'zh-CN'}>
   <header className="hive-map">
     <div className="hive-logo"><BrandMark size={29}/><span>Autonomous Hive</span></div>
     <nav aria-label={en?'Resources':'项目资源'}>
       <a href={en?docs+'README.md':guide} className="hive-guide">{en?'Local setup':'接入模型'}</a>
       <button className="hive-lng" onClick={toggle} aria-label={en?'切换为中文':'Switch to English'}>{en?'中文':'EN'}</button>
       <a className="hive-git" href={project} target="_blank" rel="noopener">GitHub <Arrow/></a>
     </nav>
   </header>
   <section className="hive-preview">
    <div className="hive-story">
     <div className="hive-edition"><i/> {en?'Open-source multi-agent system':'开源多智能体系统'} <span>v{BRAND.version}</span></div>
     <h1>{en?'Who drafted it?':'谁来提案，'}<br/><em>{en?'Who checked it?':'谁来复核？'}</em></h1>
     <p>{en?'Pick a cell to follow a worker. See how the colony splits a goal, shares evidence and reviews a draft before delivery.':'点开一格蜂房，跟着工蜂拆解目标、收集证据。再选一只验证蜂，看看它如何参与复核。'}</p>
     <div className="hive-go">
       <a className="hive-enter" href="#demo">{en?'Try the demo':'进入英文控制台'}<Arrow go/></a>
       <a className="hive-get" href={desktop} target="_blank" rel="noopener">{en?'Full release':'下载完整版'}<Arrow/></a>
     </div>
     <p className="hive-disclose">{en?'Offline simulation · No login or API key':'离线模拟 · 无需登录 · 不调用真实模型'}</p>
    </div>
    <div className="hive-window">
     <HiveStage insets={zero}/>
     <div className="hive-stage-note">
      <button className="hive-pause" onClick={()=>pause(!paused)} aria-label={paused?(en?'Play simulation':'继续演示'):(en?'Pause simulation':'暂停演示')}>
      <svg viewBox="0 0 20 20" width="15" height="15" aria-hidden="true" fill="currentColor"><path d={paused?'M5 2 L18 10 L5 18Z':'M4 3H8V17H4ZM12 3H16V17H12Z'}/></svg>
      {paused?(en?'Paused':'已暂停'):(en?'Simulation':'模拟数据')}</button>
      <span>{en?'Drag to orbit · Click a cell':'拖动旋转 · 点蜂房查看工蜂'}</span>
     </div>
    </div>
   </section>
   <footer className="hive-floor">
    <WorkerKeys en={en}/>
    <div className="hive-credits">
      <span>Apache-2.0 <span aria-hidden="true">/</span> <a href="#licenses" onClick={(e)=>{e.preventDefault();(document.getElementById("licenses") as HTMLDialogElement|null)?.showModal();}}>{en?'Notices':'许可声明'}</a></span>
      <a href={docs+(en?'docs/runtime.md':'docs/runtime.zh-CN.md')}>{en?'How the runtime works':'了解运行原理'} <Arrow/></a>
    </div>
   </footer>
 </main>
}

export function Showcase(){
 const demo=useSyncExternalStore(watch,locationState);
 const [en,set]=useState(wantsEnglish);
 const preview=useUi(s=>s.settings);
 useEffect(()=>{
   document.documentElement.lang=demo||en?'en':'zh-CN';
   document.documentElement.dataset.theme=demo?preview.theme:'night';
   document.title=demo?'Simulation · Autonomous Hive':(en?'Autonomous Hive · Interactive demo':'自主蜂巢 · 多智能体协作演示');
   if(!demo){
     useUi.setState({selected:null,highlighted:null,overlay:null,mobileTab:null,chrome:true});
   }
 },[demo,en,preview.theme]);
 function changeLanguage(){
   const next=!en;set(next);
   if(location.protocol!=='file:')history.replaceState(null,'',location.pathname+'?lang='+(next?'en':'zh'));
 }
 return demo?<App/>:<Preview en={en} toggle={changeLanguage}/>;
}
