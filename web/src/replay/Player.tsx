import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ArrowRight, ChevronFirst, ChevronLast, ChevronLeft, ChevronRight, FastForward, Pause, Play, RotateCcw } from 'lucide-react';
import { duration, viewAt } from './model';
import type { Lang, Story } from './model';
import { heading, label, tone } from './labels';
import { ReviewPanel } from './ReviewPanel';
import { SwarmMap } from './SwarmMap';
import { Timeline } from './Timeline';
import { SaveCard } from './SaveCard';

export function Player({ data, lang, sample, partial, initial }: {
  data: Story; lang: Lang; sample: boolean; partial: boolean; initial?: number;
}) {
  const zh = lang === 'zh';
  const { frames } = data;
  const end = frames.length - 1;
  const [position,setPosition] = useState(() => initial === undefined ? 0 : Math.max(0, frames.findIndex(f => f.seq === initial)));
  const [speed,setSpeed] = useState(1);
  const [playing,setPlaying] = useState(false);
  const step = Math.max(0,Math.min(position, end));
  const detail = useRef<HTMLDivElement>(null);
  const jump = useCallback((n: number) => { setPlaying(false); setPosition(Math.min(Math.max(n,0),end)); }, [end]);
  const toggle = useCallback(() => {
    if (step === end) setPosition(0);
    setPlaying(active => !active);
  },[end,step]);
  useEffect(() => {
    if (!playing) return;
    if (step >= end || document.hidden) { setPlaying(false); return; }
    const timer = window.setTimeout(() => setPosition(step + 1), 3000/speed);
    const stop = () => { if (document.hidden) setPlaying(false); };
    document.addEventListener('visibilitychange',stop);
    return () => { window.clearTimeout(timer); document.removeEventListener('visibilitychange',stop); };
  }, [end, playing, speed, step]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.metaKey || e.altKey || e.ctrlKey || e.shiftKey || e.defaultPrevented) return;
      if (e.target instanceof Element && e.target.closest('input,select,textarea,button,summary,a,[role=button],[contenteditable]')) return;
      if (e.key === 'ArrowLeft') jump(step - 1);
      else if (e.key === 'ArrowRight') jump(step + 1);
      else if (e.key === 'Home') jump(0);
      else if (e.key === 'End') jump(end);
      else if (e.key === ' ' && end > 0) toggle();
      else return;
      e.preventDefault();
    };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  }, [step, end, jump, toggle]);
  const view = useMemo(() => viewAt(frames, step), [frames, step]);
  const { current, workers, proposals, receiptCount } = view;
  const next = frames.findIndex((f,i) => i > step && f.kind === 'decision');
  const revision = frames.findIndex((f,i) => i > step && f.kind === 'candidate' && f.previous &&
    (current.kind !== 'decision' || f.previous === current.candidate));
  const jumpRevision = current.kind === 'decision' && current.outcome === 'rejected' && revision > step;
  useEffect(() => {
    // Keep the proposal comparison visible across jumps, even if the reader scrolled a long review.
    const panel = detail.current;
    if (!panel) return;
    const active = panel.querySelector<HTMLElement>('.hr-vote.current');
    panel.scrollTop = active ? Math.max(0,active.offsetTop - panel.clientHeight + active.clientHeight + 12) : 0;
  }, [step]);
  const title = heading(current,lang);
  const caption = current.kind !== 'decision' ? current.summary :
    current.outcome === 'approved' ? (zh ? '独立评审达到本版门槛，蜂巢已确认交付。' : 'The proposal reached quorum. The hive recorded a verified delivery.')
      : (zh ? '本版未通过。请查看评审意见，定位需要修订的条件。' : 'This proposal was returned. Review the objections to see what needed to change.');
  const action = playing ? zh ? '暂停' : 'Pause' : step === end ? zh ? '重播' : 'Replay' : zh ? '播放' : 'Play';
  return <>
    <div className="hr-layout">
      <Timeline frames={frames} lang={lang} position={step} jump={jump}/>
      <section className={'hr-stage '+tone(current)} aria-label={zh ? '协作现场' : 'Collaboration'}>
        <div className="hr-stage-top">
          <span className="hr-live"><i/>{playing ? zh ? '播放中' : 'Playing' : zh ? '复盘定位' : 'Step view'}</span>
          <time>{sample ? '+' + duration(frames[0].at, current.at) : new Date(current.at).toLocaleString(zh ? 'zh-CN':'en', { hour12:false })}</time>
        </div>
        <SwarmMap view={view} jump={jump} lang={lang}/>
        <div className="hr-account"><span>{zh ? '工蜂' : 'Workers'} <b>{workers.length}</b></span>
          <span>{zh ? '证据引用' : 'Citations'} <b>{receiptCount}</b></span><span>{zh ? '提案' : 'Proposals'} <b>{proposals}</b></span></div>
        <div className="hr-caption" aria-live="polite" aria-atomic="true">
          <div className="hr-speaker">
            <code>{String(step+1).padStart(2,'0')}</code>
            {'worker' in current ? <>{label(current.caste,lang)} <strong>{current.worker}</strong></> :
              current.kind === 'goal' ? zh ? '目标写入黑板' : 'Goal recorded' : zh ? '共识记录' : 'Consensus record'}
          </div>
          <h2>{title}</h2>
          <p>{caption}</p>
          {current.kind === 'finding' && <small>
            {zh ? '证据引用 ' : 'Citations '}{current.evidence_count}
            {current.confidence !== null && (zh ? ' · 工蜂置信度 ' : ' · Worker confidence ') + Math.round(100*current.confidence)+'%'}
          </small>}
          {current.kind === 'candidate' && <small>{zh ? '引用黑板记录 ' : 'Referenced entries '}{current.finding_count}</small>}
        </div>
        <div className="hr-advance">
          {jumpRevision ? <button onClick={() => jump(revision)}>{zh ? '查看修订版' : 'View revision'}<ArrowRight/></button> :
          next >= 0 ? <button onClick={() => jump(next)}>{zh ? '跳至下一次裁决' : 'Next verdict'}<FastForward/></button> :
          step > 0 && <button onClick={() => jump(0)}><RotateCcw/>{zh ? '回到起点' : 'Back to start'}</button>}
        </div>
      </section>
      <div className="hr-review" ref={detail}>
        <ReviewPanel view={view} frames={frames} lang={lang} jump={jump}/>
      </div>
      <section className="hr-player" aria-label={zh ? '播放控制' : 'Playback'}>
        <div className="hr-control">
          <button title={zh ? '第一步' : 'First step'} aria-label={zh ? '第一步' : 'First step'} disabled={!step} onClick={() => jump(0)}><ChevronFirst/></button>
          <button aria-label={zh ? '上一步' : 'Previous step'} disabled={!step} onClick={() => jump(step-1)}><ChevronLeft/></button>
          <button className="hr-play" aria-label={action} disabled={end===0} onClick={toggle}>
            {playing ? <Pause fill="currentColor"/> : step === end ? <RotateCcw/> : <Play fill="currentColor"/>}{action}
          </button>
          <button aria-label={zh ? '下一步' : 'Next step'} disabled={step===end} onClick={() => jump(step+1)}><ChevronRight/></button>
          <button title={zh ? '最后一步' : 'Last step'} aria-label={zh ? '最后一步' : 'Last step'} disabled={step===end} onClick={() => jump(end)}><ChevronLast/></button>
        </div>
        <div className="hr-seek">
          <input type="range" min={1} max={frames.length} value={step+1} aria-label={zh ? '回放进度' : 'Replay progress'}
            aria-valuetext={String(step+1)+' / '+frames.length+' '+title}
            style={{backgroundSize: String(100 * step/Math.max(1,end)) + '% 100%'}} onChange={e => jump(Number(e.target.value)-1)}/>
          <code>{step+1} / {frames.length}{partial && '+'}</code>
        </div>
        <select aria-label={zh ? '播放速度' : 'Playback speed'} value={speed} onChange={e => setSpeed(Number(e.target.value))}>
          {[0.5,1,1.5,2,3].map(s => <option key={s} value={s}>{s}×</option>)}
        </select>
        <SaveCard data={data} position={step} lang={lang} sample={sample}/>
      </section>
    </div>
    <footer><span>{sample ? zh ? '本地脚本演练 · 已替换时间和编号 · 无模型调用' :
      'Scripted example · IDs and timing replaced · No model calls' :
      zh ? '已记录的黑板贡献 · 只读快照 · 播放不会重新执行任务' : 'Recorded contributions · Read only · Playback does not rerun the mission'}</span>
      <span>{zh ? '空格 播放或暂停　← → 上一步或下一步' : 'Space Play / pause　← → Previous / next'}</span>
    </footer>
  </>;
}
