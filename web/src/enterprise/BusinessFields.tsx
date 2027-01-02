import { displayValue } from "./api";
import type { FieldDefinition, RecordAccess } from "./api";
import { visibleFields } from "./permission-model";
import { DECIMAL_MAX_LENGTH } from "./decimal-model";

export function FieldInput({
  field,
  value,
  onChange,
}: {
  field: FieldDefinition;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  if (field.type === "boolean")
    return (
      <label className="ent-checkbox">
        <input
          aria-label={field.label}
          type="checkbox"
          checked={value === true}
          onChange={(event) => onChange(event.target.checked)}
        />
        <span>
          {field.label}
          {field.required && " *"}
        </span>
      </label>
    );
  return (
    <label className={field.type === "text" ? "wide" : ""}>
      {field.label}
      {field.required && <span className="ent-required"> *</span>}
      {field.type === "text" ? (
        <textarea
          aria-label={field.label}
          required={field.required}
          rows={4}
          value={String(value ?? "")}
          onChange={(event) => onChange(event.target.value)}
        />
      ) : field.type === "enum" ? (
        <select
          aria-label={field.label}
          required={field.required}
          value={String(value ?? "")}
          onChange={(event) => onChange(event.target.value)}
        >
          <option value="">请选择</option>
          {(field.options || []).map((option) => {
            const val = typeof option === "string" ? option : option.value;
            return (
              <option key={val} value={val}>
                {typeof option === "string" ? option : option.label}
              </option>
            );
          })}
        </select>
      ) : (
        <input
          aria-label={field.label}
          required={field.required}
          type={
            field.type === "date"
              ? "date"
              : field.type === "number" || field.type === "integer"
                ? "number"
                : "text"
          }
          min={field.type === "decimal" ? undefined : field.minimum ?? undefined}
          max={field.type === "decimal" ? undefined : field.maximum ?? undefined}
          inputMode={field.type === "decimal" ? "decimal" : undefined}
          maxLength={field.type === "decimal" ? DECIMAL_MAX_LENGTH : undefined}
          autoComplete={field.type === "decimal" ? "off" : undefined}
          step={
            field.type === "integer"
              ? 1
              : field.type === "number"
                ? "any"
                : undefined
          }
          value={String(value ?? "")}
          onChange={(event) => onChange(event.target.value)}
        />
      )}{" "}
      {field.description && <small>{field.description}</small>}
      {field.type === "decimal" && <small>
        {field.decimal_places == null ? "请直接输入完整数值" : field.decimal_places === 0 ? "请输入整数" : `最多 ${field.decimal_places} 位小数`}
        {field.minimum != null && `，最小 ${field.minimum}`}
        {field.maximum != null && `，最大 ${field.maximum}`}
      </small>}
    </label>
  );
}

export function BusinessFields({
  fields,
  values,
  onChange,
  access,
}: {
  fields: FieldDefinition[];
  values: Record<string, unknown>;
  onChange: (values: Record<string, unknown>) => void;
  access?: RecordAccess;
}) {
  return (
    <>
      {visibleFields(fields, access).map((field) => access && !access.writable_fields.includes(field.key) ? (
        <div className="ent-readonly-field" key={field.key}><strong>{field.label} · 只读</strong>
          <pre>{displayValue(values[field.key])}</pre></div>
      ) : (
        <FieldInput
          key={field.key}
          field={field}
          value={values[field.key]}
          onChange={(value) => onChange({ ...values, [field.key]: value })}
        />
      ))}
    </>
  );
}
