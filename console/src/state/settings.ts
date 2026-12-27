/**
 * Visual + behaviour settings for the console ("Studio").
 * Persisted per browser as user preferences only — no analytics, no ids.
 */

export type ThemeName = 'night' | 'day';
export type LabelMode = 'auto' | 'always' | 'off';
export type QualityMode = 'auto' | 'high' | 'low';
export type RendererMode = '3d' | '2d';

export interface VisualSettings {
  theme: ThemeName;
  renderer: RendererMode;
  bloom: number;
  swarm: number;
  orbit: number;
  // motion
  simSpeed: number;
  animSpeed: number;
  director: boolean;
  directorPace: number;
  directorDepth: number;
  // comb
  cellGap: number;
  cellGlow: number;
  honeyFill: boolean;
  labels: LabelMode;
  showSpare: boolean;
  // traffic
  flightSpeed: number;
  trailLength: number;
  messageGlow: number;
  heartbeatWave: boolean;
  // field
  fieldStrength: number;
  fieldPersistence: number;
  fieldSpread: number;
  // atmosphere
  motes: number;
  lattice: number;
  vignette: number;
  grain: number;
  // system
  workload: number;
  quality: QualityMode;
  maxDpr: number;
  sound: boolean;
  volume: number;
}

export type SettingKey = keyof VisualSettings;
export type Group = 'Look' | 'Motion' | 'Traffic' | 'Field' | 'System';

interface Base<K extends SettingKey> {
  key: K;
  label: string;
  group: Group;
  hint?: string;
}
export interface RangeDef<K extends SettingKey = SettingKey> extends Base<K> {
  kind: 'range';
  min: number;
  max: number;
  step: number;
  unit?: string;
  format?: (v: number) => string;
}
export interface ToggleDef<K extends SettingKey = SettingKey> extends Base<K> {
  kind: 'toggle';
}
export interface ChoiceDef<K extends SettingKey = SettingKey> extends Base<K> {
  kind: 'choice';
  options: { value: string; label: string }[];
}
export type ParamDef = RangeDef | ToggleDef | ChoiceDef;

const x = (v: number) => `${v.toFixed(2)}×`;
const pct = (v: number) => `${Math.round(v * 100)}%`;

