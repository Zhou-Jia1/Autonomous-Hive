import type { SupplierObligations } from './supplier-governance-types';
export type ObligationMoment='current_global'|'current_exit'|'historical_exit'|'historical_closure'|'source_preview'|'live_preview';
export const obligationTitles:Record<ObligationMoment,string>={current_global:'当前供应商全局未结事项',current_exit:'当前本退出范围未结事项',historical_exit:'退出批准时的历史未结快照',historical_closure:'闭合批准时的历史未结快照',source_preview:'来源生成时的退出范围未结快照',live_preview:'本次预览时的退出范围未结依据'};
export function isSupplierObligations(value:unknown):value is SupplierObligations {
  if(!value||typeof value!=='object'||Array.isArray(value))return false;
  const v=value as SupplierObligations;
  return typeof v.authority_complete==='boolean'&&typeof v.locally_closed==='boolean'&&(v.authority_complete||!v.locally_closed)&&Array.isArray(v.items)&&Array.isArray(v.local_financial_balances)&&typeof v.statement==='string';
}
export function obligationConclusion(value:SupplierObligations,moment:ObligationMoment):string {
  if(value.authority_complete!==true)return moment==='historical_exit'||moment==='historical_closure'||moment==='source_preview'?'该历史快照当时未能完整核对，不作为当前结论。不能据此判断当时有无未结事项或认定已闭合；旧明细保持隐藏。':'当前不能完整核对未结依据，不能判断有无未结事项或认定已闭合。旧金额和事项清单已隐藏。';
  if(moment==='current_exit')return value.locally_closed?'服务本次完整核对：本退出范围没有本地未结事项。':'本退出范围仍有实际未结事项，须继续处置原责任。';
  if(moment==='historical_exit'||moment==='historical_closure'||moment==='source_preview')return value.locally_closed?'该历史快照记录当时没有本地未结事项，不作为当前结论。':'该历史快照记录当时仍有实际未结事项，不作为当前清单。';
  if(moment==='live_preview')return value.locally_closed?'本次完整预览：所选退出范围没有本地未结事项；应用前仍须重验。':'本次预览的退出范围仍有实际未结事项，不能以备注清除责任。';
  return value.locally_closed?'服务本次完整计算：没有本地未结事项。':'供应商全局仍有实际未结事项，不能据此推断某个退出范围的状态。';
}
