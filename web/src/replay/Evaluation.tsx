import { useEffect, useRef, useState, type FormEvent } from 'react';
import './evaluation.css';

type Metrics = {tokens:number; steps:number; evidence:number; specialist_handoffs:number};
type Result = {
  schema: 'hive.eval.v1'; passed:boolean; comparable?:boolean; delta?:Metrics|null; same_output?:boolean|null;
  cost_delta?:{currency:string; amount:string}|null;
  run: {id:string; version:number; checks:Record<string,boolean>; metrics:Metrics;
    cost?:{used:string; currency:string; limit:string}|null};
};

const labels: Record<string, [string, string]> = {
  verified_delivery:['Verified delivery','交付凭证'], evidence:['Evidence','证据'],
  reservations_settled:['All holds settled','预留已结算'], cost_within_limit:['Spend limit','费用上限'],
  tokens_within_limit:['Token limit','用量上限'], replay_intact:['Intact replay','复盘完整'],
  tokens:['Tokens','Token 用量'], steps:['Steps','执行步数'], specialist_handoffs:['Handoffs','专业交接'],
  baseline_tokens:['Token regression','用量回归'],
};

export function Evaluation({id, zh, version}: {id:string; zh:boolean; version:string}) {
  const [base,setBase] = useState('');
  const [strict,setStrict] = useState(false);
  const [result,setResult] = useState<Result>();
  const [error,setError] = useState(false);
  const [busy,setBusy] = useState(false);
  const inflight = useRef<AbortController | null>(null);
  const label = (name:string) => labels[name]?.[zh ? 1 : 0] || name;
  useEffect(() => () => inflight.current?.abort(), [id,version]);

  async function evaluate(event:FormEvent) {
    event.preventDefault();
    inflight.current?.abort();
    const abort = new AbortController();
    inflight.current = abort;
    setBusy(true); setResult(undefined); setError(false);
    try {
      const response = await fetch('/api/tasks/'+encodeURIComponent(id)+'/evaluate',{
        method:'POST', cache:'no-store', credentials:'same-origin', redirect:'error', signal:abort.signal,
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify(base.trim() ? {baseline_id:base.trim(),fail_on_token_increase:strict} : {}),
      });
      if (!response.ok) throw new Error('Unavailable');
      const data:Result = await response.json();
      if (data.schema !== 'hive.eval.v1' || data.run?.id !== id || !data.run.checks || !data.run.metrics)
        throw new Error('Incompatible evaluation');
      if (!abort.signal.aborted) setResult(data);
    } catch {
      if (!abort.signal.aborted) setError(true);
    } finally {
      if (!abort.signal.aborted) setBusy(false);
    }
  }
  const clear = () => { setResult(undefined); setError(false); };
  const regression = strict && result?.delta && result.delta.tokens > 0;
  return <details className="hr-eval">
    <summary>{zh ? '复评交付与资源用量' : 'Evaluate delivery and usage'}</summary>
    <p>{zh ? '只核对已有记录，不调用模型或重跑工具。可与同一目标和验收规则下的另一次运行比较。'
      : 'Check saved evidence without rerunning any model or tool. Compare runs with the same goal and acceptance criteria.'}</p>
    <form onSubmit={evaluate}>
      <label>{zh ? '基线任务 ID（选填）' : 'Baseline task ID (optional)'}
        <input type="text" maxLength={160} value={base} disabled={busy} spellCheck={false}
          onChange={e => {setBase(e.target.value); clear();}}/>
      </label>
      {base.trim() && <label><input type="checkbox" checked={strict} disabled={busy}
        onChange={e => {setStrict(e.target.checked); clear();}}/>{zh ? '用量增加时不通过' : 'Fail on token increase'}</label>}
      <button disabled={busy}>{busy ? '…' : zh ? '开始复评' : 'Run evaluation'}</button>
    </form>
    {error && <p role="alert">{zh ? '请确认当前及基线任务为有权查看的独立根任务，并刷新后重试。'
      : 'Use accessible, distinct root runs. Refresh the page and try again.'}</p>}
    {result && <div role="status">
      <strong data-pass={result.passed}>{result.passed ? (zh ? '通过' : 'Passed') : (zh ? '未通过' : 'Failed')}</strong>
      <span> · v{result.run.version}</span>
      <div className="hr-metrics">{Object.entries(result.run.metrics).map(([key,value]) => {
        const change = result.delta?.[key as keyof Metrics];
        return <div key={key}>{label(key)}<b>{value.toLocaleString()}{change !== undefined &&
           <small> ({change > 0 && '+'}{change.toLocaleString()})</small>}</b></div>;
      })}</div>
      {result.run.cost && <p>{zh ? '按配置价格估算' : 'At configured rates'} · {result.run.cost.used} / {result.run.cost.limit} {result.run.cost.currency}</p>}
      {result.cost_delta && <p>{zh ? '与基线相比的估算费用变化' : 'Estimated change from baseline'} · {result.cost_delta.amount} {result.cost_delta.currency}</p>}
      <div className="hr-checks">{Object.entries(result.run.checks).map(([key,pass]) =>
        <span key={key} data-pass={pass}>{pass ? '✓' : '×'} {label(key)}</span>)}</div>
      {result.comparable === false && <p>{zh ? '任务目标或验收规则不同，无法比较。' : 'Different goals or contracts. No comparison available.'}</p>}
      {result.same_output != null && <p>{result.same_output ? (zh ? '交付内容相同' : 'Identical verified output') :
        (zh ? '交付内容存在变化' : 'Verified output changed')}</p>}
      {regression && <p>{zh ? '用量高于基线' : 'Token usage exceeds the baseline.'}</p>}
    </div>}
  </details>;
}
