import { useCallback, useEffect, useState, type FormEvent } from 'react';
import type {
  HiveApi, Provider, ProviderProfile, RoutingPreview, RoutingSettings, RoutingStrategy, RoutingUsage,
} from '../api/hiveApi';
import { systemText } from '../../i18n/zh';
import '../styles/model-routing.css';
import { ModelBilling } from './ModelBilling';

const strategies: Record<RoutingStrategy, string> = {
  priority: '按连接优先级', economy: '预估费用最低', latency: '近期响应最快',
};
const reason: Record<string, string> = {
  ...strategies,
  priority_missing_or_mixed_rates: '单价缺失或币种不一致，按优先级选择',
  priority_no_samples: '暂无近期耗时，按优先级选择',
};
const errorText = (error: unknown) => systemText(error instanceof Error ? error.message : '未能读取模型设置');
const value = (data: FormData, field: string) => String(data.get(field) ?? '').trim();
const optionalNumber = (data: FormData, field: string) => value(data, field) ? Number(value(data, field)) : null;
const amount = (price?: string | null, currency?: string | null) =>
  price != null && currency ? price + ' ' + currency : '费用未知';

function StrategyField({ review, selected }: { review?: boolean; selected: RoutingStrategy | null }) {
  return <label className="field">
    <span>{review ? '独立复核' : '任务执行'}</span>
    <select name={review ? 'review_strategy' : 'strategy'} defaultValue={selected ?? ''}>
      {review && <option value="">沿用任务执行策略</option>}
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
      setError('请同时填写币种、输入单价和输出单价，或将三项全部留空。');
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
      <label className="field"><span>接口协议</span>
        <select value={format} onChange={e => setFormat(e.target.value as ProviderProfile['api_format'])}>
          <option value="openai">Chat Completions</option>
          <option value="openai-responses">Responses</option>
          <option value="anthropic">Anthropic Messages</option>
        </select>
      </label>
      <label className="field"><span>推理强度</span>
        <select key={format} name="effort" defaultValue={format === provider.routing?.api_format ? provider.routing.reasoning_effort ?? '' : ''}>
          <option value="">模型默认</option>
          {format !== 'anthropic' && <option value="minimal">最低</option>}
          <option value="low">低</option><option value="medium">中</option><option value="high">高</option>
          {format !== 'anthropic' && <option value="xhigh">最高</option>}
        </select>
      </label>
      <label className="field"><span>优先级（越大越优先）</span>
        <input name="priority" type="number" required min="-10" max="10" defaultValue={provider.priority ?? 0} />
      </label>
    </div>
    <div className="field-row">
      <label className="field"><span>单价币种</span>
        <input name="currency" pattern="[A-Za-z]{3}" maxLength={3} placeholder="如 CNY 或 USD" defaultValue={rates?.currency} />
      </label>
      <label className="field"><span>每百万输入 Token 单价</span>
        <input name="input" type="number" min="0" step="any" placeholder="未知" defaultValue={rates?.input_per_million} />
      </label>
      <label className="field"><span>每百万输出 Token 单价</span>
        <input name="output" type="number" min="0" step="any" placeholder="未知" defaultValue={rates?.output_per_million} />
      </label>
    </div>
    {error && <p className="setup-result err" role="alert">{error}</p>}
    <div className="setup-actions">
      <button type="submit" className="btn" disabled={busy}>{busy ? '正在保存…' : '保存连接参数'}</button>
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
      setError('请为单次费用上限指定币种。');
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
      setNotice('选模策略已保存，从下一次模型调用生效。');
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
        setPreviewError('策略已在其他页面更新，请刷新后预览。');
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
        <h3>自动选模</h3>
        <button className="mini-btn text" disabled={busy} onClick={() => { void refresh(); void load(); }}>刷新设置与用量</button>
      </div>
      <p className="small dim">适用于本账号的大屏目标和普通任务。指定模型的任务不会改用其他连接。工作台专用助手沿用原配置。</p>
      {busy && !policy && <p className="small dim" role="status">正在读取选模策略…</p>}
      {settings && policy && <form className="setup-form" key={settings.version + ':' + loaded} onSubmit={savePolicy}
        onChange={() => { setDirty(true); setNotice(''); setError(''); setPreview(undefined); }}>
        <div className="field-row">
          <StrategyField selected={policy.strategy} />
          <StrategyField review selected={policy.review_strategy} />
        </div>
        <p className="small dim">费用策略优先比较同币种且已填单价的连接。响应策略参考本节点近一小时同阶段的成功耗时。缺少可比数据时按优先级选择。</p>
        <details className="route-budgets">
          <summary>费用、响应和输出预算{policy.max_estimated_cost != null ? ' · 已设置费用上限' : '（可选）'}</summary>
          <div className="field-row">
            <label className="field"><span>比较币种</span><input name="currency" pattern="[A-Za-z]{3}" maxLength={3} defaultValue={policy.currency ?? ''} placeholder="如 CNY 或 USD" /></label>
            <label className="field"><span>单次预估费用上限</span><input name="max_estimated_cost" type="number" min="0" step="any" defaultValue={policy.max_estimated_cost ?? ''} placeholder="不限制" /></label>
            <label className="field"><span>响应目标（毫秒）</span><input name="latency_target_ms" type="number" min="1" defaultValue={policy.latency_target_ms ?? ''} placeholder="尽量满足" /></label>
          </div>
          <div className="field-row">
            <label className="field"><span>执行输出上限（Token）</span><input name="max_output_tokens" type="number" min="256" max="65536" defaultValue={policy.max_output_tokens ?? ''} placeholder="沿用连接上限" /></label>
            <label className="field"><span>复核输出上限（Token）</span><input name="review_max_output_tokens" type="number" min="256" max="65536" defaultValue={policy.review_max_output_tokens ?? ''} placeholder="沿用执行上限" /></label>
          </div>
          <p className="small dim">设置费用上限后，缺少单价、币种不符或预估超额都会暂停调用。预估按输入预留量和最大输出计算，实际费用以服务商账单为准。</p>
        </details>
        <div className="setup-actions">
          <button type="submit" className="btn primary" disabled={busy || !dirty}>保存选模策略</button>
        </div>
      </form>}
      {error && <p className="setup-result err" role="alert">{error}</p>}
      {notice && <p className="setup-result ok" role="status">{notice}</p>}
    </section>

    <section className="setup-section">
      <div className="setup-section-head"><h3>模型协议与单价</h3></div>
      {provider ? <>
        <label className="field"><span>模型连接</span>
          <select value={provider.id} onChange={e => { setSelected(e.target.value); setProfileNotice(''); }}>
            {providers?.map(p => <option value={p.id} key={p.id}>{p.name} · {p.model}{p.enabled ? '' : '（已停用）'}</option>)}
          </select>
        </label>
        {/* An unrelated policy/usage response may arrive while prices are being typed. */}
        <Profile key={[provider.id, provider.version].join(':')} provider={provider} api={api} refresh={refresh}
          invalidate={() => { setPreview(undefined); setPreviewError(''); setProfileNotice('连接参数已保存。'); }} />
        {profileNotice && <p role="status" className="setup-result ok">{profileNotice}</p>}
      </> : <p className="small dim">请先在“模型”中保存连接。</p>}
    </section>

    <section className="setup-section">
      <div className="setup-section-head"><h3>选模预览</h3></div>
      <p className="small dim">仅按已保存的参数估算，不会调用模型或扣费。{dirty ? '请先保存策略。' : ''}</p>
      <form className="setup-form" onSubmit={predict} onChange={() => { setPreview(undefined); setPreviewError(''); }}>
        <div className="field-row">
          <label className="field"><span>任务类型</span><select name="mode"><option value="colony">大屏目标</option><option value="hive">普通任务</option></select></label>
          <label className="field"><span>执行阶段</span><select name="stage"><option value="work">任务执行</option><option value="review">独立复核</option></select></label>
          <label className="field"><span>预估输入 Token</span><input name="input" type="number" min="0" required defaultValue="4000" /></label>
        </div>
        <div className="setup-actions"><button type="submit" className="btn" disabled={busy || !settings || dirty || !provider}>预览选择结果</button></div>
      </form>
      {previewError && <p className="setup-result err" role="alert">{previewError}</p>}
      {preview && <div className="route-preview" role="status">
        <strong>{preview.model} · {amount(preview.estimated_cost, preview.currency)}</strong>
        <span>{reason[preview.selected_by] ?? preview.selected_by} · {preview.eligible_count} 个候选 · 最多输出 {preview.max_output_tokens} Token</span>
        <span>{preview.median_latency_ms == null ? '暂无近期耗时' : '耗时中位数 ' + preview.median_latency_ms + ' 毫秒'}
          {preview.latency_target_met === false && ' · 未达到响应目标'}</span>
      </div>}
    </section>

    <section className="setup-section">
      <div className="setup-section-head"><h3>最近模型调用</h3></div>
      <p className="small dim">仅列出最近 5 次已记录的决策和工蜂贡献。费用按服务商返回的输入、输出用量与当时单价折算，未计阶梯、缓存优惠或附加费。</p>
      {usage?.length === 0 && <p className="small dim">尚无调用记录。</p>}
      <ul className="setup-list">
        {usage?.map(row => <li key={row.record_id}>
          <div className="grow">
            <b>{row.model}</b> · {row.routing.stage === 'review' ? '复核' : '执行'}
            <div className="small dim">{new Date(row.created_at).toLocaleString('zh-CN')} · {row.routing.latency_ms} 毫秒 · {row.tokens} Token</div>
          </div>
          <span className="mono small">{amount(row.routing.usage_cost_at_configured_rates, row.routing.currency)}</span>
        </li>)}
      </ul>
    </section>
    <ModelBilling api={api} providers={providers} />
  </div>;
}
