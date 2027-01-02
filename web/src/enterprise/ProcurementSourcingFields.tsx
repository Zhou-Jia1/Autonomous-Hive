import { useEffect, useState } from "react";
import type { BusinessRecord, FieldDefinition, RecordAccess } from "./api";
import { enterprise } from "./api";
import { BusinessFields } from "./BusinessFields";
import { RevenueRecordPicker } from "./RevenuePicker";
import type { BusinessMaterial } from "./revenue-model";

export function ProcurementSourcingFields({ fields, values, onChange, access, record }: {
  fields: FieldDefinition[]; values: Record<string, unknown>; onChange: (values: Record<string, unknown>) => void; access?: RecordAccess; record?: BusinessRecord;
}) {
  const [files, setFiles] = useState<BusinessMaterial[]>([]);
  const [error, setError] = useState("");
  const [purchase, setPurchase] = useState<BusinessRecord | null>(null), [supplier, setSupplier] = useState<BusinessRecord | null>(null);
  useEffect(() => {
    if (!record) return;
    const abort = new AbortController();
    enterprise<BusinessMaterial[]>(`/records/${encodeURIComponent(record.id)}/materials`, { signal: abort.signal }).then((items) => { if (!abort.signal.aborted) setFiles(items.filter((item) => item.bytes > 0)); }).catch((cause) => { if (!abort.signal.aborted) { setFiles([]); setError(cause.message); } });
    return () => abort.abort();
  }, [record?.id, record?.version]);
  const ordinary = fields.filter((field) => !["purchase_id", "supplier_id", "material_id"].includes(field.key));
  const visible = (key: string) => fields.some((field) => field.key === key) && (!access || access.readable_fields.includes(key));
  const writable = (key: string) => !access || access.writable_fields.includes(key);
  return <>
    {visible("purchase_id") && (writable("purchase_id") ? <RevenueRecordPicker objectKey="purchase_request" label="报价关联采购" value={purchase} initialId={String(values.purchase_id || "") || undefined} referenceOnly onChange={(item) => { setPurchase(item); onChange({ ...values, purchase_id: item?.id || "" }); }}/> : <p>报价关联采购 · 只读</p>)}
    {visible("supplier_id") && (writable("supplier_id") ? <RevenueRecordPicker objectKey="supplier" label="报价供应商" value={supplier} initialId={String(values.supplier_id || "") || undefined} referenceOnly onChange={(item) => { setSupplier(item); onChange({ ...values, supplier_id: item?.id || "" }); }}/> : <p>报价供应商 · 只读</p>)}
    <BusinessFields fields={ordinary} values={values} onChange={onChange} access={access}/>
    {visible("material_id") && <div className="wide">{record && writable("material_id") ? <label>实际报价原件<select aria-label="实际报价原件" value={String(values.material_id || "")} onChange={(event) => onChange({ ...values, material_id: event.target.value })}><option value="">选择本报价已上传的非空文件</option>{files.map((file) => <option key={file.id} value={file.id}>{file.name} · {file.bytes} 字节 · {file.sha256.slice(0, 12)}</option>)}</select></label> : <p className="ent-note">{record ? "实际报价原件字段只读。" : "先创建报价草稿，再在资料区上传供应商报价原件，选择该文件后发起审批。"}</p>}{error && <p className="ent-error">{error}</p>}</div>}
  </>;
}
