import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import {
  create,
  dateLabel,
  enterprise,
  isActiveGrant,
  recordPage,
  RequestError,
} from "./api";
import type { BusinessRecord, Grant, Member, Provider, User } from "./api";
import { memberEnabled } from "./member-status-model";
import { fullDomain, fullReadable, localDate } from "./revenue-model";
import {
  fulfillmentActions,
  fulfillmentKinds,
  fulfillmentMemberId,
  fulfillmentStates,
  milestoneAllowed,
  restoreFulfillmentCommand,
} from "./fulfillment-model";
import type {
  FulfillmentAction,
  FulfillmentCommand,
  FulfillmentPlan,
  FulfillmentReminder,
} from "./fulfillment-model";
import "./fulfillment.css";

type People = { members: Member[]; user: User };
function PlanCard({
  plan,
  members,
  user,
  perform,
}: People & {
  plan: FulfillmentPlan;
  perform: (
    path: string,
    recordId: string,
    body: Record<string, unknown>,
  ) => Promise<void>;
}) {
  const [action, setAction] = useState<FulfillmentAction>("submit");
  const [comment, setComment] = useState("");
  const [target, setTarget] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const available = (
    Object.keys(fulfillmentActions) as FulfillmentAction[]
  ).filter((key) => plan.actions?.[key]);
  const selected = available.includes(action) ? action : available[0];
  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await perform(
        `/fulfillment/plans/${encodeURIComponent(plan.id)}/actions`,
        plan.record_id,
        {
          action: selected,
          version: plan.version,
          comment,
          ...(selected === "resume" ? { generation: plan.generation } : {}),
          ...(selected === "transfer" ? { target_user_id: target } : {}),
        },
      );
      setComment("");
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <article className="fulfillment-card">
      <div className="ent-card-heading">
        <h3>{plan.title}</h3>
        <span>
          {fulfillmentStates[plan.state] || plan.state} ·{" "}
          {fulfillmentStates[plan.due_state] || plan.due_state}
        </span>
      </div>
      <p>
        负责人：
        {members.find(
          (member) => fulfillmentMemberId(member) === plan.assignee_id,
        )?.name ||
          (plan.assignee_id === user.user_id ? user.name : "已分派成员")}{" "}
        · 截止日 {plan.due_date}（{plan.timezone}）
      </p>
      <p className="ent-muted">
        关联 {plan.milestone_ids.length}{" "}
        个交付；所有选定交付验收有效后才会完成履约。
      </p>
      {plan.blocked_reason && <p className="ent-note">{plan.blocked_reason}</p>}
      {plan.task_id && (
        <a
          className="ent-link"
          href={`/legacy/?task=${encodeURIComponent(plan.task_id)}`}
          target="_blank"
          rel="noreferrer"
        >
          查看我的辅助工蜂任务
        </a>
      )}
      {available.length > 0 && (
        <form className="fulfillment-form" onSubmit={submit}>
          <label>
            处理方式
            <select
              value={selected}
              onChange={(event) =>
                setAction(event.target.value as FulfillmentAction)
              }
            >
              {available.map((key) => (
                <option value={key} key={key}>
                  {fulfillmentActions[key]}
                </option>
              ))}
            </select>
          </label>
          {selected === "transfer" && (
            <label>
              新负责人
              <select
                required
                value={target}
                onChange={(event) => setTarget(event.target.value)}
              >
                <option value="">选择有效成员</option>
                {members
                  .filter(memberEnabled)
                  .filter(
                    (member) =>
                      !!fulfillmentMemberId(member) &&
                      fulfillmentMemberId(member) !== plan.assignee_id,
                  )
                  .map((member) => (
                    <option
                      key={fulfillmentMemberId(member)}
                      value={fulfillmentMemberId(member)}
                    >
                      {member.name}
                    </option>
                  ))}
              </select>
            </label>
          )}
          <label className="wide">
            处理说明
            <textarea
              required={selected !== "start"}
              maxLength={4000}
              value={comment}
              onChange={(event) => setComment(event.target.value)}
              placeholder="记录进展、交接原因或恢复依据"
            />
          </label>
          <button className="ent-button" disabled={busy}>
            {busy ? "提交中…" : fulfillmentActions[selected]}
          </button>
        </form>
      )}
      {error && (
        <p role="alert" className="ent-note">
          {error}
        </p>
      )}
      <details>
        <summary>处理记录</summary>
        {plan.history.map((entry, index) => (
          <p key={index}>
            {dateLabel(entry.at)} ·{" "}
            {entry.action &&
              (fulfillmentActions[entry.action as FulfillmentAction] ||
                fulfillmentStates[entry.action] ||
                entry.action)}{" "}
            {entry.comment}
          </p>
        ))}
      </details>
    </article>
  );
}

