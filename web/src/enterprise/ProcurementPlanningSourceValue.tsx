import type { BusinessRecord, Member } from "./api";
import { ProcurementSourcingSourceValue } from "./ProcurementSourcingSourceValue";
import { planningSources } from "./procurement-planning-model";

const labels: Record<string, string> = { origins: "原需求与资金依据", lots: "执行批次", lines: "逐行份额", allocations: "固定份额", releases: "明确释放", reason: "方案依据", retained_amount: "保留旧履约金额", retained_reason: "旧履约处理依据", quantity: "数量", unit: "单位", currency: "币种", budget: "预算", amount: "金额", amount_cap: "金额上限", item_label: "物品规格", title: "名称", effective: "批准需求口径", effective_purchase: "批准原需求口径", funding: "资金归属", funding_snapshot: "固定原资金依据", balance: "余额", selection_reason: "选定依据", single_source_reason: "供应商比较或单一来源依据", quotes: "报价", quote_snapshot: "固定批准报价", total_amount: "总额", net_amount: "未税金额", tax_amount: "税费", freight_amount: "运费", delivery_date: "交付日期", delivery_terms: "交付条件", payment_terms: "付款条件", tax_terms: "税费口径", valid_from: "生效日", valid_until: "有效至", order_number: "正式编号", supplier_name: "供应商名称", values: "固定报价条款", allocation_basis: "批准份额依据", active_amount_cap: "当前有效金额上限", active_quantity: "当前有效数量", material: "实际原件", version: "版本", bytes: "文件字节数", state: "状态", budget_title: "资金预算名称", project_title: "项目名称", department: "部门", delivery_date_at_apply: "批准时交期" };
function clean(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(clean);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).filter(([key]) => key in labels).map(([key, item]) => [labels[key], clean(item)]));
  return value;
}
export function ProcurementPlanningSourceValue({ record, field, members }: { record: BusinessRecord; field: string; members: Member[] }) {
  if (!planningSources.has(record.object_key)) return <ProcurementSourcingSourceValue record={record} field={field} members={members}/>;
  if (["request_digest", "source_digest"].includes(field)) return <>完整来源摘要已固定，应用或发行时重新核对。</>;
  if (field === "lot_id") return <>本来源对应的执行批次，见下方批次名称、原需求及履约明细。</>;
  let value = record.values[field];
  if (typeof value === "string" && (value.startsWith("{") || value.startsWith("["))) { try { value = JSON.parse(value); } catch { return <>结构化依据无法展示，请保留原来源核对。</>; } }
  return <PlanningFrozenValue value={clean(value)}/>;
}
function PlanningFrozenValue({ value, depth = 0 }: { value: unknown; depth?: number }) {
  if (depth > 8) return <>更深层业务依据请在下方执行明细核对。</>;
  if (value == null || value === "") return <>未填写</>;
  if (Array.isArray(value)) return <div className="sourcing-frozen">{value.map((item, index) => <details key={index}><summary>业务明细 {index + 1}</summary><PlanningFrozenValue value={item} depth={depth + 1}/></details>)}</div>;
  if (typeof value === "object") return <div className="sourcing-frozen">{Object.entries(value).map(([label, item]) => <dl key={label}><dt>{label}</dt><dd><PlanningFrozenValue value={item} depth={depth + 1}/></dd></dl>)}</div>;
  return <>{typeof value === "boolean" ? value ? "是" : "否" : ({ active: "有效", terminated: "已终止", approved: "已批准", issued_local: "本地已发行" }[String(value)] || String(value))}</>;
}
