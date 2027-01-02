import { useRef, useState, type FormEvent } from 'react';
import type { BillingReport, HiveApi, Provider } from '../api/hiveApi';

const status: Record<string, string> = {
  matched: '已匹配', missing_call: '未找到调用', ambiguous: '编号冲突', model_mismatch: '模型不符',
  usage_unknown: '缺少用量', usage_mismatch: '用量不符', currency_mismatch: '币种不符',
};

const excluded: Record<string, string> = {
  not_completed: '任务尚未完成', revision_changed: '目标版本变更', settlement_gap: '用量结算未完成',
  receipt_gap: '预算记录与调用无法一一对应', statement_gap: '缺少匹配账单', usage_gap: '用量校验未通过',
  multiple_currencies: '任务包含多种币种', mixed_routing: '混合、固定或回退路由',
  profile_gap: '缺少可比的任务输入', candidate_changed: '候选模型发生变化',
};

function TaskCost({ runs }: {runs: NonNullable<BillingReport['task_runs']>}) {
  const {coverage: c, comparisons} = runs;
  return <section aria-label="完整任务费用对比">
    <h4>完整任务费用对比</h4>
    <p className="small">共 {c.total} 个任务 · 已配对 {c.paired} 个 · 待配对 {c.unpaired} 个 · 排除 {c.total - c.eligible} 个</p>
    {comparisons.map(r => <div key={r.currency} className="route-preview">
      <strong>{r.currency} · {r.pairs} 对任务</strong>
      <span>优先级策略 {r.priority}（{r.priority_calls} 次调用）</span>
      <span>费用最低策略 {r.economy}（{r.economy_calls} 次调用）</span>
      <span>前者减后者 {r.difference} · 后者更低 {r.cheaper} 对、持平 {r.equal} 对、更高 {r.costlier} 对</span>
    </div>)}
    {!comparisons.length && <p className="small dim">尚无完整配对。请核对两种策略下执行、子任务和复核的全部费用。</p>}
    {c.total > c.eligible && <details className="small">
      <summary>查看排除原因</summary>
      <ul>{Object.entries(c.exclusions).map(([k, n]) => <li key={k}>{excluded[k] ?? '证据不完整'} · {n} 个</li>)}</ul>
    </details>}
    {c.legacy_calls > 0 && <p className="small dim">{c.legacy_calls} 次旧调用缺少任务结算关联，只参与逐次对账。</p>}
    <p className="small dim">按相同目标、验收条件、候选模型和币种，依首次调用时间配对。计入已核对的重试和复核费用。结果仅描述本批样本。</p>
  </section>;
}

