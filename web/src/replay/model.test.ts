import { describe, expect, it } from 'vitest';
import { example, heading, label } from './labels';
import { duration, mergePage, selectedSteps, story, viewAt } from './model';
import { cardContents } from './SaveCard';
import type { Frame, Proposal, Vote } from './model';

const data = example('zh');
const { frames, task } = data;
const first = frames[5] as Proposal;
const vote = frames[6] as Vote;
const page = { ...data, through: 13, snapshot: 'a'.repeat(64), next_after: null, earlier: 0, skipped: 0 };

describe('replaying a real colony transcript', () => {
  it('has no vote or future status in the first proposal', () => {
    const state = viewAt(frames,5);
    expect(state.votes).toEqual([]);
    expect(state.decision).toBeUndefined();
    expect(state.workers.map(w => w.name)).not.toContain('grd-01');
    expect(state.receiptCount).toBe(2);
    expect(heading(frames[12],'zh',true)).toBe('集体裁决');
  });
  it('uses closure records rather than the vote threshold to declare a result', () => {
    expect(viewAt(frames,7).votes).toHaveLength(2);
    expect(viewAt(frames,7).decision).toBeUndefined();
    expect(viewAt(frames,8).decision?.outcome).toBe('rejected');
    expect(viewAt(frames,9).previous?.cell).toBe(first.cell);
    expect(viewAt(frames,9).votes).toHaveLength(0);
    expect(viewAt(frames,11).supporters).toBe(2);
    expect(viewAt(frames,11).decision).toBeUndefined();
    const result = viewAt(frames,12);
    expect(result.decision?.outcome).toBe('approved');
    expect(result.workers).toHaveLength(7);
    expect(result.votes.map(v => v.frame.revision)).toEqual([2,2]);
  });
  it('isolates rival proposals with the same revision and ignores cross-version votes', () => {
    const branch: Frame[] = [
      first, vote, { ...first, seq: 8, cell: 'alternative', worker: 'bld-02' },
      { ...vote, seq: 9, cell: 'other-vote', candidate: 'alternative', revision: 4 },
      { ...vote, seq: 10, cell: 'own-vote', candidate: 'alternative', stance: 'support', severity: null },
    ];
    const focused = viewAt(branch,4);
    expect(focused.votes.map(v => v.frame.cell)).toEqual(['own-vote']);
    expect(focused.proposals).toBe(2);
    expect(viewAt([vote],0).candidate).toBeUndefined();
    expect(() => viewAt([],0)).toThrow();
  });
  it('filters the index without renumbering steps or removing other evidence', () => {
    expect(selectedSteps(frames,'review','grd-01')).toEqual([6,10]);
    expect(selectedSteps(frames,'decision','')).toEqual([8,12]);
    expect(selectedSteps(frames,'decision','grd-02')).toEqual([]);
    expect(selectedSteps(frames,'work','')).toEqual([0,1,2,3,4,5,9]);
  });
  it('translates only the rehearsal and preserves worker, vote, and decision identity', () => {
    const english = story(example('en'));
    expect(english.frames).toHaveLength(frames.length);
    expect(english.frames[0]).toHaveProperty('summary',expect.stringContaining('600'));
    expect(english.frames[0]).not.toEqual(frames[0]);
    for (let i = 0; i < frames.length; i++) {
      expect(viewAt(english.frames,i).decision).toEqual(viewAt(frames,i).decision);
      expect(english.frames[i].kind).toEqual(frames[i].kind);
    }
    expect(label('toString','zh')).toBe('toString');
  });
  it('saves only visible excerpts without task identifiers, credentials or future decisions', () => {
    const partial = cardContents(data,5,'zh',true);
    expect(JSON.stringify(partial)).not.toContain('改选乙');
    expect(JSON.stringify(partial)).not.toContain('grd-01');
    expect(partial.counts?.map(c => c[1])).toEqual([0,0,2]);
    const final = cardContents({ ...data, task:{ ...task, id: 'SENSITIVE_ID' } },12,'zh',false);
    expect(final.sections.map(s => s.title)).toHaveLength(3);
    expect(final.sections[1].text).toContain('改选乙');
    expect(JSON.stringify(final)).not.toMatch(/SENSITIVE_ID|cell-0/);
    expect(final.counts?.map(c=>c[1])).toEqual([2,0,2]);
    expect(final.workerCount).toBe(7);
  });
  it('shows elapsed durations including an hour rollover and tolerates minor clock skew', () => {
    expect(duration('2026-01-01T00:01:00Z','2026-01-01T01:02:03Z')).toBe('01:01:03');
    expect(duration(frames[2].at,frames[0].at)).toBe('00:00');
  });
});

describe('replay API boundary', () => {
  it('preserves progress across a page with no readable records', () => {
    const head = mergePage({ ...page, frames: frames.slice(0,2), next_after: 2 },task.id);
    const mid = mergePage({ ...page, frames: [], next_after: 5, skipped: 1, earlier: 2 }, task.id, head);
    const tail = mergePage({ ...page, frames: frames.slice(5), earlier: 1 }, task.id, mid);
    expect(tail.frames).toEqual([...frames.slice(0,2), ...frames.slice(5)]);
    expect(tail.earlier).toBe(3);
    expect(tail.skipped).toBe(1);
    expect(tail.next_after).toBeNull();
    expect(() => mergePage(page,task.id,tail)).toThrow();
  });
  it('rejects visibility changes, cursor loops, duplicates and data from another task', () => {
    const head = mergePage({ ...page, frames: frames.slice(0,3), next_after: 3 },task.id);
    for (const bad of [
      { through: 15 }, { snapshot: 'b'.repeat(64) }, { task: {...task, policy_version: 3} },
      { next_after: 3 }, { next_after: 13 }, { frames: frames.slice(2) }, { next_after: 9 },
    ]) expect(() => mergePage({ ...page, frames: frames.slice(3), ...bad }, task.id, head)).toThrow();
    expect(() => mergePage(page,'another-mission')).toThrow();
  });
  it('does not turn malformed network responses into a demo', () => {
    for (const invalid of [
      null, {}, { ...page, schema: 'other' }, { ...page, frames: [vote, first] },
      { ...page, frames: [{...vote, issues:{}}] }, { ...page, frames:[{...vote, weight:NaN}] },
      { ...page, frames: [{...first, quorum:0}] }, { ...page, frames: [{...first, at:'bogus'}] },
    ]) expect(() => mergePage(invalid,task.id)).toThrow();
  });
});
