// Inventory engine: stock per (warehouse, item, lot) split into available,
// reserved, in-transit, quarantine and damaged buckets. Invariant: no bucket
// ever goes negative; every change is a move tied to a source document, and
// reversals create opposite moves instead of editing history.
import type { Bucket, DB, Reservation, StockMove, StockRow } from "./db.ts";
import { BUCKETS } from "./db.ts";
import { dec } from "./decimal.ts";
import type { Dec } from "./decimal.ts";

export class StockError extends Error {
  constructor(message: string, public details: Record<string, unknown> = {}) {
    super(message);
  }
}

export interface MoveInput {
  tenant_id: string; company_id: string; warehouse: string; item: string; lot?: string;
  from: Bucket | "outside"; to: Bucket | "outside"; qty: Dec | number; reason: string;
  doc: { entity: string; id: string; code: string }; actor: string; cost?: Dec; reverses?: string | null;
}

export const rowKey = (warehouse: string, item: string, lot: string) => `${warehouse}|${item}|${lot || "-"}`;

function row(db: DB, input: { tenant_id: string; company_id: string; warehouse: string; item: string; lot?: string }, now: string): StockRow {
  const key = rowKey(input.warehouse, input.item, input.lot ?? "");
  return (db.stock[key] ??= { key, tenant_id: input.tenant_id, company_id: input.company_id, warehouse: input.warehouse, item: input.item, lot: input.lot || "", available: "0", reserved: "0", in_transit: "0", quarantine: "0", damaged: "0", version: 0, updated_at: now });
}

export function move(db: DB, input: MoveInput, now: string, id: string): StockMove {
  const qty = dec.parse(input.qty);
  if (!dec.gt(qty, 0)) throw new StockError("库存移动数量必须大于 0");
  if (input.from === input.to) throw new StockError("来源与目标库存类别相同");
  const r = row(db, input, now);
  if (input.from !== "outside") {
    const have = r[input.from];
    if (dec.lt(have, qty)) {
      throw new StockError(`库存不足：${input.item} 在 ${input.warehouse}${input.lot ? `（批次 ${input.lot}）` : ""} 的${BUCKET_LABEL[input.from]}仅 ${dec.fixed(have, 4)}，需要 ${dec.fixed(qty, 4)}`, { item: input.item, warehouse: input.warehouse, lot: input.lot, bucket: input.from, available: have, required: qty });
    }
    r[input.from] = dec.sub(have, qty);
  }
  if (input.to !== "outside") r[input.to] = dec.add(r[input.to], qty);
  r.version += 1;
  r.updated_at = now;
  const record: StockMove = { id, at: now, tenant_id: input.tenant_id, company_id: input.company_id, warehouse: input.warehouse, item: input.item, lot: input.lot || "", from: input.from, to: input.to, qty, reason: input.reason, doc: input.doc, actor: input.actor, reverses: input.reverses ?? null, cost: input.cost ?? "0" };
  db.moves.push(record);
  return record;
}

export const BUCKET_LABEL: Record<Bucket | "outside", string> = { available: "可用", reserved: "已预留", in_transit: "在途", quarantine: "待检", damaged: "不良", outside: "外部" };

/** Storefront orders ship from this company's finished-goods warehouse (see effect shop.ship). */
export const SHOP_FULFILLMENT = { company: "c-mfg", warehouseType: "finished" } as const;

export function onHand(db: DB, tenant: string, item: string, warehouse?: string): Record<Bucket, Dec> {
  const out = Object.fromEntries(BUCKETS.map((b) => [b, "0"])) as Record<Bucket, Dec>;
  for (const r of Object.values(db.stock)) {
    if (r.tenant_id !== tenant || r.item !== item || (warehouse && r.warehouse !== warehouse)) continue;
    for (const b of BUCKETS) out[b] = dec.add(out[b], r[b]);
  }
  return out;
}

