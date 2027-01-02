import { afterEach,describe,expect,it,vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { SupplierObligationsView,SupplierFactCard } from '../src/enterprise/SupplierEvidence';
import { SupplierPerformanceEvidence,SupplierSubjectiveEvidence } from '../src/enterprise/SupplierPerformanceEvidence';
import { validSupplierOptions } from '../src/enterprise/SupplierWorkbench';
import { supplierPayload,makeSupplierCommand,restoreSupplierCommand } from '../src/enterprise/supplier-command-model';
import { supplierPreviewMatches } from '../src/enterprise/supplier-form-model';
import { createSupplierEvidenceScope,readSupplierAwareBusinessRecord } from '../src/enterprise/supplier-evidence-scope';
import { enterprise } from '../src/enterprise/api';
import type { BusinessRecord } from '../src/enterprise/api';
import type { SupplierCreate,SupplierFact,SupplierObligations } from '../src/enterprise/supplier-governance-types';
import { supplierCapabilityFields } from '../src/enterprise/supplier-capability-fields';
afterEach(()=>vi.unstubAllGlobals());
const render=(element:ReturnType<typeof createElement>)=>renderToStaticMarkup(element);
describe('供应商真实双库DTO与授权子集语义',()=>{
  for(const backend of ['sqlite','postgres'])it(`${backend}实际options/source/preview响应由当前consumer直接解析`,()=>{
    // Real isolated backend test responses. No runtime requests or copied secret-bearing fixture.
    const dto=JSON.parse(readFileSync(new URL(`./fixtures/supplier/DTO-${backend}.json`,import.meta.url),'utf8'));
    expect(validSupplierOptions(dto.options)).toBe(true);
    expect(supplierPayload(dto.source.record)).not.toBeNull();
    expect(supplierPreviewMatches(dto.preview.request,dto.preview)).toBe(true);
    const html=render(createElement(SupplierFactCard,{fact:dto.options.selected_supplier.capabilities[0],onOpen:()=>{}}));
    for(const key of ['profile_key','series_key','scope_key']){
      expect(html).not.toContain(key);const value=dto.options.selected_supplier.capabilities[0][key];if(typeof value==='string')expect(html).not.toContain(value);
    }
  });
  it('无完整未结权限时空清单是未知，即便混入旧值也不显示金额或闭合结论',()=>{
    const value:SupplierObligations={authority_complete:false,locally_closed:false,items:[{label:'STALE-SECRET-OBLIGATION',amount:'991188.66'}],local_financial_balances:[{debt_amount:'881199.55'}],statement:'当前无权完整核对未结依据',bank_status:'not_connected',external_accounting_status:'not_connected'};
    const html=render(createElement(SupplierObligationsView,{value}));expect(html).toContain('不能判断有无未结事项');for(const secret of ['STALE-SECRET','991188.66','881199.55','没有本地未结事项','仍有实际未结事项'])expect(html).not.toContain(secret);
    expect(render(createElement(SupplierObligationsView,{value:{...value,locally_closed:true}}))).not.toContain('没有本地未结事项');
  });
  it('完整权限的真实空清单与有未结责任分别显示，未知exit不标为闭合',()=>{
    const complete:SupplierObligations={authority_complete:true,locally_closed:true,items:[],local_financial_balances:[],statement:'实际完整核对',bank_status:'not_connected',external_accounting_status:'not_connected'};
    expect(render(createElement(SupplierObligationsView,{value:complete}))).toContain('服务本次完整计算：没有本地未结事项');
    expect(render(createElement(SupplierObligationsView,{value:{...complete,locally_closed:false,items:[{label:'实际仍应交付',amount:'3',unit:'台'}]}}))).toContain('实际仍应交付');
    const html=render(createElement(SupplierFactCard,{fact:{id:'exit',source_id:'source',status:'exit_authority_unavailable',status_label:'无完整未结依据读取权限'} as SupplierFact,onOpen:()=>{}}));expect(html).toContain('当前不能完整核对退出未结依据');expect(html).not.toContain('已闭合');
  });
  it('能力系列当前版本不冒充当下生效，过期期间不冒充当前产能',()=>{
    const html=render(createElement(SupplierFactCard,{fact:{id:'cap',source_id:'source',current:true,effective:false,expired:true,information_period_expired:true,period_start:'2026-01-01',period_end:'2026-01-31',valid_until:'2027-12-31',capacity:'90',capacity_unit:'台',series_key:'HIDDEN-SERIES',profile_key:'HIDDEN-PROFILE',scope_key:'HIDDEN-SCOPE'} as SupplierFact,onOpen:()=>{}}));
    expect(html).toContain('是否本资料系列当前版本');expect(html).toContain('是否当下生效');expect(html).toContain('信息统计期间是否已过');expect(html).toContain('2026-01-31');for(const hidden of ['HIDDEN-SERIES','HIDDEN-PROFILE','HIDDEN-SCOPE'])expect(html).not.toContain(hidden);
  });
  it('能力接续选择尊重实际期间和单位，不把另一期current版本作为本期前版',()=>{
    const dto=JSON.parse(readFileSync(new URL('./fixtures/supplier/DTO-sqlite.json',import.meta.url),'utf8')),summary=dto.options.selected_supplier;
    const actual=summary.capabilities[0],different={...actual,id:'OTHER-PERIOD-HEAD',period_start:'2030-01-01',period_end:'2030-12-31',current:true};
    const fields=supplierCapabilityFields('capability',{options:dto.options,summary:{...summary,capabilities:[actual,different]},values:{period_start:actual.period_start,period_end:actual.period_end,capacity_unit:actual.capacity_unit}})!;
    const previous=fields.find(row=>row.key==='previous_capability_id');expect(previous?.choices?.map(row=>row.id)).toEqual([actual.id]);
  });
  it('未来联系人head与仍有效旧版分别显示服务器current/effective，不提前换成未来渠道',()=>{
    const old={id:'old',source_id:'old-source',purpose:'日常联络',name:'仍有效联系人',current:false,effective:true,channel:'old@example.test',valid_from:'2026-01-01',valid_until:'2026-12-31'} as SupplierFact;
    const future={...old,id:'future',source_id:'future-source',name:'未来联系人',current:true,effective:false,channel:'future@example.test',valid_from:'2027-01-01',valid_until:'2027-12-31'};
    const past=render(createElement(SupplierFactCard,{fact:old,onOpen:()=>{}})),next=render(createElement(SupplierFactCard,{fact:future,onOpen:()=>{}}));
    expect(past).toMatch(/是否当下生效<\/dt><dd>是/);expect(next).toMatch(/是否当下生效<\/dt><dd>否/);expect(past).toContain('old@example.test');expect(past).not.toContain('future@example.test');
  });
});
describe('履约归属、正式交期与人工意见互不替代',()=>{
  it('归属不足的null比率显示未知而不是0，数量保守边界与两种交期分列',()=>{
    const metrics={coverage:{status:'insufficient_unattributed',unattributed_posting_ids:['HIDDEN-POSTING']},original_delivery_date:'2026-11-01',evaluated_delivery_date:'2026-11-10',ordered_quantity:'10',on_time_accepted_quantity:'2',formally_revised_on_time_quantity:'5',remaining_quantity:'8',remaining_quantity_is_upper_bound:true,net_accepted_quantity:'2',net_accepted_quantity_is_lower_bound:true,unit:'台',on_time_order_ratio:null,rejection_inspection_ratio:null,return_accepted_ratio:null};
    const html=render(createElement(SupplierPerformanceEvidence,{metrics}));expect(html).toContain('归属资料不足');expect(html).toContain('原始正式承诺交期');expect(html).toContain('所选正式修订交期');expect(html).toContain('正式修订交期内净留存量');expect(html).toContain('保守上界');expect(html).toContain('保守下界');expect(html).not.toContain('HIDDEN-POSTING');expect(html).not.toContain('0.000000');
  });
  it('完整归属比例保留实际分母，null或非字符串不能补成0',()=>{
    const html=render(createElement(SupplierPerformanceEvidence,{metrics:{coverage:{status:'complete_explicit'},denominators:{on_time_order_ratio:'10',rejection_inspection_ratio:'0',return_accepted_ratio:'0'},on_time_order_ratio:'0.200000',rejection_inspection_ratio:null,return_accepted_ratio:0,unit:'台'}}));
    expect(html).toContain('0.200000');expect(html).toContain('实际分母 10 台');expect(html).toContain('无适用分母，未计算');expect(html).toContain('尚不能完整核对');
  });
  it('主观意见单列实际批准人且不聚合评级，不显示actor或scope哈希',()=>{
    const html=render(createElement(SupplierSubjectiveEvidence,{value:{dimension:'交付沟通',score:'75',opinion:'实际人工意见',actual_reviewers:['ACTOR-PRIVATE-ID'],aggregate_score_applied:false},members:[{user_id:'ACTOR-PRIVATE-ID',name:'实际批准人'}]}));expect(html).toContain('实际批准人');expect(html).toContain('人工意见与评分');expect(html).toContain('不自动改变准入');expect(html).not.toContain('ACTOR-PRIVATE-ID');
  });
  it('实际验收按钮仅消费receipt_id，不把posting或return fact当业务记录',()=>{
    const html=render(createElement(SupplierPerformanceEvidence,{metrics:{coverage:{status:'complete_explicit'},events:[{receipt_id:'ACTUAL-RECEIPT-RECORD',received_date:'2026-11-10',accepted_quantity:'3',posting_id:'HIDDEN-POSTING',return_ids:['HIDDEN-RETURN']}],unit:'台'},onOpen:()=>{}}));
    expect(html).toContain('查看验收资料 1');expect(html).toContain('2026-11-10');for(const hidden of ['ACTUAL-RECEIPT-RECORD','HIDDEN-POSTING','HIDDEN-RETURN'])expect(html).not.toContain(hidden);
  });
});
describe('200筛除资料也使来源与附件失效，原POST与pending独立保留',()=>{
  it('已知部分字段不可读的供应商来源不能先打开正文再等第二次权限失败',async()=>{
    const record={id:'source',version:4,object_key:'supplier_registration_source',values:{supplier_data:'MUST-NOT-OPEN'},schema_snapshot:[{key:'supplier_data',label:'固定依据',type:'text'}],access:{actions:{read:true},readable_fields:[],writable_fields:[],policy_version:2}};
    vi.stubGlobal('fetch',vi.fn(()=>Promise.resolve(new Response(JSON.stringify(record),{headers:{'Content-Type':'application/json'}}))));
    await expect(readSupplierAwareBusinessRecord('source',new AbortController().signal,createSupplierEvidenceScope())).rejects.toMatchObject({status:403});
  });
  it('旧真实GET晚归200不能重开已失效source；新GET仍可打开当前准许来源',async()=>{
    let finishGet!:(value:Response)=>void,finishPost!:(value:Response)=>void;const scope=createSupplierEvidenceScope(),source={id:'source',version:4,object_key:'supplier_registration_source',title:'OLD-SENSITIVE-SOURCE'} as BusinessRecord;
    const request={scope:'team',reason:'实际依据',extra_values:{},idempotency_key:'ORIGINAL-KEY',data:{operation:'category_define',organization_unit_id:'actual-unit',code:'instrument',label:'仪器',rule_version:'v1'}} as SupplierCreate;
    const command=makeSupplierCommand('category_define','workspace',request,undefined,request.idempotency_key),saved=JSON.stringify(command),pending=new Map([['namespace',saved]]);
    let visible:unknown=source,files=['OLD-SENSITIVE-ORIGINAL'];scope.subscribe(()=>{visible=null;files=[];});
    vi.stubGlobal('fetch',vi.fn((_url:string,options:RequestInit)=>options.method==='POST'?new Promise<Response>(resolve=>{expect(options.signal).toBeUndefined();finishPost=resolve;}):new Promise<Response>(resolve=>{finishGet=resolve;})));
    const controller=new AbortController(),read=readSupplierAwareBusinessRecord(source.id,controller.signal,scope).then(value=>{visible=value;return value;}).catch(error=>error as Error);
    const post=enterprise('/supplier-governance/sources',{method:'POST',body:JSON.stringify(command.body)});
    scope.invalidate();expect(visible).toBeNull();expect(files).toEqual([]);expect(pending.get('namespace')).toBe(saved);expect(restoreSupplierCommand(saved,'workspace')).toEqual(command);
    finishGet(new Response(JSON.stringify(source),{headers:{'Content-Type':'application/json'}}));expect((await read).message).toContain('旧来源与附件不再使用');expect(visible).toBeNull();
    finishPost(new Response(JSON.stringify({committed:true}),{headers:{'Content-Type':'application/json'}}));expect(await post).toEqual({committed:true});expect(pending.get('namespace')).toBe(saved);
    const next=readSupplierAwareBusinessRecord(source.id,controller.signal,scope);finishGet(new Response(JSON.stringify({...source,version:5,title:'CURRENT-AUTHORIZED-SOURCE'}),{headers:{'Content-Type':'application/json'}}));expect((await next).version).toBe(5);
  });
});
