import type { Frame, Lang, Story } from './model';
import { story } from './model';
import sample from './book-fair.json';

const names: Record<string, [string, string]> = {
  goal: ['任务目标', 'Mission'], question: ['拆分问题', 'Question'], finding: ['提交发现', 'Finding'],
  candidate: ['提交提案', 'Proposal'], critique: ['独立评审', 'Review'], decision: ['集体裁决', 'Verdict'],
  approved: ['通过', 'Approved'], rejected: ['退回', 'Returned'], support: ['支持', 'Support'],
  refute: ['反对', 'Objection'], critical: ['关键问题', 'Critical'], major: ['重要问题', 'Major'],
  minor: ['轻微问题', 'Minor'], acceptance: ['验收条件', 'Criteria'], evidence: ['依据核对', 'Evidence'],
  adversarial: ['反例检查', 'Counterexample'], consistency: ['一致性', 'Consistency'],
  orchestrator: ['协调蜂', 'Coordinator'], scout: ['侦察蜂', 'Scout'], forager: ['采集蜂', 'Forager'],
  guard: ['验证蜂', 'Reviewer'], keeper: ['记忆蜂', 'Keeper'], builder: ['构建蜂', 'Builder'],
};

export function label(key: string, lang: Lang): string {
  return Object.hasOwn(names, key) ? names[key][lang === 'zh' ? 0 : 1] : key;
}

export function heading(frame: Frame, lang: Lang, future = false): string {
  const version = 'revision' in frame ? 'V' + frame.revision + ' · ' : '';
  if (future) return label(frame.kind, lang);
  switch (frame.kind) {
    case 'candidate': return version + (frame.previous ? (lang === 'zh' ? '修订提案' : 'Revision') : label('candidate', lang));
    case 'critique': return version + label(frame.stance, lang);
    case 'decision': return version + label(frame.outcome, lang);
    default: return label(frame.kind, lang);
  }
}

export function tone(frame: Frame) {
  if (frame.kind === 'decision') return frame.outcome === 'approved' ? 'mint' : 'coral';
  if (frame.kind === 'critique') return frame.stance === 'support' ? 'mint' : 'coral';
  return frame.kind === 'finding' || frame.kind === 'question' ? 'ice' : 'amber';
}

// Only the published, scripted example has a translation. Live summaries are never sent to a service.
const translation: Record<number, [string, string?]> = {
  1: ['Order 600 guides for the weekend book fair. Compare two quotes against a ¥2,000 budget and a 48-hour delivery window.'],
  2: ['Which quote is cheaper after delivery fees?'],
  3: ['Who can deliver in 48 hours?'],
  4: ['A quotes ¥2.40 per copy plus ¥150 delivery, or ¥1,590. B quotes ¥2.80 plus ¥90 delivery, or ¥1,770.'],
  5: ['A promises 72 hours. B promises 36 hours. Only B meets the 48-hour deadline.'],
  6: ['Choose A for ¥1,590. It costs ¥180 less than B.'],
  7: ['A needs 72 hours and would arrive 24 hours late.', 'Delivery exceeds 48 hours.'],
  8: ['The proposal compares prices but ignores delivery time.', 'Rule out late options before comparing prices.'],
  10: ['Choose B at ¥1,770. That leaves ¥230 in the budget. Delivery takes 36 hours, 12 hours early.'],
  11: ['600 × ¥2.80 + ¥90 = ¥1,770. This fits the budget.'],
  12: ['B meets the deadline in 36 hours. The missing constraint has been addressed.'],
};

const original = story(sample);
const translated: Story = {
  ...original, task: { ...original.task, title: 'Weekend book fair · Choosing a printer' },
  frames: original.frames.map(f => {
    if (f.kind === 'decision') return f;
    const [summary, issue] = translation[f.seq];
    return f.kind === 'critique' ? { ...f, summary, issues: issue ? [issue] : [] } : { ...f, summary };
  }),
};

export const example = (lang: Lang) => lang === 'zh' ? original : translated;
