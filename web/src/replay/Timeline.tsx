import { useEffect, useMemo, useRef, useState } from 'react';
import { ListFilter, PlayCircle } from 'lucide-react';
import { duration, selectedSteps } from './model';
import type { Filter, Frame, Lang } from './model';
import { heading, tone } from './labels';

export function Timeline({ frames, lang, position, jump }: {
  frames: Frame[]; lang: Lang; position: number; jump: (n: number) => void;
}) {
  const zh = lang === 'zh';
  const [filter, setFilter] = useState<Filter>('all');
  const [worker, setWorker] = useState('');
  const [chunk, setChunk] = useState(0);
  const workers = useMemo(() => [...new Set(frames.flatMap(f => 'worker' in f ? [f.worker] : []))], [frames]);
  const steps = useMemo(() => selectedSteps(frames, filter, worker), [frames, filter, worker]);
  const size = 100;
  const count = Math.max(1,Math.ceil(steps.length / size));
  const list = useRef<HTMLDivElement>(null);
  const cursor = steps.indexOf(position);
  useEffect(() => {
    if (cursor >= 0) setChunk(Math.floor(cursor/size));
  }, [cursor]);
  useEffect(() => {
    const active = list.current?.querySelector<HTMLElement>('[aria-current=step]');
    const parent = list.current;
    if (!active || !parent) return;
    const top = active.offsetTop - parent.scrollTop;
    if (top < 0 || top + active.offsetHeight > parent.clientHeight) {
      parent.scrollTop = active.offsetTop - parent.clientHeight * .36;
    }
  }, [position, chunk, filter, worker]);
  const options = { all: zh ? '全部步骤' : 'All steps', work: zh ? '任务与提案' : 'Work', review: zh ? '评审意见' : 'Reviews',
    decision: zh ? '裁决' : 'Verdicts' };
  return <section className="hr-timeline">
    <h2><ListFilter/>{zh ? '时间轴' : 'Timeline'}<code>{steps.length}</code></h2>
    <div className="hr-filters">
      <select aria-label={zh ? '按类型筛选' : 'Filter by type'} value={filter}
        onChange={e => { setFilter(e.target.value as Filter); setChunk(0); }}>
        {Object.entries(options).map(([k,v]) => <option key={k} value={k}>{v}</option>)}
      </select>
      <select aria-label={zh ? '按工蜂筛选' : 'Filter by worker'} value={worker}
        onChange={e => { setWorker(e.target.value); setChunk(0); }}>
        <option value="">{zh ? '全部工蜂' : 'All workers'}</option>
        {workers.map(name => <option key={name} value={name}>{name}</option>)}
      </select>
    </div>
    {(filter !== 'all' || worker) && <button className="hr-reset" onClick={() => { setFilter('all'); setWorker(''); setChunk(0); }}>
      {zh ? '仅筛选列表 · 清除筛选' : 'List only · Clear filters'}</button>}
    <div className="hr-list" ref={list}>
      {steps.slice(chunk * size, (chunk + 1) * size).map(i => {
        const f = frames[i], ahead = i > position, selected = i === position;
        return <button key={f.seq} aria-current={selected ? 'step' : undefined}
          className={'hr-step '+(ahead ? 'future' : tone(f))} onClick={() => jump(i)}>
          <span className="hr-num">{selected ? <PlayCircle/> : String(i+1).padStart(2,'0')}</span>
          <span className="hr-step-content"><b>{heading(f,lang,ahead)}</b>
            <small>{'worker' in f ? f.worker : f.kind === 'goal' ? 'HIVE' : zh ? '共识' : 'Consensus'}</small>
          </span>
          <time>{duration(frames[0].at, f.at)}</time>
        </button>;
      })}
      {!steps.length && <p className="hr-faint">{zh ? '没有符合筛选条件的步骤。' : 'No matching steps.'}</p>}
    </div>
    {count > 1 && <div className="hr-page-buttons">
      <button disabled={!chunk} onClick={() => setChunk(c => c - 1)}>{zh ? '前页' : 'Prev'}</button>
      <small>{chunk+1} / {count}</small>
      <button disabled={chunk >= count-1} onClick={() => setChunk(c => c + 1)}>{zh ? '后页' : 'Next'}</button>
    </div>}
  </section>;
}
