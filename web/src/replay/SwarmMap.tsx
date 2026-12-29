import { useId } from 'react';
import type { Lang, viewAt } from './model';
import { label } from './labels';

import { hex, points, sigils } from './shapes';

export function SwarmMap({ view, lang, jump }: {
  view: ReturnType<typeof viewAt>; lang: Lang; jump: (index: number) => void;
}) {
  const key = useId().replace(/[^a-zA-Z0-9_-]/g, '');
  const { current, workers, votes, decision } = view;
  // Keep stable positions until a larger colony requires a window of recent workers.
  const roster = workers.length <= points.length ? workers :
    [...workers].sort((a, b) => b.last - a.last).slice(0, points.length).reverse();
  const active = (name: string) => 'worker' in current ? current.worker === name :
    decision && votes.some(v => v.frame.worker === name);
  const position = (i: number) => points[i]!;
  const mark = (worker: typeof roster[number]) =>
    label(worker.caste,lang) + ' ' + worker.name + (lang === 'zh' ? '，跳至最近贡献' : ', jump to last contribution');
  const caption = lang === 'zh' ? '已参与的工蜂，点选节点定位最近一次贡献' :
    'Workers so far. Select a node to revisit its latest contribution.';
  return <div className="hr-map">
    <svg viewBox="-233 -150 466 315" role="group" aria-label={caption}>
      <defs>
        <pattern width="52" height="90" patternUnits="userSpaceOnUse" id={key+'grid'}>
          <path d="M26 0 52 15V45L26 60 0 45V15ZM26 60V90M0 45 -26 60M52 45 78 60" stroke="currentColor" opacity=".075" fill="none"/>
        </pattern>
        <radialGradient id={key+'glow'}>
          <stop stopColor="currentColor" stopOpacity=".24"/><stop offset="1" stopColor="currentColor" stopOpacity="0"/>
        </radialGradient>
      </defs>
      <path d="M-233 -150H233V165H-233Z" fill={'url(#'+key+'grid)'}/>
      <circle r="145" fill={'url(#'+key+'glow)'}/>
      <g className="hr-orbit"><circle r="72"/><circle r="105"/><path d="M0 -109 115 -68 152 21 74 92 -74 92 -152 21 -115 -68Z"/></g>
      {points.map(([x,y],i) => <g key={i}>
        <path d={'M0 0L'+x+' '+y} className={'hr-wire '+(roster[i] ? active(roster[i].name) ? 'on' : 'known' : '')}/>
        {!roster[i] && <path d={hex} transform={'translate('+x+' '+y+') scale(.53)'} className="hr-unseen"/>}
      </g>)}
      <g className="hr-core">
        <path d={hex} transform="scale(1.98)" opacity=".26"/><path d={hex} transform="scale(1.72)"/>
        <path d={hex} transform="scale(1.42)" strokeWidth=".5" opacity=".6"/>
        <g transform="translate(0 -11) scale(.27)">
          <path d={hex} transform="translate(0 -26)" fill="currentColor"/>
          <path d={hex} transform="translate(-26 20)" strokeWidth="5"/><path d={hex} transform="translate(26 20)" strokeWidth="5"/>
        </g>
        <text y="20">{'revision' in current ? 'V'+current.revision : 'HIVE'}</text>
      </g>
      {roster.map((worker,i) => {
        const [x,y] = position(i);
        return <g key={worker.name} role="button" aria-label={mark(worker)} tabIndex={0}
          className={'hr-node '+(active(worker.name) ? 'on' : '')} transform={'translate('+x+' '+y+')'}
          onClick={() => jump(worker.last)} onKeyDown={e => {
            if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); jump(worker.last); }
          }}>
          <title>{mark(worker)}</title>
          <path d={hex} className="hr-gem"/>
          <path d={Object.hasOwn(sigils,worker.caste) ? sigils[worker.caste] : sigils.forager} className="hr-sigil"/>
          <text y="44">{worker.name.length > 12 ? worker.name.slice(0,11)+'…' : worker.name}</text>
        </g>;
      })}
    </svg>
    {workers.length > points.length && <small>{lang === 'zh' ? '最近 7 只工蜂' : 'Last 7 workers'}</small>}
  </div>;
}
