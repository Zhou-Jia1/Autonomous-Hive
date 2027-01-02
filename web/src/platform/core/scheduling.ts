// Shift auto-scheduling. Deterministic constructive heuristic + local repair.
// Inputs: staff, shifts, date range, per-shift coverage, approved leave,
// holidays, locked (manual) entries. Hard constraints: one shift per person
// per day, no work on approved leave, minimum rest between shifts, maximum
// consecutive working days, never overwrite locked entries. Preferences
// (soft): balance total shifts, balance night shifts, balance weekends.
// Not adaptive/learning: the same input always yields the same output.

export interface ShiftDef { id: string; code: string; start: string; end: string; overnight: boolean; hours: number }
export interface Assignment { user: string; date: string; shift: string; locked?: boolean; source: "auto" | "manual" | "locked" }
export interface ScheduleInput {
  staff: Array<{ id: string; name: string }>;
  shifts: ShiftDef[];
  from: string;
  days: number;
  coverage: Record<string, number>;
  leave: Array<{ user: string; from: string; to: string }>;
  holidays: string[];
  locked: Assignment[];
  rules: { minRestHours: number; maxConsecutive: number; skipHolidays: boolean };
}
export interface Explanation { user: string; date: string; shift: string; reason: string }
export interface Unmet { date: string; shift: string; needed: number; assigned: number; why: string }
export interface ScheduleResult {
  assignments: Assignment[];
  explanations: Explanation[];
  unmet: Unmet[];
  violations: string[];
  metrics: { coverage: number; fairness_sd: number; night_sd: number; weekend_sd: number; hard_violations: number; per_user: Record<string, { total: number; night: number; weekend: number; hours: number }> };
  algorithm: string;
}

const addDays = (d: string, n: number) => new Date(Date.parse(d) + n * 86400000).toISOString().slice(0, 10);
const minutes = (t: string) => { const [h, m] = t.split(":").map(Number); return h * 60 + m; };
const isWeekend = (d: string) => { const w = new Date(`${d}T00:00:00Z`).getUTCDay(); return w === 0 || w === 6; };

/** Absolute start/end in minutes since epoch-day for rest checks. */
function span(date: string, s: ShiftDef): [number, number] {
  const base = Date.parse(`${date}T00:00:00Z`) / 60000;
  const start = base + minutes(s.start);
  let end = base + minutes(s.end);
  if (s.overnight || end <= start) end += 1440;
  return [start, end];
}

export function restOk(a: { date: string; shift: ShiftDef }, b: { date: string; shift: ShiftDef }, minRestHours: number): boolean {
  const [as, ae] = span(a.date, a.shift);
  const [bs, be] = span(b.date, b.shift);
  const gap = as < bs ? bs - ae : as - be;
  return gap >= minRestHours * 60;
}

