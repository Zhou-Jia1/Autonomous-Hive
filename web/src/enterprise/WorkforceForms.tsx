import { useState } from "react";
import type { FormEvent } from "react";
export interface WorkforceChoice {
  id: string;
  name: string;
}
export interface WorkforceField {
  key: string;
  label: string;
  type?: "text" | "textarea" | "select" | "multi" | "date" | "number";
  options?: WorkforceChoice[];
  value?: string;
  required?: boolean;
  help?: string;
  readOnly?: boolean;
}
export interface WorkforceFormSpec {
  label: string;
  action: string;
  path: string;
  method?: "POST" | "PATCH";
  version: number;
  fields: WorkforceField[];
  fixed?: Record<string, unknown>;
}
export function workforceFormBody(
  spec: WorkforceFormSpec,
  data: FormData,
): Record<string, unknown> {
  const body: Record<string, unknown> = {
    version: spec.version,
    ...spec.fixed,
  };
  for (const f of spec.fields) {
    const raw =
      f.type === "multi"
        ? data.getAll(f.key).map(String)
        : String(data.get(f.key) ?? "").trim();
    if (Array.isArray(raw)) body[f.key] = raw;
    else if (f.key === "end_date") body[f.key] = raw || null;
    else if (f.type === "number") {
      if (!/^\d+$/.test(raw) || !Number.isSafeInteger(Number(raw)))
        throw new Error(f.label + "须为有效整数。");
      body[f.key] = Number(raw);
    } else if (f.key === "target_user_id") {
      if (raw) body[f.key] = raw;
    } else body[f.key] = raw;
  }
  return body;
}
export function WorkforceForm({
  spec,
  busy,
  onSend,
  onCancel,
}: {
  spec: WorkforceFormSpec;
  busy: boolean;
  onSend: (
    spec: WorkforceFormSpec,
    body: Record<string, unknown>,
  ) => Promise<void>;
  onCancel: () => void;
}) {
  const [error, setError] = useState("");
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError("");
    try {
      void onSend(spec, workforceFormBody(spec, new FormData(e.currentTarget)));
    } catch (cause) {
      setError((cause as Error).message);
    }
  }
  return (
    <form className="wf-form" onSubmit={submit} aria-label={spec.label}>
      <h3>{spec.label}</h3>
      {spec.fields.map((f) => (
        <label key={f.key}>
          <span>
            {f.label}
            {f.required !== false && " *"}
          </span>
          {f.type === "select" || f.type === "multi" ? (
            <select
              name={f.key}
              required={f.required !== false}
              multiple={f.type === "multi"}
              defaultValue={f.type === "multi" ? [] : (f.value ?? "")}
              disabled={busy}
            >
              {f.type !== "multi" && <option value="">请选择</option>}
              {f.options?.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                </option>
              ))}
            </select>
          ) : f.type === "textarea" ? (
            <textarea
              name={f.key}
              required={f.required !== false}
              defaultValue={f.value}
              maxLength={500}
              disabled={busy}
            />
          ) : (
            <input
              name={f.key}
              type={
                f.type === "date"
                  ? "date"
                  : f.type === "number"
                    ? "number"
                    : "text"
              }
              required={f.required !== false}
              defaultValue={f.value}
              readOnly={f.readOnly}
              disabled={busy}
              min={f.type === "number" ? 1 : undefined}
              maxLength={f.key === "quantity" ? 80 : 160}
            />
          )}
          {f.help && <small>{f.help}</small>}
        </label>
      ))}
      {error && (
        <p role="alert" className="ent-error">
          {error}
        </p>
      )}
      <div className="wf-buttons">
        <button className="ent-button primary" type="submit" disabled={busy}>
          {busy ? "正在核对与保存…" : spec.label}
        </button>
        <button
          className="ent-button"
          type="button"
          disabled={busy}
          onClick={onCancel}
        >
          关闭表单
        </button>
      </div>
      <p className="ent-muted">
        按当前资料版本提交；提交后如结果未知，请先使用原请求标识核对。
      </p>
    </form>
  );
}
