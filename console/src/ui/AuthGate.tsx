import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { ApiError, HiveApi } from '../api/hiveApi';
import { BRAND } from '../config/brand';
import { useAccount } from '../state/account';
import { useHub } from '../state/hub';
import { useHive, useUi } from '../state/stores';
import { BrandMark } from './CasteGlyph';

/** An older session probe must never replace or sign out a newer identity. */
export async function refreshHiveAccount(api: Pick<HiveApi, 'me'>, live: () => boolean = () => true, signal?: AbortSignal) {
  const revision = useAccount.getState().revision;
  const current = () => !signal?.aborted && live() && revision === useAccount.getState().revision;
  try {
    const user = await api.me(signal);
    if (current()) useAccount.getState().setUser(user);
  } catch (error) {
    if (current() && error instanceof ApiError && [401, 403].includes(error.status)) useAccount.getState().setUser(null);
  }
}

/** Recheck the shared cookie even if the old account's socket remains open. */
export function watchHiveAccount(api: Pick<HiveApi, 'me'>) {
  let pending: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout>;
  const probe = () => {
    pending?.abort();
    clearTimeout(timer);
    const controller = new AbortController();
    pending = controller;
    const deadline = setTimeout(() => controller.abort(), 10_000);
    controller.signal.addEventListener('abort', () => clearTimeout(deadline), { once: true });
    void refreshHiveAccount(api, () => pending === controller, controller.signal).finally(() => {
      clearTimeout(deadline);
      if (pending !== controller) return;
      pending = undefined;
      timer = setTimeout(probe, useAccount.getState().status === 'unknown' ? 3_000 : 15_000);
    });
  };
  const visible = () => { if (!document.hidden) probe(); };
  const restored = (event: PageTransitionEvent) => { if (event.persisted) probe(); };
  window.addEventListener('focus', visible);
  window.addEventListener('online', probe);
  window.addEventListener('pageshow', restored);
  document.addEventListener('visibilitychange', visible);
  probe();
  return () => {
    clearTimeout(timer);
    pending?.abort();
    pending = undefined;
    window.removeEventListener('focus', visible);
    window.removeEventListener('online', probe);
    window.removeEventListener('pageshow', restored);
    document.removeEventListener('visibilitychange', visible);
  };
}

/**
 * Account plumbing for the hive backend: checks the session on load, notices when
 * the live stream asks for a sign-in, and shows the sign-in gate when needed.
 * Rendered only when the transport points at the hive backend.
 */
export function HiveAccess({ base }: { base: string }) {
  const hub = useHub();
  const status = useAccount((s) => s.status);
  const api = useMemo(() => new HiveApi(base), [base]);

  useEffect(() => {
    const stop = watchHiveAccount(api);
    // A session can expire while streaming; the backend then closes with "unauthorized".
    const off = useHive.subscribe((s, prev) => {
      if (s.connection === prev.connection || s.connection.status !== 'error') return;
      if (hub.transport.lastErrorCode === 'unauthorized' && useAccount.getState().status !== 'signed-out') {
        useAccount.getState().setUser(null);
      }
    });
    return () => {
      stop();
      off();
    };
  }, [api, hub]);

  return status === 'signed-out' ? <SignIn api={api} /> : null;
}

type Mode = 'signin' | 'create';

function SignIn({ api }: { api: HiveApi }) {
  const [mode, setMode] = useState<Mode>('signin');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [name, setName] = useState('');
  const [team, setTeam] = useState('');
  const [invite, setInvite] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const user =
        mode === 'signin'
          ? await api.login(email.trim(), password)
          : await api.register({
              email: email.trim(),
              password,
              name: name.trim() || email.split('@')[0],
              team_name: team.trim() || "My team",
              ...(invite.trim() ? { invite_token: invite.trim() } : {}),
            });
      setPassword('');
      useAccount.getState().setUser(user);
      // HiveHub owns the socket lifecycle for all account changes.
      useUi.getState().toast(mode === 'signin' ? `Signed in as ${user.name}` : `Welcome, ${user.name}. Your colony is ready.`, 'ok');
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setBusy(false);
    }
  };

  const tooShort = mode === 'create' && password.length > 0 && password.length < 10;

  // Everything behind the gate is out of reach (keyboard and screen readers) until a session exists.
  const gate = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const siblings = [...(gate.current?.parentElement?.children ?? [])].filter(
      (el): el is HTMLElement => el instanceof HTMLElement && el !== gate.current && !el.classList.contains('toasts') && !el.inert,
    );
    siblings.forEach((el) => (el.inert = true));
    return () => siblings.forEach((el) => (el.inert = false));
  }, []);

  return (
    <div className="auth-gate" role="dialog" aria-modal="true" aria-labelledby="auth-title" ref={gate}>
      <form className="auth-card" onSubmit={(e) => void submit(e)} noValidate>
        <header className="auth-head">
          <BrandMark />
          <div>
            <h2 id="auth-title">{mode === 'signin' ? "Sign in to your hive" : "Start a colony"}</h2>
            <p className="dim small">{BRAND.name} is connected to a live hive backend. Its colony is private to your team.</p>
          </div>
        </header>
        <a className="auth-locale" href="/console/zh/" lang="zh-CN">中文控制台</a>

        <div className="seg auth-tabs" role="tablist">
          <button type="button" role="tab" aria-selected={mode === 'signin'} className={mode === 'signin' ? 'on' : ''} onClick={() => setMode('signin')}>
            Sign in
          </button>
          <button type="button" role="tab" aria-selected={mode === 'create'} className={mode === 'create' ? 'on' : ''} onClick={() => setMode('create')}>
            Create account
          </button>
        </div>

        <label className="field">
          <span>Email</span>
          <input type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus />
        </label>
        <label className="field">
          <span>Password</span>
          <input
            type="password"
            autoComplete={mode === 'signin' ? 'current-password' : 'new-password'}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            minLength={10}
            required
            aria-invalid={tooShort}
          />
          {mode === 'create' && <small className={tooShort ? 'warn-text' : 'dim'}>At least 10 characters</small>}
        </label>
        {mode === 'create' && (
          <>
            <div className="field-row">
              <label className="field">
                <span>Your name</span>
                <input autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} placeholder={email.split('@')[0] || "Your name"} />
              </label>
              <label className="field">
                <span>Team</span>
                <input value={team} onChange={(e) => setTeam(e.target.value)} placeholder="My team" disabled={!!invite.trim()} />
              </label>
            </div>
            <label className="field">
              <span>Invitation code <em className="dim">optional, joins an existing team</em></span>
              <input value={invite} onChange={(e) => setInvite(e.target.value)} autoComplete="off" spellCheck={false} />
            </label>
          </>
        )}

        {error && (
          <p className="auth-error" role="alert">
            {error}
          </p>
        )}

        <button className="btn primary auth-submit" type="submit" disabled={busy || !email || !password || tooShort}>
          {busy ? "Working…" : mode === 'signin' ? "Sign in" : "Create account"}
        </button>
        <a className="link auth-note" href="/legacy/report.html?demo=replay" target="_blank" rel="noopener">
          Explore mission replay · No sign-in required ↗
        </a>
        <p className="dim small auth-note">
          The backend keeps your session in an HttpOnly cookie. This page never stores your password or session token.
        </p>
      </form>
    </div>
  );
}
