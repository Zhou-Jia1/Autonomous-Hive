import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import {
  HiveApi,
  STANDARD_TOOLS,
  type ColonyOverview,
  type Grant,
  type Provider,
  type ProviderDraft,
  type ProviderTest,
} from '../api/hiveApi';
import type { Caste } from '../../protocol/schema';
import { useAccount } from '../state/account';
import { useHub } from '../state/hub';
import { useHive, useUi } from '../state/stores';
import { CasteGlyph } from '../../ui/CasteGlyph';
import { CASTE_META, CASTE_ORDER } from './format';
import { Icon } from '../../ui/Icon';
import { ModelRouting } from './ModelRouting';
import { providerState, systemText } from '../../i18n/zh';

type Tab = 'model' | 'routing' | 'access' | 'colony' | 'account';

const TABS: [Tab, string][] = [
  ['model', "模型"],
  ['routing', "选模与费用"],
  ['access', "授权"],
  ['colony', "蜂群"],
  ['account', "账户"],
];

const message = (err: unknown) => systemText(err instanceof Error ? err.message : '请求失败');

/** Everything a live hive needs before it can work: a model, a tool authorization, a colony. */
export function Setup() {
  const base = useHive((s) => s.connection.info?.api);
  const api = useMemo(() => new HiveApi(base ?? ''), [base]);
  const [tab, setTab] = useState<Tab>('model');
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [grants, setGrants] = useState<Grant[] | null>(null);
  const close = () => useUi.getState().open(null);

  const refresh = useCallback(async () => {
    const [p, g] = await Promise.allSettled([api.providers(), api.grants()]);
    setProviders(p.status === 'fulfilled' ? p.value : []);
    setGrants(g.status === 'fulfilled' ? g.value : []);
  }, [api]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const ready = {
    model: !!providers?.some((p) => p.enabled),
    access: !!grants?.some(active),
  };

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && close()}>
      <div className="help setup" role="dialog" aria-modal="true" aria-label="蜂巢系统设置">
        <header className="drawer-head">
          <div>
            <h2>蜂巢系统设置</h2>
            <p className="dim small">
              
              任务需要可用模型和执行授权，工蜂只能调用授权范围内的工具。
            </p>
            <a href="/legacy/" target="_blank" rel="noopener">MCP 与高级工具</a>
          </div>
          <button className="icon-btn" onClick={close} aria-label="关闭系统设置" autoFocus>
            <Icon name="close" />
          </button>
        </header>
        <nav className="setup-tabs" aria-label="系统设置分类">
          {TABS.map(([id, label]) => {
            const done = id === 'model' ? ready.model : id === 'access' ? ready.access : null;
            return (
              <button key={id} className={tab === id ? 'on' : ''} onClick={() => setTab(id)} aria-pressed={tab === id}>
                {done !== null && <i className={`step ${done ? 'ok' : providers === null ? '' : 'todo'}`} aria-hidden="true" />}
                {label}
                {done === false && providers !== null && <span className="sr-only">  （需要配置）</span>}
              </button>
            );
          })}
        </nav>
        <div className="setup-body">
          {tab === 'model' && <ModelSection api={api} providers={providers} onChange={refresh} onRoute={() => setTab('routing')} />}
          {tab === 'routing' && <ModelRouting api={api} providers={providers} refresh={refresh} />}
          {tab === 'access' && <AccessSection api={api} grants={grants} onChange={refresh} />}
          {tab === 'colony' && <ColonySection api={api} />}
          {tab === 'account' && <AccountSection api={api} />}
        </div>
      </div>
    </div>
  );
}

function active(g: Grant) {
  return !g.revoked && (g.expires_at === null || g.expires_at * 1000 > Date.now());
}

function Section({ title, children, aside }: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="setup-section">
      <div className="setup-section-head">
        <h3>{title}</h3>
        {aside}
      </div>
      {children}
    </section>
  );
}

/* ------------------------------------------------------------------ */
/* Model                                                               */
/* ------------------------------------------------------------------ */

const EMPTY: ProviderDraft = {
  name: "主要模型",
  base_url: 'https://api.openai.com/v1',
  model: '',
  api_key: '',
  output_token_parameter: 'max_tokens',
};

