import type { HiveEvent } from '../../protocol/schema';
import type { VisualSettings } from '../state/settings';

export interface Insets {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

export interface RendererHooks {
  onHover?(id: string | null, x: number, y: number): void;
  onSelect?(id: string | null): void;
  onManual?(): void;
}

/** What the React stage needs from any visual engine (2D canvas or WebGL). */
export interface StageRenderer {
  start(): void;
  pause(): void;
  dispose(): void;
  setSettings(s: VisualSettings): void;
  setInsets(i: Insets): void;
  setSelected(id: string | null): void;
  setHighlight(id: string | null): void;
  focusAgent(id: string, depth?: number): void;
  fit(): void;
  zoomBy(f: number): void;
  ingest(e: HiveEvent): void;
}

export function webgl2Available(): boolean {
  try {
    const c = document.createElement('canvas');
    return !!c.getContext('webgl2');
  } catch {
    return false;
  }
}
