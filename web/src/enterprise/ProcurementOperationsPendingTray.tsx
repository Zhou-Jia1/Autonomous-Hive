import { useEffect, useState } from "react";
import type { User } from "./api";
import { enterprise } from "./api";
import { DomainCommandStatus, domainCommandChanged, restoreDomainCommand, useDomainCommand } from "./domain-command";
import type { DomainCommand } from "./domain-command";
import { pendingOperations, operationsPrefix, operationResultValid } from "./procurement-operations-model";
import { replenishmentResultValid } from "./ProcurementReplenishmentForm";
import { procurementResultValid } from "./procurement-model";

function PendingOperation({ item, user, mode, onOpenRecord, onChanged }: {
  item: DomainCommand; user: User; mode: "operation" | "replenishment" | "legacy"; onOpenRecord: (id: string) => void; onChanged: () => void;
}) {
  const command = useDomainCommand(user, mode === "replenishment" ? "procurement-replenishment" : mode === "legacy" ? "procurement" : "procurement-operations", item.record_id, mode === "replenishment" ? "/record-create" : mode === "legacy" ? "/procurement" : operationsPrefix,
    async () => { await enterprise(`${mode === "legacy" ? "/procurement" : operationsPrefix}/summary?record_id=${encodeURIComponent(item.record_id)}`); onChanged(); },
    undefined, undefined, mode === "replenishment" ? replenishmentResultValid : mode === "legacy" ? procurementResultValid : operationResultValid);
  if (!command.pending) return null;
  return <article className="ent-note"><p>采购业务有完整原请求等待核对。仅显示原操作与标识；当前业务资料须重新取得权限后读取。</p><DomainCommandStatus command={command}/><button type="button" className="ent-button" onClick={() => onOpenRecord(item.record_id)}>打开原请求关联记录</button></article>;
}
export function ProcurementOperationsPendingTray({ user, onOpenRecord, onChanged }: {
  user: User; onOpenRecord: (id: string) => void; onChanged: () => void;
}) {
  const [items, setItems] = useState<Array<{ command: DomainCommand; mode: "operation" | "replenishment" | "legacy" }>>([]);
  useEffect(() => {
    const sync = () => { try {
      const next: Array<{ command: DomainCommand; mode: "operation" | "replenishment" | "legacy" }> = pendingOperations(sessionStorage, user).map((command) => ({ command, mode: "operation" as const }));
      const prefix = `hive:procurement-replenishment:${user.tenant_id}:${user.user_id}:`;
      for (let index = 0; index < sessionStorage.length; index++) {
        const key = sessionStorage.key(index); if (!key?.startsWith(prefix)) continue;
        const command = restoreDomainCommand(sessionStorage.getItem(key), key.slice(prefix.length), "/record-create");
        if (command) next.push({ command, mode: "replenishment" as const });
      }
      const legacyPrefix = `hive:procurement:${user.tenant_id}:${user.user_id}:`;
      for (let index = 0; index < sessionStorage.length; index++) {
        const key = sessionStorage.key(index); if (!key?.startsWith(legacyPrefix)) continue;
        const command = restoreDomainCommand(sessionStorage.getItem(key), key.slice(legacyPrefix.length), "/procurement");
        if (command) next.push({ command, mode: "legacy" });
      }
      setItems(next);
    } catch { /* Preserve original requests when browser storage is temporarily unavailable. */ } };
    sync(); window.addEventListener(domainCommandChanged, sync); return () => window.removeEventListener(domainCommandChanged, sync);
  }, [user.tenant_id, user.user_id]);
  return items.length ? <aside className="procurement-operation-recovery" aria-label="采购退货变更原请求恢复"><h3>待核对的采购原请求</h3>{items.map(({ command, mode }) => <PendingOperation key={`${user.tenant_id}:${user.user_id}:${mode}:${command.record_id}`} item={command} user={user} mode={mode} onOpenRecord={onOpenRecord} onChanged={onChanged}/>)}</aside> : null;
}