export const PARAMS: ParamDef[] = [
  { key: 'theme', label: "主题", group: 'Look', kind: 'choice', options: [{ value: 'night', label: "夜间" }, { value: 'day', label: "日间" }] },
  { key: 'renderer', label: "显示模式", group: 'Look', kind: 'choice', options: [{ value: '3d', label: "3D 蜂巢" }, { value: '2d', label: "二维地图" }], hint: "3D 需要 WebGL2，不支持时自动切换为二维地图" },
  { key: 'bloom', label: "泛光强度", group: 'Look', kind: 'range', min: 0, max: 2.5, step: 0.05, format: x, hint: "仅用于 3D：明亮边缘向外扩散的光晕" },
  { key: 'cellGlow', label: "蜂房亮度", group: 'Look', kind: 'range', min: 0, max: 2, step: 0.05, format: x },
  { key: 'cellGap', label: "蜂房间距", group: 'Look', kind: 'range', min: 0, max: 0.3, step: 0.01, format: pct },
  { key: 'honeyFill', label: "显示进度填充", group: 'Look', kind: 'toggle', hint: "蜂房内的填充高度表示任务进度" },
  { key: 'labels', label: "蜂房标签", group: 'Look', kind: 'choice', options: [{ value: 'auto', label: "自动" }, { value: 'always', label: "始终显示" }, { value: 'off', label: "关闭" }] },
  { key: 'showSpare', label: "显示空闲空间", group: 'Look', kind: 'toggle', hint: "显示蜂群外围的空蜂房轮廓" },
  { key: 'lattice', label: "背景网格", group: 'Look', kind: 'range', min: 0, max: 1, step: 0.05, format: pct },
  { key: 'vignette', label: "边缘暗角", group: 'Look', kind: 'range', min: 0, max: 1, step: 0.05, format: pct },
  { key: 'grain', label: "画面颗粒", group: 'Look', kind: 'range', min: 0, max: 0.6, step: 0.02, format: pct },
  { key: 'motes', label: "漂浮粒子数量", group: 'Look', kind: 'range', min: 0, max: 600, step: 10 },

  { key: 'director', label: "自动运镜", group: 'Motion', kind: 'toggle', hint: "镜头自动跟随最活跃的工蜂" },
  { key: 'orbit', label: "镜头缓慢旋转", group: 'Motion', kind: 'range', min: 0, max: 1, step: 0.05, format: pct, hint: "仅用于 3D：镜头切换之间缓慢环绕" },
  { key: 'directorPace', label: "镜头停留时间", group: 'Motion', kind: 'range', min: 4, max: 24, step: 0.5, unit: 's' },
  { key: 'directorDepth', label: "近景放大倍数", group: 'Motion', kind: 'range', min: 1.2, max: 3.5, step: 0.05, format: x },
  { key: 'animSpeed', label: "动画速度", group: 'Motion', kind: 'range', min: 0.4, max: 2, step: 0.05, format: x },

  { key: 'flightSpeed', label: "通信动画速度", group: 'Traffic', kind: 'range', min: 0.4, max: 2.5, step: 0.05, format: x },
  { key: 'trailLength', label: "轨迹长度", group: 'Traffic', kind: 'range', min: 0.1, max: 1, step: 0.02, format: pct },
  { key: 'messageGlow', label: "通信亮度", group: 'Traffic', kind: 'range', min: 0, max: 2, step: 0.05, format: x },
  { key: 'swarm', label: "蜂群粒子密度", group: 'Traffic', kind: 'range', min: 0, max: 2, step: 0.05, format: x, hint: "仅用于 3D：工作中工蜂周围的活动粒子" },
  { key: 'heartbeatWave', label: "心跳波纹", group: 'Traffic', kind: 'toggle', hint: "协调蜂的心跳会在蜂巢中形成波纹" },

  { key: 'fieldStrength', label: "活动痕迹强度", group: 'Field', kind: 'range', min: 0, max: 2, step: 0.05, format: x, hint: "工作活动会留下逐渐消退的热力痕迹" },
  { key: 'fieldPersistence', label: "活动痕迹时长", group: 'Field', kind: 'range', min: 0.2, max: 4, step: 0.1, unit: 's' },
  { key: 'fieldSpread', label: "活动痕迹范围", group: 'Field', kind: 'range', min: 0, max: 1, step: 0.05, format: pct },

  { key: 'simSpeed', label: "模拟速度", group: 'System', kind: 'range', min: 0.25, max: 3, step: 0.05, format: x, hint: "仅用于模拟器" },
  { key: 'workload', label: "模拟目标数量", group: 'System', kind: 'range', min: 0, max: 5, step: 1, hint: "仅用于模拟器；设为 0 时等待手动提交目标" },
  { key: 'quality', label: "渲染质量", group: 'System', kind: 'choice', options: [{ value: 'auto', label: "自动" }, { value: 'high', label: "高" }, { value: 'low', label: "低" }] },
  { key: 'maxDpr', label: "最大像素比例", group: 'System', kind: 'range', min: 1, max: 2, step: 0.25, format: x },
  { key: 'sound', label: "声音提示", group: 'System', kind: 'toggle', hint: "关键事件使用轻柔的合成提示音，默认关闭" },
  { key: 'volume', label: "音量", group: 'System', kind: 'range', min: 0, max: 1, step: 0.05, format: pct },
];

export const GROUPS: Group[] = ['Look', 'Motion', 'Traffic', 'Field', 'System'];

export const DEFAULTS: VisualSettings = {
  theme: 'night',
  renderer: '3d',
  bloom: 1,
  swarm: 1,
  orbit: 0.5,
  simSpeed: 1,
  animSpeed: 1,
  director: true,
  directorPace: 8,
  directorDepth: 2.4,
  cellGap: 0.08,
  cellGlow: 1,
  honeyFill: true,
  labels: 'auto',
  showSpare: true,
  flightSpeed: 1,
  trailLength: 0.42,
  messageGlow: 1,
  heartbeatWave: true,
  fieldStrength: 1,
  fieldPersistence: 1.6,
  fieldSpread: 0.45,
  motes: 260,
  lattice: 0.45,
  vignette: 0.6,
  grain: 0.12,
  workload: 3,
  quality: 'auto',
  maxDpr: 2,
  sound: false,
  volume: 0.5,
};

export interface Preset {
  id: string;
  name: string;
  blurb: string;
  values: VisualSettings;
}

