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
  { key: 'theme', label: "Theme", group: 'Look', kind: 'choice', options: [{ value: 'night', label: "Night" }, { value: 'day', label: "Day" }] },
  { key: 'renderer', label: "Renderer", group: 'Look', kind: 'choice', options: [{ value: '3d', label: "3D hive" }, { value: '2d', label: "2D map" }], hint: "3D requires WebGL2. Falls back to 2D automatically." },
  { key: 'bloom', label: "Bloom", group: 'Look', kind: 'range', min: 0, max: 2.5, step: 0.05, format: x, hint: "3D only · light bleeding from bright edges" },
  { key: 'cellGlow', label: "Cell glow", group: 'Look', kind: 'range', min: 0, max: 2, step: 0.05, format: x },
  { key: 'cellGap', label: "Cell spacing", group: 'Look', kind: 'range', min: 0, max: 0.3, step: 0.01, format: pct },
  { key: 'honeyFill', label: "Progress fills cells", group: 'Look', kind: 'toggle', hint: "Task progress rises inside each cell" },
  { key: 'labels', label: "Cell labels", group: 'Look', kind: 'choice', options: [{ value: 'auto', label: "Auto" }, { value: 'always', label: "Always" }, { value: 'off', label: "Close" }] },
  { key: 'showSpare', label: "Show spare capacity", group: 'Look', kind: 'toggle', hint: "Outline empty cells around the colony" },
  { key: 'lattice', label: "Backdrop lattice", group: 'Look', kind: 'range', min: 0, max: 1, step: 0.05, format: pct },
  { key: 'vignette', label: "Vignette", group: 'Look', kind: 'range', min: 0, max: 1, step: 0.05, format: pct },
  { key: 'grain', label: "Film grain", group: 'Look', kind: 'range', min: 0, max: 0.6, step: 0.02, format: pct },
  { key: 'motes', label: "Drifting motes", group: 'Look', kind: 'range', min: 0, max: 600, step: 10 },

  { key: 'director', label: "Auto director", group: 'Motion', kind: 'toggle', hint: "Camera follows the busiest agents" },
  { key: 'orbit', label: "Camera drift", group: 'Motion', kind: 'range', min: 0, max: 1, step: 0.05, format: pct, hint: "3D only · slow orbit between shots" },
  { key: 'directorPace', label: "Shot length", group: 'Motion', kind: 'range', min: 4, max: 24, step: 0.5, unit: 's' },
  { key: 'directorDepth', label: "Close-up depth", group: 'Motion', kind: 'range', min: 1.2, max: 3.5, step: 0.05, format: x },
  { key: 'animSpeed', label: "Animation speed", group: 'Motion', kind: 'range', min: 0.4, max: 2, step: 0.05, format: x },

  { key: 'flightSpeed', label: "Message speed", group: 'Traffic', kind: 'range', min: 0.4, max: 2.5, step: 0.05, format: x },
  { key: 'trailLength', label: "Trail length", group: 'Traffic', kind: 'range', min: 0.1, max: 1, step: 0.02, format: pct },
  { key: 'messageGlow', label: "Message glow", group: 'Traffic', kind: 'range', min: 0, max: 2, step: 0.05, format: x },
  { key: 'swarm', label: "Swarm density", group: 'Traffic', kind: 'range', min: 0, max: 2, step: 0.05, format: x, hint: "3D only · particles buzzing around working agents" },
  { key: 'heartbeatWave', label: "Heartbeat waves", group: 'Traffic', kind: 'toggle', hint: "Orchestrator pulses ripple through the comb" },

  { key: 'fieldStrength', label: "Trace intensity", group: 'Field', kind: 'range', min: 0, max: 2, step: 0.05, format: x, hint: "Activity leaves a fading heat trace" },
  { key: 'fieldPersistence', label: "Trace memory", group: 'Field', kind: 'range', min: 0.2, max: 4, step: 0.1, unit: 's' },
  { key: 'fieldSpread', label: "Trace spread", group: 'Field', kind: 'range', min: 0, max: 1, step: 0.05, format: pct },

  { key: 'simSpeed', label: "Simulation speed", group: 'System', kind: 'range', min: 0.25, max: 3, step: 0.05, format: x, hint: "Simulator only" },
  { key: 'workload', label: "Auto objectives", group: 'System', kind: 'range', min: 0, max: 5, step: 1, hint: "Simulator only · 0 = idle until you submit one" },
  { key: 'quality', label: "Render quality", group: 'System', kind: 'choice', options: [{ value: 'auto', label: "Auto" }, { value: 'high', label: "High" }, { value: 'low', label: "Low" }] },
  { key: 'maxDpr', label: "Max pixel ratio", group: 'System', kind: 'range', min: 1, max: 2, step: 0.25, format: x },
  { key: 'sound', label: "Sonification", group: 'System', kind: 'toggle', hint: "Soft synthesized tones for key events · off by default" },
  { key: 'volume', label: "Volume", group: 'System', kind: 'range', min: 0, max: 1, step: 0.05, format: pct },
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
  { id: 'showcase', name: "Showcase", blurb: "Rich motion for demos", values: DEFAULTS },
  {
    id: 'calm',
    name: "Calm",
    blurb: "Slow, low-motion, easy on the eyes",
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
    name: "Work",
    blurb: "Dense labels, steady camera",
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
    name: "Projector",
    blurb: "Light theme, high contrast",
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

const KEY = import.meta.env.MODE === 'offline' ? 'autonomous-hive.demo.settings.v1' : 'alveary.settings.v1';
const MINE_KEY = import.meta.env.MODE === 'offline' ? 'autonomous-hive.demo.mine.v1' : 'alveary.mine.v1';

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
