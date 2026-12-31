import { useState } from "react";
import type { FormEvent } from "react";
import { ArrowUpRight, Hexagon } from "lucide-react";
import { post } from "../api";
import type { Entity } from "../api";

export function Login({ onLogin }: { onLogin: (user: Entity) => void }) {
  const [register, setRegister] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    const body = Object.fromEntries(new FormData(event.currentTarget));
    if (!body.invite_token) delete body.invite_token;
    try {
      onLogin(await post(`/auth/${register ? "register" : "login"}`, body));
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="login">
      <div className="login-story">
        <div className="brand">
          <Hexagon /> HIVE
        </div>
        <div>
          <span className="eyebrow">AUTONOMOUS WORKSPACE</span>
          <h1>
            Give your goals
            <br />
             momentum.
          </h1>
          <p>Work together, review the evidence and carry lessons into the next task.</p>
          <div className="login-orbit">
            <Hexagon size={110} strokeWidth={0.7} />
            <span>Objective</span>
            <span>Tools</span>
            <span>Evidence</span>
          </div>
        </div>
        <small>Private workspaces · Shared goals · Continuous learning</small>
      </div>
      <div className="login-panel">
        <form onSubmit={submit}>
          <h2>{register ? "Set up your workspace" : "Welcome back"}</h2>
          <p className="muted">
            {register
              ? "Create a team or join one with an invitation."
              : "Sign in to pick up your tasks and standing goals."}
          </p>
          {register && (
            <label>
              Name
              <input name="name" required autoComplete="name" />
            </label>
          )}
          <label>
            Email
            <input name="email" type="email" required autoComplete="email" />
          </label>
          <label>
            Password
            <input
              name="password"
              type="password"
              minLength={10}
              maxLength={200}
              required
              autoComplete={register ? "new-password" : "current-password"}
            />
          </label>
          {register && (
            <>
              <label>
                Team name
                <input name="team_name" defaultValue="My team" />
              </label>
              <label>
                Invite token <small>To join an existing team</small>
                <input name="invite_token" />
              </label>
            </>
          )}
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          <button className="primary" disabled={busy}>
            {busy ? "Connecting…" : register ? "Create account" : "Sign in"}
            <ArrowUpRight size={16} />
          </button>
          <button
            className="text-button"
            type="button"
            onClick={() => setRegister(!register)}
          >
            {register ? "Sign in to an existing account" : "Create an account or join a team"}
          </button>
        </form>
      </div>
    </div>
  );
}
