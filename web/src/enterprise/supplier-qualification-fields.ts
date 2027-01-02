import { choice,dated,field,factChoices,policies,previous,reviewers,stringValue } from './SupplierFields';
import type { SupplierField,SupplierFormContext } from './SupplierFields';
import type { SupplierOperation } from './supplier-governance-types';
export function supplierQualificationFields(op:SupplierOperation,c:SupplierFormContext):SupplierField[]|null {
  if(op==='qualification'){
    const selected=Array.isArray(c.values.policy_ids)?c.values.policy_ids as string[]:[];
    const types=[...new Set(c.options.policies.filter(r=>selected.includes(r.id)).flatMap(r=>Array.isArray(r.required_qualification_types)?r.required_qualification_types.filter((v):v is string=>typeof v==='string'):[]))];
    return [policies(c,true),field('qualification_type','所选规则要求的实际资质类型','select',true,types.map(t=>choice(t,t))),field('rule_version','本次核对规则版本'),field('certificate_reference','真实证书编号或业务凭据'),field('declared_issuer','资料声明的颁发方'),field('information_date','资料信息日','date'),...dated(),reviewers(c),previous('previous_qualification_id','续接的原资质版本',c.summary?.qualifications)];
  }
  if(op==='qualification_withdrawal')return [field('qualification_id','实际被撤回的当前资质','select',true,factChoices(c.summary?.qualifications,true)),field('withdrawal_date','实际撤回生效日','date'),reviewers(c)];
  if(op==='admission'){
    const policy=c.options.policies.find(r=>r.id===c.values.policy_id),grades=Array.isArray(policy?.allowed_grades)?policy.allowed_grades.filter((v):v is string=>typeof v==='string'):[];
    return [policies(c),field('decision','本次真实准入结论','select',true,[choice('admitted','准入'),choice('conditional','附条件准入（明确限额）'),choice('rejected','拒绝')]),field('grade','所选规则实际准入等级','select',true,grades.map(g=>choice(g,g))),field('rule_version','本次评审规则版本'),field('qualification_ids','本次明确引用的逐证版本','multi',false,factChoices(c.summary?.qualifications,true)),reviewers(c),field('review_basis','真实评审依据','textarea'),...dated(),field('review_due','复审日（须在本次有效期内）','date'),previous('previous_admission_id','本次复审接续的原准入决定',c.summary?.admissions)];
  }
  return null;
}
