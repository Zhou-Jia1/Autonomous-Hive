import { choice,dated,factChoices,field,previous,reviewers } from './SupplierFields';
import type { SupplierField,SupplierFormContext } from './SupplierFields';
import type { SupplierOperation } from './supplier-governance-types';
export function supplierConfigFields(op:SupplierOperation,c:SupplierFormContext):SupplierField[]|null {
  const org=field('organization_unit_id','真实采购组织','select',true,c.options.organizations.filter(r=>r.active!==false).map(r=>choice(r.id,r.name)));
  if(op==='category_define')return [org,field('code','供应品类业务编码'),field('label','供应品类名称'),field('rule_version','分类规则版本'),previous('previous_category_id','本次接续的原品类版本',c.options.categories)];
  if(op==='scope_policy')return [org,field('category_id','正式已批准供应品类','select',true,factChoices(c.options.categories,true)),field('region','明确治理地域'),field('buyer_id','实际法定买方（可不指定）','select',false,factChoices(c.options.buyers)),field('policy_version','本次治理规则版本'),...dated(),field('enabled','本规则启用','checkbox',false),field('enforcement','新承诺适用策略','select',true,[choice('selected_origins','仅治理已明确映射的原需求'),choice('all_new_commitments','未映射新需求也拒绝新承诺')]),field('required_qualification_types','必须具备的资质类型（每行一种）','lines',false),field('allowed_grades','可准入等级（每行一种）','lines'),reviewers(c),previous('previous_policy_id','接续的原治理规则版本',c.options.policies)];
  if(op==='origin_mapping')return [field('purchase_id','本次明确映射的实际采购需求','select',true,c.options.purchases.map(r=>choice(r.id,r.title))),field('policy_id','该需求实际适用的已批准规则','select',true,factChoices(c.options.policies,true)),previous('previous_mapping_id','该实际需求接续的原映射',c.options.origin_mappings.filter(r=>r.purchase_id===c.values.purchase_id))];
  return null;
}
