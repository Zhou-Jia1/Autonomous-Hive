import type { BusinessRecord, Member } from "./api";
import { displayValue } from "./api";
import { fulfillmentMemberId } from "./fulfillment-model";
import type { WorkPackage } from "./project-execution-model";
export function ProjectExecutionSourceValue({
  record,
  field,
  members,
}: {
  record: BusinessRecord;
  field: string;
  members: Member[];
}) {
  const value = record.values[field];
  if (
    !["project_plan", "project_closeout"].includes(record.object_key) ||
    !["work_packages", "remaining", "acceptance_ids"].includes(field)
  )
    return <>{displayValue(value)}</>;
  const memberName = (id: string) =>
    members.find((member) => fulfillmentMemberId(member) === id)?.name || id;
  try {
    const items: unknown =
      typeof value === "string" ? JSON.parse(value) : value;
    if (!Array.isArray(items)) throw new Error();
    if (!items.length) return <>无</>;
    if (field === "work_packages") {
      const packages = items as WorkPackage[];
      return (
        <div className="execution-source-values">
          {packages.map((item, index) => (
            <article key={item.key || index}>
              <strong>{item.title}</strong>
              <p>
                受派人：{memberName(item.assignee_id)} · {item.start_date} 至{" "}
                {item.end_date} · 每日 {item.daily_hours} 小时
              </p>
              <p>真实交付：{item.deliverable_id}</p>
              <p>
                前置：
                {item.predecessors
                  .map(
                    (key) =>
                      packages.find((other) => other.key === key)?.title ||
                      "受限工作包",
                  )
                  .join("、") || "无"}
              </p>
              <p>{item.description}</p>
            </article>
          ))}
        </div>
      );
    }
    if (field === "remaining")
      return (
        <div>
          {items.map((item, index) => (
            <p key={index}>
              {String(item.description)} · 接收人{" "}
              {memberName(String(item.assignee_id))} · {String(item.due_date)}
            </p>
          ))}
        </div>
      );
    return (
      <ul>
        {items.map((item, index) => (
          <li key={index}>{String(item)}</li>
        ))}
      </ul>
    );
  } catch {
    return (
      <span className="ent-error">
        结构化来源无法读取，请回到项目核对审批来源。
      </span>
    );
  }
}
