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
import type { Caste } from '../protocol/schema';
import { useAccount } from '../state/account';
import { useHub } from '../state/hub';
import { useHive, useUi } from '../state/stores';
import { CasteGlyph } from './CasteGlyph';
import { CASTE_META, CASTE_ORDER } from './format';
import { Icon } from './Icon';
import { ModelRouting } from './ModelRouting';
import { countLabel, providerState, systemText } from '../i18n/en';

type Tab = 'model' | 'routing' | 'access' | 'colony' | 'account';

const TABS: [Tab, string][] = [
  ['model', "Model"],
  ['routing', "Routing & costs"],
  ['access', "Authorization"],
  ['colony', "Colony"],
  ['account', "Account"],
];

const message = (err: unknown) => systemText(err instanceof Error ? err.message : 'Request failed');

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
      <div className="help setup" role="dialog" aria-modal="true" aria-label="Hive settings">
        <header className="drawer-head">
          <div>
            <h2>Hive settings</h2>
            <p className="dim small">
              
              Connect a model and grant access to the tools your agents need.
            </p>
            <a href="/legacy/" target="_blank" rel="noopener">MCP & advanced tools</a>
          </div>
          <button className="icon-btn" onClick={close} aria-label="Close setup" autoFocus>
            <Icon name="close" />
          </button>
        </header>
        <nav className="setup-tabs" aria-label="Setup sections">
          {TABS.map(([id, label]) => {
            const done = id === 'model' ? ready.model : id === 'access' ? ready.access : null;
            return (
              <button key={id} className={tab === id ? 'on' : ''} onClick={() => setTab(id)} aria-pressed={tab === id}>
                {done !== null && <i className={`step ${done ? 'ok' : providers === null ? '' : 'todo'}`} aria-hidden="true" />}
                {label}
                {done === false && providers !== null && <span className="sr-only">  (required)</span>}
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
  name: "Primary model",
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
        setResult({ ok: true, text: `${countLabel(res.models.length, 'model')} available at ${res.base_url}` });
      } else if (kind === 'test') {
        setResult({ ok: true, text: describe(await api.testProvider({ ...probe, model: draft.model.trim() })) });
      } else {
        await api.createProvider({ ...draft, base_url: draft.base_url.trim(), model: draft.model.trim(), name: draft.name.trim() || "Model" });
        setDraft(EMPTY);
        setModels([]);
        toast("Model connected", 'ok');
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
      <Section title="Model connections" aside={<button className="mini-btn text" onClick={onRoute}>Set model routing and prices</button>}>
        {providers === null ? (
          <p className="dim small">Loading…</p>
        ) : providers.length === 0 ? (
          <p className="dim small">No model yet. Connect any OpenAI-compatible endpoint below. Its key is sealed by the backend and never sent back to this page.</p>
        ) : (
          <ul className="setup-list">
            {providers.map((p) => (
              <li key={p.id}>
                <div className="grow">
                  <b>{p.name}</b> <span className="mono small">{p.model}</span>
                  <div className="dim small mono">
                    {host(p.base_url)} · {p.has_api_key ? 'Key saved' : 'No key'} · {providerState(p.enabled).status}
                  </div>
                </div>
                <button className="mini-btn text" onClick={() => void testSaved(p)} disabled={testing === p.id}>
                  {testing === p.id ? "Testing…" : "Test"}
                </button>
                <button className={`chip ${p.enabled ? 'on' : ''}`} onClick={() => void toggle(p)} aria-pressed={p.enabled} aria-label={`${providerState(p.enabled).action}: ${p.name}`} title={providerState(p.enabled).action}>
                  {p.enabled ? 'Disable' : 'Enable'}
                </button>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Connect a model">
        <p className="dim small">Add a connection below. Saved models appear above. Enable a connection to let tasks call a model.</p>
        <form
          className="setup-form"
          onSubmit={(e) => {
            e.preventDefault();
            void run('save');
          }}
        >
          <div className="field-row">
            <label className="field">
              <span>Name</span>
              <input value={draft.name} onChange={(e) => set('name', e.target.value)} />
            </label>
            <label className="field">
              <span>API base URL</span>
              <input value={draft.base_url} onChange={(e) => set('base_url', e.target.value)} spellCheck={false} inputMode="url" />
            </label>
          </div>
          <div className="field-row">
            <label className="field">
              <span>API key</span>
              <input type="password" value={draft.api_key} onChange={(e) => set('api_key', e.target.value)} autoComplete="off" spellCheck={false} />
            </label>
            <label className="field">
              <span>Model</span>
              <input value={draft.model} onChange={(e) => set('model', e.target.value)} list="setup-models" spellCheck={false} placeholder="Model ID" />
              <datalist id="setup-models">
                {models.map((m) => (
                  <option key={m} value={m} />
                ))}
              </datalist>
            </label>
          </div>
          <div className="field">
            <span>Output limit parameter</span>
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
              {busy === 'models' ? "Listing…" : "List models"}
            </button>
            <button type="button" className="btn" onClick={() => void run('test')} disabled={!!busy || !draft.model}>
              {busy === 'test' ? "Testing…" : "Test connection"}
            </button>
            <button type="submit" className="btn primary" disabled={!!busy || !draft.model || !draft.base_url}>
              {busy === 'save' ? "Saving…" : "Save model"}
            </button>
          </div>
        </form>
      </Section>
    </>
  );
}

function describe(t: ProviderTest) {
  return `${systemText(t.message)} ${t.model} · ${t.latency_ms} ms · ${countLabel(t.tokens, 'token')}${t.usage_reported ? '' : ' (estimate)'}`;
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
  const [name, setName] = useState("Console missions");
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
      if (daily !== null && (!Number.isInteger(daily) || daily < 100)) throw new Error("Daily token cap must be a whole number of at least 100");
      await api.createGrant({ name: name.trim() || "Console missions", tools: [...tools], daily_tokens: daily });
      toast("Authorization created", 'ok');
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
      toast(`Revoked “${g.name}”`, 'ok');
      await onChange();
    } catch (err) {
      toast(message(err), 'error');
    }
  };

  return (
    <>
      <Section title="Authorizations">
        {grants === null ? (
          <p className="dim small">Loading…</p>
        ) : grants.length === 0 ? (
          <p className="dim small">None yet. Missions cannot start until you create one.</p>
        ) : (
          <ul className="setup-list">
            {grants.map((g) => (
              <li key={g.id} className={active(g) ? '' : 'off'}>
                <div className="grow">
                  <b>{g.name}</b>
                  {g === newest && <span className="tag-ok">Default for new objectives</span>}
                  <div className="dim small">
                    {countLabel(g.tools.length, 'tool')}{g.domains.length ? ` · ${countLabel(g.domains.length, 'domain')}` : ''}
                    {g.daily_tokens ? ` · ${g.daily_tokens.toLocaleString('en-US')} tokens/day` : ' · Unlimited tokens'}
                    {g.revoked ? ' · Revoked' : !active(g) ? ' · Expired' : ''}
                  </div>
                </div>
                {active(g) && (
                  <button className="mini-btn danger text" onClick={() => void revoke(g)}>
                    
                    Revoke
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="New authorization" aside={<span className="dim small">{tools.size}  / {countLabel(STANDARD_TOOLS.length, 'tool')}</span>}>
        <p className="dim small">
          
          Review what agents may do. Nothing here reaches private networks or sends credentials; web tools are read-only and public.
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
            <span>Name</span>
            <input value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <label className="field">
            <span>
              
              Daily token budget <em className="dim">optional</em>
            </span>
            <input value={cap} onChange={(e) => setCap(e.target.value.replace(/[^\d]/g, ''))} inputMode="numeric" placeholder="no cap" />
          </label>
        </div>
        {error && <p className="setup-result err">{error}</p>}
        <div className="setup-actions">
          <button className="btn primary" onClick={() => void create()} disabled={busy || tools.size === 0}>
            {busy ? "Creating…" : "Create authorization"}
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
  if (!data) return <p className="dim small">Loading…</p>;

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
        title="Colony"
        aside={
          <button className="mini-btn text" onClick={() => void load()}>
            
            Refresh
          </button>
        }
      >
        <div className="setup-stats">
          <Stat label="Agent" value={String(live.length)} />
          <Stat label="Specialization" value={data.division_of_labour.toFixed(2)} hint="0 = generalists, 1 = specialists. Requires 3 turns per agent." />
          <Stat label="Autoscaling" value={data.regulation ? "On" : "Close"} hint="Adds agents to a caste under sustained demand and retires long-idle ones" />
        </div>
        {admin && (
          <div className="setup-actions">
            <button className="btn" onClick={() => void setRegulation(!data.regulation)}>
              {data.regulation ? "Disable autoscaling" : "Enable autoscaling"}
            </button>
          </div>
        )}
      </Section>
      <Section title="Agent roles">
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
                    {agents.length} active{limits ? ` · bounds ${limits[0]}–${limits[1]}` : ''} · reputation {rep.toFixed(2)}
                  </div>
                </div>
                {admin && (
                  <button
                    className="mini-btn text"
                    onClick={() => void hub.command({ type: 'agent.spawn', caste: caste as Caste }, `Added ${CASTE_META[caste].one}`).then(load)}
                  >
                    
                    + Add
                  </button>
                )}
              </li>
            );
          })}
        </ul>
        {!admin && <p className="dim small">Only team administrators can change the colony.</p>}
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

  if (!user) return <p className="dim small">Not signed in.</p>;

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
      <Section title="Account">
        <dl className="setup-dl">
          <dt>Name</dt>
          <dd>{user.name}</dd>
          <dt>Email</dt>
          <dd className="mono">{user.email}</dd>
          <dt>Team</dt>
          <dd>{team ?? '—'}</dd>
          <dt>Role</dt>
          <dd>{user.role === 'admin' ? "Administrator" : "Member"}</dd>
        </dl>
        <div className="setup-actions">
          <button className="btn" onClick={() => void signOut()}>
            
            Sign out
          </button>
        </div>
      </Section>
      {user.role === 'admin' && (
        <Section title="Invite a teammate">
          <p className="dim small">An invitation code lets one person join this team (and its colony) when they create an account.</p>
          {code ? (
            <div className="invite-code">
              <code>{code}</code>
              <button
                className="mini-btn text"
                onClick={() => void navigator.clipboard?.writeText(code).then(() => toast("Invitation code copied", 'ok'))}
              >
                <Icon name="copy" size={14} />  Copy
              </button>
            </div>
          ) : (
            <div className="setup-actions">
              <button className="btn" onClick={() => void invite()}>
                
                Create invitation code
              </button>
            </div>
          )}
        </Section>
      )}
    </>
  );
}