export const PRESETS: Preset[] = [
  { id: 'showcase', name: "展示", blurb: "适合演示的丰富动态效果", values: DEFAULTS },
  {
    id: 'calm',
    name: "舒缓",
    blurb: "节奏缓慢、动态较少，适合长时间查看",
    values: {
      ...DEFAULTS,
      simSpeed: 0.6,
      animSpeed: 0.7,
      directorPace: 16,
      directorDepth: 1.7,
      trailLength: 0.3,
      heartbeatWave: false,
      fieldStrength: 0.6,
      motes: 80,
      grain: 0,
      workload: 1,
      orbit: 0.2,
      swarm: 0.6,
      bloom: 0.8,
    },
  },
  {
    id: 'ops',
    name: "工作",
    blurb: "清晰标签和稳定视角",
    values: {
      ...DEFAULTS,
      director: false,
      labels: 'always',
      cellGlow: 0.7,
      fieldStrength: 0.5,
      motes: 0,
      grain: 0,
      vignette: 0.25,
      workload: 4,
      simSpeed: 1.2,
      orbit: 0,
      bloom: 0.6,
      swarm: 0.5,
    },
  },
  {
    id: 'projector',
    name: "投影",
    blurb: "明亮主题与高对比度",
    values: {
      ...DEFAULTS,
      theme: 'day',
      labels: 'always',
      cellGlow: 0.8,
      motes: 0,
      grain: 0,
      vignette: 0,
      lattice: 0.6,
      directorDepth: 2,
      bloom: 0.4,
    },
  },
];

/** Clamp / coerce arbitrary input (imports, storage) into valid settings. */
export function sanitizeSettings(input: unknown, base: VisualSettings = DEFAULTS): VisualSettings {
  const out: VisualSettings = { ...base };
  if (!input || typeof input !== 'object') return out;
  const src = input as Record<string, unknown>;
  const o = out as unknown as Record<string, unknown>;
  for (const p of PARAMS) {
    const v = src[p.key];
    if (v === undefined) continue;
    if (p.kind === 'range' && typeof v === 'number' && Number.isFinite(v)) {
      o[p.key] = Math.min(p.max, Math.max(p.min, v));
    } else if (p.kind === 'toggle' && typeof v === 'boolean') {
      o[p.key] = v;
    } else if (p.kind === 'choice' && typeof v === 'string' && p.options.some((opt) => opt.value === v)) {
      o[p.key] = v;
    }
  }
  return out;
}

export function diffFrom(a: VisualSettings, b: VisualSettings): SettingKey[] {
  return (Object.keys(a) as SettingKey[]).filter((k) => a[k] !== b[k]);
}

/* ------------------------------------------------------------------ */
/* Persistence (localStorage, preferences only)                        */
/* ------------------------------------------------------------------ */

const KEY = 'alveary.settings.v1';
const MINE_KEY = 'alveary.mine.v1';

export interface StoredSettings {
  preset: string;
  values: VisualSettings;
}

function read(key: string): unknown {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function loadStored(): StoredSettings | null {
  const raw = read(KEY) as Partial<StoredSettings> | null;
  if (!raw || typeof raw !== 'object') return null;
  return { preset: typeof raw.preset === 'string' ? raw.preset : 'custom', values: sanitizeSettings(raw.values) };
}

export function saveStored(s: StoredSettings) {
  try {
    localStorage.setItem(KEY, JSON.stringify(s));
  } catch {
    /* storage unavailable: settings stay in memory */
  }
}

export function loadMine(): VisualSettings | null {
  const raw = read(MINE_KEY);
  return raw ? sanitizeSettings(raw) : null;
}

export function saveMine(v: VisualSettings) {
  try {
    localStorage.setItem(MINE_KEY, JSON.stringify(v));
  } catch {
    /* ignore */
  }
}

export function forgetStored() {
  try {
    localStorage.removeItem(KEY);
    localStorage.removeItem(MINE_KEY);
  } catch {
    /* ignore */
  }
}

export function prefersReducedMotion(): boolean {
  try {
    return matchMedia('(prefers-reduced-motion: reduce)').matches;
  } catch {
    return false;
  }
}

/** URL ?preset= wins, then the saved session, then reduced-motion, then Showcase. */
export function initialSettings(search: string): StoredSettings {
  const q = new URLSearchParams(search);
  const mine = loadMine();
  const want = (q.get('preset') || '').toLowerCase();
  const fromUrl = want === 'mine' && mine ? mine : PRESETS.find((p) => p.id === want)?.values;
  let result: StoredSettings;
  if (fromUrl) result = { preset: want, values: fromUrl };
  else {
    const stored = loadStored();
    if (stored) result = stored;
    else if (prefersReducedMotion()) result = { preset: 'calm', values: { ...PRESETS[1].values, director: false, motes: 0 } };
    else result = { preset: mine ? 'mine' : 'showcase', values: mine ?? DEFAULTS };
  }
  const theme = q.get('theme');
  if (theme === 'day' || theme === 'night') result = { ...result, values: { ...result.values, theme } };
  return result;
}
