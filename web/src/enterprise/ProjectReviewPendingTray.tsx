import { useEffect, useState } from "react";
import type { User } from "./api";
import { enterprise } from "./api";
import { DomainCommandStatus, domainCommandChanged, useDomainCommand } from "./domain-command";
import type { DomainCommand } from "./domain-command";
import { pendingProjectReviews, reviewPrefix, reviewResultValid } from "./project-review-model";

function PendingReview({ item, user, onOpenRecord, onChanged }: {
  item: DomainCommand; user: User; onOpenRecord: (id: string) => void; onChanged: () => void;
}) {
  const command = useDomainCommand(user, "project-review", item.record_id, reviewPrefix, async () => {
    await enterprise(`${reviewPrefix}/summary?record_id=${encodeURIComponent(item.record_id)}`); onChanged();
  }, undefined, item.record_id, reviewResultValid);
  if (!command.pending) return null;
  return <article className="ent-note"><p>项目 <code>{item.record_id}</code> 的复核请求仍待核对。交接转移或审批卡片移走后，仍可核对原结果。</p>
    <DomainCommandStatus command={command}/><button className="ent-button" onClick={() => onOpenRecord(item.record_id)}>打开原请求关联项目</button>
  </article>;
}
export function ProjectReviewPendingTray({ user, onOpenRecord, onChanged }: {
  user: User; onOpenRecord: (id: string) => void; onChanged: () => void;
}) {
  const [items, setItems] = useState<DomainCommand[]>([]);
  useEffect(() => {
    const sync = () => { try { setItems(pendingProjectReviews(sessionStorage, user)); } catch { /* Preserve recovery entries when session storage is unavailable. */ } };
    sync(); window.addEventListener(domainCommandChanged, sync);
    return () => window.removeEventListener(domainCommandChanged, sync);
  }, [user.tenant_id, user.user_id]);
  return items.length ? <aside className="project-review-recovery" aria-label="项目复核原请求恢复"><h3>待核对的项目复核原请求</h3>
    {items.map((item) => <PendingReview key={`${user.tenant_id}:${user.user_id}:${item.record_id}`} item={item} user={user} onOpenRecord={onOpenRecord} onChanged={onChanged}/>)}
  </aside> : null;
}
