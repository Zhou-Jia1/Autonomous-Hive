import { lazy, StrictMode, useEffect, useState } from "react";
import { DeferredSection } from "../zh/components/DeferredSection";
import { createRoot } from "react-dom/client";
import { Building2, LogIn, ServerCog, ShieldCheck } from "lucide-react";
import "./styles.css";
import { useApi } from "./api/hooks.ts";
import { BackendSignIn } from "./app/BackendSignIn.tsx";
import { SessionProvider, useSession } from "./app/session.tsx";
import { Avatar, Button, ErrorState, Skeleton, Tag, Toasts } from "./ui/kit.tsx";

const Shell = lazy(async () => ({ default: (await import("./app/Shell.tsx")).Shell }));

interface Persona { id: string; name: string; title: string; tenant: string; color: string }

const SCENARIOS: Array<{ id: string; why: string }> = [
  { id: "u-rep", why: "销售代表：只看本人客户/商机，报价→合同→订单" },
  { id: "u-se", why: "销售经理：团队数据、折扣审批，11 月代理销售总监" },
  { id: "u-cfo", why: "财务总监：集团+商贸兼岗，付款/薪资审批，已委托总账会计" },
  { id: "u-ap", why: "应付会计：三单匹配、付款申请（不能执行付款）" },
  { id: "u-cashier", why: "出纳：执行付款、银行对账" },
  { id: "u-wms", why: "仓库主管：发货、收货、领料、调拨盘点" },
  { id: "u-qc", why: "检验员：来料/完工检验与让步" },
  { id: "u-plan", why: "计划员：MRP、工单下达" },
  { id: "u-w1", why: "车间主任：开工、报工、排班" },
  { id: "u-hrbp", why: "人事专员：招聘入职、调动离职（不能看薪资）" },
  { id: "u-payroll", why: "薪酬专员：薪资核算与社保" },
  { id: "u-pm", why: "项目经理：项目/甘特/工时；同时借调计划部" },
  { id: "u-svc", why: "售后经理：服务工单、结算、知识库" },
  { id: "u-op1", why: "操作工：移动打卡、请假、报工" },
  { id: "u-admin", why: "平台管理员：低代码、测试平台、集成、监控" },
  { id: "u-sec", why: "安全管理员：角色、委托、策略、审计" },
  { id: "u-aud", why: "审计：全域只读、个人信息脱敏" },
  { id: "u-sz", why: "苏州厂长：分公司 + 跨公司兼任生产副总监" },
  { id: "u-ceo", why: "总经理：经营总览、大额审批" },
  { id: "u-qm", why: "其他租户管理员：验证租户隔离" },
];

function SignIn() {
  const { signIn, selectTransport } = useSession();
  const people = useApi<Persona[]>("/session/personas");
  return (
    <main style={{ minHeight: "100%", display: "grid", placeItems: "center", padding: 20, background: "radial-gradient(circle at 10% 0, rgba(54,81,212,.12), transparent 40%), var(--bg)" }}>
      <section className="card" style={{ width: "min(1040px, 100%)" }}>
        <div className="bd" style={{ padding: 28 }}>
          <div className="row between wrap">
            <div className="row gap-3"><span className="avatar lg" style={{ background: "linear-gradient(135deg,#5b74ff,#22b5a6)", borderRadius: 12 }}>衡</span><div><h1>衡远协同平台</h1><p className="muted">统一身份 · 组织隔离 · 跨系统业务 · AI 知识/对话/测试</p></div></div>
            <div className="row wrap"><Tag tone="sim" plain>契约模拟环境</Tag><Button kind="primary" icon={<LogIn size={15} />} onClick={() => selectTransport("backend")}>使用真实账号</Button></div>
          </div>
          <div className="callout sim mt-4"><ServerCog size={16} /><div className="grow"><b>演示身份登录</b>　以下岗位和业务数据只保存在当前浏览器。要处理真实业务，请选择「使用真实账号」。</div></div>
          <h3 className="mt-4">选择要体验的岗位身份</h3>
          {people.error ? <ErrorState error={people.error} onRetry={people.reload} /> : !people.data ? <Skeleton rows={6} /> : (
            <div className="grid g-auto mt-3">
              {SCENARIOS.map((s) => {
                const p = people.data!.find((x) => x.id === s.id);
                if (!p) return null;
                return (
                  <button key={p.id} className="card hoverable" style={{ textAlign: "left", padding: 12, cursor: "pointer", display: "flex", gap: 10, alignItems: "flex-start" }} onClick={() => void signIn(p.id)}>
                    <Avatar name={p.name} color={p.color} />
                    <span className="col" style={{ gap: 2 }}><b>{p.name} <span className="muted small">{p.title}</span></b><span className="small muted">{s.why}</span>{p.tenant !== "t-hy" && <Tag tone="warning">其他租户</Tag>}</span>
                  </button>
                );
              })}
            </div>
          )}
          <div className="row wrap mt-4 small muted" style={{ gap: 16 }}><span className="row"><ShieldCheck size={14} />每个请求都在服务端（契约模拟）重新校验权限与数据范围</span><span className="row"><Building2 size={14} />4 家公司 · 30 个部门 · 40 个岗位 · 兼岗/借调/代理</span><span className="row"><LogIn size={14} />切换身份会清除上一身份的本地离线数据</span></div>
        </div>
      </section>
      <Toasts />
    </main>
  );
}

function Root() {
  const { me, loading, error, signOut, transport } = useSession();
  if (loading && !me) return <div className="page"><Skeleton rows={10} /></div>;
  if (!me) {
    if (transport === "backend") return <BackendSignIn />;
    if (error) return <div className="page"><ErrorState error={error} onRetry={() => location.reload()} /><div className="row" style={{ justifyContent: "center" }}><Button onClick={() => void signOut()}>重新选择身份</Button></div></div>;
    return <SignIn />;
  }
  return <DeferredSection name="协同工作台">
    <Shell key={[transport, me.user.id, me.context.assignment_id ?? me.context.position_id].join(":")} />
  </DeferredSection>;
}

function assistantCompatibilityRoute() {
  return location.hash.split("?")[0].replace(/\/$/, "") === "#/m/ai-chat/chat";
}

// Resolve this one legacy entry before the platform's demonstration sign-in surface.
function PlatformEntry() {
  const [redirecting, setRedirecting] = useState(assistantCompatibilityRoute);
  useEffect(() => {
    const redirect = () => {
      if (!assistantCompatibilityRoute()) return;
      setRedirecting(true);
      const target = new URL("/assistant/", location.origin);
      const session = new URLSearchParams(location.hash.split("?")[1] || "").get("session") || new URLSearchParams(location.search).get("session");
      if (session) target.searchParams.set("session", session);
      location.replace(target.href);
    };
    redirect(); window.addEventListener("hashchange", redirect);
    return () => window.removeEventListener("hashchange", redirect);
  }, []);
  if (redirecting) return <main className="page" role="status">正在打开数字助理工作台…</main>;
  return <SessionProvider><Root /></SessionProvider>;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <PlatformEntry />
  </StrictMode>,
);