function ModelSection({ api, providers, onChange, onRoute }: {
  api: HiveApi; providers: Provider[] | null; onChange: () => Promise<void>; onRoute: () => void;
}) {
  const [draft, setDraft] = useState<ProviderDraft>(EMPTY);
  const [models, setModels] = useState<string[]>([]);
  const [busy, setBusy] = useState<'test' | 'save' | 'models' | null>(null);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const set = <K extends keyof ProviderDraft>(k: K, v: ProviderDraft[K]) => setDraft((d) => ({ ...d, [k]: v }));
  const toast = useUi((s) => s.toast);

  const probe = { base_url: draft.base_url.trim(), api_key: draft.api_key, output_token_parameter: draft.output_token_parameter };

  const run = async (kind: 'test' | 'save' | 'models') => {
    setBusy(kind);
    setResult(null);
    try {
      if (kind === 'models') {
        const res = await api.listModels(probe);
        setModels(res.models.map((m) => m.id));
        setResult({ ok: true, text: `${res.models.length} 个可用模型，服务地址： ${res.base_url}` });
      } else if (kind === 'test') {
        setResult({ ok: true, text: describe(await api.testProvider({ ...probe, model: draft.model.trim() })) });
      } else {
        await api.createProvider({ ...draft, base_url: draft.base_url.trim(), model: draft.model.trim(), name: draft.name.trim() || "模型" });
        setDraft(EMPTY);
        setModels([]);
        toast("模型连接已保存", 'ok');
        await onChange();
      }
    } catch (err) {
      setResult({ ok: false, text: message(err) });
    } finally {
      setBusy(null);
    }
  };

  const toggle = async (p: Provider) => {
    try {
      await api.updateProvider(p.id, { enabled: !p.enabled });
      await onChange();
    } catch (err) {
      toast(message(err), 'error');
    }
  };

  const [testing, setTesting] = useState<string | null>(null);
  const testSaved = async (p: Provider) => {
    setTesting(p.id);
    try {
      toast(describe(await api.testProvider({ provider_id: p.id })), 'ok');
    } catch (err) {
      toast(message(err), 'error');
    } finally {
      setTesting(null);
    }
  };

  return (
    <>
      <Section title="模型连接" aside={<button className="mini-btn text" onClick={onRoute}>配置自动选模与单价</button>}>
        {providers === null ? (
          <p className="dim small">正在加载…</p>
        ) : providers.length === 0 ? (
          <p className="dim small">尚未配置模型。可在下方连接兼容 OpenAI 的服务，密钥由后端加密保存，不会返回页面。</p>
        ) : (
          <ul className="setup-list">
            {providers.map((p) => (
              <li key={p.id}>
                <div className="grow">
                  <b>{p.name}</b> <span className="mono small">{p.model}</span>
                  <div className="dim small mono">
                    {host(p.base_url)} · {p.has_api_key ? '密钥已保存' : '未配置密钥'} · {providerState(p.enabled).status}
                  </div>
                </div>
                <button className="mini-btn text" onClick={() => void testSaved(p)} disabled={testing === p.id}>
                  {testing === p.id ? "正在测试…" : "测试"}
                </button>
                <button className={`chip ${p.enabled ? 'on' : ''}`} onClick={() => void toggle(p)} aria-pressed={p.enabled} aria-label={`${providerState(p.enabled).action}：${p.name}`} title={providerState(p.enabled).action}>
                  {p.enabled ? '停用' : '启用'}
                </button>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="新建模型连接">
        <p className="dim small">下方用于新增连接。已保存的模型显示在上方；至少启用一个连接后，任务才能调用模型。</p>
        <form
          className="setup-form"
          onSubmit={(e) => {
            e.preventDefault();
            void run('save');
          }}
        >
          <div className="field-row">
            <label className="field">
              <span>名称</span>
              <input value={draft.name} onChange={(e) => set('name', e.target.value)} />
            </label>
            <label className="field">
              <span>API 地址</span>
              <input value={draft.base_url} onChange={(e) => set('base_url', e.target.value)} spellCheck={false} inputMode="url" />
            </label>
          </div>
          <div className="field-row">
            <label className="field">
              <span>API 密钥</span>
              <input type="password" value={draft.api_key} onChange={(e) => set('api_key', e.target.value)} autoComplete="off" spellCheck={false} />
            </label>
            <label className="field">
              <span>模型</span>
              <input value={draft.model} onChange={(e) => set('model', e.target.value)} list="setup-models" spellCheck={false} placeholder="模型标识" />
              <datalist id="setup-models">
                {models.map((m) => (
                  <option key={m} value={m} />
                ))}
              </datalist>
            </label>
          </div>
          <div className="field">
            <span>输出 Token 参数</span>
            <div className="seg">
              {(['max_tokens', 'max_completion_tokens'] as const).map((v) => (
                <button type="button" key={v} className={draft.output_token_parameter === v ? 'on' : ''} onClick={() => set('output_token_parameter', v)}>
                  <code>{v}</code>
                </button>
              ))}
            </div>
          </div>
          {result && (
            <p className={`setup-result ${result.ok ? 'ok' : 'err'}`} role="status">
              {result.text}
            </p>
          )}
          <div className="setup-actions">
            <button type="button" className="btn" onClick={() => void run('models')} disabled={!!busy || !draft.base_url}>
              {busy === 'models' ? "正在获取…" : "获取可用模型"}
            </button>
            <button type="button" className="btn" onClick={() => void run('test')} disabled={!!busy || !draft.model}>
              {busy === 'test' ? "正在测试…" : "测试模型连接"}
            </button>
            <button type="submit" className="btn primary" disabled={!!busy || !draft.model || !draft.base_url}>
              {busy === 'save' ? "正在保存…" : "保存模型"}
            </button>
          </div>
        </form>
      </Section>
    </>
  );
}

function describe(t: ProviderTest) {
  return `${systemText(t.message)} ${t.model} · ${t.latency_ms} 毫秒 · ${t.tokens} Token${t.usage_reported ? '' : '（估算）'}`;
}

function host(url: string) {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

/* ------------------------------------------------------------------ */
/* Authorization                                                       */
/* ------------------------------------------------------------------ */

function AccessSection({ api, grants, onChange }: { api: HiveApi; grants: Grant[] | null; onChange: () => Promise<void> }) {
  const [tools, setTools] = useState<Set<string>>(() => new Set(STANDARD_TOOLS.map((t) => t.id)));
  const [name, setName] = useState("蜂巢任务授权");
  const [cap, setCap] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const toast = useUi((s) => s.toast);
  const newest = grants?.filter(active)[0];

  const flip = (id: string) =>
    setTools((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const create = async () => {
    setBusy(true);
    setError(null);
    try {
      const daily = cap.trim() ? Number(cap) : null;
      if (daily !== null && (!Number.isInteger(daily) || daily < 100)) throw new Error("Token 日预算须为不小于 100 的整数");
      await api.createGrant({ name: name.trim() || "蜂巢任务授权", tools: [...tools], daily_tokens: daily });
      toast("执行授权已创建", 'ok');
      await onChange();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (g: Grant) => {
    try {
      await api.revokeGrant(g.id);
      toast(`已撤销授权“${g.name}”`, 'ok');
      await onChange();
    } catch (err) {
      toast(message(err), 'error');
    }
  };

  return (
    <>
      <Section title="执行授权">
        {grants === null ? (
          <p className="dim small">正在加载…</p>
        ) : grants.length === 0 ? (
          <p className="dim small">尚无可用授权，创建后才能执行任务。</p>
        ) : (
          <ul className="setup-list">
            {grants.map((g) => (
              <li key={g.id} className={active(g) ? '' : 'off'}>
                <div className="grow">
                  <b>{g.name}</b>
                  {g === newest && <span className="tag-ok">用于新建任务</span>}
                  <div className="dim small">
                    {g.tools.length} 个工具{g.domains.length ? ` · ${g.domains.length} 个域名` : ''}
                    {g.daily_tokens ? ` · ${g.daily_tokens.toLocaleString('zh-CN')} Token/日` : ' · Token 不限额'}
                    {g.revoked ? ' · 已撤销' : !active(g) ? ' · 已过期' : ''}
                  </div>
                </div>
                {active(g) && (
                  <button className="mini-btn danger text" onClick={() => void revoke(g)}>
                    
                    撤销授权
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="新建执行授权" aside={<span className="dim small">{tools.size}  / {STANDARD_TOOLS.length}  个工具</span>}>
        <p className="dim small">
          
          请确认工蜂可执行的操作。此处的默认工具不访问私有网络或发送凭据，网页工具仅用于只读公网检索。
        </p>
        <ul className="tool-list">
          {STANDARD_TOOLS.map((t) => (
            <li key={t.id}>
              <label>
                <input type="checkbox" checked={tools.has(t.id)} onChange={() => flip(t.id)} />
                <code>{t.id}</code>
                <span className="dim small">{t.label}</span>
              </label>
            </li>
          ))}
        </ul>
        <div className="field-row">
          <label className="field">
            <span>名称</span>
            <input value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <label className="field">
            <span>
              
              Token 日预算 <em className="dim">选填</em>
            </span>
            <input value={cap} onChange={(e) => setCap(e.target.value.replace(/[^\d]/g, ''))} inputMode="numeric" placeholder="不限额" />
          </label>
        </div>
        {error && <p className="setup-result err">{error}</p>}
        <div className="setup-actions">
          <button className="btn primary" onClick={() => void create()} disabled={busy || tools.size === 0}>
            {busy ? "正在创建…" : "创建授权"}
          </button>
        </div>
      </Section>
    </>
  );
}

/* ------------------------------------------------------------------ */
/* Colony                                                              */
/* ------------------------------------------------------------------ */

function ColonySection({ api }: { api: HiveApi }) {
  const [data, setData] = useState<ColonyOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const admin = useAccount((s) => s.user?.role === 'admin');
  const hub = useHub();
  const toast = useUi((s) => s.toast);

  const load = useCallback(async () => {
    try {
      setData(await api.colony());
      setError(null);
    } catch (err) {
      setError(message(err));
    }
  }, [api]);

  useEffect(() => {
    void load();
  }, [load]);

  if (error) return <p className="setup-result err">{error}</p>;
  if (!data) return <p className="dim small">正在加载…</p>;

  const live = data.agents.filter((a) => !a.retired);
  const byCaste = CASTE_ORDER.map((c) => ({ caste: c, agents: live.filter((a) => a.caste === c) }));

  const setRegulation = async (on: boolean) => {
    try {
      await api.colonySettings({ regulation: on });
      await load();
    } catch (err) {
      toast(message(err), 'error');
    }
  };

  return (
    <>
      <Section
        title="蜂群"
        aside={
          <button className="mini-btn text" onClick={() => void load()}>
            
            刷新
          </button>
        }
      >
        <div className="setup-stats">
          <Stat label="工蜂" value={String(live.length)} />
          <Stat label="专业化程度" value={data.division_of_labour.toFixed(2)} hint="0 表示通用分工，1 表示高度专业化；每只工蜂至少完成 3 轮后计算" />
          <Stat label="自动扩缩容" value={data.regulation ? "开启" : "关闭"} hint="需求持续增加时孵化工蜂，长期空闲时回收工蜂" />
        </div>
        {admin && (
          <div className="setup-actions">
            <button className="btn" onClick={() => void setRegulation(!data.regulation)}>
              {data.regulation ? "关闭自动扩缩容" : "开启自动扩缩容"}
            </button>
          </div>
        )}
      </Section>
      <Section title="工蜂分工">
        <ul className="caste-table">
          {byCaste.map(({ caste, agents }) => {
            const limits = data.limits[caste];
            const rep = agents.length ? agents.reduce((s, a) => s + a.reputation, 0) / agents.length : 0;
            return (
              <li key={caste}>
                <CasteGlyph caste={caste as Caste} size={16} />
                <div className="grow">
                  <b>{CASTE_META[caste].label}</b> <span className="dim small">{CASTE_META[caste].role}</span>
                  <div className="dim small mono">
                    {agents.length}  活跃{limits ? ` · 范围 ${limits[0]}–${limits[1]}` : ''}  · 信誉 {rep.toFixed(2)}
                  </div>
                </div>
                {admin && (
                  <button
                    className="mini-btn text"
                    onClick={() => void hub.command({ type: 'agent.spawn', caste: caste as Caste }, `已添加${CASTE_META[caste].one}`).then(load)}
                  >
                    
                    + 添加
                  </button>
                )}
              </li>
            );
          })}
        </ul>
        {!admin && <p className="dim small">只有团队管理员可以调整蜂群。</p>}
      </Section>
    </>
  );
}

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="setup-stat" title={hint}>
      <span className="dim small">{label}</span>
      <b className="mono">{value}</b>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Account                                                             */
/* ------------------------------------------------------------------ */

function AccountSection({ api }: { api: HiveApi }) {
  const user = useAccount((s) => s.user);
  const team = useHive((s) => s.hive.cluster?.name);
  const hub = useHub();
  const toast = useUi((s) => s.toast);
  const [code, setCode] = useState<string | null>(null);

  if (!user) return <p className="dim small">尚未登录。</p>;

  const signOut = async () => {
    try {
      await api.logout();
    } catch (err) {
      toast(message(err), 'error');
      return;
    }
    useUi.getState().open(null);
    useAccount.getState().setUser(null);
    hub.reconnect();
  };

  const invite = async () => {
    try {
      setCode((await api.invite()).token);
    } catch (err) {
      toast(message(err), 'error');
    }
  };

  return (
    <>
      <Section title="当前账户">
        <dl className="setup-dl">
          <dt>名称</dt>
          <dd>{user.name}</dd>
          <dt>邮箱</dt>
          <dd className="mono">{user.email}</dd>
          <dt>团队</dt>
          <dd>{team ?? '—'}</dd>
          <dt>身份</dt>
          <dd>{user.role === 'admin' ? "管理员" : "成员"}</dd>
        </dl>
        <div className="setup-actions">
          <button className="btn" onClick={() => void signOut()}>
            
            退出登录
          </button>
        </div>
      </Section>
      {user.role === 'admin' && (
        <Section title="邀请团队成员">
          <p className="dim small">邀请码可供一位新成员在注册时加入当前团队和蜂群。</p>
          {code ? (
            <div className="invite-code">
              <code>{code}</code>
              <button
                className="mini-btn text"
                onClick={() => void navigator.clipboard?.writeText(code).then(() => toast("邀请码已复制", 'ok'))}
              >
                <Icon name="copy" size={14} />  复制
              </button>
            </div>
          ) : (
            <div className="setup-actions">
              <button className="btn" onClick={() => void invite()}>
                
                生成邀请码
              </button>
            </div>
          )}
        </Section>
      )}
    </>
  );
}
