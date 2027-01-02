import { BusinessFields } from "./BusinessFields";
import type { FieldDefinition } from "./api";
import type { FinanceItem } from "./procurement-finance-model";
import { financeLabel } from "./procurement-finance-model";

export function FinanceText({ label, value, onChange, required = true, type = "text", multiline = false }: { label: string; value: string; onChange: (value: string) => void; required?: boolean; type?: string; multiline?: boolean }) {
  return <label>{label}{multiline ? <textarea required={required} aria-label={label} value={value} onChange={(event) => onChange(event.target.value)}/> : <input required={required} aria-label={label} type={type} value={value} onChange={(event) => onChange(event.target.value)}/>}</label>;
}
export function FinanceDecimal({ label, value, onChange, required = true }: { label: string; value: string; onChange: (value: string) => void; required?: boolean }) {
  return <label>{label}<input required={required} aria-label={label} inputMode="decimal" pattern="(?:0|[1-9][0-9]*)(?:\.[0-9]+)?" autoComplete="off" maxLength={80} value={value} onChange={(event) => onChange(event.target.value)}/></label>;
}
export function FinanceSelect({ label, value, items, onChange, required = true, empty = "选择已核验资料" }: { label: string; value: string; items: FinanceItem[]; onChange: (value: string) => void; required?: boolean; empty?: string }) {
  return <label>{label}<select required={required} aria-label={label} value={value} onChange={(event) => onChange(event.target.value)}><option value="">{empty}</option>{items.map((item) => <option key={item.id} value={item.id}>{financeLabel(item)}</option>)}</select></label>;
}
export function FinanceExtraFields({ fields, values, onChange }: { fields: FieldDefinition[]; values: Record<string, unknown>; onChange: (values: Record<string, unknown>) => void }) {
  const extra = fields.filter((field) => !["finance_data", "reason", "request_digest"].includes(field.key));
  return extra.length ? <BusinessFields fields={extra} values={values} onChange={onChange}/> : null;
}
