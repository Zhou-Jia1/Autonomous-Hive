import { describe,expect,it } from 'vitest';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { SupplierExitObligations } from '../src/enterprise/SupplierExitObligations';
import { SupplierObligationsView } from '../src/enterprise/SupplierObligationsView';
import { SupplierFactCard } from '../src/enterprise/SupplierEvidence';
import { isSupplierObligations,obligationConclusion } from '../src/enterprise/supplier-obligations-model';
import type { SupplierFact,SupplierObligations } from '../src/enterprise/supplier-governance-types';
const samples=[{backend:'sqlite',suffix:'0',sha:'96ca9b547bddf8b9cfe198d1c782483e1fc0eadc7a86b7534b5df1096221a6fd'},{backend:'postgres',suffix:'1',sha:'fdb65dfb52cf773aeb76dcd79c7da3d741a54ca97d1b4180937fdeb8708418db'}];
function sample(suffix:string){return readFileSync(new URL(`./fixtures/supplier/actual-exit-scope-${suffix}.json`,import.meta.url));}
const render=(value:ReturnType<typeof createElement>)=>renderToStaticMarkup(value);
const obligations=(closed:boolean,amount?:string):SupplierObligations=>({authority_complete:true,locally_closed:closed,scope_keys:['INTERNAL-SCOPE-HASH'],items:amount?[{label:'本范围真实未结',amount,currency:'CNY'}]:[],local_financial_balances:[],statement:'按所选实际范围核对，不证明外部结清',bank_status:'not_connected',external_accounting_status:'not_connected'});
describe('真实双库退出A已闭与供应商B未结的独立consumer',()=>{
  for(const entry of samples)it(`${entry.backend}样例SHA固定：本退出范围A闭合不从B的82.5全局未结推断`,()=>{
    const bytes=sample(entry.suffix);expect(createHash('sha256').update(bytes).digest('hex')).toBe(entry.sha);
    const dto=JSON.parse(bytes.toString('utf8')),summary=dto.summary,exit=summary.exits[0];
    expect(dto.pure_read_before).toEqual(dto.pure_read_after);
    expect(isSupplierObligations(summary.obligations)).toBe(true);expect(isSupplierObligations(exit.current_obligations)).toBe(true);
    expect(summary.obligations.locally_closed).toBe(false);expect(exit.current_obligations.locally_closed).toBe(true);
    const scoped=render(createElement(SupplierExitObligations,{fact:exit,onOpen:()=>{}})),global=render(createElement(SupplierObligationsView,{value:summary.obligations}));
    expect(scoped).toContain('当前本退出范围未结事项');expect(scoped).toContain('本退出范围没有本地未结事项');expect(scoped).toContain('退出批准时的历史未结快照');expect(scoped).toContain('闭合批准时的历史未结快照');// A retains its real 82.5 debt and 82.5 settlement; only A open_amount is zero.
    expect(scoped).toContain('本地未结额</dt><dd>0</dd>');expect(scoped).not.toContain('本地未结额</dt><dd>82.5</dd>');
    expect(global).toContain('当前供应商全局未结事项');expect(global).toContain('本地未结额</dt><dd>82.5</dd>');expect(global).toContain('供应商全局仍有实际未结事项');
    for(const key of [...(exit.scope_keys||[]),...(exit.current_obligations.scope_keys||[])])expect(scoped).not.toContain(key);
  });
});
describe('当前范围、批准历史和未知依据分开展示',()=>{
  it('当前、退出时和闭合时不同金额与不同结论各保留，不互相替代',()=>{
    const fact={id:'exit',source_id:'exit-source',operation:'exit',current_obligations:obligations(false,'3.11'),obligations_at_exit:obligations(false,'8.22'),recorded_at:'2026-11-01T09:00:00+08:00',closures:[{id:'closure',source_id:'closure-source',closure_snapshot:obligations(true),recorded_at:'2026-11-02T09:00:00+08:00'}]} as SupplierFact;
    const html=render(createElement(SupplierExitObligations,{fact,onOpen:()=>{}}));expect(html).toContain('3.11');expect(html).toContain('8.22');expect(html).toContain('本退出范围仍有实际未结事项');expect(html).toContain('该历史快照记录当时没有本地未结事项，不作为当前结论');expect(html).toContain('查看此历史闭合的真实来源与审批');
  });
  it('缺映射或无完整权限均为不能完整核对，不说无事项或擅称权限故障',()=>{
    const unknown={...obligations(false),authority_complete:false,statement:'原采购范围映射依据不足，不能完整核对',items:[{label:'STALE-PRIVATE-DETAIL',amount:'998877.66'}]};
    const html=render(createElement(SupplierObligationsView,{value:unknown,moment:'current_exit'}));expect(html).toContain('当前不能完整核对未结依据');for(const wrong of ['当前无权','本退出范围没有本地未结事项','998877.66','STALE-PRIVATE-DETAIL'])expect(html).not.toContain(wrong);
  });
  it('未返回current_obligations时不能从历史已闭或供应商全局状态补当前结论',()=>{
    const fact={id:'exit',source_id:'source',operation:'exit',obligations_at_exit:obligations(true)} as SupplierFact;
    const html=render(createElement(SupplierExitObligations,{fact,onOpen:()=>{}}));expect(html).toContain('当前未返回本退出范围的完整核验');expect(html).not.toContain('服务本次完整核对：本退出范围没有');expect(html).toContain('不作为当前结论');
  });
  it('当前范围后来完整闭合时，历史unknown仍只描述当时未知而非当前无法核对',()=>{
    const historical={...obligations(false),authority_complete:false,items:[{label:'OLD-HIDDEN-DETAIL',amount:'991177.33'}]};
    const fact={id:'exit',source_id:'source',operation:'exit',current_obligations:obligations(true),obligations_at_exit:historical} as SupplierFact;
    const html=render(createElement(SupplierExitObligations,{fact,onOpen:()=>{}}));expect(html).toContain('本退出范围没有本地未结事项');expect(html).toContain('该历史快照当时未能完整核对，不作为当前结论');for(const wrong of ['当前不能完整核对未结依据','OLD-HIDDEN-DETAIL','991177.33'])expect(html).not.toContain(wrong);
    for(const moment of ['historical_exit','historical_closure','source_preview'] as const)expect(obligationConclusion(historical,moment)).toContain('当时未能完整核对');
    expect(obligationConclusion(historical,'live_preview')).toContain('当前不能完整核对');
  });
  it('单独退出闭合事实只展示历史闭合快照，不伪造当前本范围重算',()=>{
    const fact={id:'closure',source_id:'closure-source',operation:'exit_close',closure_snapshot:obligations(true)} as SupplierFact;
    const html=render(createElement(SupplierFactCard,{fact,onOpen:()=>{}}));expect(html).toContain('闭合批准时的历史未结快照');expect(html).not.toContain('当前本退出范围未结事项');expect(html).toContain('不作为当前结论');
  });
  it('预览、生成时快照和当前全局均显式标时点，scope哈希不入DOM',()=>{
    for(const moment of ['source_preview','live_preview','current_global'] as const){const html=render(createElement(SupplierObligationsView,{value:obligations(true),moment}));expect(html).not.toContain('INTERNAL-SCOPE-HASH');expect(html).not.toContain('scope_keys');}
    expect(obligationConclusion(obligations(true),'source_preview')).toContain('历史快照');expect(obligationConclusion(obligations(true),'live_preview')).toContain('应用前仍须重验');
  });
  it('不完整或矛盾的obligations结构不能作为当前服务核验消费',()=>{
    for(const value of [null,{},[],{...obligations(true),authority_complete:undefined},{...obligations(true),authority_complete:false},{...obligations(true),items:undefined}])expect(isSupplierObligations(value)).toBe(false);
  });
});
