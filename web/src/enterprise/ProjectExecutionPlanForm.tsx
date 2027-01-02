import { useState } from "react";
import type { BusinessRecord, Member } from "./api";
import { RevenueRecordPicker } from "./RevenuePicker";
import { activeMemberOptions } from "./member-status-model";
import { fulfillmentMemberId } from "./fulfillment-model";
import type { WorkPackage, ExecutionPlan } from "./project-execution-model";
import { planRequest } from "./project-execution-model";
export function ProjectExecutionPlanForm({
  project,
  members,
  plan,
  disabled,
  onSubmit,
  onError,
}: {
  project: BusinessRecord;
  members: Member[];
  plan: ExecutionPlan | null;
  disabled: boolean;
  onSubmit: (body: Record<string, unknown>) => void;
  onError: (message: string) => void;
}) {
  const [title, setTitle] = useState("");
  const [scope, setScope] = useState("");
  const [timezone, setTimezone] = useState("Asia/Shanghai");
  const [reason, setReason] = useState("");
  const [packages, setPackages] = useState<WorkPackage[]>([]);
  const [sources, setSources] = useState<Record<string, BusinessRecord | null>>(
    {},
  );
  function update(key: string, change: Partial<WorkPackage>) {
    setPackages((items) =>
      items.map((item) => (item.key === key ? { ...item, ...change } : item)),
    );
  }
  function add() {
    setPackages((items) => [
      ...items,
      {
        key: crypto.randomUUID(),
        title: "",
        deliverable_id: "",
        assignee_id: "",
        start_date: "",
        end_date: "",
        daily_hours: "",
        predecessors: [],
        description: "",
      },
    ]);
  }
  return (
    <details className="execution-form">
      <summary>编制工作包计划草稿</summary>
      <p className="ent-muted">
        每个工作包选择真实交付与成员。草稿经正常审批后，回到项目发布才生效。成员容量未配置时保持未知。
      </p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          try {
            onSubmit(
              planRequest(project, title, scope, timezone, packages, reason),
            );
          } catch (cause) {
            onError((cause as Error).message);
          }
        }}
      >
        <fieldset disabled={disabled}>
          <label>
            计划标题
            <input
              required
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
          <label>
            范围说明
            <textarea
              required
              value={scope}
              onChange={(e) => setScope(e.target.value)}
            />
          </label>
          <label>
            计划时区
            <input
              required
              value={timezone}
              onChange={(e) => setTimezone(e.target.value)}
            />
          </label>
          <label>
            编制或变更原因
            <textarea
              required
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          <div className="execution-buttons">
            <button type="button" className="ent-button" onClick={add}>
              添加工作包
            </button>
            {plan && (
              <button
                type="button"
                className="ent-button"
                onClick={() => {
                  setTitle(`${plan.title} · 修订`);
                  setScope(plan.scope_statement);
                  setTimezone(plan.timezone);
                  setPackages(
                    plan.packages.map((item) => ({
                      ...item,
                      predecessors: [...item.predecessors],
                    })),
                  );
                  setSources({});
                }}
              >
                复制当前计划编制修订
              </button>
            )}
          </div>
          {packages.map((item, index) => (
            <article className="execution-package" key={item.key}>
              <h4>工作包 {index + 1}</h4>
              <label>
                工作包标题
                <input
                  required
                  value={item.title}
                  onChange={(e) => update(item.key, { title: e.target.value })}
                />
              </label>
              <RevenueRecordPicker
                objectKey="deliverable"
                referenceOnly
                label={`工作包${index + 1}交付`}
                value={sources[item.key] || null}
                initialId={item.deliverable_id || undefined}
                refreshToken={project.version}
                onChange={(record) => {
                  setSources((items) => ({ ...items, [item.key]: record }));
                  update(item.key, { deliverable_id: record?.id || "" });
                }}
              />
              <div className="execution-grid">
                <label>
                  受派人
                  <select
                    required
                    value={item.assignee_id}
                    onChange={(e) =>
                      update(item.key, { assignee_id: e.target.value })
                    }
                  >
                    <option value="">请选择成员</option>
                    {activeMemberOptions(members).map((member) => (
                      <option
                        key={fulfillmentMemberId(member)}
                        value={fulfillmentMemberId(member)}
                      >
                        {member.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  开始日期
                  <input
                    required
                    type="date"
                    value={item.start_date}
                    onChange={(e) =>
                      update(item.key, { start_date: e.target.value })
                    }
                  />
                </label>
                <label>
                  结束日期
                  <input
                    required
                    type="date"
                    value={item.end_date}
                    onChange={(e) =>
                      update(item.key, { end_date: e.target.value })
                    }
                  />
                </label>
                <label>
                  每天安排工时
                  <input
                    required
                    inputMode="decimal"
                    placeholder="例如 4.5"
                    value={item.daily_hours}
                    onChange={(e) =>
                      update(item.key, { daily_hours: e.target.value })
                    }
                  />
                </label>
              </div>
              <label>
                前置工作包（可多选）
                <select
                  multiple
                  value={item.predecessors}
                  onChange={(e) =>
                    update(item.key, {
                      predecessors: Array.from(
                        e.target.selectedOptions,
                        (option) => option.value,
                      ),
                    })
                  }
                >
                  {packages
                    .filter((other) => other.key !== item.key)
                    .map((other) => (
                      <option key={other.key} value={other.key}>
                        {other.title || `工作包 ${packages.indexOf(other) + 1}`}
                      </option>
                    ))}
                </select>
              </label>
              <label>
                工作说明
                <textarea
                  value={item.description}
                  onChange={(e) =>
                    update(item.key, { description: e.target.value })
                  }
                />
              </label>
              <button
                type="button"
                className="ent-button"
                onClick={() =>
                  setPackages((items) =>
                    items
                      .filter((other) => other.key !== item.key)
                      .map((other) => ({
                        ...other,
                        predecessors: other.predecessors.filter(
                          (key) => key !== item.key,
                        ),
                      })),
                  )
                }
              >
                移除工作包 {index + 1}
              </button>
            </article>
          ))}
          <button
            className="ent-button ent-primary"
            disabled={!packages.length}
          >
            保存计划草稿并进入审批来源
          </button>
        </fieldset>
      </form>
    </details>
  );
}
