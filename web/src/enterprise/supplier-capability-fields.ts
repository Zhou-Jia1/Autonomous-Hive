import { choice,dated,field,policies,previous,reviewers } from './SupplierFields';
import type { SupplierField,SupplierFormContext } from './SupplierFields';
import type { SupplierOperation } from './supplier-governance-types';
export function supplierCapabilityFields(op:SupplierOperation,c:SupplierFormContext):SupplierField[]|null {
  if(op==='capability'){
    const units=c.options.capacity_units,regions=[...new Set(c.options.policies.filter(p=>Array.isArray(c.values.policy_ids)&&(c.values.policy_ids as string[]).includes(p.id)).map(p=>typeof p.region==='string'?p.region:'').filter(Boolean))];
    return [policies(c,true),field('capacity','明确声明产能','decimal'),field('capacity_unit','业务计量单位（可明确声明新单位）','choice-text',true,units.map(u=>choice(u,u)),'可选当前可读业务的实际单位；首次档案可按原件明确声明新单位，不能冒充官方单位目录。'),field('period_start','产能统计期间起日','date'),field('period_end','产能统计期间终日','date'),field('delivery_regions','明确可交付的规则地域','multi',true,regions.map(r=>choice(r,r))),field('information_date','产能信息截至日','date'),field('declared_by','实际资料声明人'),...dated(),reviewers(c),previous('previous_capability_id','本统计期间接续的原能力版本',c.summary?.capabilities.filter(r=>r.period_start===c.values.period_start&&r.period_end===c.values.period_end&&r.capacity_unit===c.values.capacity_unit))];
  }
  if(op==='contact_change')return [field('purpose','联系人实际业务用途'),field('name','联系人姓名'),field('channel_type','实际联络方式','select',true,[choice('phone','电话'),choice('email','电子邮箱'),choice('postal','邮寄地址'),choice('internal_contact','内部联络')]),field('channel','实际联系渠道','textarea'),field('visibility','个人资料可见范围','select',true,[choice('private','仅实际资料责任人'),choice('team','当前有权团队')]),...dated(),reviewers(c),previous('previous_contact_id','本次接续的原联系人版本',c.summary?.contacts)];
  return null;
}
