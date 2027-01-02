import type { BusinessRecord, Member } from "./api";
import { displayValue } from "./api";
import { ProjectReviewSourceValue } from "./ProjectReviewSourceValue";
import { operationLabels, operationSourceKinds } from "./procurement-operations-model";
import { fulfillmentMemberId } from "./fulfillment-model";

export function ProcurementOperationsSourceValue({ record, field, members }: { record: BusinessRecord; field: string; members: Member[] }) {
  if (!operationSourceKinds.has(record.object_key)) return <ProjectReviewSourceValue record={record} field={field} members={members}/>;
  if (field === "change_type") return <>{operationLabels[String(record.values[field])] || "变更方式未知"}</>;
  if (field === "responsible_user_id") return <>{members.find((member) => fulfillmentMemberId(member) === record.values[field])?.name || displayValue(record.values[field])}</>;
  if (field === "request_digest") return <code>{displayValue(record.values[field])}</code>;
  return <>{displayValue(record.values[field])}</>;
}
