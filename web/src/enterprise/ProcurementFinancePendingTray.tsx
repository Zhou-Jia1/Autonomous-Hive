import { useEffect, useState } from "react";
import type { User } from "./api";
import { enterprise, RequestError } from "./api";
import type { DomainCommand } from "./domain-command";
import { DomainCommandStatus, domainCommandChanged, notifyDomainAccessLost, restoreDomainCommand, useDomainCommand } from "./domain-command";
import { financePrefix, financeResultValid } from "./procurement-finance-model";
import { purposeDomain, purposePrefix, purposeResultValid } from "./procurement-purpose-model";

export function pendingFinance(storage: Pick<Storage, "length" | "key" | "getItem">, user: User): DomainCommand[] {
  const namespaces = [["procurement-settlement",financePrefix],[purposeDomain,purposePrefix]], values: DomainCommand[] = [];
  for (let index = 0; index < storage.length; index++) { const key = storage.key(index); if (!key) continue; for (const [domain,endpoint] of namespaces) { const prefix=`hive:${domain}:${user.tenant_id}:${user.user_id}:`; if (!key.startsWith(prefix)) continue; const command = restoreDomainCommand(storage.getItem(key), key.slice(prefix.length), endpoint); if (command) values.push(command); } }
  return values;
}
function Pending({ item, user, onChanged, onOpenRecord, onAccessLost }: { item: DomainCommand; user: User; onChanged: () => void; onOpenRecord: (id: string) => void; onAccessLost:(cause:RequestError)=>void }) {
  const [error, setError] = useState("");
  const resolve = () => enterprise<{ anchor: { record_id: string } }>(`${financePrefix}/summary?anchor=${encodeURIComponent(item.record_id)}`);
  const purpose=item.action.startsWith("purpose_correction_");
  const command = useDomainCommand(user, purpose ? purposeDomain : "procurement-settlement", item.record_id, purpose ? purposePrefix : financePrefix, async () => { await resolve(); onChanged(); }, undefined, undefined, purpose ? purposeResultValid : financeResultValid,onAccessLost);
  if (!command.pending) return null;
  async function open() { try { const facts = await resolve(); if (!facts.anchor?.record_id) throw new Error("来源尚未能解析，请保留原请求。"); onOpenRecord(facts.anchor.record_id); } catch (cause) { notifyDomainAccessLost(cause,onAccessLost);setError((cause as Error).message); } }
  return <article className="ent-note"><p>采购财务原请求待核对，原完整请求和标识保留。不要重复登记发票、债务或付款来源。</p><DomainCommandStatus command={command}/>{error && <p className="ent-error">{error}</p>}<button className="ent-button" type="button" onClick={() => void open()}>核验权限并打开真实业务来源</button></article>;
}
export function ProcurementFinancePendingTray({ user, onChanged, onOpenRecord,onAccessLost }: { user: User; onChanged: () => void; onOpenRecord: (id: string) => void;onAccessLost:(cause:RequestError)=>void }) {
  const [values, setValues] = useState<DomainCommand[]>([]);
  useEffect(() => { const sync = () => { try { setValues(pendingFinance(sessionStorage, user)); } catch { /* Unknown originals stay preserved. */ } }; sync(); window.addEventListener(domainCommandChanged, sync); return () => window.removeEventListener(domainCommandChanged, sync); }, [user.tenant_id, user.user_id]);
  return values.length ? <aside aria-label="采购财务原请求恢复"><h3>待核对的采购财务请求</h3>{values.map((item) => <Pending key={`${item.action}:${item.record_id}`} item={item} user={user} onChanged={onChanged} onOpenRecord={onOpenRecord} onAccessLost={onAccessLost}/>)}</aside> : null;
}
