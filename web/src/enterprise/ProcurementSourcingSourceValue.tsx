import { useEffect, useState } from "react";
import type { BusinessRecord, Member } from "./api";
import { displayValue, enterprise } from "./api";
import type { BusinessMaterial } from "./revenue-model";
import { ProcurementOperationsSourceValue } from "./ProcurementOperationsSourceValue";

export function ProcurementSourcingSourceValue({ record, field, members }: { record: BusinessRecord; field: string; members: Member[] }) {
  if (!["supplier_quote", "purchase_order_source"].includes(record.object_key)) return <ProcurementOperationsSourceValue record={record} field={field} members={members}/>;
  if (["purchase_id", "supplier_id", "selected_quote_id", "material_id"].includes(field)) return <ReferenceValue record={record} field={field}/>;
  if (["comparison_snapshot", "funding_snapshot", "effective_purchase", "purchase_snapshot"].includes(field)) {
    let value = record.values[field];
    try { if (typeof value === "string") value = JSON.parse(value); } catch { return <span>固定比较资料格式无法展示，请核对来源。</span>; }
    return <FrozenValue value={value}/>;
  }
  if (["request_digest", "source_digest"].includes(field)) return <span>服务固定的完整来源摘要，发行时自动核对。</span>;
  return <>{displayValue(record.values[field])}</>;
}
const labels: Record<string, string> = {
  funding_snapshot: "固定资金依据", selected_quote_id: "固定选定报价", comparable: "是否可直接比较", comparison_notes: "比较条件差异", baseline_id: "项目基线", baseline_source_id: "基线批准来源", values: "固定报价条款", status: "状态", source_id: "批准来源", project_id: "所属项目", budget_id: "资金预算", source_record_id: "批准记录", reserved_amount: "预算占用金额", available_amount: "预算可用金额", planned_amount: "预算总额", parent_reservation_id: "上级预算占用",
  purchase: "原采购", purchase_id: "关联采购", effective_purchase: "批准采购口径", quantity: "数量", unit: "单位", currency: "币种", budget: "批准预算", quotes: "比选报价", supplier: "供应商", company_name: "供应商名称", title: "标题", net_amount: "未税金额", tax_amount: "税费", freight_amount: "运费", total_amount: "总额", tax_terms: "税费口径", valid_from: "有效起始日", valid_until: "有效截止日", delivery_date: "交期", delivery_terms: "交付条件", payment_terms: "付款条件", material: "原件", sha256: "文件摘要", bytes: "文件字节", version: "版本", state: "采购状态", source_kind: "资金归属类别", amount: "金额", selection_reason: "选定依据", single_source_reason: "单一来源说明", recorded_at: "记录时间", change_id: "批准变更引用", budget_record_id: "资金预算引用", reservation_id: "原预算承诺引用", parent_project_id: "所属项目引用",
};
export function FrozenValue({ value, depth = 0 }: { value: unknown; depth?: number }) {
  if (depth > 8) return <span>嵌套业务依据</span>;
  if (value == null || value === "") return <span>未填写</span>;
  if (Array.isArray(value)) return <div className="sourcing-frozen">{value.map((item, index) => <details key={index}><summary>固定比选依据 {index + 1}</summary><FrozenValue value={item} depth={depth + 1}/></details>)}</div>;
  if (typeof value === "object") return <div className="sourcing-frozen">{Object.entries(value).filter(([key]) => !key.endsWith("_id") && !key.endsWith("_access") && !key.endsWith("_content") && !["id", "format_version", "schema_snapshot", "snapshots", "domain_locks", "access", "request_digest", "source_digest", "reference_ids"].includes(key)).map(([key, item]) => <dl key={key}><dt>{labels[key] || "固定业务依据"}</dt><dd><FrozenValue value={item} depth={depth + 1}/></dd></dl>)}</div>;
  return <>{typeof value === "boolean" ? value ? "是" : "否" : ({ active: "有效", terminated: "已终止", approved: "已批准", project_allocation: "项目预算分配", project_purchase: "项目采购承诺", issued_local: "本地已发行" }[String(value)] || String(value))}</>;
}
function ReferenceValue({ record, field }: { record: BusinessRecord; field: string }) {
  const identifier = String(record.values[field] || "");
  const [label, setLabel] = useState("");
  useEffect(() => {
    setLabel(""); if (!identifier) return;
    const abort = new AbortController();
    const request = field === "material_id"
      ? enterprise<BusinessMaterial[]>(`/records/${encodeURIComponent(record.id)}/materials`, { signal: abort.signal }).then((items) => items.find((item) => item.id === identifier)?.name || "原件当前不可读取")
      : enterprise<BusinessRecord>(`/records/${encodeURIComponent(identifier)}`, { signal: abort.signal }).then((item) => item.title);
    request.then((name) => { if (!abort.signal.aborted) setLabel(name); }).catch(() => { if (!abort.signal.aborted) setLabel("关联资料当前不可读取"); });
    return () => abort.abort();
  }, [record.id, record.version, identifier, field]);
  return <>{!identifier ? "未选择" : label || "正在核对关联资料…"}</>;
}
