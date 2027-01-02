import type { BusinessRecord, Member } from "./api";
import { financeEnvelope, financeSources } from "./procurement-finance-model";
import { ProcurementPlanningSourceValue } from "./ProcurementPlanningSourceValue";
import { purposeReservationValues } from "./procurement-purpose-model";

const labels: Record<string, string> = {
  legal_name: "法定名称", legal_identity: "法定身份", identity_scheme: "身份规范", jurisdiction: "地区",
  official_identity: "发票身份", invoice_type: "票种", invoice_date: "开票日期", currency: "币种", direction: "票据方向",
  manual_review: "人工核对依据", lines: "逐行明细", description: "物品或费用说明", kind: "类型", quantity: "数量", unit: "单位",
  net_amount: "净额", tax_amount: "税额", gross_amount: "含税额", original_fields: "票面原字段", reason: "依据",
  component_allocations: "金额组成桥接", invoice_component: "发票组成", order_component: "订单组成", amount: "金额",
  due_basis: "到期依据", type: "方式", date: "依据日期", installments: "分期安排", due_date: "到期日期",
  basis_type: "起算类型", basis_date: "起算日期", basis_reason: "约定条款", coverage_grants: "明确成本重叠", economic_slice_key: "经济片段依据",
  debt_component_id: "债务组成", quantity_cap: "批准数量容量", net_cap: "净额容量", tax_cap: "税额容量", freight_cap: "运费容量",
  mask: "账户掩码", account_mask: "账户掩码", paid_date: "凭据日期", source_system: "凭据来源", source_reference: "来源编号",
  distinct_payment_reason: "独立付款核对依据", terms_evidence: "预付条款依据", state: "执行观察", correction_type: "纠正类型",
  net_debt_amount: "有效债务", debt_amount: "本地债务", settled_amount: "本地结算", open_amount: "本地待匹配", credit_amount: "供应商信用余额",
  reserved_amount: "付款保留", available_to_request: "可申请金额", principal: "实际来源本金", available: "尚未分配",
  components: "金额组成", C: "实际成本 C", D: "发票债务 D", A: "未核转预付 A", X: "明确成本重叠 X", F: "金融下限 F",
  financial_floor: "金融下限", current_cost: "实际净成本", evidence_class: "证据等级", mode: "更正方式", request: "本次批准请求", financial_candidate: "金融下限候选", scopes: "各原资金范围", cap: "批准资金上限", remaining: "独立余额",
  available_amount: "未分配本金", allocated_amount: "已本地分配本金", refunded_amount: "已依据来源退款", current_amount: "当前有效净成本", effective_amount: "有效金额", retained_amount: "原范围保留金额",
  net_remaining: "未匹配净数量", remaining_quantity: "当前未解除数量", active_amount: "当前有效覆盖金额", advance_transfers: "同步明确预付核转", coverage_changes: "同步覆盖释放与恢复", action: "处理方式",
  operation: "明确批准的业务操作", net_cost_at_create: "固定来源时的实际净成本",
  credited: "正式红字已抵减", effective_face: "正式抵减后的有效票面", used: "当前有效匹配用量",
  not_due: "尚未到期", "1_30": "逾期 1 至 30 天", "31_60": "逾期 31 至 60 天", "61_90": "逾期 61 至 90 天", over_90: "逾期超过 90 天", valid: "服务核验通过",
  preview: "服务核验后的完整用途更正", changes: "逐项原消耗及恢复", label: "实际业务片段", targets: "完整原消费操作", rematches: "同批按原用途重新匹配",
  original_amount: "原批准额度", consumed_amount: "原实际消耗", restored_amount: "已明确恢复", remaining_amount: "当前净余额",
  settlement_reversal_amount: "本次反转原结算", reservation_restore_amount: "本次恢复原申请保留", advance_restore_amount: "本次恢复未核转预付",
  reservation_release_amount: "本次释放未执行转换保留", rematch_amount: "本批重新匹配", payables: "更正后实际应付余额", advances: "更正后逐笔预付余额", reservations: "更正后原申请槽位", payments: "更正后原现金本金",
  final_payables: "实际生效后应付余额", final_advances: "实际生效后预付余额", final_reservations: "实际生效后申请保留", final_payments: "实际生效后现金本金",
  context_label: "原消费的完整业务依据", installment_label: "原申请稳定期次",
};
const words: Record<string, string> = { blue: "蓝字", red: "红字", goods: "实物", charge: "无实物费用", net: "净额", tax: "税额", freight: "运费", fixed_date: "固定约定日期", invoice_date: "发票日期", receipt_date: "实际验收日期", manual_evidence: "人工来源凭据", not_connected: "未接入外部来源", outcome_unknown: "执行结果未知，保留占用", not_executed: "有依据的未执行观察", credit: "正式红字贷项", release: "解除错误匹配", transfer: "实际换货覆盖转移", literal_v1: "保留原标识的版本 1", settlement_reverse: "撤销本地分配", reservation_release: "释放未执行申请", payment_identity_merge: "同笔付款身份合流", refund: "真实退款来源核对", cost_credit: "应用已批准原成本贷项", cost_credit_reverse: "撤销实际原成本贷项", cost_reverse: "冲销实际原成本整笔", coverage_only: "仅更正明确经济覆盖", advance_transfer: "预付款向实际应付核转", invoice_match_correction: "正式发票匹配更正" };

