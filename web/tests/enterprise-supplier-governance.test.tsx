import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe,expect,it } from 'vitest';
import type { BusinessRecord } from '../src/enterprise/api';
import { DomainCommandStatus,domainStatusResult,restoreDomainCommand } from '../src/enterprise/domain-command';
import { supplierFields,buildSupplierData,supplierDay,supplierPreviewMatches } from '../src/enterprise/supplier-form-model';
import { makeSupplierCommand,makeSupplierCaseCommand,restoreSupplierCommand,supplierPayload,supplierResultValid } from '../src/enterprise/supplier-command-model';
import { supplierOperations,supplierSourceMap,supplierFactMap,supplierPrefix } from '../src/enterprise/supplier-governance-types';
import type { SupplierCreate,SupplierFact,SupplierFormValues,SupplierOptions,SupplierSummary,SupplierOperation } from '../src/enterprise/supplier-governance-types';
import { SupplierSourceValue,SupplierHistory } from '../src/enterprise/SupplierEvidence';
import { SupplierSourceForm } from '../src/enterprise/SupplierSourceForm';
import { validSupplierOptions } from '../src/enterprise/SupplierWorkbench';
import { SupplierFinanceLinks,supplierAccountMask } from '../src/enterprise/SupplierFinanceLinks';
import type { SupplierCase } from '../src/enterprise/supplier-governance-types';