export function autoSchedule(input: ScheduleInput): ScheduleResult {
  const dates = Array.from({ length: input.days }, (_, i) => addDays(input.from, i)).filter((d) => !(input.rules.skipHolidays && input.holidays.includes(d)));
  const byCode = new Map(input.shifts.map((s) => [s.id, s]));
  const out: Assignment[] = input.locked.map((a) => ({ ...a, locked: true, source: "locked" as const }));
  const explanations: Explanation[] = [];
  const unmet: Unmet[] = [];
  const onLeave = (u: string, d: string) => input.leave.some((l) => l.user === u && l.from <= d && l.to >= d);
  const load = (u: string) => out.filter((a) => a.user === u).length;
  const nights = (u: string) => out.filter((a) => a.user === u && byCode.get(a.shift)?.overnight).length;
  const weekends = (u: string) => out.filter((a) => a.user === u && isWeekend(a.date)).length;
  const consecutive = (u: string, d: string) => {
    let n = 0;
    for (let k = 1; k <= input.rules.maxConsecutive; k++) { if (out.some((a) => a.user === u && a.date === addDays(d, -k))) n++; else break; }
    let m = 0;
    for (let k = 1; k <= input.rules.maxConsecutive; k++) { if (out.some((a) => a.user === u && a.date === addDays(d, k))) m++; else break; }
    return n + m + 1;
  };
  const restAround = (u: string, d: string, s: ShiftDef) => out.filter((a) => a.user === u && Math.abs(Date.parse(a.date) - Date.parse(d)) <= 86400000 && a.date !== d).every((a) => restOk({ date: a.date, shift: byCode.get(a.shift)! }, { date: d, shift: s }, input.rules.minRestHours));
  // Nights first (hardest to cover), then the rest; dates in order.
  const order = [...input.shifts].sort((a, b) => Number(b.overnight) - Number(a.overnight));
  for (const d of dates) {
    for (const s of order) {
      const need = input.coverage[s.code] ?? 0;
      let have = out.filter((a) => a.date === d && a.shift === s.id).length;
      while (have < need) {
        const candidates = input.staff.filter((p) => !out.some((a) => a.user === p.id && a.date === d));
        const reasons: Record<string, number> = {};
        const feasible = candidates.filter((p) => {
          if (onLeave(p.id, d)) { reasons["请假"] = (reasons["请假"] ?? 0) + 1; return false; }
          if (consecutive(p.id, d) > input.rules.maxConsecutive) { reasons[`连续上班超过 ${input.rules.maxConsecutive} 天`] = (reasons[`连续上班超过 ${input.rules.maxConsecutive} 天`] ?? 0) + 1; return false; }
          if (!restAround(p.id, d, s)) { reasons[`班间休息不足 ${input.rules.minRestHours} 小时`] = (reasons[`班间休息不足 ${input.rules.minRestHours} 小时`] ?? 0) + 1; return false; }
          return true;
        });
        if (!feasible.length) {
          const busy = input.staff.length - candidates.length;
          unmet.push({ date: d, shift: s.code, needed: need, assigned: have, why: `无可用人员（已排其他班 ${busy}${Object.entries(reasons).map(([k, v]) => `；${k} ${v}`).join("")}）` });
          break;
        }
        // Soft objective: fewest total shifts, then fewest nights (for night shifts), then fewest weekends, then id (deterministic).
        feasible.sort((a, b) => load(a.id) - load(b.id) || (s.overnight ? nights(a.id) - nights(b.id) : 0) || (isWeekend(d) ? weekends(a.id) - weekends(b.id) : 0) || a.id.localeCompare(b.id));
        const pick = feasible[0];
        out.push({ user: pick.id, date: d, shift: s.id, source: "auto" });
        explanations.push({ user: pick.id, date: d, shift: s.code, reason: `可用 ${feasible.length} 人中当前排班最少（${load(pick.id) - 1} 班${s.overnight ? `，夜班 ${nights(pick.id) - 1}` : ""}${isWeekend(d) ? `，周末 ${weekends(pick.id) - 1}` : ""}），满足休息与连续上班约束` });
        have++;
      }
    }
  }
  const violations = validateSchedule(out, input);
  const perUser: ScheduleResult["metrics"]["per_user"] = {};
  for (const p of input.staff) perUser[p.id] = { total: load(p.id), night: nights(p.id), weekend: weekends(p.id), hours: out.filter((a) => a.user === p.id).reduce((s, a) => s + (byCode.get(a.shift)?.hours ?? 0), 0) };
  const sd = (xs: number[]) => { const m = xs.reduce((s, x) => s + x, 0) / (xs.length || 1); return Math.round(Math.sqrt(xs.reduce((s, x) => s + (x - m) ** 2, 0) / (xs.length || 1)) * 100) / 100; };
  const required = dates.length * Object.values(input.coverage).reduce((s, x) => s + x, 0);
  const covered = dates.reduce((s, d) => s + input.shifts.reduce((t, sh) => t + Math.min(input.coverage[sh.code] ?? 0, out.filter((a) => a.date === d && a.shift === sh.id).length), 0), 0);
  return {
    assignments: out, explanations, unmet, violations,
    metrics: { coverage: required ? Math.round((covered / required) * 1000) / 10 : 100, fairness_sd: sd(Object.values(perUser).map((x) => x.total)), night_sd: sd(Object.values(perUser).map((x) => x.night)), weekend_sd: sd(Object.values(perUser).map((x) => x.weekend)), hard_violations: violations.length, per_user: perUser },
    algorithm: "确定性构造启发式 v1：先夜班后白班，按“总班数→夜班数→周末数→工号”择优；硬约束不可违反，覆盖不足时明确报告不可行原因",
  };
}

/** Hard-constraint validator (also used for manual edits and swaps). */
export function validateSchedule(assignments: Assignment[], input: Pick<ScheduleInput, "shifts" | "leave" | "rules">): string[] {
  const byCode = new Map(input.shifts.map((s) => [s.id, s]));
  const problems: string[] = [];
  const byUser = new Map<string, Assignment[]>();
  for (const a of assignments) byUser.set(a.user, [...(byUser.get(a.user) ?? []), a]);
  for (const [user, list] of byUser) {
    const sorted = list.slice().sort((a, b) => a.date.localeCompare(b.date));
    const seen = new Set<string>();
    for (const a of sorted) {
      if (seen.has(a.date)) problems.push(`${user} 在 ${a.date} 有多个班次`);
      seen.add(a.date);
      if (input.leave.some((l) => l.user === user && l.from <= a.date && l.to >= a.date)) problems.push(`${user} 在 ${a.date} 已批准请假但被排班`);
    }
    for (let i = 1; i < sorted.length; i++) {
      const prev = sorted[i - 1];
      const cur = sorted[i];
      const ps = byCode.get(prev.shift);
      const cs = byCode.get(cur.shift);
      if (ps && cs && Date.parse(cur.date) - Date.parse(prev.date) <= 86400000 && !restOk({ date: prev.date, shift: ps }, { date: cur.date, shift: cs }, input.rules.minRestHours)) problems.push(`${user} ${prev.date}→${cur.date} 班间休息不足 ${input.rules.minRestHours} 小时`);
    }
    let run = 1;
    for (let i = 1; i < sorted.length; i++) {
      run = Date.parse(sorted[i].date) - Date.parse(sorted[i - 1].date) === 86400000 ? run + 1 : 1;
      if (run > input.rules.maxConsecutive) { problems.push(`${user} 截至 ${sorted[i].date} 连续上班 ${run} 天`); break; }
    }
  }
  return problems;
}
