import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { create, displayValue, enterprise, formValues } from "./api";
import type { BusinessRecord, RecordAccess, Schema } from "./api";
import { BusinessFields } from "./BusinessFields";
import { decimalReentryFields, migrationValues } from "./record-model";
import { isDecimalString } from "./decimal-model";

export function RecordMigration({
  record,
  target,
  onClose,
  onSaved,
}: {
  record: BusinessRecord;
  target: Schema;
  onClose: () => void;
  onSaved: (record: BusinessRecord) => void;
}) {
  const [values, setValues] = useState(() => migrationValues(record, target));
  const [acknowledged, setAcknowledged] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [access, setAccess] = useState<RecordAccess | null>(null);
  const [accessError, setAccessError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setAccess(null); setAccessError("");
    const query = new URLSearchParams({ object_key: target.key, scope: record.scope, record_id: record.id });
    enterprise<RecordAccess>(`/permissions/effective?${query}`, { signal: controller.signal }).then((value) => {
      if (!controller.signal.aborted) setAccess(value);
    }).catch((cause) => { if (!controller.signal.aborted) setAccessError(cause.message); });
    return () => controller.abort();
  }, [record.id, record.scope, target.key, target.revision]);
  const permitted = !!access && access.actions.update === true && target.fields.every((field) =>
    access.readable_fields.includes(field.key) && access.writable_fields.includes(field.key));
  const submitting = useRef(false);
  const reentry = decimalReentryFields(record, target);
  const removed = (record.schema_snapshot || []).filter(
    (field) => !target.fields.some((current) => current.key === field.key),
  );

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (submitting.current) return;
    if (!permitted) { setError("当前权限不足以迁移到目标模型，请先核对所有目标字段的读写权限。"); return; }
    setError("");
    if (removed.length && !acknowledged) {
      setError("请先确认不再使用的字段将从新版本记录移除。");
      return;
    }
    try {
      for (const field of reentry) {
        if (!isDecimalString(values[field.key])) throw new Error(`请核对原始凭据，重新填写“${field.label}”的完整数值。`);
      }
      const next = formValues(target, values);
      submitting.current = true;
      setBusy(true);
      const updated = await create<BusinessRecord>(
        `/records/${encodeURIComponent(record.id)}/migrate`,
        {
          version: record.version,
          target_revision: target.revision,
          values: next,
        },
      );
      onSaved(updated);
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit}>
      <fieldset disabled={busy}>
        <div className="ent-note">
          <strong>{record.title}</strong>
          <br />
          将业务模型从修订 {record.schema_revision} 显式迁移到修订{" "}
          {target.revision}。请核对新字段和数据类型，旧版本保留在业务历史中。
        </div>
        {permitted && reentry.length > 0 && <div className="ent-warning">
          <p>以下数值来自旧版本，请核对原始凭据后重新填写。系统无法从旧值还原可能丢失的精度。</p>
          {reentry.map(field => <p key={field.key}>{field.label} · 旧值：{displayValue(record.values[field.key])}</p>)}
        </div>}
        {removed.length > 0 && (
          <div className="ent-warning">
            <p>
              新模型不再包含：{removed.map((field) => field.label).join("、")}。
            </p>
            <label className="ent-checkbox">
              <input
                type="checkbox"
                checked={acknowledged}
                onChange={(event) => setAcknowledged(event.target.checked)}
              />
              <span>确认从新版本记录中移除这些字段</span>
            </label>
          </div>
        )}
        <div className="ent-form-grid">
          {permitted && <BusinessFields
            fields={target.fields}
            values={values}
            onChange={setValues}
            access={access || undefined}
          />}
        </div>
        {!access && !accessError && <p className="ent-muted">正在核对目标模型字段权限…</p>}
        {accessError && <div className="ent-error" role="alert">目标模型权限读取失败：{accessError}</div>}
        {access && !permitted && <p className="ent-warning">当前权限不足以迁移到目标模型，需要读取并写入全部目标字段。</p>}
        {error && (
          <div className="ent-error" role="alert">
            {error}
          </div>
        )}
        <div className="ent-form-actions">
          <button type="button" className="ent-button" onClick={onClose}>
            取消
          </button>
          <button
            className="ent-button primary"
            disabled={busy || !permitted || (removed.length > 0 && !acknowledged)}
          >
            {busy ? "正在迁移…" : "核对并迁移记录"}
          </button>
        </div>
      </fieldset>
    </form>
  );
}
