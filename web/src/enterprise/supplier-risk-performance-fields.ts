import { choice,dated,field,factChoices,policies,previous,reviewers } from './SupplierFields';
import type { SupplierField,SupplierFormContext } from './SupplierFields';
import type { SupplierOperation } from './supplier-governance-types';
export function supplierRiskPerformanceFields(op:SupplierOperation,c:SupplierFormContext):SupplierField[]|null {
  if(op==='performance'){
    const orders=c.options.orders.filter(r=>r.supplier_id===c.summary?.supplier.id),selected=orders.find(r=>r.issue_id===c.values.issue_id);
    return [field('issue_id','实际已发行的 L / M 订单','select',true,orders.map(r=>choice(r.issue_id,r.label))),...(selected?.order_kind==='allocated'?[field('order_line_id','该正式订单的实际评价行','select',true,selected.lines.map(l=>choice(l.id,l.label)))]:[]),field('evaluation_date','实际评价日','date'),field('dimension','主观意见评价维度'),field('score','主观评分（0至100，不代替事实指标）','decimal'),field('opinion','实际评价意见','textarea'),reviewers(c)];
  }
  if(op==='performance_review')return [field('performance_id','本次提出异议或复核的实际评价','select',true,factChoices(c.summary?.performances)),field('review_type','本次意见性质','select',true,[choice('internal_objection','内部代录异议（非外部认证）'),choice('review','正式复核'),choice('correction','追加更正')]),field('dimension','本次意见评价维度'),field('score','本次追加评分（可不评分）','decimal',false),field('opinion','本次真实意见与依据','textarea'),reviewers(c),previous('previous_review_id','本次接续的原复核版本',c.summary?.performance_reviews)];
  if(op==='risk')return [policies(c),field('decision','风险处置方式','select',true,[choice('report','报告风险'),choice('suspend','暂停新增承诺'),choice('restore','依据整改证据恢复')]),field('category','风险业务分类'),field('evidence_date','实际证据日','date'),field('description','具体风险与适用范围','textarea'),...dated(),reviewers(c),previous('previous_risk_id','实际当前风险或暂停依据',c.summary?.risks),...(c.values.decision==='restore'?[field('restoration_basis','新的实际整改与恢复依据','textarea')]:[])];
  if(op==='exit')return [policies(c,true),field('exit_date','本次退出日','date'),field('handling_owner_id','真实未结事项责任人','select',true,c.options.reviewers.map(r=>choice(r.id,r.name))),field('handling_due','未结事项处置期限','date'),reviewers(c)];
  if(op==='exit_close')return [field('exit_id','本次核对闭合的真实退出决定','select',true,factChoices(c.summary?.exits)),field('closure_basis','逐项真实闭合依据','textarea'),reviewers(c)];
  return null;
}
