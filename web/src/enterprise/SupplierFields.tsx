import type { SupplierFact, SupplierFormValues, SupplierOptions, SupplierSummary } from './supplier-governance-types';

export interface SupplierChoice {id:string;label:string}
export interface SupplierField {key:string;label:string;type?:'text'|'date'|'decimal'|'textarea'|'select'|'multi'|'lines'|'checkbox'|'choice-text';required?:boolean;choices?:SupplierChoice[];note?:string}
export interface SupplierFormContext {options:SupplierOptions;summary:SupplierSummary|null;values:SupplierFormValues}
export const stringValue=(v:unknown)=>typeof v==='string'?v:'';
export const choice=(id:string,label:string):SupplierChoice=>({id,label});
export function factLabel(row:SupplierFact):string {
  const display=row.display||{};
  const scope=display.scope&&typeof display.scope==='object'?display.scope as Record<string,unknown>:{};
  const parts=[stringValue(row.label),...['supplier_name','organization','category','region','order_number','purchase_title','qualification_type','certificate_reference','policy_version','rule_version','name','purpose','valid_from','valid_until','information_date','period_start','period_end','capacity','capacity_unit'].map(k=>stringValue(display[k])||stringValue(row[k])||stringValue(scope[k]))].filter(Boolean);
  if(row.current===true)parts.push('本资料系列当前版本');
  if(row.withdrawn===true)parts.push('已撤回');
  if(row.expired===true)parts.push('已过期');
  return [...new Set(parts)].join(' · ')||'实际已授权业务依据';
}
export const factChoices=(rows:SupplierFact[]=[],currentOnly=false)=>rows.filter(r=>!currentOnly||r.current===true).map(r=>choice(r.id,factLabel(r)));
export function field(key:string,label:string,type:SupplierField['type']='text',required=true,choices?:SupplierChoice[],note?:string):SupplierField{return {key,label,type,required,choices,note};}
export const dated=()=>[field('valid_from','生效日（北京时间）','date'),field('valid_until','有效截止日（包含当日）','date')];
export const reviewers=(c:SupplierFormContext)=>field('reviewer_user_ids','实际评审人','multi',true,c.options.reviewers.map(r=>choice(r.id,r.name)),'本次标准流程仍须由这些实际人员批准。');
export const policies=(c:SupplierFormContext,multi=false)=>field(multi?'policy_ids':'policy_id','实际适用治理范围',multi?'multi':'select',true,factChoices(c.options.policies,true));
export const previous=(key:string,label:string,rows:SupplierFact[]=[])=>field(key,label,'select',false,factChoices(rows,true),'换版请选择服务标为当前的原版本；首次办理留空。');
export function SupplierFields({fields,values,onChange,disabled}:{fields:SupplierField[];values:SupplierFormValues;onChange:(key:string,value:string|string[]|boolean)=>void;disabled:boolean}) {
  return <div className="supplier-fields">{fields.map(f=>{
    const value=values[f.key];
    if(f.type==='multi')return <fieldset className="supplier-field-group" key={f.key} disabled={disabled}><legend>{f.label}{f.required?' *':''}</legend>{!f.choices?.length&&<p className="ent-muted">当前没有可完整读取的候选，请先办理所需业务依据。</p>}{f.choices?.map(item=><label className="ent-checkbox" key={item.id}><input type="checkbox" checked={Array.isArray(value)&&(value as string[]).includes(item.id)} onChange={e=>onChange(f.key,e.target.checked?[...(Array.isArray(value)?value as string[]:[]),item.id]:(value as string[]).filter(id=>id!==item.id))}/><span>{item.label}</span></label>)}{f.note&&<p className="ent-note">{f.note}</p>}</fieldset>;
    if(f.type==='checkbox')return <label className="ent-checkbox" key={f.key}><input type="checkbox" checked={value===true} onChange={e=>onChange(f.key,e.target.checked)}/>{f.label}</label>;
    return <label key={f.key}>{f.label}{f.required?' *':''}{f.type==='select'?<select required={f.required} value={stringValue(value)} onChange={e=>onChange(f.key,e.target.value)}><option value="">{f.required?'选择实际可读业务对象':'首次办理／不指定原版本'}</option>{f.choices?.map(item=><option key={item.id} value={item.id}>{item.label}</option>)}</select>:f.type==='textarea'||f.type==='lines'?<textarea required={f.required} value={f.type==='lines'&&Array.isArray(value)?(value as string[]).join('\n'):stringValue(value)} onChange={e=>onChange(f.key,f.type==='lines'?e.target.value.split('\n'):e.target.value)} rows={3}/>:<><input type={f.type==='date'?'date':'text'} inputMode={f.type==='decimal'?'decimal':undefined} list={f.type==='choice-text'?`supplier-${f.key}-choices`:undefined} required={f.required} value={stringValue(value)} onChange={e=>onChange(f.key,e.target.value)}/>{f.type==='choice-text'&&<datalist id={`supplier-${f.key}-choices`}>{f.choices?.map(item=><option key={item.id} value={item.id}>{item.label}</option>)}</datalist>}</>}{f.type==='select'&&stringValue(value)&&<span className="ent-note supplier-selected">{f.choices?.find(item=>item.id===value)?.label}</span>}{f.note&&<span className="ent-note">{f.note}</span>}</label>;
  })}</div>;
}
