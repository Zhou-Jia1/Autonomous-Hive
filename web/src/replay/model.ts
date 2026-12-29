export type Kind = 'goal' | 'question' | 'finding' | 'candidate' | 'critique' | 'decision';
export type Lang = 'zh' | 'en';
export type Outcome = 'approved' | 'rejected';
type Common = { seq: number; at: string };
type Note = Common & { cell: string; summary: string; evidence_count: number };
type Work = Note & { worker: string; caste: string };

export type Proposal = Work & {
  kind: 'candidate'; revision: number; previous: string | null; quorum: number; finding_count: number;
};
export type Vote = Work & {
  kind: 'critique'; candidate: string; revision: number; stance: 'support' | 'refute';
  lens: string | null; severity: 'minor' | 'major' | 'critical' | null; issues: string[]; weight: number;
};
type Decision = Common & { kind: 'decision'; candidate: string; revision: number; outcome: Outcome };
export type Frame =
  | (Note & { kind: 'goal' })
  | (Work & { kind: 'question' })
  | (Work & { kind: 'finding'; question: string | null; confidence: number | null })
  | Proposal | Vote | Decision;
export type Task = {
  id: string; title: string; mode: string; status: string; goal_version: number | null; policy_version: number | null;
};
export type Story = { schema: 'hive.replay.v1'; task: Task; frames: Frame[] };
export type Page = Story & {
  through: number; snapshot: string; next_after: number | null; skipped: number; earlier: number;
};

const record = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const count = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;
const id = (v: unknown): v is string => typeof v === 'string' && v.length > 0;
const revision = (v: unknown) => count(v) && v > 0;
const optionalId = (v: unknown) => v === null || id(v);
const validVersion = (v: unknown) => v === null || revision(v);

function validFrame(f: unknown): f is Frame {
  if (!record(f) || !revision(f.seq) || typeof f.at !== 'string' || !Number.isFinite(Date.parse(f.at))) return false;
  if (f.kind === 'decision') {
    return id(f.candidate) && revision(f.revision) && (f.outcome === 'approved' || f.outcome === 'rejected');
  }
  if (!id(f.cell) || typeof f.summary !== 'string' || !count(f.evidence_count)) return false;
  if (f.kind === 'goal') return true;
  if (!id(f.worker) || !id(f.caste)) return false;
  switch (f.kind) {
    case 'question': return true;
    case 'finding': return optionalId(f.question) && (f.confidence === null ||
      (typeof f.confidence === 'number' && f.confidence >= 0 && f.confidence <= 1));
    case 'candidate': return revision(f.quorum) && revision(f.revision) &&
      optionalId(f.previous) && count(f.finding_count);
    case 'critique': return id(f.candidate) && revision(f.revision) && optionalId(f.lens) &&
      Array.isArray(f.issues) && f.issues.every(issue => typeof issue === 'string') &&
      typeof f.weight === 'number' && Number.isFinite(f.weight) && f.weight >= 0 &&
      ((f.stance === 'support' && f.severity === null) ||
        (f.stance === 'refute' && (f.severity === 'critical' || f.severity === 'major' || f.severity === 'minor')));
    default: return false;
  }
}

export function story(value: unknown): Story {
  if (!record(value) || value.schema !== 'hive.replay.v1' || !record(value.task) ||
      !id(value.task.id) || !id(value.task.title) || !id(value.task.mode) || !id(value.task.status) ||
      !validVersion(value.task.goal_version) || !validVersion(value.task.policy_version) ||
      !Array.isArray(value.frames) || !value.frames.every(validFrame)) throw new Error('invalid-story');
  const frames: Frame[] = value.frames;
  if (frames.some((f, i) => i > 0 && f.seq <= frames[i - 1].seq)) throw new Error('unordered-frames');
  return { schema: value.schema, task: value.task as Task, frames };
}

