import type { AgentState, Caste } from '../../protocol/schema';

export const CASTE_META: Record<Caste, { label: string; one: string; role: string }> = {
  orchestrator: { label: "协调蜂", one: "协调蜂", role: "规划与协调" },
  scout: { label: "侦察蜂", one: "侦察蜂", role: "研究与检索" },
  forager: { label: "采集蜂", one: "采集蜂", role: "工具执行" },
  builder: { label: "构建蜂", one: "构建蜂", role: "综合交付" },
  guard: { label: "验证蜂", one: "验证蜂", role: "独立验证" },
  keeper: { label: "记忆蜂", one: "记忆蜂", role: "经验记忆" },
};

export const CASTE_ORDER: Caste[] = ['orchestrator', 'scout', 'forager', 'builder', 'guard', 'keeper'];

export const STATE_LABEL: Record<AgentState, string> = {
  idle: "空闲",
  thinking: "分析中",
  acting: "执行中",
  waiting: "等待中",
  blocked: "已阻塞",
  paused: "已暂停",
  offline: "离线",
};

export const PHASE_LABEL: Record<Caste, string> = {
  orchestrator: "规划",
  scout: "调查",
  forager: "采集",
  builder: "构建",
  guard: "验证",
  keeper: "归档",
};

export function fmtNum(n: number): string {
  if (!Number.isFinite(n)) return '—';
  const a = Math.abs(n);
  if (a >= 1e8) return `${(n / 1e8).toFixed(1)}亿`;
  if (a >= 1e4) return `${(n / 1e4).toFixed(1)}万`;
  if (a >= 1000) return `${(n / 1e3).toFixed(2)}千`;
  return `${Math.round(n)}`;
}

export function fmtMs(ms: number): string {
  if (!ms) return '—';
  if (ms < 1000) return `${Math.round(ms)}毫秒`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}秒`;
  const seconds = Math.round(ms / 1000);
  return `${Math.floor(seconds / 60)}分${String(seconds % 60).padStart(2, '0')}秒`;
}

export function fmtClock(ts: number): string {
  const d = new Date(ts);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`;
}

export function fmtPct(v: number): string {
  return `${(v * 100).toFixed(v < 0.1 ? 1 : 0)}%`;
}
