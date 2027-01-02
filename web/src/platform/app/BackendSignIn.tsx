import { Building2, LogIn, LogOut, RefreshCw } from "lucide-react";
import { Button, Tag, Toasts } from "../ui/kit.tsx";
import { useSession } from "./session.tsx";

export function BackendSignIn() {
  const { backend, error, signInAccount, initializeCompany, signOut, refresh, selectTransport } = useSession();
  const canInitialize = backend?.can_bootstrap && !backend.initialized && backend.user.role === "admin";
  return (
    <main style={{ minHeight: "100%", display: "grid", placeItems: "center", padding: 16, background: "var(--bg)" }}>
      <section className="card" style={{ width: "min(460px, 100%)", minWidth: 0 }} aria-labelledby="account-heading">
        <div className="bd col gap-3" style={{ padding: "clamp(18px, 5vw, 30px)" }}>
          <div className="row between wrap">
            <h1 id="account-heading">衡远协同平台</h1>
            <Tag tone="live">真实账号</Tag>
          </div>
          {error && <div role="alert" className="callout err">{error.message}</div>}
          {!backend ? (
            <form className="col gap-3" onSubmit={(event) => {
              event.preventDefault();
              const values = new FormData(event.currentTarget);
              void signInAccount(String(values.get("email")).trim(), String(values.get("password")));
            }}>
              <p className="muted">使用蜂巢账号登录，系统会读取你在当前组织的有效任职。</p>
              <label className="field"><span className="label">邮箱</span>
                <input className="input" style={{ height: 40 }} name="email" autoComplete="username" type="email" required />
              </label>
              <label className="field"><span className="label">密码</span>
                <input className="input" style={{ height: 40 }} name="password" autoComplete="current-password" type="password" required />
              </label>
              <Button kind="primary" type="submit" size="lg" icon={<LogIn size={16} />}>登录协同平台</Button>
            </form>
          ) : (
            <>
              <div className="col" style={{ overflowWrap: "anywhere" }}>
                <b>{backend.user.name}</b><span className="small muted">{backend.user.email}</span>
              </div>
              {canInitialize ? (
                <form className="col gap-3" onSubmit={(event) => {
                  event.preventDefault();
                  const values = new FormData(event.currentTarget);
                  void initializeCompany(String(values.get("company_name")).trim());
                }}>
                  <h2>首次设置组织</h2>
                  <p>提交后将创建公司、平台管理部和管理岗位，并为当前账号分配首个任职。请核对公司全称后再提交。</p>
                  <label className="field"><span className="label">公司全称</span>
                    <input className="input" style={{ height: 40 }} name="company_name" autoComplete="organization" maxLength={200} required />
                  </label>
                  <Button type="submit" kind="primary" size="lg" icon={<Building2 size={16} />}>创建公司并进入平台</Button>
                </form>
              ) : backend.contexts.length === 0 ? (
                <p role="status">{backend.initialized
                  ? "当前账号尚无有效任职，请联系组织管理员分配部门与岗位。"
                  : "当前组织尚未初始化，请联系组织管理员完成首次设置。"}</p>
              ) : null}
            </>
          )}
          <div className="row wrap">
            <Button icon={<RefreshCw size={14} />} onClick={() => void refresh()}>重新检查会话</Button>
            {backend && <Button icon={<LogOut size={14} />} onClick={() => void signOut()}>退出账号</Button>}
          </div>
          <p className="small muted">部分业务接口仍在建设中。未上线的功能会显示提示，真实模式不会使用演示身份或离线权限。</p>
          <Button kind="ghost" onClick={() => selectTransport("contract")}>切换到演示模式</Button>
          {backend && <span className="small muted">切换模式会保留蜂巢登录会话，共用设备请先退出账号。</span>}
        </div>
      </section>
      <Toasts />
    </main>
  );
}