export function ModelBilling({ api, providers }: { api: HiveApi; providers: Provider[] | null }) {
  const [report, setReport] = useState<BillingReport>();
  const [busy, setBusy] = useState(false);
  const [batch, setBatch] = useState('');
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [confirm, setConfirm] = useState(false);
  const active = useRef(false);
  const run = async (work: () => Promise<void>) => {
    if (active.current) return;
    active.current = true;
    setBusy(true); setError(''); setNotice(''); setConfirm(false);
    try { await work(); } catch (e) {
      setError(e instanceof Error ? e.message : '对账失败，请重试');
    } finally { setBusy(false); active.current = false; }
  };
  async function load(offset = 0, id = '') {
    const next = await api.billing(offset, id);
    setBatch(id);
    setReport(next);
  }
  const upload = (evt: FormEvent<HTMLFormElement>) => {
    evt.preventDefault();
    const form = evt.currentTarget;
    const data = new FormData(form);
    const file = data.get('bill');
    const provider = data.get('connection');
    if (!(file instanceof File) || !file.size || !provider) { setError('请先选择模型连接和账单文件。'); return; }
    if (file.size > 4 * 1024 * 1024) { setError('账单超过 4 MiB，请按调用拆分。'); return; }
    void run(async () => {
      const result = await api.importBill(String(provider), file);
      setNotice('已导入 ' + result.accepted + ' 条，跳过重复记录 ' + result.duplicates + ' 条。');
      form.reset(); setReport(undefined); setBatch('');
      await load();
    });
  };
  return <section className="setup-section billing" aria-busy={busy}>
    <div className="setup-section-head"><h3>供应商账单对账</h3>
      <button type="button" className="mini-btn" disabled={busy} onClick={() => void run(() => load())}>
        {busy ? '处理中…' : report ? '刷新全部' : '查看对账结果'}
      </button>
    </div>
    <p className="small dim">导入供应商逐次调用的 UTF-8 CSV，每次请求一行，按原币种填写实际净费用。仅本人可见。单次最多 4 MiB、2 万行。</p>
    <form className="setup-form" onSubmit={upload}>
      <label className="field"><span>对应模型连接</span>
        <select name="connection" required defaultValue="" disabled={busy}>
          <option value="" disabled>选择本次账单对应的连接</option>
          {providers?.map(p => <option value={p.id} key={p.id}>{p.name} · {p.model}</option>)}
        </select>
      </label>
      <label className="field"><span>账单文件</span>
        <input name="bill" type="file" accept=".csv,text/csv" required disabled={busy} />
      </label>
      <div className="setup-actions"><button type="submit" className="btn" disabled={busy || !providers?.length}>导入并核对</button>
        <a className="mini-btn" download href={api.billingTemplate()}>下载 CSV 模板</a></div>
    </form>
    {error && <p className="setup-result err" role="alert">{error}</p>}
    {notice && <p className="setup-result" role="status">{notice}</p>}
    {report && <>
      <label className="field"><span>对账批次</span>
        <select disabled={busy} value={batch} onChange={e => { const id = e.target.value; void run(() => load(0, id)); }}>
          <option value="">全部有效批次</option>
          {report.batches.map(b => <option value={b.id} key={b.id}>{new Date(b.created_at).toLocaleString('zh-CN')} · {providers?.find(p => p.id === b.provider_id)?.name ?? '历史连接'} · {b.count} 条 · {b.id.slice(0, 6)}</option>)}
        </select>
      </label>
      {batch && <div className="setup-actions">{confirm
        ? <><button type="button" className="btn" disabled={busy} onClick={() => void run(async () => {
          await api.voidBill(batch); setReport(undefined); setBatch(''); setNotice('该批次已从对账中撤销，模型调用记录保留。'); await load();
        })}>确认撤销当前批次</button>
          <button type="button" className="mini-btn" onClick={() => setConfirm(false)}>取消</button></>
        : <button type="button" className="mini-btn" disabled={busy} onClick={() => setConfirm(true)}>撤销导入</button>}</div>}
      <p className="small">账单匹配 {report.matched} / {report.total} 笔</p>
      <p className="small dim">本人已记录 {report.calls} 次模型决策，其中 {report.calls_without_bill} 次未关联任何账单，含 {report.calls_without_id} 次缺少请求编号。</p>
      {report.totals.map(t => <div className="route-preview" key={t.currency}>
        <strong>{t.currency} · 账单合计 {t.billed}</strong>
        <span>已匹配 {t.matched} · 待核对 {t.unmatched}</span>
        {t.priced_count > 0 && <span>同币种可核对 {t.priced_count} 笔，账单 {t.comparable_billed}，配置折算 {t.configured}，差额 {t.difference}</span>}
      </div>)}
      {report.task_runs && <TaskCost runs={report.task_runs} />}
      {batch && <p className="small dim">切换至「全部有效批次」可核对跨账单的完整任务费用。</p>}
      <h4>同类调用费用对比</h4>
      {!report.comparisons.length && <p className="small dim">暂无可配对的已完成任务。需同时具备优先级策略与费用最低策略的匹配账单。</p>}
      {report.comparisons.map(v => <div key={v.currency + v.stage} className="route-preview">
        <strong>{v.stage === 'review' ? '复核' : '执行'} · {v.pairs} 对 · {v.currency}</strong>
        <span>优先级策略 {v.priority}　费用最低策略 {v.economy}</span>
        <span>前者减后者 {v.difference}</span>
      </div>)}
      <p className="small dim">仅比较已完成任务中目标、阶段与候选连接等条件一致的逐次调用。文件由用户提供，未向供应商验真，差额不能代表全系统节省。</p>
      <ul className="setup-list">{report.items.map(r => <li key={r.batch_id + ':' + r.line}>
        <div className="grow"><b>{status[r.status] ?? r.status}</b> · {r.model}
          <div className="small dim">{r.batch_id.slice(0, 6)} · 第 {r.line} 行 · 输入 {r.input_tokens} / 输出 {r.output_tokens}</div></div>
        <span className="mono small">{r.currency} {r.amount}</span>
      </li>)}</ul>
      {report.total > 15 && <div className="setup-actions">
        <button type="button" className="mini-btn" disabled={busy || !report.offset} onClick={() => void run(() => load(report.offset - 15, batch))}>上一页</button>
        <span>{report.offset + 1}–{report.offset + report.items.length} / {report.total}</span>
        <button type="button" className="mini-btn" disabled={busy || report.offset + 15 >= report.total} onClick={() => void run(() => load(report.offset + 15, batch))}>下一页</button>
      </div>}
    </>}
  </section>;
}