/** Lots with available stock, oldest first (FIFO allocation). */
export function lotsFifo(db: DB, tenant: string, item: string, warehouse: string, bucket: Bucket = "available"): StockRow[] {
  return Object.values(db.stock).filter((r) => r.tenant_id === tenant && r.item === item && r.warehouse === warehouse && dec.gt(r[bucket], 0)).sort((a, b) => a.lot.localeCompare(b.lot));
}

/** Reserve up to `qty` from available stock (FIFO across lots); returns reserved amount. */
export function reserve(db: DB, opts: { tenant_id: string; company_id: string; warehouse: string; item: string; qty: Dec; doc: { entity: string; id: string; code: string; line: number }; actor: string; partial: boolean }, now: string, nextId: () => string): Dec {
  let remaining = dec.parse(opts.qty);
  const lots = lotsFifo(db, opts.tenant_id, opts.item, opts.warehouse);
  const total = dec.sum(lots, (l) => l.available);
  if (!opts.partial && dec.lt(total, remaining)) throw new StockError(`可用库存不足，无法全额预留（可用 ${dec.fixed(total, 4)}，需要 ${dec.fixed(remaining, 4)}）`);
  let reserved = "0";
  for (const lot of lots) {
    if (!dec.gt(remaining, 0)) break;
    const take = dec.min(lot.available, remaining);
    move(db, { tenant_id: opts.tenant_id, company_id: opts.company_id, warehouse: opts.warehouse, item: opts.item, lot: lot.lot, from: "available", to: "reserved", qty: take, reason: "预留", doc: opts.doc, actor: opts.actor }, now, nextId());
    db.reservations.push({ id: nextId(), tenant_id: opts.tenant_id, warehouse: opts.warehouse, item: opts.item, lot: lot.lot, qty: take, consumed: "0", doc: { entity: opts.doc.entity, id: opts.doc.id, line: opts.doc.line }, state: "active", created_at: now });
    reserved = dec.add(reserved, take);
    remaining = dec.sub(remaining, take);
  }
  return reserved;
}

export function activeReservations(db: DB, entity: string, id: string, line?: number): Reservation[] {
  return db.reservations.filter((r) => r.doc.entity === entity && r.doc.id === id && r.state === "active" && (line === undefined || r.doc.line === line));
}

/** Release unconsumed reservations back to available. */
export function release(db: DB, entity: string, id: string, actor: string, code: string, company_id: string, now: string, nextId: () => string, line?: number): Dec {
  let released = "0";
  for (const r of activeReservations(db, entity, id, line)) {
    const left = dec.sub(r.qty, r.consumed);
    if (dec.gt(left, 0)) {
      move(db, { tenant_id: r.tenant_id, company_id, warehouse: r.warehouse, item: r.item, lot: r.lot, from: "reserved", to: "available", qty: left, reason: "释放预留", doc: { entity, id, code }, actor }, now, nextId());
      released = dec.add(released, left);
    }
    r.state = "released";
  }
  return released;
}

