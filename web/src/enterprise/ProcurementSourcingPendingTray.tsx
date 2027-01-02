import { useEffect, useState } from "react";
import type { User } from "./api";
import { enterprise } from "./api";
import type { DomainCommand } from "./domain-command";
import { DomainCommandStatus, domainCommandChanged, useDomainCommand } from "./domain-command";
import { pendingSourcing, sourcingPrefix, sourcingResultValid } from "./procurement-sourcing-model";

function Pending({ item, user, onChanged, onOpenRecord }: { item: DomainCommand; user: User; onChanged: () => void; onOpenRecord: (id: string) => void }) {
  const command = useDomainCommand(user, "procurement-sourcing", item.record_id, sourcingPrefix,
    async () => { await enterprise(`${sourcingPrefix}/summary?record_id=${encodeURIComponent(item.record_id)}`); onChanged(); },
    undefined, undefined, sourcingResultValid);
  if (!command.pending) return null;
  return <article className="ent-note"><p>询比价或采购订单原请求待核对；刷新不会重新生成订单。当前资料须重新取得权限后读取。</p><DomainCommandStatus command={command}/><button className="ent-button" type="button" onClick={() => onOpenRecord(item.record_id)}>打开原采购</button></article>;
}
export function ProcurementSourcingPendingTray({ user, onChanged, onOpenRecord }: { user: User; onChanged: () => void; onOpenRecord: (id: string) => void }) {
  const [items, setItems] = useState<DomainCommand[]>([]);
  useEffect(() => {
    const sync = () => { try { setItems(pendingSourcing(sessionStorage, user)); } catch { /* Keep uncertain requests intact. */ } };
    sync(); window.addEventListener(domainCommandChanged, sync); return () => window.removeEventListener(domainCommandChanged, sync);
  }, [user.tenant_id, user.user_id]);
  return items.length ? <aside aria-label="采购寻源原请求恢复"><h3>待核对的采购订单请求</h3>{items.map((item) => <Pending key={`${user.tenant_id}:${user.user_id}:${item.record_id}`} item={item} user={user} onChanged={onChanged} onOpenRecord={onOpenRecord}/>)}</aside> : null;
}
