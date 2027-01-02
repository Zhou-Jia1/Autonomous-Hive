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
            让目标
            <br />
            持续向前。
          </h1>
          <p>探索未知，复用经验。让每次工作都成为下一次进步的起点。</p>
          <div className="login-orbit">
            <Hexagon size={110} strokeWidth={0.7} />
            <span>目标</span>
            <span>能力</span>
            <span>证据</span>
          </div>
        </div>
        <small>个人边界 · 团队协作 · 持续演化</small>
      </div>
      <div className="login-panel">
        <form onSubmit={submit}>
          <h2>{register ? "建立你的工作空间" : "回到工作空间"}</h2>
          <p className="muted">
            {register
              ? "创建团队，或使用邀请加入已有团队。"
              : "登录后继续你的任务与长期目标。"}
          </p>
          {register && (
            <label>
              姓名
              <input name="name" required autoComplete="name" />
            </label>
          )}
          <label>
            邮箱
            <input name="email" type="email" required autoComplete="email" />
          </label>
          <label>
            密码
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
                团队名称
                <input name="team_name" defaultValue="我的团队" />
              </label>
              <label>
                邀请令牌 <small>加入已有团队时填写</small>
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
            {busy ? "连接中…" : register ? "创建账户" : "登录"}
            <ArrowUpRight size={16} />
          </button>
          <button
            className="text-button"
            type="button"
            onClick={() => setRegister(!register)}
          >
            {register ? "使用已有账户登录" : "创建账户或加入团队"}
          </button>
        </form>
      </div>
    </div>
  );
}