// Unit fixtures only. These are not runtime seed data or business acceptance evidence.
const supplier:BusinessRecord={id:'UNIT-PRIVATE-SUPPLIER-ID',object_key:'supplier',title:'试验仪器供应商',values:{company_name:'试验仪器供应商'},schema_revision:1,status:'approved',owner_id:'reviewer',scope:'team',version:4};
const fact=(id:string,label:string,other:Record<string,unknown>={}):SupplierFact=>({id,source_id:`SOURCE-${id}`,label,display:{label},current:true,...other});
const arrays={registrations:[],identity_candidates:[fact('candidate','负责人员可读注册')],identity_resolutions:[],entity_links:[],qualifications:[fact('qualification','计量设备资质')],qualification_withdrawals:[],admissions:[fact('admission','原批准准入')],capabilities:[fact('capability','原能力资料')],contacts:[fact('contact','原正式业务联系人')],performances:[fact('performance','真实订单评价')],performance_reviews:[fact('review','原评价复核')],risks:[fact('risk','当前范围暂停')],exits:[fact('exit','正式退出决定')],exit_closures:[],cases:[]};
const summary:SupplierSummary={visibility_basis:'currently_authorized_sources',finance_profiles:[],supplier,legacy_status:'legacy_unreviewed',as_of:'2026-11-10',boundary:{official_registry:'not_connected'},...arrays,obligations:{authority_complete:true,items:[],local_financial_balances:[],locally_closed:true,statement:'本地核对不代表外部结清',bank_status:'not_connected',external_accounting_status:'not_connected'}};
const options:SupplierOptions={origin_mappings:[],capacity_units:['台'],suppliers:[supplier],organizations:[{id:'organization',name:'设备采购部',type:'department',version:1}],categories:[fact('category','仪器品类')],policies:[fact('policy','设备采购部 · 仪器 · 华东',{required_qualification_types:['计量设备'],allowed_grades:['一级'],region:'华东'})],buyers:[fact('buyer','真实法定买方')],reviewers:[{id:'reviewer',name:'实际评审人'}],purchases:[{...supplier,id:'purchase',object_key:'purchase_request',title:'正式仪器需求'}],orders:[{order_kind:'allocated',issue_id:'issue',order_id:'order',supplier_id:supplier.id,label:'正式订单 PO-2026 · 仪器行',lines:[{id:'line',label:'光谱仪 · 3台',purchase_id:'purchase',quantity:'3',unit:'台',delivery_date:'2026-11-09',total_amount:'90',currency:'CNY'}]}],cases:[],operations:Object.keys(supplierOperations) as SupplierOperation[],boundary:{official_registry:'not_connected'},selected_supplier:summary};
function filled(operation:SupplierOperation):SupplierFormValues {
  const values:SupplierFormValues={policy_ids:['policy'],policy_id:'policy',decision:operation==='admission'?'admitted':'report',issue_id:'issue'};
  const fields=supplierFields(operation,{options,summary,values});
  for(const f of fields){if(f.type==='checkbox')values[f.key]=false;else if(f.type==='multi')values[f.key]=f.choices?.length?[f.choices[0].id]:[];else if(f.type==='lines')values[f.key]=['真实业务说明'];else if(f.type==='select')values[f.key]=f.required?f.choices?.[0]?.id||'':'';else if(f.type==='date')values[f.key]='2026-11-10';else values[f.key]=f.type==='decimal'?'25':'真实业务说明';}
  return values;
}
function body(operation:SupplierOperation):SupplierCreate{return {scope:'team',reason:'真实办理依据',idempotency_key:'ORIGINAL-RAW-KEY-MUST-STAY-HIDDEN',extra_values:{},data:buildSupplierData(operation,{options,summary,values:filled(operation)})};}
function source(request:SupplierCreate):BusinessRecord{return {...supplier,id:'actual-source',object_key:supplierSourceMap[request.data.operation],values:{reason:request.reason,request_digest:'HIDDEN-DIGEST',supplier_data:JSON.stringify({format_version:1,protocol:'supplier_governance_v1',record_ids:[supplier.id],fact_refs:[],data:{payload_type:`${request.data.operation}_v1`,request,display:{supplier_name:supplier.title}}})}};}
describe('供应商治理十五操作的实际选择与严格请求',()=>{
  for(const operation of Object.keys(supplierOperations) as SupplierOperation[])it(`${operation}只组装已定义的实际业务请求`,()=>{
    const data=body(operation).data;expect(data.operation).toBe(operation);expect(supplierSourceMap[operation]).toBeTruthy();expect(supplierFactMap[operation]).toBeTruthy();expect(Object.values(data)).not.toContain(undefined);
  });
  it('服务缺失候选或summary数组不能降级为可办理的假空数据',()=>{
    expect(validSupplierOptions(options)).toBe(true);for(const key of ['orders','buyers','cases','policies'])expect(validSupplierOptions({...options,[key]:undefined})).toBe(false);
    expect(validSupplierOptions({...options,selected_supplier:{...summary,contacts:undefined}})).toBe(false);
  });
  it('实际组织、评审人、订单行和current版本均不能手填或猜测',()=>{
    for(const [op,key] of [['category_define','organization_unit_id'],['admission','reviewer_user_ids'],['performance','order_line_id']] as [SupplierOperation,string][]){const values=filled(op);values[key]=key.endsWith('_ids')?['invented']:'invented';expect(()=>buildSupplierData(op,{options,summary,values})).toThrow('真实可读');}
    const values=filled('capability');values.previous_capability_id='capability';expect(()=>buildSupplierData('capability',{options,summary:{...summary,capabilities:[fact('capability','旧版',{current:false})]},values})).toThrow('真实可读');
  });
  it('大数产能保持原十进制字符串，拒绝数字、指数和负数',()=>{
    const values=filled('capability');values.capacity='9007199254740993.000000001';expect((buildSupplierData('capability',{options,summary,values}) as {capacity:string}).capacity).toBe(values.capacity);
    for(const capacity of [25,'1e3','-1','0'])expect(()=>buildSupplierData('capability',{options,summary,values:{...values,capacity} as SupplierFormValues})).toThrow();
  });
  it('业务日期真实且截止当日包含，复审及产能期间不能反序',()=>{
    expect(supplierDay('2026-02-30')).toBe(false);expect(supplierDay('2028-02-29')).toBe(true);
    expect(()=>buildSupplierData('admission',{options,summary,values:{...filled('admission'),review_due:'2026-11-11'}})).toThrow('复审日');
    expect(()=>buildSupplierData('capability',{options,summary,values:{...filled('capability'),period_end:'2026-11-09'}})).toThrow('产能期间');
  });
  it('附条件必须明确逐操作/币种正限额；评分与实际履约指标分开',()=>{
    const values={...filled('admission'),decision:'conditional'};expect(()=>buildSupplierData('admission',{options,summary,values})).toThrow('限额');
    const limits=[{operation:'order_issue' as const,currency:'CNY',maximum_amount:'9007199254740993.01'}];expect((buildSupplierData('admission',{options,summary,values:{...values,limits}}) as {limits:unknown}).limits).toEqual(limits);
    expect(()=>buildSupplierData('admission',{options,summary,values:{...values,limits:[...limits,...limits]}})).toThrow('不重复');
    expect(()=>buildSupplierData('performance',{options,summary,values:{...filled('performance'),score:'101'}})).toThrow('0至100');
  });
  it('选中实际M发行行才送allocated；不允许前端提供计算指标',()=>{
    const request=buildSupplierData('performance',{options,summary,values:{...filled('performance'),metrics:'forged'}});expect(request).toMatchObject({order_kind:'allocated',issue_id:'issue',order_line_id:'line',rule_version:'actual_delivery_v1'});expect(request).not.toHaveProperty('metrics');
  });
  it('预览必须完整匹配原key/operation/真实字段，允许后端可选null规范化',()=>{
    const expected=body('category_define'),value={operation:expected.data.operation,source_key:supplierSourceMap[expected.data.operation],request:{...expected,anchor_id:null,version:null},display:{organization:'设备采购部'},boundary:{}};
    expect(supplierPreviewMatches(expected,value)).toBe(true);expect(supplierPreviewMatches(expected,{...value,request:{...expected,idempotency_key:'changed'}})).toBe(false);expect(supplierPreviewMatches(expected,{...value,source_key:'supplier_registration_source'})).toBe(false);
  });
});
describe('供应商治理来源、无record根命令及隐私展示',()=>{
  it('首次能力档案无订单仍可按真实原件明确声明计量单位，不冒认官方单位目录',()=>{
    const values={...filled('capability'),capacity_unit:'台／统计月'};
    expect(buildSupplierData('capability',{options:{...options,orders:[],capacity_units:[]},summary,values})).toMatchObject({capacity_unit:'台／统计月',period_start:'2026-11-10',period_end:'2026-11-10'});
  });
  it('事项动作保存真实case版本、以其真实source作为anchor，恢复必须匹配CASE_ACTIONS事实',()=>{
    const item={...fact('case-1','资质到期'),version:2,actions:{acknowledge:true,resolve:false}} as SupplierCase;
    const command=makeSupplierCaseCommand(item,'acknowledge','本人实际接收','ORIGINAL-CASE-KEY');
    expect(new URL(command.status_path,'https://local.invalid').searchParams.get('anchor')).toBe(item.source_id);
    expect(restoreSupplierCommand(JSON.stringify(command),`case:${item.id}`)).toEqual(command);
    const record=source(body('qualification'));record.id=item.source_id;
    const result={record,result:{id:'action-fact',case_id:item.id,source_id:item.source_id},result_kind:'enterprise_supplier_governance_case_actions'};
    expect(supplierResultValid(command,result)).toBe(true);expect(supplierResultValid(command,{...result,result:{...result.result,case_id:'other'}})).toBe(false);
    expect(restoreSupplierCommand(JSON.stringify({...command,status_path:command.status_path.replace(item.source_id,item.id)}),`case:${item.id}`)).toBeNull();
  });
  it('只展示既有N档案与账户遮罩，不把明文、secret或指纹带入界面',()=>{
    expect(supplierAccountMask('6222000012345678')).not.toContain('62220000');expect(supplierAccountMask('****5678')).toBe('****5678');
    const html=renderToStaticMarkup(createElement(SupplierFinanceLinks,{profiles:[{id:'profile',supplier_id:supplier.id,buyer_id:'private-buyer',source_id:'profile-source',label:'正式买方适用档案',accounts:[{id:'account',source_id:'account-source',mask:'****5678',currency:'CNY',current:true,external_verified:false}],account_authority:'procurement_finance_profiles',bank_verification:'not_connected'}],onOpen:()=>{}}));
    expect(html).toContain('****5678');expect(html).toContain('独立核对');expect(html).not.toContain('private-buyer');expect(html).not.toContain('account-source');
  });
  it('无record配置只在本地namespace保存workspace，status省anchor且绝不送record_id',()=>{
    const original=body('category_define'),command=makeSupplierCommand('category_define','workspace',original,undefined,original.idempotency_key),url=new URL(command.status_path,'https://local.invalid');
    expect(url.searchParams.has('anchor')).toBe(false);expect(url.searchParams.has('record_id')).toBe(false);expect(restoreDomainCommand(JSON.stringify(command),'workspace',supplierPrefix)).toEqual(command);
    expect(restoreSupplierCommand(JSON.stringify({...command,status_path:command.status_path+'&anchor=unit:organization'}),'workspace')).toBeNull();
  });
  it('实际anchor/version/action/key及路径不能静默替换，完整body保持原样',()=>{
    const original={...body('registration'),anchor_id:supplier.id,version:4},command=makeSupplierCommand('registration',supplier.id,original,undefined,original.idempotency_key),raw=JSON.stringify(command);
    expect(restoreSupplierCommand(raw,supplier.id)?.body).toEqual(original);
    for(const changed of [{...command,body:{...command.body,version:0}},{...command,status_path:command.status_path.replace('supplier_governance_create','supplier_governance_apply')},{...command,path:'/procurement-settlement/corrections'}])expect(restoreSupplierCommand(JSON.stringify(changed),supplier.id)).toBeNull();expect(raw).toBe(JSON.stringify(command));
  });
  it('create恢复须是同种来源record；apply须是该来源的真实对应fact',()=>{
    const request=body('qualification'),record=source(request),create=makeSupplierCommand('qualification','workspace',request),apply=makeSupplierCommand('qualification',record.id,{version:4,material_id:'physical-original'},record.id);
    const saved={found:true,record,result:record,result_kind:'enterprise_records'};expect(supplierResultValid(create,domainStatusResult(create,saved))).toBe(true);expect(supplierResultValid(create,{...saved,result_kind:supplierFactMap.qualification})).toBe(false);
    const result={id:'real-fact',source_id:record.id};expect(supplierResultValid(apply,{record,result,result_kind:supplierFactMap.qualification})).toBe(true);expect(supplierResultValid(apply,{record,result:{...result,source_id:'other'},result_kind:supplierFactMap.qualification})).toBe(false);
  });
  it('五键envelope及payload/source映射严格，页面不dump内部引用、摘要或原key',()=>{
    const request=body('registration'),record=source(request);expect(supplierPayload(record)).not.toBeNull();
    const html=renderToStaticMarkup(createElement(SupplierSourceValue,{record,field:'supplier_data'}));expect(html).toContain('人工');for(const hidden of ['UNIT-PRIVATE-SUPPLIER-ID','ORIGINAL-RAW-KEY','HIDDEN-DIGEST','record_ids','fact_refs'])expect(html).not.toContain(hidden);
    expect(supplierPayload({...record,object_key:supplierSourceMap.contact_change})).toBeNull();
  });
  it('十五操作分组业务文案、退出责任与事实/主观口径可见，不暴露raw account',()=>{
    const form=renderToStaticMarkup(createElement(SupplierSourceForm,{options,summary,disabled:false,onSubmit:()=>{},onError:()=>{}}));for(const label of Object.values(supplierOperations))expect(form).toContain(label);expect(form).not.toContain('placeholder="JSON"');
    const html=renderToStaticMarkup(createElement(SupplierHistory,{summary:{...summary,performances:[fact('performance','PO-2026履约',{metrics:{ordered_quantity:'3',net_accepted_quantity:'2',account_number:'NEVER-RENDER-ACCOUNT'}})]},onOpen:()=>{}}));expect(html).toContain('所选正式订单数量');expect(html).toContain('本地核对不代表外部结清');expect(html).not.toContain('NEVER-RENDER-ACCOUNT');
  });
  it('待核对区只显示业务动作，不显示原key或私有联系人body',()=>{
    const command=makeSupplierCommand('category_define','workspace',body('category_define'));
    const html=renderToStaticMarkup(createElement(DomainCommandStatus,{command:{pending:command,busy:false,error:'',notice:'',rejected:false,execute:async()=>undefined,check:async()=>{},setError:()=>{},release:()=>{}}}));expect(html).toContain('生成供应商治理审批来源');expect(html).not.toContain(command.body.idempotency_key);
  });
});
