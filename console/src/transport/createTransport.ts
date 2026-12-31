import { MockTransport } from './MockTransport';
import { WebSocketTransport } from './WebSocketTransport';
import type { HiveTransport } from './types';

export interface TransportChoice {
  transport: HiveTransport;
  /** Set when the requested source could not be used. */
  warning?: string;
}

/**
 * Picks the data source from the URL or build-time env:
 *   ?source=mock[&seed=42]                      in-browser simulator (explicit only)
 *   ?source=ws&url=wss://host/hive              live cluster
 *   VITE_HIVE_SOURCE=ws  VITE_HIVE_WS_URL=...    same, baked at build time
 *   ?source=hive                                the autonomous-hive backend serving this page (default)
 *                                               (or proxied to it in development)
 */
export function createTransport(search: string): TransportChoice {
  const q = new URLSearchParams(search);
  const env = import.meta.env;
  const source = (q.get('source') ?? env.VITE_HIVE_SOURCE ?? 'hive').toLowerCase();

  if (source === 'hive') {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
    return {
      transport: new WebSocketTransport({
        url: `${scheme}://${location.host}/api/hive/ws`,
        label: "Hive backend",
        api: '',
      }),
    };
  }

  if (source === 'ws') {
    const url = q.get('url') ?? env.VITE_HIVE_WS_URL;
    if (url) {
      try {
        const trusted = String(env.VITE_HIVE_TRUSTED_HOSTS ?? 'localhost,127.0.0.1,[::1]')
          .split(',')
          .map((s: string) => s.trim())
          .filter(Boolean);
        return { transport: new WebSocketTransport({ url, trustedHosts: trusted }) };
      } catch (err) {
        return { transport: mock(q), warning: `Invalid WebSocket URL (${(err as Error).message}). Using the simulator.` };
      }
    }
    return { transport: mock(q), warning: "No WebSocket URL given. Using the simulator." };
  }
  return { transport: mock(q) };
}

function mock(q: URLSearchParams) {
  const seedParam = Number(q.get('seed'));
  const seed = Number.isFinite(seedParam) && seedParam > 0 ? seedParam : Math.floor(Math.random() * 1e9);
  return new MockTransport({ seed, clusterName: q.get('cluster') ?? undefined });
}
