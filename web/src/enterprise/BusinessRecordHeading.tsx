import type { BusinessRecord } from "./api";
import { statusLabel } from "./api";

export function BusinessRecordHeading({record,objectName}:{record:BusinessRecord;objectName:string}) {
  return <div className="ent-card-heading"><div><p className="ent-kicker">{objectName}</p><h2>{record.title}</h2><p className="ent-muted">{record.scope==="private"?"仅本人可见":"团队共享"} · 记录版本 {record.version} · 模型修订 {record.schema_revision}</p></div><span className={`ent-status ent-status-${record.status}`}>{statusLabel(record.status)}</span></div>;
}
