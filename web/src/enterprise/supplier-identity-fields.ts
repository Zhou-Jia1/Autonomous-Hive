import { choice,field,factChoices,reviewers } from './SupplierFields';
import type { SupplierField,SupplierFormContext } from './SupplierFields';
import type { SupplierOperation } from './supplier-governance-types';
export function supplierIdentityFields(op:SupplierOperation,c:SupplierFormContext):SupplierField[]|null {
  if(op==='registration')return [field('jurisdiction','声明法域'),field('identity_value','声明的法定身份原文'),field('legal_name','声明的法定名称'),field('aliases','正式别名（每行一个）','lines',false),field('submitted_date','实际资料提交日','date'),field('responsible_user_id','实际内部责任人','select',true,c.options.reviewers.map(r=>choice(r.id,r.name)))];
  if(op==='identity_resolution')return [field('candidate_id','有权核对的待裁决注册','select',true,factChoices(c.summary?.identity_candidates)),field('decision','真实裁决结论','select',true,[choice('link_existing','建立实体对应（不合并账款）'),choice('reject_registration','拒绝本次注册')]),reviewers(c),field('review_basis','双方真实原件与裁决依据','textarea')];
  return null;
}
