import { useCallback, useEffect, useState, type FormEvent } from 'react';
import type {
  HiveApi, Provider, ProviderProfile, RoutingPreview, RoutingSettings, RoutingStrategy, RoutingUsage,
} from '../api/hiveApi';
import { countLabel, systemText } from '../i18n/en';
import '../styles/model-routing.css';
import { ModelBilling } from './ModelBilling';

const strategies: Record<RoutingStrategy, string> = {
  priority: 'Connection priority', economy: 'Lowest estimated cost', latency: 'Fastest recent response',
};
const reason: Record<string, string> = {
  ...strategies,
  priority_missing_or_mixed_rates: 'Missing prices or mixed currencies. Using priority.',
  priority_no_samples: 'No recent timing data. Using priority.',
};
const errorText = (error: unknown) => systemText(error instanceof Error ? error.message : 'Could not load model settings');
const value = (data: FormData, field: string) => String(data.get(field) ?? '').trim();
const optionalNumber = (data: FormData, field: string) => value(data, field) ? Number(value(data, field)) : null;
const amount = (price?: string | null, currency?: string | null) =>
  price != null && currency ? price + ' ' + currency : 'Unknown cost';

function StrategyField({ review, selected }: { review?: boolean; selected: RoutingStrategy | null }) {
  return <label className="field">
    <span>{review ? 'Independent review' : 'Execution'}</span>
    <select name={review ? 'review_strategy' : 'strategy'} defaultValue={selected ?? ''}>
      {review && <option value="">Use execution policy</option>}
      {Object.entries(strategies).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
    </select>
  </label>;
}

function Profile({ provider, api, refresh, invalidate }: {
  provider: Provider; api: HiveApi; refresh: () => Promise<void>; invalidate: () => void;
}) {
  const [format, setFormat] = useState(provider.routing?.api_format ?? 'openai');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const rates = provider.routing?.pricing;
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const input = value(data, 'input');
    const output = value(data, 'output');
    const currency = value(data, 'currency').toUpperCase();
    if ((input || output || currency) && !(input && output && currency)) {
      setError('Set the currency and both prices, or leave all three blank.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      await api.updateProvider(provider.id, {
        expected_version: provider.version,
        priority: Number(value(data, 'priority')),
        routing: {
          api_format: format,
          reasoning_effort: (value(data, 'effort') || null) as ProviderProfile['reasoning_effort'],
          pricing: currency ? { currency, input_per_million: input, output_per_million: output } : null,
        },
      });
      await refresh();
      invalidate();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  return <form className="setup-form" onSubmit={submit}>
    <div className="field-row">
      <label className="field"><span>API protocol</span>
        <select value={format} onChange={e => setFormat(e.target.value as ProviderProfile['api_format'])}>
          <option value="openai">Chat Completions</option>
          <option value="openai-responses">Responses</option>
          <option value="anthropic">Anthropic Messages</option>
        </select>
      </label>
      <label className="field"><span>Reasoning effort</span>
        <select key={format} name="effort" defaultValue={format === provider.routing?.api_format ? provider.routing.reasoning_effort ?? '' : ''}>
          <option value="">Model default</option>
          {format !== 'anthropic' && <option value="minimal">Minimal</option>}
          <option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option>
          {format !== 'anthropic' && <option value="xhigh">Maximum</option>}
        </select>
      </label>
      <label className="field"><span>Priority (higher first)</span>
        <input name="priority" type="number" required min="-10" max="10" defaultValue={provider.priority ?? 0} />
      </label>
    </div>
    <div className="field-row">
      <label className="field"><span>Currency</span>
        <input name="currency" pattern="[A-Za-z]{3}" maxLength={3} placeholder="e.g. USD or CNY" defaultValue={rates?.currency} />
      </label>
      <label className="field"><span>Input price per 1M tokens</span>
        <input name="input" type="number" min="0" step="any" placeholder="Unknown" defaultValue={rates?.input_per_million} />
      </label>
      <label className="field"><span>Output price per 1M tokens</span>
        <input name="output" type="number" min="0" step="any" placeholder="Unknown" defaultValue={rates?.output_per_million} />
      </label>
    </div>
    {error && <p className="setup-result err" role="alert">{error}</p>}
    <div className="setup-actions">
      <button type="submit" className="btn" disabled={busy}>{busy ? 'Saving…' : 'Save connection settings'}</button>
    </div>
  </form>;
}

export function ModelRouting({ api, providers, refresh }: {
  api: HiveApi; providers: Provider[] | null; refresh: () => Promise<void>;
}) {
  const [settings, setSettings] = useState<RoutingSettings>();
  const [usage, setUsage] = useState<RoutingUsage[]>();
  const [selected, setSelected] = useState('');
  const [preview, setPreview] = useState<RoutingPreview>();
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [notice, setNotice] = useState('');
  const [profileNotice, setProfileNotice] = useState('');
  const [loaded, setLoaded] = useState(0);
  const [error, setError] = useState('');
  const [previewError, setPreviewError] = useState('');
  const provider = providers?.find(p => p.id === selected) ?? providers?.[0];
  const load = useCallback(async () => {
    setBusy(true);
    setError('');
    setNotice('');
    setProfileNotice('');
    setPreview(undefined);
    setPreviewError('');
    try {
      const [current, records] = await Promise.all([api.routing(), api.routingUsage()]);
      setSettings(current);
      setUsage(records);
      setDirty(false);
      setLoaded(n => n + 1);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }, [api]);
  useEffect(() => { void load(); }, [load]);

  const savePolicy = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!settings) return;
    const data = new FormData(event.currentTarget);
    const currency = value(data, 'currency').toUpperCase() || null;
    const maxCost = value(data, 'max_estimated_cost') || null;
    if (maxCost && !currency) {
      setError('Choose a currency for the per-call cost limit.');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    setPreview(undefined);
    setPreviewError('');
    try {
      const updated = await api.saveRouting({ version: settings.version, policy: {
        strategy: value(data, 'strategy') as RoutingStrategy,
        review_strategy: (value(data, 'review_strategy') || null) as RoutingStrategy | null,
        currency, max_estimated_cost: maxCost,
        max_output_tokens: optionalNumber(data, 'max_output_tokens'),
        review_max_output_tokens: optionalNumber(data, 'review_max_output_tokens'),
        latency_target_ms: optionalNumber(data, 'latency_target_ms'),
      } });
      setSettings(updated);
      setDirty(false);
      setNotice('Saved. Routing changes take effect on the next call.');
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const predict = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setPreviewError('');
    setPreview(undefined);
    try {
      const result = await api.routePreview(Number(value(data, 'input')), value(data, 'stage') === 'review',
        value(data, 'mode') === 'colony' ? 'colony' : 'hive');
      if (result.policy_version !== settings?.version) {
        setPreviewError('The policy changed elsewhere. Refresh before previewing.');
      } else {
        setPreview(result);
      }
    } catch (err) {
      setPreviewError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const policy = settings?.policy;
  return <div className="model-routing">
    <section className="setup-section">
      <div className="setup-section-head">
        <h3>Model routing</h3>
        <button className="mini-btn text" disabled={busy} onClick={() => { void refresh(); void load(); }}>Refresh settings and usage</button>
      </div>
      <p className="small dim">Applies to your console objectives and workspace tasks. Pinned models keep their connection. Dedicated assistants keep their own settings.</p>
      {busy && !policy && <p className="small dim" role="status">Loading routing policy…</p>}
      {settings && policy && <form className="setup-form" key={settings.version + ':' + loaded} onSubmit={savePolicy}
        onChange={() => { setDirty(true); setNotice(''); setError(''); setPreview(undefined); }}>
        <div className="field-row">
          <StrategyField selected={policy.strategy} />
          <StrategyField review selected={policy.review_strategy} />
        </div>
        <p className="small dim">Cost routing compares connections with rates in the same currency. Speed uses successful calls for this phase on this node in the past hour. Priority breaks ties when data is missing.</p>
        <details className="route-budgets">
          <summary>Cost, latency and output budgets{policy.max_estimated_cost != null ? ' · Cost limit set' : ' (optional)'}</summary>
          <div className="field-row">
            <label className="field"><span>Comparison currency</span><input name="currency" pattern="[A-Za-z]{3}" maxLength={3} defaultValue={policy.currency ?? ''} placeholder="e.g. USD or CNY" /></label>
            <label className="field"><span>Estimated cost limit per call</span><input name="max_estimated_cost" type="number" min="0" step="any" defaultValue={policy.max_estimated_cost ?? ''} placeholder="No limit" /></label>
            <label className="field"><span>Latency target (ms)</span><input name="latency_target_ms" type="number" min="1" defaultValue={policy.latency_target_ms ?? ''} placeholder="Best effort" /></label>
          </div>
          <div className="field-row">
            <label className="field"><span>Execution token limit</span><input name="max_output_tokens" type="number" min="256" max="65536" defaultValue={policy.max_output_tokens ?? ''} placeholder="Use connection limit" /></label>
            <label className="field"><span>Review token limit</span><input name="review_max_output_tokens" type="number" min="256" max="65536" defaultValue={policy.review_max_output_tokens ?? ''} placeholder="Use execution limit" /></label>
          </div>
          <p className="small dim">A cost limit blocks calls with missing prices, a currency mismatch or an estimate above the limit. Estimates use the input reservation and output limit. Check your provider’s statement for actual charges.</p>
        </details>
        <div className="setup-actions">
          <button type="submit" className="btn primary" disabled={busy || !dirty}>Save policy</button>
        </div>
      </form>}
      {error && <p className="setup-result err" role="alert">{error}</p>}
      {notice && <p className="setup-result ok" role="status">{notice}</p>}
    </section>

    <section className="setup-section">
      <div className="setup-section-head"><h3>Protocols and rates</h3></div>
      {provider ? <>
        <label className="field"><span>Model connections</span>
          <select value={provider.id} onChange={e => { setSelected(e.target.value); setProfileNotice(''); }}>
            {providers?.map(p => <option value={p.id} key={p.id}>{p.name} · {p.model}{p.enabled ? '' : '(disabled)'}</option>)}
          </select>
        </label>
        {/* An unrelated policy/usage response may arrive while prices are being typed. */}
        <Profile key={[provider.id, provider.version].join(':')} provider={provider} api={api} refresh={refresh}
          invalidate={() => { setPreview(undefined); setPreviewError(''); setProfileNotice('Connection settings saved.'); }} />
        {profileNotice && <p role="status" className="setup-result ok">{profileNotice}</p>}
      </> : <p className="small dim">Save a connection under Models first.</p>}
    </section>

    <section className="setup-section">
      <div className="setup-section-head"><h3>Preview routing</h3></div>
      <p className="small dim">Estimates use saved settings. No model call or charge.{dirty ? 'Save the policy first.' : ''}</p>
      <form className="setup-form" onSubmit={predict} onChange={() => { setPreview(undefined); setPreviewError(''); }}>
        <div className="field-row">
          <label className="field"><span>Task type</span><select name="mode"><option value="colony">Console objective</option><option value="hive">Workspace task</option></select></label>
          <label className="field"><span>Phase</span><select name="stage"><option value="work">Execution</option><option value="review">Independent review</option></select></label>
          <label className="field"><span>Estimated input tokens</span><input name="input" type="number" min="0" required defaultValue="4000" /></label>
        </div>
        <div className="setup-actions"><button type="submit" className="btn" disabled={busy || !settings || dirty || !provider}>Preview selection</button></div>
      </form>
      {previewError && <p className="setup-result err" role="alert">{previewError}</p>}
      {preview && <div className="route-preview" role="status">
        <strong>{preview.model} · {amount(preview.estimated_cost, preview.currency)}</strong>
        <span>{reason[preview.selected_by] ?? preview.selected_by} · {countLabel(preview.eligible_count, 'candidate')} · Max output {preview.max_output_tokens} Token</span>
        <span>{preview.median_latency_ms == null ? 'No recent latency data' : 'Median latency ' + preview.median_latency_ms + '  ms'}
          {preview.latency_target_met === false && ' · Latency above target'}</span>
      </div>}
    </section>

    <section className="setup-section">
      <div className="setup-section-head"><h3>Recent model calls</h3></div>
      <p className="small dim">The five latest recorded decisions and worker contributions. Estimates use reported usage and rates at the time of each call. They exclude tiered pricing, cache discounts and surcharges.</p>
      {usage?.length === 0 && <p className="small dim">No calls recorded.</p>}
      <ul className="setup-list">
        {usage?.map(row => <li key={row.record_id}>
          <div className="grow">
            <b>{row.model}</b> · {row.routing.stage === 'review' ? 'Review' : 'Run'}
            <div className="small dim">{new Date(row.created_at).toLocaleString('en-US')} · {row.routing.latency_ms} ms · {row.tokens} Token</div>
          </div>
          <span className="mono small">{amount(row.routing.usage_cost_at_configured_rates, row.routing.currency)}</span>
        </li>)}
      </ul>
    </section>
    <ModelBilling api={api} providers={providers} />
  </div>;
}