export function FulfillmentPanel({
  record,
  user,
  members,
  grants,
  providers,
  onRecordChanged,
}: People & {
  record: BusinessRecord;
  grants: Grant[];
  providers: Provider[];
  onRecordChanged: (record: BusinessRecord) => void;
}) {
  if (!fulfillmentKinds.has(record.object_key)) return null;
  return fullReadable(record) ? (
    <FulfillmentDetail
      key={record.id}
      {...{ record, user, members, grants, providers, onRecordChanged }}
    />
  ) : (
    <section className="ent-panel">
      <h2>履约跟踪</h2>
      <p className="ent-note">需要完整业务数据读取权限才能查看跟踪计划。</p>
    </section>
  );
}
function FulfillmentDetail({
  record,
  user,
  members,
  grants,
  providers,
  onRecordChanged,
}: People & {
  record: BusinessRecord;
  grants: Grant[];
  providers: Provider[];
  onRecordChanged: (record: BusinessRecord) => void;
}) {
  const [plans, setPlans] = useState<FulfillmentPlan[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [show, setShow] = useState(false);
  const [title, setTitle] = useState(`${record.title} · 履约跟踪`);
  const [due, setDue] = useState(String(record.values.due_date || localDate()));
  const [assignee, setAssignee] = useState(user.user_id);
  const [milestones, setMilestones] = useState<BusinessRecord[]>(
    record.object_key === "deliverable" ? [record] : [],
  );
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState({ items: [] as BusinessRecord[], total: 0 });
  const [useAI, setUseAI] = useState(false);
  const [grant, setGrant] = useState("");
  const [provider, setProvider] = useState("");
  const [goal, setGoal] = useState("");
  const storageKey = `hive:fulfillment:${user.tenant_id}:${user.user_id}:${record.id}`;
  const [pending, setPending] = useState(() =>
    restoreFulfillmentCommand(sessionStorage.getItem(storageKey), record.id),
  );
  const refresh = useCallback(async () => {
    const result = await enterprise<{ plans: FulfillmentPlan[] }>(
      `/fulfillment/records/${encodeURIComponent(record.id)}`,
    );
    setPlans(result.plans);
  }, [record.id]);
  useEffect(() => {
    refresh().catch((cause) => setError(cause.message));
  }, [refresh, record.version]);
  useEffect(() => {
    if (!show || record.object_key === "deliverable") return;
    let active = true;
    recordPage(offset, "deliverable", search, 20)
      .then((next) => {
        if (active) setPage(next);
      })
      .catch((cause) => {
        if (active) setError(cause.message);
      });
    return () => {
      active = false;
    };
  }, [offset, search, show, record.object_key]);
  async function syncRecord() {
    await refresh();
    onRecordChanged(
      await enterprise<BusinessRecord>(
        `/records/${encodeURIComponent(record.id)}`,
      ),
    );
  }
  async function send(command: FulfillmentCommand) {
    try {
      await create(command.path, command.body);
    } catch (cause) {
      if (cause instanceof RequestError && [409, 422].includes(cause.status)) {
        const rejected = { ...command, rejected: true };
        sessionStorage.setItem(storageKey, JSON.stringify(rejected));
        setPending(rejected);
      }
      throw cause;
    }
    sessionStorage.removeItem(storageKey);
    setPending(null);
    setCanClear(false);
    await syncRecord();
  }
  async function perform(
    path: string,
    recordId: string,
    body: Record<string, unknown>,
  ) {
    if (pending) throw new Error("请先核对此前的提交结果。");
    const command = {
      path,
      record_id: recordId,
      body: { ...body, command_id: crypto.randomUUID() },
    };
    sessionStorage.setItem(storageKey, JSON.stringify(command));
    setPending(command);
    setCanClear(false);
    await send(command);
  }
  async function recover() {
    if (!pending) return;
    setBusy(true);
    setError("");
    try {
      const result = await enterprise<{ found: boolean }>(
        `/fulfillment/command-status?${new URLSearchParams({ record_id: record.id, command_id: pending.body.command_id })}`,
      );
      if (result.found) {
        sessionStorage.removeItem(storageKey);
        setPending(null);
        await syncRecord();
      } else {
        setError(
          pending.rejected
            ? "原请求已被拒绝且未登记结果；可以重试原请求，或按当前版本重新填写。"
            : "暂未查到原请求。结果仍待确认，请保留原请求标识重试。",
        );
        setCanClear(pending.rejected === true);
      }
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const [canClear, setCanClear] = useState(false);
  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await perform(
        `/fulfillment/records/${encodeURIComponent(record.id)}`,
        record.id,
        {
          version: record.version,
          title,
          due_date: due,
          assignee_id: assignee,
          milestone_ids: milestones.map((item) => item.id),
          ...(useAI
            ? {
                ai: { grant_id: grant, provider_id: provider, task_goal: goal },
              }
            : {}),
        },
      );
      setShow(false);
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="ent-panel fulfillment-panel">
      <div className="ent-card-heading">
        <h2>履约跟踪与到期提醒</h2>
        <button
          className="ent-button"
          onClick={() => syncRecord().catch((cause) => setError(cause.message))}
        >
          刷新跟踪
        </button>
      </div>
      <p className="ent-muted">
        按选定交付持续核对验收，到期提醒保存在“我的待办”。辅助工蜂完成工作后，仍须交付验收。
      </p>
      {pending && (
        <div className="ent-note">
          <p>有一项提交等待确认；保留原版本和请求标识。</p>
          <button className="ent-button" disabled={busy} onClick={recover}>
            核对原命令结果
          </button>{" "}
          <button
            className="ent-button"
            disabled={busy}
            onClick={() => {
              setBusy(true);
              send(pending)
                .catch((cause) => setError(cause.message))
                .finally(() => setBusy(false));
            }}
          >
            重试原请求
          </button>
          {canClear && (
            <button
              className="ent-button"
              onClick={() => {
                sessionStorage.removeItem(storageKey);
                setPending(null);
                setCanClear(false);
              }}
            >
              放弃已确认未提交的请求
            </button>
          )}
        </div>
      )}
      {error && (
        <p role="alert" className="ent-note">
          {error}
        </p>
      )}
      {plans.map((plan) => (
        <PlanCard
          key={`${plan.id}-${plan.version}`}
          {...{ plan, user, members, perform }}
        />
      ))}
      {record.status === "approved" &&
        !record.active_process_id &&
        fullDomain(record) &&
        !plans.some(
          (plan) => !["completed", "cancelled"].includes(plan.state),
        ) &&
        !pending && (
          <button className="ent-button" onClick={() => setShow(!show)}>
            {show ? "收起新计划" : "建立履约计划"}
          </button>
        )}
      {show && (
        <form className="fulfillment-form" onSubmit={submit}>
          <label>
            计划名称
            <input
              required
              maxLength={200}
              value={title}
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
          <label>
            截止日期
            <input
              required
              type="date"
              value={due}
              onChange={(event) => setDue(event.target.value)}
            />
            <small>按北京时间当日结束核对到期。</small>
          </label>
          <label>
            负责人
            <select
              required
              value={assignee}
              onChange={(event) => setAssignee(event.target.value)}
            >
              {members
                .filter(memberEnabled)
                .filter((member) => !!fulfillmentMemberId(member))
                .map((member) => (
                  <option
                    key={fulfillmentMemberId(member)}
                    value={fulfillmentMemberId(member)}
                  >
                    {member.name}
                  </option>
                ))}
            </select>
          </label>
          <div className="wide">
            <strong>需要完成验收的交付</strong>
            {milestones.map((item) => (
              <p key={item.id}>
                {item.title}{" "}
                {record.object_key !== "deliverable" && (
                  <button
                    type="button"
                    className="ent-link"
                    onClick={() =>
                      setMilestones(
                        milestones.filter((other) => other.id !== item.id),
                      )
                    }
                  >
                    移除
                  </button>
                )}
              </p>
            ))}
          </div>
          {record.object_key !== "deliverable" && (
            <div className="wide">
              <input
                type="search"
                aria-label="查找履约交付"
                placeholder="搜索交付名称"
                value={search}
                onChange={(event) => {
                  setSearch(event.target.value);
                  setOffset(0);
                }}
              />
              {page.items
                .filter((candidate) => milestoneAllowed(record, candidate))
                .map((item) => (
                  <p key={item.id}>
                    <button
                      type="button"
                      className="ent-link"
                      disabled={
                        milestones.some(
                          (selected) => selected.id === item.id,
                        ) || milestones.length >= 200
                      }
                      onClick={() => setMilestones([...milestones, item])}
                    >
                      ＋ {item.title}
                    </button>
                  </p>
                ))}
              <button
                type="button"
                className="ent-button"
                disabled={!offset}
                onClick={() => setOffset(offset - 20)}
              >
                上一页
              </button>{" "}
              <span>
                {" "}
                {offset + 1}–{Math.min(offset + 20, page.total)} /{" "}
                {page.total}{" "}
              </span>
              <button
                type="button"
                className="ent-button"
                disabled={offset + 20 >= page.total}
                onClick={() => setOffset(offset + 20)}
              >
                下一页
              </button>
            </div>
          )}
          <label className="wide ent-checkbox">
            <input
              type="checkbox"
              checked={useAI}
              onChange={(event) => setUseAI(event.target.checked)}
            />
            由我的辅助工蜂执行跟进（使用我选择的授权与模型）
          </label>
          {useAI && (
            <>
              <label>
                执行授权
                <select
                  required
                  value={grant}
                  onChange={(event) => setGrant(event.target.value)}
                >
                  <option value="">选择有效授权</option>
                  {grants.filter(isActiveGrant).map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                执行模型
                <select
                  required
                  value={provider}
                  onChange={(event) => setProvider(event.target.value)}
                >
                  <option value="">选择可用模型</option>
                  {providers
                    .filter((item) => item.enabled !== false)
                    .map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.name}
                      </option>
                    ))}
                </select>
              </label>
              <label className="wide">
                跟进目标
                <textarea
                  required
                  maxLength={30000}
                  value={goal}
                  onChange={(event) => setGoal(event.target.value)}
                  placeholder="描述需要调查、准备或核对的结果"
                />
                <small>
                  辅助工蜂任务归创建者私有；不会把未验收结果自动当成履约完成。
                </small>
              </label>
            </>
          )}
          <button
            className="ent-button primary"
            disabled={busy || !milestones.length || !!pending}
          >
            {busy ? "创建中…" : "创建并持续跟踪"}
          </button>
        </form>
      )}
    </section>
  );
}