/** A page may contain no visible frames. Pagination advances on the scanned cursor, not the last visible step. */
export function mergePage(input: unknown, taskId: string, before?: Page): Page {
  const part = story(input);
  const after = before?.next_after ?? 0;
  if (!record(input) || part.task.id !== taskId || !count(input.through) ||
      !count(input.skipped) || !count(input.earlier) || !id(input.snapshot) || !/^[a-f0-9]{64}$/.test(input.snapshot) ||
      (before && (before.next_after === null || input.snapshot !== before.snapshot || input.through !== before.through ||
        before.task.goal_version !== part.task.goal_version || before.task.policy_version !== part.task.policy_version)) ||
      !(input.next_after === null || (count(input.next_after) && input.next_after > after && input.next_after < input.through))) {
    throw new Error('invalid-page');
  }
  const max = input.next_after ?? input.through;
  if (part.frames.length > 100 || part.frames.some(f => f.seq <= after || f.seq > max)) throw new Error('invalid-range');
  return {
    ...part, task: before?.task ?? part.task, frames: before ? before.frames.concat(part.frames) : part.frames,
    snapshot: input.snapshot, through: input.through, next_after: input.next_after,
    skipped: (before?.skipped ?? 0) + input.skipped, earlier: (before?.earlier ?? 0) + input.earlier,
  };
}

/** Branch by exact candidate ID. Two workers may each have a version 1. No future vote or closure leaks into view. */
export function viewAt(frames: Frame[], position: number) {
  if (!Number.isInteger(position) || position < 0 || position >= frames.length) throw new RangeError('invalid-position');
  const current = frames[position];
  const known = new Map<string, Proposal>();
  const workers = new Map<string, { name: string; caste: string; actions: number; last: number }>();
  const indices = new Map<string, number>();
  let receiptCount = 0;
  for (let i = 0; i <= position; i++) {
    const frame = frames[i];
    if ('cell' in frame) {
      indices.set(frame.cell, i);
      receiptCount += frame.evidence_count;
    }
    if ('worker' in frame) {
      const entry = workers.get(frame.worker);
      workers.set(frame.worker, { name: frame.worker, caste: frame.caste, actions: (entry?.actions ?? 0) + 1, last: i });
    }
    if (frame.kind === 'candidate') known.set(frame.cell, frame);
  }
  const candidate = current.kind === 'candidate' ? current : 'candidate' in current ? known.get(current.candidate) : undefined;
  const previous = candidate?.previous ? known.get(candidate.previous) : undefined;
  const votes: Array<{ frame: Vote; index: number }> = [];
  let decision: Decision | undefined;
  if (candidate) {
    for (let i = indices.get(candidate.cell)! + 1; i <= position; i++) {
      const f = frames[i];
      if (!('candidate' in f) || f.candidate !== candidate.cell || f.revision !== candidate.revision) continue;
      if (f.kind === 'decision') { decision = f; break; }
      votes.push({ frame: f, index: i });
    }
  }
  return { current, candidate, previous, decision, votes, indices, workers: [...workers.values()],
    proposals: known.size, receiptCount, supporters: votes.filter(v => v.frame.stance === 'support').length };
}

export type Filter = 'all' | 'work' | 'review' | 'decision';
export function selectedSteps(frames: Frame[], filter: Filter, worker: string): number[] {
  const indices: number[] = [];
  for (const [i, frame] of frames.entries()) {
    if (worker && (!('worker' in frame) || frame.worker !== worker)) continue;
    if (filter === 'review' && frame.kind !== 'critique') continue;
    if (filter === 'decision' && frame.kind !== 'decision') continue;
    if (filter === 'work' && (frame.kind === 'critique' || frame.kind === 'decision')) continue;
    indices.push(i);
  }
  return indices;
}

export function duration(from: string, to: string): string {
  const diff = Math.max(0, Math.round((Date.parse(to) - Date.parse(from)) / 1000));
  const fields = [Math.floor(diff / 60) % 60, diff % 60];
  if (diff >= 3600) fields.unshift(Math.floor(diff / 3600));
  return fields.map(unit => String(unit).padStart(2, '0')).join(':');
}
