import { useEffect, useRef, useState } from "react";
import { enterprise } from "./api";
import type { Member, User } from "./api";
import { fulfillmentMemberId } from "./fulfillment-model";
import { localDate } from "./revenue-model";
import {
  capacityConflict,
  executionDate,
  executionHours,
  executionPrefix,
} from "./project-execution-model";
import type { ExecutionCapacity } from "./project-execution-model";
export function ProjectExecutionCapacity({
  members,
  user,
  disabled,
  refreshToken,
  onSubmit,
  onError,
  onOpenRecord,
}: {
  members: Member[];
  user: User;
  disabled: boolean;
  refreshToken: unknown;
  onSubmit: (body: Record<string, unknown>) => void;
  onError: (message: string) => void;
  onOpenRecord: (id: string) => void;
}) {
  const [member, setMember] = useState(user.user_id);
  const [from, setFrom] = useState(localDate);
  const [to, setTo] = useState(localDate);
  const [timezone, setTimezone] = useState("Asia/Shanghai");
  const [capacity, setCapacity] = useState<ExecutionCapacity | null>(null);
  const [hours, setHours] = useState<Record<string, string>>({});
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const sequence = useRef(0);
  useEffect(() => {
    const request = ++sequence.current;
    setCapacity(null);
    setHours({});
    setLoading(true);
    const query = new URLSearchParams({
      member_id: member,
      date_from: from,
      date_to: to,
      timezone,
    });
    enterprise<ExecutionCapacity>(`${executionPrefix}/capacity?${query}`)
      .then((next) => {
        if (request === sequence.current) {
          setCapacity(next);
          setError("");
          setHours(
            Object.fromEntries(
              next.days.map((day) => [day.date, day.available_hours ?? ""]),
            ),
          );
        }
      })
      .catch((cause) => {
        if (request === sequence.current) {
          setCapacity(null);
          setError(cause.message);
        }
      })
      .finally(() => {
        if (request === sequence.current) setLoading(false);
      });
    return () => {
      sequence.current++;
    };
  }, [member, from, to, timezone, refreshToken]);
  return (
    <details className="execution-form">
      <summary>成员日容量与跨项目冲突</summary>
      <div className="execution-grid">
        <label>
          查询成员
          <select value={member} onChange={(e) => setMember(e.target.value)}>
            {members.map((item) => (
              <option
                key={fulfillmentMemberId(item)}
                value={fulfillmentMemberId(item)}
              >
                {item.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          起始日期
          <input
            type="date"
            value={from}
            onChange={(e) => setFrom(e.target.value)}
          />
        </label>
        <label>
          结束日期
          <input
            type="date"
            value={to}
            onChange={(e) => setTo(e.target.value)}
          />
        </label>
        <label>
          容量时区
          <input
            value={timezone}
            onChange={(e) => setTimezone(e.target.value)}
          />
        </label>
      </div>
      {loading && <p>正在读取当前容量…</p>}
      {error && (
        <p role="alert" className="ent-error">
          {error}；原容量与排期已隐藏。
        </p>
      )}
      {capacity && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            try {
              const days = capacity.days
                .filter(
                  (day) =>
                    hours[day.date] !== "" &&
                    hours[day.date] !== day.available_hours,
                )
                .map((day) => ({
                  date: executionDate(day.date),
                  available_hours: executionHours(hours[day.date], true),
                  version: day.version,
                }));
              if (!days.length)
                throw new Error("请填写需要配置或修改的日期容量。");
              if (!reason.trim()) throw new Error("请填写容量变更依据。");
              onSubmit({
                member_id: member,
                timezone,
                days,
                reason: reason.trim(),
              });
            } catch (cause) {
              onError((cause as Error).message);
            }
          }}
        >
          <p className="ent-muted">
            未配置的日期显示未知；隐藏项目仅保留受限提示。工作包每天占用实际容量，冲突须先调整容量或批准新排期。
          </p>
          <div className="execution-days">
            {capacity.days.map((day) => (
              <article
                key={day.date}
                className={
                  capacityConflict(day)
                    ? "execution-day execution-conflict"
                    : "execution-day"
                }
              >
                <strong>{day.date}</strong>
                <label>
                  可用工时
                  {capacity.can_manage ? (
                    <input
                      aria-label={`${day.date}可用工时`}
                      inputMode="decimal"
                      placeholder="未配置（未知）"
                      value={hours[day.date] ?? ""}
                      disabled={disabled}
                      onChange={(e) =>
                        setHours((values) => ({
                          ...values,
                          [day.date]: e.target.value,
                        }))
                      }
                    />
                  ) : (
                    <span>{day.available_hours ?? "未知"}</span>
                  )}
                </label>
                <p>
                  已排 {day.occupied_hours ?? "未知"} · 剩余{" "}
                  {day.remaining_hours ?? "未知"}
                  {capacityConflict(day) ? " · 容量冲突" : ""}
                </p>
                {day.visibility === "restricted" && (
                  <p>含无权查看的项目占用，合计未知。</p>
                )}
                {day.allocations.map((item, index) => (
                  <p key={`${item.work_id}-${index}`}>
                    <button
                      type="button"
                      className="ent-button"
                      onClick={() => onOpenRecord(item.project_id)}
                    >
                      查看关联项目
                    </button>{" "}
                    · {item.hours} 小时
                  </p>
                ))}
              </article>
            ))}
          </div>
          {capacity.can_manage && (
            <fieldset disabled={disabled}>
              <label>
                容量变更依据
                <textarea
                  required
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
              <button className="ent-button">保存变更的日期容量</button>
            </fieldset>
          )}
        </form>
      )}
    </details>
  );
}