export function FulfillmentInbox({
  user,
  members,
  onOpenRecord,
}: People & { onOpenRecord: (id: string) => void }) {
  const [data, setData] = useState<{
    items: FulfillmentPlan[];
    reminders: FulfillmentReminder[];
  }>({ items: [], reminders: [] });
  const [error, setError] = useState("");
  const refresh = useCallback(
    async () => setData(await enterprise("/fulfillment/inbox")),
    [],
  );
  useEffect(() => {
    refresh().catch((cause) => setError(cause.message));
  }, [refresh]);
  async function perform(
    path: string,
    recordId: string,
    body: Record<string, unknown>,
  ) {
    const key = `hive:fulfillment:${user.tenant_id}:${user.user_id}:${recordId}`;
    if (sessionStorage.getItem(key))
      throw new Error("该记录有一项提交待核对，请打开记录中的履约计划处理。");
    const command = {
      path,
      record_id: recordId,
      body: { ...body, command_id: crypto.randomUUID() },
    };
    sessionStorage.setItem(key, JSON.stringify(command));
    try {
      await create(path, command.body);
    } catch (cause) {
      if (cause instanceof RequestError && [409, 422].includes(cause.status))
        sessionStorage.setItem(
          key,
          JSON.stringify({ ...command, rejected: true }),
        );
      throw cause;
    }
    sessionStorage.removeItem(key);
    await refresh();
  }
  return (
    <section className="ent-panel fulfillment-panel">
      <div className="ent-card-heading">
        <h2>履约待办与提醒</h2>
        <button
          className="ent-button"
          onClick={() => refresh().catch((cause) => setError(cause.message))}
        >
          刷新履约待办
        </button>
      </div>
      {error && (
        <p role="alert" className="ent-note">
          {error}
        </p>
      )}
      {data.reminders.map((reminder) => (
        <div className="fulfillment-reminder" key={reminder.id}>
          <span>
            {reminder.title || "履约提醒"} ·{" "}
            {fulfillmentStates[reminder.phase] || reminder.phase}
          </span>
          {!reminder.read_at && (
            <button
              className="ent-button"
              onClick={() =>
                perform(
                  `/fulfillment/reminders/${reminder.id}/ack`,
                  reminder.record_id,
                  { version: reminder.version },
                ).catch((cause) => setError(cause.message))
              }
            >
              标为已读
            </button>
          )}
        </div>
      ))}
      {data.items.map((plan) => (
        <div key={`${plan.id}-${plan.version}`}>
          <button
            className="ent-link"
            onClick={() => onOpenRecord(plan.record_id)}
          >
            打开业务记录
          </button>
          <PlanCard {...{ plan, user, members, perform }} />
        </div>
      ))}
      {!data.items.length && !data.reminders.length && (
        <p className="ent-muted">当前没有分派给你的履约事项。</p>
      )}
    </section>
  );
}
