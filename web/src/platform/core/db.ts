// In-memory store used by the contract mock. Shape mirrors the tables the
// backend needs (see docs/platform/数据模型与迁移.md); every mutation runs in
// a transaction that restores the snapshot on failure.
import type { FieldRule } from "./access.ts";
import type { AiStore } from "./ai-chat.ts";
import type { KbStore } from "./ai-kb.ts";
import type { TestStore } from "./testing.ts";
import type { Dec } from "./decimal.ts";
import type { NumberingRule } from "./numbering.ts";
import type { OrgData } from "./org.ts";
import type { Policy, RoleDef } from "./roles.ts";
import type { AuditEvent, Rec } from "./types.ts";
import type { WfDefinition, WfInstance, WfTask } from "./workflow.ts";

export type Bucket = "available" | "reserved" | "in_transit" | "quarantine" | "damaged";
export const BUCKETS: Bucket[] = ["available", "reserved", "in_transit", "quarantine", "damaged"];

export interface StockRow {
  key: string; tenant_id: string; company_id: string; warehouse: string; item: string; lot: string;
  available: Dec; reserved: Dec; in_transit: Dec; quarantine: Dec; damaged: Dec; version: number; updated_at: string;
}
export interface StockMove {
  id: string; at: string; tenant_id: string; company_id: string; warehouse: string; item: string; lot: string;
  from: Bucket | "outside"; to: Bucket | "outside"; qty: Dec; reason: string;
  doc: { entity: string; id: string; code: string }; actor: string; reverses?: string | null; cost: Dec;
}
export interface Reservation {
  id: string; tenant_id: string; warehouse: string; item: string; lot: string; qty: Dec; consumed: Dec;
  doc: { entity: string; id: string; line: number }; state: "active" | "consumed" | "released"; created_at: string;
}
export interface Notification {
  id: string; tenant_id: string; user_id: string; kind: string; title: string; body: string; link?: string;
  dedupe: string; count: number; created_at: string; updated_at: string; read_at: string | null; priority: "normal" | "high";
  channels: Record<string, "delivered" | "queued" | "sent" | "failed" | "skipped">; source_event?: string;
}
export interface NotificationPrefs { muted: string[]; channels: Record<string, boolean>; digest: boolean; quiet_hours?: [string, string] | null }
export interface OutboxEvent {
  id: string; tenant_id: string; type: string; entity: string; record_id: string; payload: Record<string, unknown>;
  dedupe_key: string; created_at: string;
  deliveries: Array<{ subscriber: string; status: "pending" | "delivered" | "failed" | "dead" | "skipped"; attempts: number; last_error?: string | null; next_retry_at?: string | null }>;
}
export interface AttachmentVersion { v: number; name: string; size: number; mime: string; sha: string; uploaded_by: string; at: string; note?: string }
export interface Attachment {
  id: string; tenant_id: string; company_id: string; entity: string; record_id: string; name: string; classification: "internal" | "confidential" | "public";
  versions: AttachmentVersion[]; scan: "clean" | "rejected"; retention_until: string | null; deleted_at: string | null; created_by: string;
  content?: string;
}
export interface ExportLog { id: string; tenant_id: string; user_id: string; entity: string; rows: number; fields: string[]; masked: string[]; at: string; format: string; filters: string; via: string }
export interface Design {
  id: string; tenant_id: string; kind: "form" | "layout" | "print" | "numbering" | "codegen" | "report" | "dashboard";
  key: string; name: string; entity: string | null; version: number; status: "draft" | "published" | "archived";
  content: Record<string, unknown>; updated_at: string; updated_by: string; published_at: string | null;
  history: Array<{ version: number; at: string; by: string; note: string; content: Record<string, unknown> }>;
}
export interface WebhookDelivery {
  id: string; tenant_id: string; integration: string; event: string; delivery_id: string; signature_ok: boolean; received_at: string;
  status: "processed" | "duplicate" | "rejected" | "failed" | "dead"; attempts: number; error: string | null; payload_hash: string; payload: Record<string, unknown>;
}
export interface JobRun { id: string; tenant_id: string; job: string; started_at: string; finished_at: string; status: "success" | "failed" | "skipped"; detail: string }
export interface Message { id: string; tenant_id: string; channel: string; author: string; body: string; at: string; mentions: string[]; via?: "user" | "ai" | "system" }
export interface AiRun {
  id: string; tenant_id: string; user_id: string; at: string; question: string; intent: string; mode: "simulated" | "live";
  steps: Array<{ agent: string; tool: string; status: "ok" | "denied" | "skipped" | "failed"; detail: string; ms: number; tokens: number }>;
  outcome: "answered" | "drafted" | "awaiting_confirmation" | "executed" | "refused" | "failed" | "cancelled";
  tokens: number; latency_ms: number; flagged_injection: boolean; confirmed_by?: string | null;
}

export interface DB {
  schema: number;
  seq: number;
  seededAt: string;
  clockOffsetMs: number;
  tables: Record<string, Record<string, Rec>>;
  audit: AuditEvent[];
  idem: Record<string, { fp: string; status: number; body: unknown; at: string }>;
  counters: Record<string, number>;
  stock: Record<string, StockRow>;
  moves: StockMove[];
  reservations: Reservation[];
  wf: { definitions: WfDefinition[]; instances: WfInstance[]; tasks: WfTask[] };
  notifications: Notification[];
  prefs: Record<string, NotificationPrefs>;
  outbox: OutboxEvent[];
  attachments: Attachment[];
  exports: ExportLog[];
  designs: Design[];
  numbering: NumberingRule[];
  webhooks: WebhookDelivery[];
  jobs: JobRun[];
  messages: Message[];
  ai: AiRun[];
  carts: Record<string, Array<{ listing: string; qty: number }>>;
  org: OrgData;
  orgHistory: Array<{ at: string; actor: string; change: string; detail: Record<string, unknown> }>;
  fieldRules: FieldRule[];
  customRoles: RoleDef[];
  policies: Policy[];
  kb: KbStore;
  aiStore: AiStore;
  tests: TestStore;
}

export const SCHEMA_VERSION = 3;

export interface Persistence {
  load(): DB | null;
  save(db: DB): void;
  clear(): void;
}

export const memoryPersistence = (): Persistence => {
  let held: DB | null = null;
  // Holds the live reference; cloning happens only on load so commits stay cheap.
  return { load: () => (held ? structuredClone(held) : null), save: (db) => { held = db; }, clear: () => { held = null; } };
};

export function browserPersistence(key = "hy-platform-contract-db"): Persistence {
  let timer: ReturnType<typeof setTimeout> | null = null;
  return {
    load() {
      try {
        const raw = globalThis.localStorage?.getItem(key);
        if (!raw) return null;
        const db = JSON.parse(raw) as DB;
        return db.schema === SCHEMA_VERSION ? db : null;
      } catch {
        return null;
      }
    },
    save(db) {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        try {
          globalThis.localStorage?.setItem(key, JSON.stringify(db));
        } catch {
          // Quota exceeded: keep working in memory; the UI shows the persistence state.
          (globalThis as { __platformPersistError?: boolean }).__platformPersistError = true;
        }
      }, 250);
    },
    clear() {
      try { globalThis.localStorage?.removeItem(key); } catch { /* ignore */ }
    },
  };
}
