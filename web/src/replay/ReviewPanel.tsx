import { ArrowUpRight, Check, CircleHelp, FileCheck2, GitPullRequest, Minus, ShieldCheck, X } from 'lucide-react';
import type { Frame, Lang, viewAt, Vote } from './model';
import { label } from './labels';

type Props = { view: ReturnType<typeof viewAt>; frames: Frame[]; lang: Lang; jump: (index: number) => void };

function Review({ vote, lang, onClick, active }: {
  vote: Vote; lang: Lang; onClick: () => void; active: boolean;
}) {
  const ok = vote.stance === 'support';
  return <button type="button" className={'hr-vote ' + (active ? 'current' : '')} onClick={onClick}>
    <span className="hr-row">
      <b className={ok ? 'mint' : 'coral'}>{ok ? <Check/> : <X/>}{label(vote.stance, lang)}</b>
      <code>{vote.worker}</code><ArrowUpRight/>
    </span>
    <span>{vote.summary}</span>
    {vote.issues.map((issue,i) => <span key={i} className="hr-issue">{issue}</span>)}
    <small>{[vote.lens, vote.severity].filter(Boolean).map(x => label(x!, lang)).join(' · ')}
      {' · '}{lang === 'zh' ? '加权分' : 'Weight'} {vote.weight}</small>
  </button>;
}

export function ReviewPanel({ view, frames, lang, jump }: Props) {
  const { current, candidate, previous, decision, votes, indices, supporters } = view;
  const zh = lang === 'zh';
  if (!candidate) {
    const steps = Array.from(indices.values()).filter(i => ['goal','question','finding'].includes(frames[i].kind));
    const shown = steps.slice(-5);
    const focus = current.kind === 'finding' && current.question ? indices.get(current.question) : undefined;
    return <section className="hr-detail" aria-label={zh ? '任务脉络' : 'Context'}>
      <h2><CircleHelp/>{zh ? '任务脉络' : 'Context'}</h2>
      {'candidate' in current && <p className="hr-notice">{zh ? '这一步缺少可核对的提案记录。' : 'The matching proposal is unavailable.'}</p>}
      {steps.length > shown.length && <p className="hr-faint">{zh ? '仅展示最近 5 条，全部步骤可在时间轴查看。' : 'Showing the last five. See the timeline for all steps.'}</p>}
      {shown.map(i => {
        const f = frames[i];
        return 'summary' in f ? <button key={f.seq} type="button" className={'hr-context ' +
          (current.seq === f.seq || focus === i ? 'current' : '')} onClick={() => jump(i)}>
          <small>{label(f.kind, lang)}{'worker' in f ? ' · ' + f.worker : ''}<ArrowUpRight/></small>
          <span>{f.summary}</span>
        </button> : null;
      })}
      {current.kind === 'goal' && <div className="hr-intro">
        <GitPullRequest/><strong>{zh ? '从问题到交付' : 'From question to delivery'}</strong>
        <p>{zh ? '播放或选择时间轴上的步骤，查看每只工蜂的贡献。提案出现后，这里会列出对应版本的评审意见。'
          : 'Play or select a step to follow each contribution. Reviews will appear here alongside their proposal.'}</p>
      </div>}
    </section>;
  }
  return <section className="hr-detail" aria-label={zh ? '评审记录' : 'Review record'}>
    <h2><ShieldCheck/>{zh ? '评审记录' : 'Review record'}
      <span className={'hr-chip '+(decision ? decision.outcome === 'approved' ? 'mint' : 'coral' : 'amber')}>
        {decision ? label(decision.outcome, lang) : zh ? '待裁决' : 'Open'}
      </span>
    </h2>
    <div className="hr-counts">
      <span><b className="mint">{supporters}</b>{label('support', lang)}</span>
      <span><b className="coral">{votes.length - supporters}</b>{label('refute', lang)}</span>
      <span><b>{candidate.quorum}</b>{zh ? '所需支持' : 'Quorum'}</span>
    </div>
    <details className="hr-explain">
      <summary>{zh ? '怎样判定通过？' : 'How is approval decided?'}</summary>
      <p>{zh ? '提案人不能自评。独立支持人数须达到提交时的门槛，支持总分至少为反对总分的两倍，且没有关键反对意见。此处仅统计已播放的可见票，最终状态取自蜂巢裁决记录。'
        : 'Authors cannot vote on their own proposal. Approval requires the original quorum, at least twice as much weighted support as opposition, and no critical objection. Counts reflect visible reviews so far. The recorded verdict determines the final status.'}</p>
    </details>
    <div className="hr-group-title"><GitPullRequest/>{previous ? zh ? '修订对照' : 'Revision history' : zh ? '当前提案' : 'Proposal'}</div>
    {previous && <button className="hr-context old" type="button" onClick={() => jump(indices.get(previous.cell)!)}>
      <small>V{previous.revision} · {previous.worker}<ArrowUpRight/></small><span>{previous.summary}</span>
    </button>}
    <button className="hr-context current" type="button" onClick={() => jump(indices.get(candidate.cell)!)}>
      <small>V{candidate.revision} · {candidate.worker}<ArrowUpRight/></small><span>{candidate.summary}</span>
    </button>
    <div className="hr-group-title"><FileCheck2/>{zh ? '本版意见' : 'Reviews'} <code>{votes.length}</code></div>
    {!votes.length && <p className="hr-faint"><Minus/>{zh ? '此时还没有可见的评审意见。' : 'No visible reviews at this step.'}</p>}
    {votes.map(v => <Review key={v.frame.seq} vote={v.frame} lang={lang} active={current.seq === v.frame.seq} onClick={() => jump(v.index)}/>)}
  </section>;
}
