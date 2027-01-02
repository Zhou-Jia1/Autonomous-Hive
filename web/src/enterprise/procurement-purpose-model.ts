import type { BusinessRecord } from "./api";
import type { DomainCommand } from "./domain-command";
import type { FinanceItem } from "./procurement-finance-model";
import { financePrefix, positiveFinanceAmount } from "./procurement-finance-model";

export const purposePrefix = `${financePrefix}/purpose-corrections`;
export const purposeSource = "purchase_purpose_correction_source";
export const purposeDomain = "procurement-purpose-corrections";
export type PurposeOperation = "request_settlement_reverse" | "paid_advance_transfer_inverse" | "unpaid_advance_transfer_inverse";
export const purposeOperations: Record<PurposeOperation, string> = {
  request_settlement_reverse: "反转原申请结算并恢复原申请保留",
  paid_advance_transfer_inverse: "反转已付预付核转并恢复未核转预付",
  unpaid_advance_transfer_inverse: "按明确未执行依据逆转未付转换",
};
export interface PurposeRematch { key: string; payable_id: string; amount: string; schedule_id?: string | null; installment_key?: string | null }
export interface PurposeTarget {
  operation: PurposeOperation; settlement_line_id?: string | null; advance_transfer_id?: string | null;
  reservation_release_ids: string[]; rematches: PurposeRematch[];
}
export interface PurposeCandidate extends FinanceItem {
  context_label?: string;
  operation: PurposeOperation; settlement_line_id?: string; advance_transfer_id?: string;
  reservation_release_ids: string[]; reservation_releases?: FinanceItem[]; rematch_payables?: FinanceItem[];
  eligible: boolean; reason?: string; amount?: string; original_amount?: string; consumed_amount?: string;
  restored_amount?: string; remaining_amount?: string;
  requires_rematch?: boolean; default_rematches?: PurposeRematch[]; same_batch_rematch_supported?: boolean;
  required_payable_id?: string | null; required_installment_key?: string | null;
}
export interface PurposeOptions {
  record: BusinessRecord; actions: Record<string, boolean>; action_reasons?: Record<string, string>;
  targets: PurposeCandidate[]; bank_status?: string; accounting_status?: string;
}
export interface PurposePreview {
  state_digest: string; valid: boolean; targets: PurposeTarget[]; payables: FinanceItem[];
  advances: FinanceItem[]; reservations: Record<string,string>; payments: FinanceItem[]; changes: FinanceItem[]; financial_floor: unknown;
  reservation_descriptors?: PurposeReservationDescriptor[];
}
export interface PurposeReservationDescriptor {
  id: string; request_source_id: string; label: string; context_label?: string; currency: string;
  original_amount: string; remaining_amount: string; due_date?: string | null;
  invoice_identity?: string; invoice_line_description?: string; purchase_title?: string; order_number?: string;
  installment_label?: string;
}
export interface PurposeHistory { record: BusinessRecord; batches: FinanceItem[]; bank_status?: string; accounting_status?: string }
export interface PurposeRematchRow { key: string; payable_id: string; amount: string; installment_key: string }
export interface PurposeTargetRow { key: string; operation: PurposeOperation; candidate_id: string; release_ids: string[]; rematches: PurposeRematchRow[] }
export function newPurposeTarget(): PurposeTargetRow {
  return { key: crypto.randomUUID(), operation: "request_settlement_reverse", candidate_id: "", release_ids: [], rematches: [] };
}
export function purposeCandidateItems(options: PurposeOptions, operation: PurposeOperation): PurposeCandidate[] {
  return options.targets.filter(item => item.operation === operation && item.eligible === true).map((item,index)=>({...item,label:`${item.context_label || item.label || item.title || purposeOperations[item.operation]} · 原消费 ${typeof item.amount==="string"?item.amount:"待核验"} ${item.currency||""} · 片段 ${index+1}`}));
}
export function normalizePurposeOptions(value: PurposeOptions): PurposeOptions {
  if (!value?.record?.id || !value.actions || !Array.isArray(value.targets)) throw new Error("用途更正候选响应不完整，请重新核验。");
  if(value.targets.some(target=>!Object.hasOwn(purposeOperations,target.operation)||!Array.isArray(target.reservation_release_ids)||target.reservation_release_ids.some(id=>typeof id!=="string")))throw new Error("用途更正原消费协议不完整，请重新核验。");
  return {...value,targets:value.targets.map(target=>({...target,id:target.id || target.settlement_line_id || target.advance_transfer_id || ""})).filter(target=>!!target.id)};
}
export function purposeInstallments(payable: FinanceItem): FinanceItem[] {
  const schedule = payable.schedule as FinanceItem | undefined;
  const items = (Array.isArray(payable.installments) ? payable.installments : schedule?.installments || []) as Array<Record<string, unknown>>;
  return items.filter(item => typeof item.key === "string" && !!item.key).map((item,index) => ({ ...item, id:String(item.key), label:`第${index + 1}期 · ${typeof item.amount === "string" ? item.amount : "金额待核验"} · 到期 ${typeof item.due_date === "string" ? item.due_date : "日期待核验"}` }));
}
export function purposeTargets(rows: PurposeTargetRow[], options: PurposeOptions): PurposeTarget[] {
  if (!rows.length) throw new Error("须明确至少一个原始消费片段。");
  const used = new Set<string>();
  return rows.map((row,index) => {
    const target = purposeCandidateItems(options,row.operation).find(item=>item.id === row.candidate_id);
    if (!target) throw new Error(`第${index + 1}项须从当前可办理的原消费中选择。`);
    const consumption = [...(target.settlement_line_id ? [`settlement:${target.settlement_line_id}`] : []),...(target.advance_transfer_id ? [`transfer:${target.advance_transfer_id}`] : []),...target.reservation_release_ids.map(id=>`release:${id}`)];
    if (!consumption.length || consumption.some(id=>used.has(id))) throw new Error("同一原消费不能在一批重复更正。");
    consumption.forEach(id=>used.add(id));
    if (row.operation === "request_settlement_reverse") {
      const expected = [...target.reservation_release_ids].sort(), actual = [...row.release_ids].sort();
      if (!expected.length || new Set(actual).size !== actual.length || JSON.stringify(expected) !== JSON.stringify(actual)) throw new Error("须逐项核对原完整结算实际消费的全部申请释放，不能遗漏或重复。");
    } else if (row.release_ids.length) throw new Error("预付逆核转不能混入申请结算释放。");
    if (row.operation === "unpaid_advance_transfer_inverse" && row.rematches.length) throw new Error("未付转换逆转不能重新匹配实际现金。");
    const rematches = row.rematches.map((match,lineIndex) => {
      const payable = target.rematch_payables?.find(item=>item.id === match.payable_id);
      if (!payable) throw new Error(`第${index + 1}项重匹配第${lineIndex + 1}行须选择原用途范围内的实际应付。`);
      if (row.operation === "request_settlement_reverse" && target.required_payable_id && target.required_payable_id !== payable.id) throw new Error("申请用途只允许原真实应付，不能改绑其他片段。");
      if (!positiveFinanceAmount(match.amount)) throw new Error("重新匹配金额须为明确正数字符串。");
      const schedule = payable.schedule as FinanceItem | undefined;
      const scheduleId = typeof payable.schedule_id === "string" ? payable.schedule_id : schedule?.id;
      const installments = purposeInstallments(payable);
      if (row.operation === "request_settlement_reverse" && (target.required_installment_key || null) !== (match.installment_key || null)) throw new Error("须保留原申请的稳定分期用途，不能选择其他到期片段。");
      if (installments.length && (!scheduleId || !installments.some(item=>item.id === match.installment_key))) throw new Error("须明确服务返回的当前批准分期及稳定到期片段。");
      if (!installments.length && match.installment_key) throw new Error("当前应付没有可核验的批准分期。");
      return {key:match.key,payable_id:payable.id,amount:match.amount,...(installments.length ? {schedule_id:scheduleId,installment_key:match.installment_key} : {})};
    });
    return {operation:row.operation,...(target.settlement_line_id ? {settlement_line_id:target.settlement_line_id} : {}),...(target.advance_transfer_id ? {advance_transfer_id:target.advance_transfer_id} : {}),reservation_release_ids:row.operation === "request_settlement_reverse" ? [...row.release_ids] : [],rematches};
  });
}
export function validPurposePreview(value: unknown): value is PurposePreview {
  const preview = value as PurposePreview | undefined;
  return !!preview && preview.valid === true && typeof preview.state_digest === "string" && !!preview.state_digest && [preview.targets,preview.changes,preview.payables,preview.advances,preview.payments].every(Array.isArray) && purposeReservationValues(preview.reservations,preview.reservation_descriptors)!==null && (preview.financial_floor as {valid?:unknown}|undefined)?.valid === true;
}
export function purposeReservationValues(value:unknown,descriptors?:unknown):FinanceItem[]|null {
  if(!value||typeof value!=="object"||Array.isArray(value))return null;
  const prototype=Object.getPrototypeOf(value);if(prototype!==Object.prototype&&prototype!==null)return null;
  const amounts=Object.values(value);
  if(amounts.some(amount=>typeof amount!=="string"||!/^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$/.test(amount)))return null;
  if(descriptors!==undefined){
    if(!Array.isArray(descriptors)||descriptors.length!==Object.keys(value).length)return null;
    const known=new Map<string,PurposeReservationDescriptor>();
    for(const item of descriptors){
      if(!item||typeof item!=="object"||typeof item.id!=="string"||known.has(item.id)||!Object.hasOwn(value,item.id)||item.remaining_amount!==(value as Record<string,string>)[item.id]||typeof item.original_amount!=="string"||!/^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$/.test(item.original_amount)||typeof item.label!=="string"||!item.label||typeof item.currency!=="string"||!item.currency||typeof item.request_source_id!=="string"||!item.request_source_id||(item.context_label!==undefined&&typeof item.context_label!=="string"))return null;
      known.set(item.id,item as PurposeReservationDescriptor);
    }
    return Object.entries(value).map(([id,amount],index)=>{const item=known.get(id)!;return{id:`slot-${index+1}`,label:item.context_label||item.label,currency:item.currency,original_amount:item.original_amount,remaining_amount:String(amount),...(typeof item.due_date==="string"?{due_date:item.due_date}:{}),...(typeof item.installment_label==="string"?{installment_label:item.installment_label}:{})};});
  }
  return amounts.map((amount,index)=>({id:`slot-${index+1}`,label:`原申请保留槽位 ${index+1}`,remaining_amount:String(amount)}));
}
export function purposePreviewMatches(request:PurposeTarget[],preview:PurposeTarget[]):boolean {
  const normalized=(targets:PurposeTarget[])=>targets.map(target=>({operation:target.operation,settlement_line_id:target.settlement_line_id||null,advance_transfer_id:target.advance_transfer_id||null,reservation_release_ids:[...target.reservation_release_ids].sort(),rematches:target.rematches.map(match=>({key:match.key,payable_id:match.payable_id,amount:match.amount,schedule_id:match.schedule_id||null,installment_key:match.installment_key||null}))}));
  try{return JSON.stringify(normalized(request))===JSON.stringify(normalized(preview));}catch{return false;}
}
export function purposeResultValid(command: DomainCommand,value: unknown): boolean {
  const response = value as {record?:BusinessRecord;result?:{id?:string};result_kind?:string} | undefined;
  return !!response?.record?.id && response.record.object_key === purposeSource && Number.isInteger(response.record.version) && (command.action === "purpose_correction_create" ? response.result_kind === "enterprise_records" && response.result?.id === response.record.id : command.action === "purpose_correction_apply" && !!response.result?.id && response.result_kind === "enterprise_payable_purpose_correction_batches");
}
