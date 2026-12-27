import type { Command, CommandResult, HiveEvent } from '../protocol/schema';

export type ConnectionStatus = 'idle' | 'connecting' | 'open' | 'reconnecting' | 'closed' | 'error';

export interface TransportInfo {
  kind: 'mock' | 'websocket';
  /** Human label shown in the UI, e.g. "In-browser simulator" or a host name. */
  label: string;
  /** Capabilities that only make sense for some sources. */
  canPause: boolean;
  canSetSpeed: boolean;
  canSetWorkload: boolean;
  /** REST base of a hive backend ('' = same origin). Present only for the hive backend. */
  api?: string;
}

/**
 * Everything the console needs from a data source.
 * Implement this to plug the console into any backend.
 */
export interface HiveTransport {
  readonly info: TransportInfo;
  connect(): void;
  disconnect(): void;
  /** Ordered, validated protocol events (including snapshots). */
  onEvent(cb: (e: HiveEvent) => void): () => void;
  onStatus(cb: (status: ConnectionStatus, detail?: string) => void): () => void;
  /** Send an operator command. Never rejects: failures resolve with ok=false. */
  send(cmd: Command): Promise<CommandResult>;
  /** Start over with a fresh snapshot (after signing in or out). */
  reconnect?(): void;
  /** Code of the last server error frame, e.g. "unauthorized". */
  readonly lastErrorCode?: string | null;
  setPaused?(paused: boolean): void;
  setSpeed?(multiplier: number): void;
  setWorkload?(objectives: number): void;
}

export class Emitter<T extends unknown[]> {
  private fns = new Set<(...a: T) => void>();
  on(fn: (...a: T) => void) {
    this.fns.add(fn);
    return () => {
      this.fns.delete(fn);
    };
  }
  emit(...a: T) {
    for (const fn of this.fns) {
      try {
        fn(...a);
      } catch (err) {
        console.error('[alveary] listener failed', err);
      }
    }
  }
}

export function requestId(): string {
  try {
    return crypto.randomUUID();
  } catch {
    return `r-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  }
}
