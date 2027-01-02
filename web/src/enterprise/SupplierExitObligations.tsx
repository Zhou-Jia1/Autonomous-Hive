import type { SupplierFact } from './supplier-governance-types';
import { isSupplierObligations } from './supplier-obligations-model';
import { SupplierObligationsView } from './SupplierObligationsView';
import { SupplierValues } from './SupplierValues';

export function SupplierExitObligations({fact,onOpen}:{fact:SupplierFact;onOpen:(id:string)=>void}) {
  if(fact.operation!=='exit'&&fact.operation!=='exit_close')return null;
  return <section className="supplier-exit-obligations" aria-label="退出范围与历史时点的未结依据">
    {fact.operation==='exit'&&<>
      {isSupplierObligations(fact.current_obligations)?<SupplierObligationsView value={fact.current_obligations} moment="current_exit"/>:<section><h3>当前本退出范围未结事项</h3><p className="ent-warning">当前未返回本退出范围的完整核验，不能判断有无未结事项或认定已闭合。请重新核验当前依据。</p></section>}
      {isSupplierObligations(fact.obligations_at_exit)&&<details><summary>查看退出批准时的历史未结快照</summary><SupplierValues value={{recorded_at:fact.recorded_at}}/><SupplierObligationsView value={fact.obligations_at_exit} moment="historical_exit"/></details>}
      {Array.isArray(fact.closures)&&fact.closures.filter((row):row is SupplierFact=>!!row&&typeof row==='object'&&!Array.isArray(row)).map((closure,index)=>isSupplierObligations(closure.closure_snapshot)?<details key={closure.id||index}><summary>查看闭合批准时的历史未结快照 {index+1}</summary><SupplierValues value={{recorded_at:closure.recorded_at}}/><SupplierObligationsView value={closure.closure_snapshot} moment="historical_closure"/>{closure.source_id&&<button className="ent-button" type="button" onClick={()=>onOpen(closure.source_id)}>查看此历史闭合的真实来源与审批</button>}</details>:null)}
    </>}
    {fact.operation==='exit_close'&&isSupplierObligations(fact.closure_snapshot)&&<SupplierObligationsView value={fact.closure_snapshot} moment="historical_closure"/>}
    <p className="ent-note">当前本范围、历史时点和供应商全局分别核对。另一范围的未结事项不直接决定本范围的退出闭合；银行与外部会计仍未接入。</p>
  </section>;
}
