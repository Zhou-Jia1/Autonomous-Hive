import { useEffect, useState } from "react";
import type { User } from "./api";
import {
  DomainCommandStatus,
  domainCommandChanged,
  restoreDomainCommand,
  useDomainCommand,
} from "./domain-command";
import type { DomainCommand } from "./domain-command";

export function pendingReconciliationCases(
  storage: Pick<Storage, "length" | "key" | "getItem">,
  user: User,
): Array<{ domain: string; caseId: string; command: DomainCommand }> {
  const result: Array<{
    domain: string;
    caseId: string;
    command: DomainCommand;
  }> = [];
  const identity = `:${user.tenant_id}:${user.user_id}:`;
  for (let index = 0; index < storage.length; index++) {
    const key = storage.key(index);
    if (
      !key?.startsWith("hive:reconciliation-case-") ||
      !key.includes(identity)
    )
      continue;
    try {
      const raw = storage.getItem(key);
      const recordId = key.slice(key.indexOf(identity) + identity.length);
      const command = restoreDomainCommand(raw, recordId, "/reconciliation");
      const match = command?.path.match(
        /^\/reconciliation\/cases\/([^/]+)\/actions$/,
      );
      if (!command || !match) continue;
      const caseId = decodeURIComponent(match[1]);
      const domain = `reconciliation-case-${caseId}`;
      if (key !== `hive:${domain}${identity}${recordId}`) continue;
      result.push({ domain, caseId, command });
    } catch {
      /* Damaged entries stay in storage and are never discarded here. */
    }
  }
  return result;
}
function PendingCase({
  item,
  user,
  onOpenRecord,
  reload,
}: {
  item: ReturnType<typeof pendingReconciliationCases>[number];
  user: User;
  onOpenRecord: (id: string) => void;
  reload: () => Promise<void>;
}) {
  const command = useDomainCommand(
    user,
    item.domain,
    item.command.record_id,
    "/reconciliation",
    reload,
  );
  if (!command.pending) return null;
  return (
    <article className="ent-note">
      <p>
        对账工作 <code>{item.caseId}</code>{" "}
        的原请求待核对。转交或筛选移走工作，不代表原请求未保存。
      </p>
      <DomainCommandStatus command={command} />
      <button
        className="ent-button"
        onClick={() => onOpenRecord(item.command.record_id)}
      >
        打开原请求关联记录
      </button>
    </article>
  );
}
export function ReconciliationPendingTray({
  user,
  onOpenRecord,
  reload,
}: {
  user: User;
  onOpenRecord: (id: string) => void;
  reload: () => Promise<void>;
}) {
  const [items, setItems] = useState<
    ReturnType<typeof pendingReconciliationCases>
  >([]);
  useEffect(() => {
    const sync = () => {
      try {
        setItems(pendingReconciliationCases(sessionStorage, user));
      } catch {
        /* Keep current recovery information if storage temporarily fails. */
      }
    };
    sync();
    window.addEventListener(domainCommandChanged, sync);
    return () => window.removeEventListener(domainCommandChanged, sync);
  }, [user]);
  return items.length ? (
    <aside aria-label="对账原请求恢复">
      <h3>待核对的对账原请求</h3>
      {items.map((item) => (
        <PendingCase
          key={item.caseId}
          item={item}
          user={user}
          onOpenRecord={onOpenRecord}
          reload={reload}
        />
      ))}
    </aside>
  ) : null;
}
