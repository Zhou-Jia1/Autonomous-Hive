import { countLabel } from '../i18n/en';
import { useRef, useState, type FormEvent } from 'react';
import type { BillingReport, HiveApi, Provider } from '../api/hiveApi';

const status: Record<string, string> = {
  matched: 'Matched', missing_call: 'Call not found', ambiguous: 'ID conflict', model_mismatch: 'Model mismatch',
  usage_unknown: 'Missing usage', usage_mismatch: 'Usage mismatch', currency_mismatch: 'Currency mismatch',
};

const excluded: Record<string, string> = {
  not_completed: 'Task incomplete', revision_changed: 'Objective changed', settlement_gap: 'Usage settlement pending',
  receipt_gap: 'Budget entries do not match calls one to one', statement_gap: 'No matching statement', usage_gap: 'Usage check failed',
  multiple_currencies: 'Mixed currencies in task', mixed_routing: 'Mixed, fixed or fallback routing',
  profile_gap: 'No comparable task input', candidate_changed: 'Model candidates changed',
};

function TaskCost({ runs }: {runs: NonNullable<BillingReport['task_runs']>}) {
  const {coverage: c, comparisons} = runs;
  return <section aria-label="End-to-end cost comparison">
    <h4>End-to-end cost comparison</h4>
    <p className="small">Total {countLabel(c.total, 'task')} · Matched {c.paired} · Pending {c.unpaired} · Excluded {c.total - c.eligible} </p>
    {comparisons.map(r => <div key={r.currency} className="route-preview">
      <strong>{r.currency} · {countLabel(r.pairs, 'task pair')}</strong>
      <span>Priority routing {r.priority} ({countLabel(r.priority_calls, 'call')})</span>
      <span>Lowest cost {r.economy} ({countLabel(r.economy_calls, 'call')})</span>
      <span>Priority minus lowest cost {r.difference} · Lower {countLabel(r.cheaper, 'pair')}, equal {countLabel(r.equal, 'pair')}, higher {countLabel(r.costlier, 'pair')}</span>
    </div>)}
    {!comparisons.length && <p className="small dim">No complete pairs. Check execution, subtask and review costs for both policies.</p>}
    {c.total > c.eligible && <details className="small">
      <summary>Show exclusions</summary>
      <ul>{Object.entries(c.exclusions).map(([k, n]) => <li key={k}>{excluded[k] ?? 'Incomplete evidence'} · {n} </li>)}</ul>
    </details>}
    {c.legacy_calls > 0 && <p className="small dim">{c.legacy_calls} older calls have no task settlement. Only per-call reconciliation is available.</p>}
    <p className="small dim">Pairs match on objective, criteria, models and currency, ordered by first call. Costs include verified retries and reviews. Results cover this sample only.</p>
  </section>;
}

