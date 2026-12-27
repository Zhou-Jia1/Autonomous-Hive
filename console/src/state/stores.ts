import { create } from 'zustand';
import type { HiveEvent } from '../protocol/schema';
import type { ConnectionStatus, TransportInfo } from '../transport/types';
import { initialHiveState, reduceAll, type HiveState } from './reducer';
import {
  PRESETS,
  diffFrom,
  forgetStored,
  initialSettings,
  loadMine,
  saveMine,
  saveStored,
  type VisualSettings,
} from './settings';

/* ------------------------------------------------------------------ */
/* Hive data                                                           */
/* ------------------------------------------------------------------ */

interface HiveStore {
  hive: HiveState;
  connection: { status: ConnectionStatus; detail?: string; info: TransportInfo | null };
  apply(events: readonly HiveEvent[]): void;
  setConnection(status: ConnectionStatus, detail?: string): void;
  setInfo(info: TransportInfo): void;
}

export const useHive = create<HiveStore>((set) => ({
  hive: initialHiveState(),
  connection: { status: 'idle', info: null },
  apply: (events) => set((s) => ({ hive: reduceAll(s.hive, events) })),
  setConnection: (status, detail) => set((s) => ({ connection: { ...s.connection, status, detail } })),
  setInfo: (info) => set((s) => ({ connection: { ...s.connection, info } })),
}));

/* ------------------------------------------------------------------ */
/* UI state                                                            */
/* ------------------------------------------------------------------ */

export interface Toast {
  id: number;
  text: string;
  tone: 'info' | 'ok' | 'warn' | 'error';
}

export type Overlay = 'studio' | 'command' | 'help' | 'setup' | null;
export type MobileTab = 'colony' | 'feed' | 'objectives' | null;

interface UiStore {
  settings: VisualSettings;
  preset: string;
  mine: VisualSettings | null;
  selected: string | null;
  highlighted: string | null;
  overlay: Overlay;
  leftRail: boolean;
  rightRail: boolean;
  chrome: boolean;
  simPaused: boolean;
  deckOpen: boolean;
  mobileTab: MobileTab;
  toasts: Toast[];

  setSetting<K extends keyof VisualSettings>(key: K, value: VisualSettings[K]): void;
  applyPreset(id: string): void;
  importSettings(values: VisualSettings, preset?: string): void;
  saveAsMine(): void;
  forgetSaved(): void;
  select(id: string | null): void;
  highlight(id: string | null): void;
  open(o: Overlay): void;
  toggle(o: Exclude<Overlay, null>): void;
  setRails(left?: boolean, right?: boolean): void;
  setChrome(v: boolean): void;
  setSimPaused(v: boolean): void;
  toggleDeck(): void;
  setMobileTab(t: MobileTab): void;
  toast(text: string, tone?: Toast['tone']): void;
  dismiss(id: number): void;
}

const boot = initialSettings(typeof location !== 'undefined' ? location.search : '');
const kiosk = typeof location !== 'undefined' && new URLSearchParams(location.search).get('kiosk') === '1';
let toastId = 0;

const persist = (preset: string, values: VisualSettings) => saveStored({ preset, values });

export const presetValues = (id: string, mine: VisualSettings | null): VisualSettings | null =>
  id === 'mine' ? mine : (PRESETS.find((p) => p.id === id)?.values ?? null);

export const useUi = create<UiStore>((set, get) => ({
  settings: boot.values,
  preset: boot.preset,
  mine: loadMine(),
  selected: null,
  highlighted: null,
  overlay: null,
  leftRail: true,
  rightRail: true,
  chrome: !kiosk,
  simPaused: false,
  deckOpen: true,
  mobileTab: null,
  toasts: [],

  setSetting: (key, value) => {
    const settings = { ...get().settings, [key]: value };
    set({ settings });
    persist(get().preset, settings);
  },
  applyPreset: (id) => {
    const values = presetValues(id, get().mine);
    if (!values) return;
    set({ settings: { ...values }, preset: id });
    persist(id, values);
  },
  importSettings: (values, preset) => {
    const id = preset && presetValues(preset, get().mine) ? preset : 'custom';
    set({ settings: values, preset: id });
    persist(id, values);
  },
  saveAsMine: () => {
    const mine = { ...get().settings };
    saveMine(mine);
    set({ mine, preset: 'mine' });
    persist('mine', mine);
  },
  forgetSaved: () => {
    forgetStored();
    set({ mine: null, preset: get().preset === 'mine' ? 'custom' : get().preset });
  },
  select: (id) => set({ selected: id }),
  highlight: (id) => set({ highlighted: id }),
  open: (overlay) => set({ overlay }),
  toggle: (o) => set({ overlay: get().overlay === o ? null : o }),
  setRails: (left, right) =>
    set((s) => ({ leftRail: left ?? s.leftRail, rightRail: right ?? s.rightRail })),
  setChrome: (chrome) => set({ chrome }),
  setSimPaused: (simPaused) => set({ simPaused }),
  toggleDeck: () => set((s) => ({ deckOpen: !s.deckOpen })),
  setMobileTab: (mobileTab) => set({ mobileTab }),
  toast: (text, tone = 'info') => {
    const id = ++toastId;
    set((s) => ({ toasts: [...s.toasts.slice(-3), { id, text, tone }] }));
    setTimeout(() => get().dismiss(id), tone === 'error' ? 5200 : 3200);
  },
  dismiss: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
}));

/** Keys that differ from the active preset (shown as "modified" in Studio). */
export function modifiedKeys(): Set<string> {
  const { settings, preset, mine } = useUi.getState();
  const ref = presetValues(preset, mine);
  return new Set(ref ? diffFrom(settings, ref) : []);
}
