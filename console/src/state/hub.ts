import { createContext, useContext } from 'react';
import type { Command, CommandResult, HiveEvent } from '../protocol/schema';
import type { HiveTransport } from '../transport/types';
import { useHive, useUi } from './stores';
import { telemetry } from './telemetry';
import { systemText } from '../i18n/zh';
import { accountScope, useAccount } from './account';

type Listener = (e: HiveEvent) => void;

/**
 * Fans protocol events out to:
 *  - the renderer / sonifier, immediately (for precise animation timing)
 *  - the React store, batched (~12 Hz) so the DOM is not re-rendered per event
 */
export class HiveHub {
  readonly transport: HiveTransport;
  private listeners = new Set<Listener>();
  private pending: HiveEvent[] = [];
  private flushTimer: ReturnType<typeof setTimeout> | null = null;
  private offs: (() => void)[] = [];
  private started = false;
  private identityEpoch = 0;
  private awaitingSnapshot = false;

  constructor(transport: HiveTransport) {
    this.transport = transport;
    this.awaitingSnapshot = transport.info.api !== undefined;
    useHive.getState().setInfo(transport.info);
    this.offs.push(
      transport.onEvent((e) => this.ingest(e)),
      transport.onStatus((s, d) => useHive.getState().setConnection(s, d)),
    );
    if (transport.info.api !== undefined) this.offs.push(useAccount.subscribe((account, previous) => {
      if (accountScope(account) === accountScope(previous)) return;
      this.clearPending();
      this.transport.disconnect();
      if (this.started && account.status === 'signed-in') this.reconnect();
    }));
  }

  start() {
    if (this.started) return;
    this.started = true;
    if (this.transport.info.api !== undefined && useAccount.getState().status !== 'signed-in') return;
    this.transport.connect();
  }

  stop() {
    this.started = false;
    this.clearPending();
    this.transport.disconnect();
    this.offs.forEach((f) => f());
    this.offs = [];
  }

  /** Reconnect from scratch (a different account may see a different colony). */
  reconnect() {
    this.clearPending();
    if (this.transport.info.api !== undefined && useAccount.getState().status === 'signed-out') {
      this.transport.disconnect();
      return;
    }
    if (this.transport.reconnect) this.transport.reconnect();
    else {
      this.transport.disconnect();
      this.transport.connect();
    }
  }

  subscribe(fn: Listener) {
    this.listeners.add(fn);
    return () => {
      this.listeners.delete(fn);
    };
  }

  private ingest(e: HiveEvent) {
    if (this.transport.info.api !== undefined && useAccount.getState().status !== 'signed-in') return;
    if (this.awaitingSnapshot && e.type !== 'cluster.snapshot') return;
    if (e.type === 'cluster.snapshot') {
      // A snapshot replaces pending deltas from the previous authorization view.
      this.pending = [];
      if (this.flushTimer) clearTimeout(this.flushTimer);
      this.flushTimer = null;
      this.awaitingSnapshot = false;
    }
    telemetry.ingest(e);
    this.pending.push(e);
    // Revocations must reach the store before text/cache subscribers clear their
    // views, so an intervening canvas timer cannot repaint the old projection.
    if (e.type === 'cluster.snapshot' || e.type === 'agent.left' ||
        (e.type === 'agent.state' && e.data.projection_restricted)) this.flush();
    else if (!this.flushTimer) this.flushTimer = setTimeout(() => this.flush(), 80);
    for (const l of this.listeners) {
      try {
        l(e);
      } catch (err) {
        console.error('[alveary] event listener failed', err);
      }
    }
  }

  private flush() {
    if (this.flushTimer) clearTimeout(this.flushTimer);
    this.flushTimer = null;
    if (!this.pending.length) return;
    const batch = this.pending;
    this.pending = [];
    useHive.getState().apply(batch);
  }

  private clearPending() {
    this.identityEpoch++;
    this.awaitingSnapshot = true;
    this.pending = [];
    if (this.flushTimer) clearTimeout(this.flushTimer);
    this.flushTimer = null;
    telemetry.messages.length = 0;
  }

  /** Send a command and surface the outcome as a toast. */
  async command(cmd: Command, okText?: string): Promise<CommandResult> {
    const epoch = this.identityEpoch;
    const res = await this.transport.send(cmd);
    if (epoch !== this.identityEpoch) return res;
    const ui = useUi.getState();
    if (!res.ok) {
      const error = res.error ?? "命令执行失败";
      ui.toast(systemText(error), 'error');
      // The hive backend names the Setup section that fixes the problem.
      if (this.transport.info.api !== undefined && error.includes('Setup →')) ui.open('setup');
    } else if (okText) ui.toast(okText, 'ok');
    return res;
  }
}

export const HubContext = createContext<HiveHub | null>(null);

export function useHub(): HiveHub {
  const hub = useContext(HubContext);
  if (!hub) throw new Error("蜂巢连接上下文不可用");
  return hub;
}