export function FinanceValues({ value, depth = 0 }: { value: unknown; depth?: number }) {
  if (depth > 9) return <span>更深层依据请从相关实际来源核对。</span>;
  if (value == null || value === "") return <span>未填写</span>;
  if (Array.isArray(value)) return <div className="finance-values">{value.map((item, index) => <article className="finance-line" key={index}><h4>明细 {index + 1}</h4><FinanceValues value={item} depth={depth + 1}/></article>)}</div>;
  if (typeof value === "object") {
    const source=value as Record<string,unknown>;
    const entries = Object.entries(source).filter(([key]) => Object.hasOwn(labels,key)).map(([key,item])=>[key,(key==="reservations"||key==="final_reservations")&&!Array.isArray(item)?purposeReservationValues(item,source[key==="reservations"?"reservation_descriptors":"final_reservation_descriptors"])||"原申请逐行保留依据不完整，请重新核验。":item] as const);
    return entries.length ? <dl className="finance-values">{entries.map(([key, item]) => <div key={key}><dt>{labels[key]}</dt><dd><FinanceValues value={key === "action" && item === "release" ? "释放已批准经济覆盖" : key === "action" && item === "restore" ? "恢复对应经济覆盖释放" : item} depth={depth + 1}/></dd></div>)}</dl> : <span>相关来源与版本已固定；请在下方业务明细核对。</span>;
  }
  const purposeWords: Record<string,string> = {request_settlement_reverse:"反转原申请结算并恢复原保留",paid_advance_transfer_inverse:"反转已付预付核转并恢复预付额度",unpaid_advance_transfer_inverse:"按明确未执行依据逆转未付转换"};
  return <>{typeof value === "boolean" ? value ? "是" : "否" : purposeWords[String(value)] || words[String(value)] || String(value)}</>;
}
export function ProcurementFinanceSourceValue({ record, field, members }: { record: BusinessRecord; field: string; members: Member[] }) {
  if (!financeSources.has(record.object_key)) return <ProcurementPlanningSourceValue record={record} field={field} members={members}/>;
  if (field === "request_digest") return <>完整请求及原始来源已固定，应用时重新核验。</>;
  if (field !== "finance_data") return <FinanceValues value={record.values[field]}/>;
  const envelope = financeEnvelope(record.values.finance_data);
  if (record.object_key === "purchase_purpose_correction_source") return envelope?.data.payload_type === "payment_purpose_correction_v1" && envelope.data.preview ? <><p className="ent-note">整行反转、原额度恢复及本批重匹配均按下列实际预览批准；恢复保留不代表可以再次对外付款。</p><FinanceValues value={envelope.data.preview}/></> : <span className="ent-warning">用途更正的完整批准预览不完整，请保留来源重新核验。</span>;
  return envelope ? <FinanceValues value={envelope.data}/> : <span className="ent-warning">固定财务依据格式不完整，请保留原来源核验，不能据此确认业务。</span>;
}
