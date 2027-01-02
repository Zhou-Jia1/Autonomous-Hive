import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { workforceRequest } from "./workforce-api";
import { object } from "./workforce-model";
import type { WorkforceIdentity } from "./workforce-model";
export function parseBusy(value: unknown) {
  const v = object(value);
  if (
    v.purpose !== "planning.busy" ||
    v.uncovered_state !== "unknown" ||
    !Array.isArray(v.intervals)
  )
    throw new Error("忙闲响应不完整，未推断可用工时。");
  return v.intervals.map((item) => {
    const r = object(item);
    if (
      typeof r.start_at !== "string" ||
      typeof r.end_at !== "string" ||
      !["busy", "unknown"].includes(String(r.state)) ||
      typeof r.version !== "string"
    )
      throw new Error("忙闲区间响应不完整。");
    return {
      start_at: r.start_at,
      end_at: r.end_at,
      state: r.state as "busy" | "unknown",
      version: r.version,
    };
  });
}
export function WorkforceAvailability({
  identity,
  onFailure,
}: {
  identity: Required<WorkforceIdentity>;
  onFailure: (e: unknown) => void;
}) {
  const [rows, setRows] = useState<ReturnType<typeof parseBusy> | null>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [query, setQuery] = useState("");
  const generation = useRef(0),
    request = useRef<AbortController | null>(null);
  useEffect(() => {
    const clear = () => {
      generation.current++;
      request.current?.abort();
      setRows(null);
      setQuery("");
      setBusy(false);
    };
    window.addEventListener("focus", clear);
    document.addEventListener("visibilitychange", clear);
    return () => {
      clear();
      window.removeEventListener("focus", clear);
      document.removeEventListener("visibilitychange", clear);
    };
  }, []);
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget),
      n = ++generation.current,
      controller = new AbortController();
    request.current?.abort();
    request.current = controller;
    setRows(null);
    setError("");
    setBusy(true);
    const params = new URLSearchParams({
      employee_id: String(data.get("employee_id")),
      start_at: String(data.get("start_at")),
      end_at: String(data.get("end_at")),
      purpose: "planning.busy",
    });
    try {
      const value = parseBusy(
        await workforceRequest("/availability?" + params, identity, {
          signal: controller.signal,
        }),
      );
      if (n === generation.current && !controller.signal.aborted) {
        setRows(value);
        setQuery(
          String(data.get("start_at")) + " 至 " + String(data.get("end_at")),
        );
      }
    } catch (cause) {
      if (n === generation.current && !controller.signal.aborted) {
        setError((cause as Error).message);
        onFailure(cause);
      }
    } finally {
      if (n === generation.current) setBusy(false);
    }
  }
  return (
    <section className="ent-panel wf-availability">
      <h2>获授权的忙闲区间</h2>
      <p>
        按明确人员标识和区间核对。未覆盖、已撤销或来源失效均显示未知；未知不代表空闲，不会自动扣减工时。
      </p>
      <form className="wf-busy-form" onSubmit={submit}>
        <label>
          独立人员标识
          <input required name="employee_id" />
        </label>
        <label>
          查询开始时刻
          <input
            required
            name="start_at"
            placeholder="2026-11-12T09:00:00+08:00"
          />
        </label>
        <label>
          查询结束时刻
          <input
            required
            name="end_at"
            placeholder="2026-11-12T18:00:00+08:00"
          />
        </label>
        <button className="ent-button" disabled={busy} type="submit">
          {busy ? "正在核对…" : "核对当前忙闲"}
        </button>
      </form>
      {error && (
        <p role="alert" className="ent-error">
          {error}
        </p>
      )}
      {rows && (
        <div role="status">
          <p>查询区间：{query}</p>
          {rows.length === 0 ? (
            <p>当前没有获授权且可用的忙闲事实，整个查询区间为未知。</p>
          ) : (
            rows.map((r) => (
              <article
                className={"wf-interval " + r.state}
                key={r.version + r.start_at}
              >
                <strong>
                  {r.state === "busy" ? "忙碌" : "未知，需重新核对"}
                </strong>
                <span>
                  {r.start_at} 至 {r.end_at}
                </span>
                <small>事实版本：{r.version}</small>
              </article>
            ))
          )}
          <p className="ent-note">以上区间以外的时间均为未知。</p>
        </div>
      )}
    </section>
  );
}
