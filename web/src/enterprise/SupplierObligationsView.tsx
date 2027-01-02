import type { SupplierObligations } from './supplier-governance-types';
import { SupplierValues } from './SupplierValues';
import { obligationConclusion,obligationTitles } from './supplier-obligations-model';
import type { ObligationMoment } from './supplier-obligations-model';

export function SupplierObligationsView({value,moment='current_global'}:{value:SupplierObligations;moment?:ObligationMoment}) {
  const complete=value.authority_complete===true;
  return <section className="supplier-obligations"><h3>{obligationTitles[moment]}</h3><p>{value.statement}</p>{!complete?<p className="ent-warning">{obligationConclusion(value,moment)}</p>:<><p className={value.locally_closed?'ent-note':'ent-warning'}>{obligationConclusion(value,moment)}</p>{value.items.map((item,i)=><article className="supplier-fact" key={i}><strong>{typeof item.label==='string'?item.label:'实际未结事项'}</strong><SupplierValues value={item}/></article>)}{value.local_financial_balances.map((balance,i)=><article className="supplier-fact" key={i}><h4>原本地金融责任 {i+1}</h4><SupplierValues value={balance}/></article>)}</>}<p className="ent-muted">银行与外部会计未接入；本地闭合不证明外部结清。</p></section>;
}