/** Consume reserved stock first (by reservation), then available (FIFO), shipping it out. */
export function consume(db: DB, opts: { tenant_id: string; company_id: string; warehouse: string; item: string; qty: Dec; reservationDoc?: { entity: string; id: string; line?: number }; doc: { entity: string; id: string; code: string }; actor: string; reason: string; cost: Dec; lot?: string }, now: string, nextId: () => string): Array<{ lot: string; qty: Dec }> {
  let remaining = dec.parse(opts.qty);
  const used: Array<{ lot: string; qty: Dec }> = [];
  if (opts.reservationDoc) {
    for (const r of activeReservations(db, opts.reservationDoc.entity, opts.reservationDoc.id, opts.reservationDoc.line).filter((x) => x.item === opts.item && x.warehouse === opts.warehouse && (!opts.lot || x.lot === opts.lot))) {
      if (!dec.gt(remaining, 0)) break;
      const take = dec.min(dec.sub(r.qty, r.consumed), remaining);
      if (!dec.gt(take, 0)) continue;
      move(db, { tenant_id: opts.tenant_id, company_id: opts.company_id, warehouse: opts.warehouse, item: opts.item, lot: r.lot, from: "reserved", to: "outside", qty: take, reason: opts.reason, doc: opts.doc, actor: opts.actor, cost: dec.mul(take, opts.cost, 2) }, now, nextId());
      r.consumed = dec.add(r.consumed, take);
      if (dec.gte(r.consumed, r.qty)) r.state = "consumed";
      used.push({ lot: r.lot, qty: take });
      remaining = dec.sub(remaining, take);
    }
  }
  if (dec.gt(remaining, 0)) {
    const lots = lotsFifo(db, opts.tenant_id, opts.item, opts.warehouse).filter((l) => !opts.lot || l.lot === opts.lot);
    const total = dec.sum(lots, (l) => l.available);
    if (dec.lt(total, remaining)) throw new StockError(`可用库存不足：${opts.item} 还需 ${dec.fixed(remaining, 4)}，可用 ${dec.fixed(total, 4)}`, { item: opts.item, shortage: dec.sub(remaining, total) });
    for (const lot of lots) {
      if (!dec.gt(remaining, 0)) break;
      const take = dec.min(lot.available, remaining);
      move(db, { tenant_id: opts.tenant_id, company_id: opts.company_id, warehouse: opts.warehouse, item: opts.item, lot: lot.lot, from: "available", to: "outside", qty: take, reason: opts.reason, doc: opts.doc, actor: opts.actor, cost: dec.mul(take, opts.cost, 2) }, now, nextId());
      used.push({ lot: lot.lot, qty: take });
      remaining = dec.sub(remaining, take);
    }
  }
  return used;
}

/** Reverse every move of a document (newest first) by applying opposite moves. */
export function reverseDocument(db: DB, entity: string, id: string, actor: string, now: string, nextId: () => string): number {
  const moves = db.moves.filter((m) => m.doc.entity === entity && m.doc.id === id && !m.reverses && !db.moves.some((x) => x.reverses === m.id)).reverse();
  for (const m of moves) {
    move(db, { tenant_id: m.tenant_id, company_id: m.company_id, warehouse: m.warehouse, item: m.item, lot: m.lot, from: m.to, to: m.from, qty: m.qty, reason: `冲销：${m.reason}`, doc: m.doc, actor, cost: m.cost, reverses: m.id }, now, nextId());
  }
  return moves.length;
}

/** Invariant check used by tests and the monitoring page. */
export function checkInvariants(db: DB): string[] {
  const problems: string[] = [];
  for (const r of Object.values(db.stock)) for (const b of BUCKETS) if (dec.lt(r[b], 0)) problems.push(`${r.key} ${b} 为负数 ${r[b]}`);
  const byKey = new Map<string, Record<Bucket, Dec>>();
  for (const m of db.moves) {
    const key = rowKey(m.warehouse, m.item, m.lot);
    const acc = byKey.get(key) ?? (Object.fromEntries(BUCKETS.map((b) => [b, "0"])) as Record<Bucket, Dec>);
    if (m.from !== "outside") acc[m.from] = dec.sub(acc[m.from], m.qty);
    if (m.to !== "outside") acc[m.to] = dec.add(acc[m.to], m.qty);
    byKey.set(key, acc);
  }
  for (const [key, acc] of byKey) {
    const r = db.stock[key];
    if (!r) continue;
    for (const b of BUCKETS) if (!dec.eq(acc[b], r[b])) problems.push(`${key} ${b} 账面 ${r[b]} 与流水合计 ${acc[b]} 不一致`);
  }
  for (const res of db.reservations) if (res.state === "active" && dec.gt(res.consumed, res.qty)) problems.push(`预留 ${res.id} 消耗超过预留数量`);
  return problems;
}
