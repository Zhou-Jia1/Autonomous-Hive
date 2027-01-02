import { describe,expect,it } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { Member,ProcessInstance } from '../src/enterprise/api';
import { ProcessSnapshot,SupplierProcessContext } from '../src/enterprise/SupplierProcessSnapshot';
const render=(element:ReturnType<typeof createElement>)=>renderToStaticMarkup(element);
const members=[{id:'HIDDEN-ACTOR-ID',name:'实际经办员'}] as Member[];
function process(name='实际供应商甲'):ProcessInstance {
  const payload={format_version:1,protocol:'supplier_governance_v1',record_ids:['HIDDEN-SUPPLIER-ID'],fact_refs:[{kind:'entity',id:'HIDDEN-FACT-ID'}],data:{payload_type:'registration_v1',request:{data:{operation:'registration',supplier_id:'HIDDEN-SUPPLIER-ID',jurisdiction:'CN-QA',identity_scheme:'manual_exact_v1',identity_value:'公开声明业务号',legal_name:'公开声明主体',responsible_user_id:'HIDDEN-ACTOR-ID'},reason:'按合成非空原件核对',idempotency_key:'HIDDEN-ORIGINAL-KEY'},display:{supplier_name:name,identity_digest:'HIDDEN-IDENTITY-DIGEST',channel:'PRIVATE-CONTEXT-MUST-NOT-RENDER'}}};
  return {id:'HIDDEN-PROCESS-ID',version:4,title:'供应商注册与身份资料',record_title:'供应商注册与身份资料',status:'completed',definition_id:'definition',record_id:'HIDDEN-SOURCE-ID',object_key:'supplier_registration_source',snapshot:{supplier_data:JSON.stringify(payload),reason:'本次实际办理依据',request_digest:'HIDDEN-REQUEST-HASH'},history:[{action:'approve',actor_id:'HIDDEN-ACTOR-ID',at:'2026-11-11T06:00:00+00:00',comment:'对照原件本人批准',node_id:'HIDDEN-NODE-ID',raw_key:'HIDDEN-HISTORY-KEY'}]};
}
describe('供应商标准流程的可辨业务上下文与安全审批快照',()=>{
  it('同标题甲乙流程使用各自服务冻结供应商名称区分，不带私有核验字段',()=>{
    const a=render(createElement(SupplierProcessContext,{process:process('实际供应商甲')})),b=render(createElement(SupplierProcessContext,{process:process('实际供应商乙')}));
    expect(a).toContain('实际供应商甲');expect(b).toContain('实际供应商乙');expect(a).not.toEqual(b);
    for(const hidden of ['HIDDEN-','PRIVATE-CONTEXT','公开声明业务号','supplier_data'])expect(a+b).not.toContain(hidden);
  });
  it('SUP展开使用业务字段与实际批准人名称，原key/hash/内部指针和canonical载荷不入DOM',()=>{
    const html=render(createElement(ProcessSnapshot,{process:process(),members}));
    for(const visible of ['公开声明主体','公开声明业务号','实际供应商甲','本次实际办理依据','实际经办员','对照原件本人批准'])expect(html).toContain(visible);
    for(const hidden of ['HIDDEN-','supplier_governance_v1','idempotency_key','record_ids','request_digest','actor_id','node_id','<pre>'])expect(html).not.toContain(hidden);
    expect(html).toContain('审批时');expect(html).toContain('当前');
  });
  it('错误协议不显示伪上下文或原始快照，明确要求重新核验',()=>{
    const p=process();p.snapshot!.supplier_data=String(p.snapshot!.supplier_data).replace('supplier_governance_v1','untrusted_protocol');
    const context=render(createElement(SupplierProcessContext,{process:p})),html=render(createElement(ProcessSnapshot,{process:p,members}));
    expect(context).toBe('');expect(html).toContain('重新核验');for(const hidden of ['HIDDEN-','untrusted_protocol','实际供应商甲','公开声明业务号'])expect(html).not.toContain(hidden);
  });
  it('来源类型与操作错配时不采用任意JSON内的supplier_name',()=>{
    const p=process();p.object_key='supplier_admission_source';
    expect(render(createElement(SupplierProcessContext,{process:p}))).toBe('');
    const html=render(createElement(ProcessSnapshot,{process:p,members}));expect(html).toContain('重新核验');expect(html).not.toContain('实际供应商甲');expect(html).not.toContain('HIDDEN-');
  });
  it('名称只是React文本，超长名称有限长度且没有ID或对象fallback',()=>{
    const escaped=render(createElement(SupplierProcessContext,{process:process('<script>业务名称</script>')}));expect(escaped).toContain('&lt;script&gt;');expect(escaped).not.toContain('<script>');
    const long=render(createElement(SupplierProcessContext,{process:process('甲'.repeat(500))}));expect(long).not.toContain('甲'.repeat(161));
    for(const name of ['a'.repeat(64),'123e4567-e89b-12d3-a456-426614174000'])expect(render(createElement(SupplierProcessContext,{process:process(name)}))).toBe('');
  });
  it('非SUP流程继续原有通用展示，不把任意同名字段误当治理来源',()=>{
    const p=process();p.object_key='expense';p.snapshot={amount:'12.5',note:'普通审批输入'};
    expect(render(createElement(SupplierProcessContext,{process:p}))).toBe('');const html=render(createElement(ProcessSnapshot,{process:p,members}));expect(html).toContain('12.5');expect(html).toContain('普通审批输入');expect(html).toContain('<pre>');
  });
});