export function ModelBilling({ api, providers }: { api: HiveApi; providers: Provider[] | null }) {
  const [report, setReport] = useState<BillingReport>();
  const [busy, setBusy] = useState(false);
  const [billName, setBillName] = useState('');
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
      setError(e instanceof Error ? e.message : 'Reconciliation failed. Try again.');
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
    if (!(file instanceof File) || !file.size || !provider) { setError('Choose a connection and a billing file.'); return; }
    if (file.size > 4 * 1024 * 1024) { setError('File exceeds 4 MiB. Split it by request.'); return; }
    void run(async () => {
      const result = await api.importBill(String(provider), file);
      setNotice('Imported ' + result.accepted + '  rows, skipped ' + result.duplicates + '  duplicates.');
      form.reset(); setBillName(''); setReport(undefined); setBatch('');
      await load();
    });
  };
  return <section className="setup-section billing" aria-busy={busy}>
    <div className="setup-section-head"><h3>Provider billing</h3>
      <button type="button" className="mini-btn" disabled={busy} onClick={() => void run(() => load())}>
        {busy ? 'Processing…' : report ? 'Refresh all' : 'View reconciliation'}
      </button>
    </div>
    <p className="small dim">Import a UTF-8 CSV with one row per request and the net charge in its original currency. Only you can see this data. Limit 4 MiB and 20,000 rows per import.</p>
    <form className="setup-form" onSubmit={upload}>
      <label className="field"><span>Model connection</span>
        <select name="connection" required defaultValue="" disabled={busy}>
          <option value="" disabled>Select the connection for this statement</option>
          {providers?.map(p => <option value={p.id} key={p.id}>{p.name} · {p.model}</option>)}
        </select>
      </label>
      <label className="field"><span>Billing file</span>
        <span className="bill-file">
            <span aria-hidden="true">Choose CSV</span>
            <input name="bill" type="file" aria-label="Billing file" accept=".csv,text/csv" required disabled={busy}
              onChange={event => setBillName(event.currentTarget.files?.[0]?.name ?? '')} />
          </span>
          <small role="status">{billName || 'No file selected'}</small>
      </label>
      <div className="setup-actions"><button type="submit" className="btn" disabled={busy || !providers?.length}>Import and reconcile</button>
        <a className="mini-btn" download href={api.billingTemplate()}>Download CSV template</a></div>
    </form>
    {error && <p className="setup-result err" role="alert">{error}</p>}
    {notice && <p className="setup-result" role="status">{notice}</p>}
    {report && <>
      <label className="field"><span>Import batch</span>
        <select disabled={busy} value={batch} onChange={e => { const id = e.target.value; void run(() => load(0, id)); }}>
          <option value="">All active batches</option>
          {report.batches.map(b => <option value={b.id} key={b.id}>{new Date(b.created_at).toLocaleString('en-US')} · {providers?.find(p => p.id === b.provider_id)?.name ?? 'Past connection'} · {countLabel(b.count, 'row')} · {b.id.slice(0, 6)}</option>)}
        </select>
      </label>
      {batch && <div className="setup-actions">{confirm
        ? <><button type="button" className="btn" disabled={busy} onClick={() => void run(async () => {
          await api.voidBill(batch); setReport(undefined); setBatch(''); setNotice('This batch was removed from reconciliation. Model calls are still recorded.'); await load();
        })}>Confirm removal</button>
          <button type="button" className="mini-btn" onClick={() => setConfirm(false)}>Cancel</button></>
        : <button type="button" className="mini-btn" disabled={busy} onClick={() => setConfirm(true)}>Undo import</button>}</div>}
      <p className="small">Statement matches {report.matched} / {countLabel(report.total, 'entry', 'entries')}</p>
      <p className="small dim">You have {countLabel(report.calls, 'recorded routing decision')}, {report.calls_without_bill} without statements, including {report.calls_without_id} without request IDs.</p>
      {report.totals.map(t => <div className="route-preview" key={t.currency}>
        <strong>{t.currency} · Billed {t.billed}</strong>
        <span>Matched {t.matched} · Unverified {t.unmatched}</span>
        {t.priced_count > 0 && <span>Comparable in currency {countLabel(t.priced_count, 'call')}, billed {t.comparable_billed}, estimated {t.configured}, difference {t.difference}</span>}
      </div>)}
      {report.task_runs && <TaskCost runs={report.task_runs} />}
      {batch && <p className="small dim">Select “All active batches” to compare full task costs across statements.</p>}
      <h4>Cost per comparable call</h4>
      {!report.comparisons.length && <p className="small dim">No comparable completed tasks. Match statements for both priority and lowest-cost routing.</p>}
      {report.comparisons.map(v => <div key={v.currency + v.stage} className="route-preview">
        <strong>{v.stage === 'review' ? 'Review' : 'Run'} · {countLabel(v.pairs, 'pair')} · {v.currency}</strong>
        <span>Priority routing {v.priority}　Lowest cost {v.economy}</span>
        <span>Priority minus lowest cost {v.difference}</span>
      </div>)}
      <p className="small dim">Compares calls from completed tasks with the same objective, phase and eligible connections. Imported files are user-provided and unverified by the provider. This difference does not measure overall savings.</p>
      <ul className="setup-list">{report.items.map(r => <li key={r.batch_id + ':' + r.line}>
        <div className="grow"><b>{status[r.status] ?? r.status}</b> · {r.model}
          <div className="small dim">{r.batch_id.slice(0, 6)} · Row {r.line} · Input {r.input_tokens} / Output {r.output_tokens}</div></div>
        <span className="mono small">{r.currency} {r.amount}</span>
      </li>)}</ul>
      {report.total > 15 && <div className="setup-actions">
        <button type="button" className="mini-btn" disabled={busy || !report.offset} onClick={() => void run(() => load(report.offset - 15, batch))}>Previous</button>
        <span>{report.offset + 1}–{report.offset + report.items.length} / {report.total}</span>
        <button type="button" className="mini-btn" disabled={busy || report.offset + 15 >= report.total} onClick={() => void run(() => load(report.offset + 15, batch))}>Next</button>
      </div>}
    </>}
  </section>;
}

