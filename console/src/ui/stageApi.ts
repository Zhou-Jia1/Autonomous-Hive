import type { Sonifier } from '../audio/sonifier';
import type { StageRenderer } from '../render/types';

/** Imperative handles shared between the stage and the rest of the UI. */
export const stage: { renderer: StageRenderer | null; sonifier: Sonifier | null } = {
  renderer: null,
  sonifier: null,
};

if (import.meta.env.DEV) (window as unknown as { __alveary: typeof stage }).__alveary = stage;

export function toggleFullscreen() {
  if (document.fullscreenElement) void document.exitFullscreen();
  else void document.documentElement.requestFullscreen?.().catch(() => undefined);
}
