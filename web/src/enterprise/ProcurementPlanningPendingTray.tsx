import { useEffect, useState } from "react";
import type { User } from "./api";
import { enterprise } from "./api";
import { DomainCommandStatus, domainCommandChanged, useDomainCommand } from "./domain-command";
import type { DomainCommand } from "./domain-command";
import { pendingPlanning, planningPrefix, planningResultValid } from "./procurement-planning-model";
import type { PlanningSummary } from "./procurement-planning-model";

function Pending({ item, user, onChanged, onOpenRecord }: { item: DomainCommand; user: User; onChanged: () => void; onOpenRecord: (id: string) => void }) {
  const [error, setError] = useState("");
  async function summary() { return enterprise<PlanningSummary>(`${planningPrefix}/summary?anchor=${encodeURIComponent(item.record_id)}`); }
  const command = useDomainCommand(user, "procurement-planning", item.record_id, planningPrefix, async () => { await summary(); onChanged(); }, undefined, undefined, planningResultValid);
  async function open() { try { const facts = await summary(); if (!facts.anchor.record_id) throw new Error("原请求来源未能解析，请保留待核对请求。"); onOpenRecord(facts.anchor.record_id); } catch (cause) { setError((cause as Error).message); } }
  if (!command.pending) return null;
  return <article className="ent-note"><p>需求分配、批次订单或验收原请求待核对，原来源和版本已保留。不同批次独立核对，不重新分配或重复收货。</p><DomainCommandStatus command={command}/>{error && <p className="ent-error">{error}</p>}<button type="button" className="ent-button" onClick={() => void open()}>核验权限并打开对应业务来源</button></article>;
}
export function ProcurementPlanningPendingTray({ user, onChanged, onOpenRecord }: { user: User; onChanged: () => void; onOpenRecord: (id: string) => void }) {
  const [items, setItems] = useState<DomainCommand[]>([]);
  useEffect(() => { const sync = () => { try { setItems(pendingPlanning(sessionStorage, user)); } catch { /* Keep pending requests when storage is unavailable. */ } }; sync(); window.addEventListener(domainCommandChanged, sync); return () => window.removeEventListener(domainCommandChanged, sync); }, [user.tenant_id, user.user_id]);
  return items.length ? <aside aria-label="采购分配原请求恢复"><h3>待核对的需求分配与批次请求</h3>{items.map((item) => <Pending key={`${user.tenant_id}:${user.user_id}:${item.record_id}`} item={item} user={user} onChanged={onChanged} onOpenRecord={onOpenRecord}/>)}</aside> : null;
}
