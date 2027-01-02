import { useState } from "react";
import type { FormEvent } from "react";
import type { BusinessRecord, Member, User } from "./api";
import { memberEnabled } from "./member-status-model";
import { fulfillmentMemberId } from "./fulfillment-model";
import { RevenueRecordPicker } from "./RevenuePicker";
import { collectionAmount, localDate } from "./revenue-model";
import { exactHours } from "./project-cost-model";
import {
  DomainCommandStatus,
  makeDomainCommand,
  useDomainCommand,
} from "./domain-command";

export function CostDraftForm({
  project,
  user,
  members,
  onOpenRecord,
}: {
  project: BusinessRecord;
  user: User;
  members: Member[];
  onOpenRecord: (record: BusinessRecord) => void;
}) {
  const [kind, setKind] = useState("project_baseline");
  const [title, setTitle] = useState("");
  const [budget, setBudget] = useState<BusinessRecord | null>(null);
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState("CNY");
  const [member, setMember] = useState(user.user_id);
  const [scope, setScope] = useState("");
  const [deliverables, setDeliverables] = useState("");
  const [reason, setReason] = useState("");
  const [date, setDate] = useState(localDate);
  const [hours, setHours] = useState("");
  const [rate, setRate] = useState("");
  const [description, setDescription] = useState("");
  const command = useDomainCommand(
    user,
    "project-source-draft",
    project.id,
    "/record-create",
    async () => {},
    (result) => {
      if (result && typeof result === "object" && "id" in result)
        onOpenRecord(result as BusinessRecord);
    },
  );
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (command.busy || command.pending) return;
    try {
      const values =
        kind === "project_baseline"
          ? {
              project_id: project.id,
              budget_id: budget?.id,
              amount: collectionAmount(amount, currency),
              currency,
              scope_statement: scope.trim(),
              deliverables: deliverables.trim(),
              responsible_user_id: member,
              change_reason: reason.trim(),
            }
          : {
              project_id: project.id,
              member_id: member,
              work_date: date,
              hours: exactHours(hours),
              hourly_rate: exactHours(rate, true),
              currency,
              description: description.trim(),
            };
      await command.execute(
        makeDomainCommand("/record-create", project.id, "create", "/records", {
          object_key: kind,
          title: title.trim(),
          values,
          scope: project.scope,
        }),
      );
    } catch (cause) {
      command.setError((cause as Error).message);
    }
  }
  return (
    <details>
      <summary>创建项目批准基线或工时草稿</summary>
      <p className="ent-muted">
        项目固定为“{project.title}
        ”。创建后上传实际文件，并从记录详情发起正常审批；批准后返回项目登记。
      </p>
      <DomainCommandStatus command={command} />
      <form className="cost-form" onSubmit={(event) => void submit(event)}>
        <fieldset disabled={command.busy || !!command.pending}>
          <label>
            项目来源草稿类别
            <select
              aria-label="项目来源草稿类别"
              value={kind}
              onChange={(event) => setKind(event.target.value)}
            >
              <option value="project_baseline">项目批准基线</option>
              <option value="project_time_entry">项目工时来源</option>
            </select>
          </label>
          <label>
            项目来源草稿标题
            <input
              required
              aria-label="项目来源草稿标题"
              maxLength={200}
              value={title}
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
          {kind === "project_baseline" && (
            <>
              <RevenueRecordPicker
                objectKey="budget_plan"
                label="基线批准预算"
                value={budget}
                onChange={setBudget}
              />
              <label>
                基线分配金额
                <input
                  required
                  aria-label="基线分配金额"
                  inputMode="decimal"
                  value={amount}
                  onChange={(event) => setAmount(event.target.value)}
                />
              </label>
            </>
          )}
          <label>
            项目来源币种
            <select
              aria-label="项目来源币种"
              value={currency}
              onChange={(event) => setCurrency(event.target.value)}
            >
              {["CNY", "USD", "EUR", "HKD", "JPY"].map((key) => (
                <option key={key}>{key}</option>
              ))}
            </select>
          </label>
          <label>
            {kind === "project_baseline" ? "基线负责人" : "工时所属成员"}
            <select
              required
              aria-label="项目来源成员"
              value={member}
              onChange={(event) => setMember(event.target.value)}
            >
              <option value="">选择有效成员</option>
              {members
                .filter(memberEnabled)
                .filter((item) => !!fulfillmentMemberId(item))
                .map((item) => (
                  <option
                    key={fulfillmentMemberId(item)}
                    value={fulfillmentMemberId(item)}
                  >
                    {item.name}
                  </option>
                ))}
            </select>
          </label>
          {kind === "project_baseline" ? (
            <>
              <label>
                批准范围说明
                <textarea
                  required
                  aria-label="批准范围说明"
                  value={scope}
                  onChange={(event) => setScope(event.target.value)}
                />
              </label>
              <label>
                批准交付说明
                <textarea
                  required
                  aria-label="批准交付说明"
                  value={deliverables}
                  onChange={(event) => setDeliverables(event.target.value)}
                />
              </label>
              <label>
                基线建立或变更原因
                <textarea
                  required
                  aria-label="基线建立或变更原因"
                  value={reason}
                  onChange={(event) => setReason(event.target.value)}
                />
              </label>
            </>
          ) : (
            <>
              <label>
                工时发生日期
                <input
                  required
                  aria-label="工时发生日期"
                  type="date"
                  value={date}
                  onChange={(event) => setDate(event.target.value)}
                />
              </label>
              <div className="recon-form-grid">
                <label>
                  批准工时
                  <input
                    required
                    aria-label="批准工时"
                    inputMode="decimal"
                    value={hours}
                    onChange={(event) => setHours(event.target.value)}
                  />
                </label>
                <label>
                  精确小时费率
                  <input
                    required
                    aria-label="精确小时费率"
                    inputMode="decimal"
                    value={rate}
                    onChange={(event) => setRate(event.target.value)}
                  />
                </label>
              </div>
              <label>
                工时工作说明
                <textarea
                  required
                  aria-label="工时工作说明"
                  value={description}
                  onChange={(event) => setDescription(event.target.value)}
                />
              </label>
            </>
          )}
          <button
            className="ent-button"
            disabled={kind === "project_baseline" && !budget}
          >
            创建草稿并打开审批入口
          </button>
        </fieldset>
      </form>
    </details>
  );
}
