import type { HiveEvent, MessageKind } from '../protocol/schema';

export interface MessageRecord {
  ts: number;
  from: string;
  to: string;
  kind: MessageKind;
}

/**
 * High-rate data the React store does not need to hold: a bounded buffer of
 * point-to-point messages for the timeline ticks and the comms matrix.
 */
class Telemetry {
  readonly messages: MessageRecord[] = [];
  private cap = 6000;

  ingest(e: HiveEvent) {
    if (e.type === 'cluster.snapshot') {
      this.messages.length = 0;
      return;
    }
    if (e.type !== 'message.sent' || e.data.to === '*') return;
    this.messages.push({ ts: e.ts, from: e.data.from, to: e.data.to, kind: e.data.kind });
    if (this.messages.length > this.cap) this.messages.splice(0, this.messages.length - this.cap);
  }

  /** Messages with ts >= since (binary search on the time-ordered buffer). */
  since(since: number): MessageRecord[] {
    const m = this.messages;
    let lo = 0;
    let hi = m.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (m[mid].ts < since) lo = mid + 1;
      else hi = mid;
    }
    return m.slice(lo);
  }
}

export const telemetry = new Telemetry();
