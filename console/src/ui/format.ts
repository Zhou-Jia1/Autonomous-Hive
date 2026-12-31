import type { AgentState, Caste } from '../protocol/schema';

export const CASTE_META: Record<Caste, { label: string; one: string; role: string }> = {
  orchestrator: { label: "Orchestrator", one: "Orchestrator", role: "Planning" },
  scout: { label: "Scout", one: "Scout", role: "Research" },
  forager: { label: "Forager", one: "Forager", role: "Tools" },
  builder: { label: "Builder", one: "Builder", role: "Synthesis" },
  guard: { label: "Guard", one: "Guard", role: "Verification" },
  keeper: { label: "Keeper", one: "Keeper", role: "Memory" },
};

export const CASTE_ORDER: Caste[] = ['orchestrator', 'scout', 'forager', 'builder', 'guard', 'keeper'];

export const STATE_LABEL: Record<AgentState, string> = {
  idle: "Idle",
  thinking: "Thinking",
  acting: "Running",
  waiting: "Waiting",
  blocked: "Blocked",
  paused: "Paused",
  offline: "Offline",
};

export const PHASE_LABEL: Record<Caste, string> = {
  orchestrator: "Plan",
  scout: "Survey",
  forager: "Gather",
  builder: "Build",
  guard: "Verify",
  keeper: "Archive",
};

export function fmtNum(n: number): string {
  if (!Number.isFinite(n)) return '—';
  const a = Math.abs(n);
  if (a >= 1e9) return `${(n / 1e9).toFixed(1)}B`;
  if (a >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (a >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
  return `${Math.round(n)}`;
}

export function fmtMs(ms: number): string {
  if (!ms) return '—';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const seconds = Math.round(ms / 1000);
  return `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, '0')}s`;
}

export function fmtClock(ts: number): string {
  const d = new Date(ts);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`;
}

export function fmtPct(v: number): string {
  return `${(v * 100).toFixed(v < 0.1 ? 1 : 0)}%`;
}
