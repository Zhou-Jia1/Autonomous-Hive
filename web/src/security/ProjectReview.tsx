import { useEffect, useState, type ReactNode } from "react";
import { Activity, ArrowUpRight, BookOpen, CircleAlert, Clock3, Layers3, ScanLine } from "lucide-react";
import { ApiRequestError } from "../zh/api";
import { checkLabel, type Row, type View } from "./model";
import { lastReviewedAt, loadReviewSummary, reviewScope, type ReviewSummary } from "./project-review-model";
import "./project-review.css";

type ReviewState = { status: "loading" } | { status: "unavailable"; message: string } | { status: "ready"; data: ReviewSummary };
type Navigate = (view: View) => void;

function ReviewLink({ projectId, view, go, children }: { projectId: string; view: View; go: Navigate; children: ReactNode }) {
  const query = new URLSearchParams({ project: projectId, view });
  return <a href={"?" + query} onClick={event => {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    go(view);
  }}>{children}<ArrowUpRight size={14} aria-hidden="true" /></a>;
}

export function ProjectReviewBoard({ project, state, go, retry }: { project: Row; state: ReviewState; go: Navigate; retry: () => void }) {
  const data = state.status === "ready" && state.data.project_id === project.id ? state.data : null;
  const eventTime = data && lastReviewedAt(data);
  const checks = Array.isArray(project.allowed_checks) ? project.allowed_checks.map(checkLabel) : [];
  const link = (view: View, label: string) => <ReviewLink projectId={project.id} view={view} go={go}>{label}</ReviewLink>;
  return <section className="spr-board" aria-labelledby="spr-title">
    <header><h2 id="spr-title"><Layers3 size={19} aria-hidden="true" />项目审阅</h2>
      {eventTime && <span><Clock3 size={14} aria-hidden="true" />最近项目活动 {eventTime}</span>}
    </header>
    {!data && <div className="spr-feedback" role={state.status === "unavailable" ? "alert" : "status"}>
      {state.status === "unavailable" ? <><CircleAlert size={17} aria-hidden="true" /><p>{state.message}</p>
        <button onClick={retry}>重新读取摘要</button></> : <p>正在读取所选项目的审阅摘要…</p>}
    </div>}
    {data && <div className="spr-steps">
      <article><h3><ScanLine size={16} aria-hidden="true" />检查范围</h3>
        <p className="spr-scope" title={reviewScope(project)}>{reviewScope(project)}</p>
        <p>{checks.length ? checks.join("、") : "未登记允许的检查"}</p>
        <footer>{link("scope", "核对项目范围")}</footer>
      </article>
      <article><h3><Activity size={16} aria-hidden="true" />检查运行</h3>
        <p className="spr-metric"><strong>{data.runs.total}</strong> 次运行</p>
        <p>已测 {data.coverage.tested} / {data.coverage.total} 项覆盖组合 · 待检查 {data.coverage.unreviewed}</p>
        {(data.coverage.failed > 0 || data.coverage.blocked > 0 || data.coverage.skipped > 0) &&
          <p className="spr-attention">失败 {data.coverage.failed} · 受阻 {data.coverage.blocked} · 跳过 {data.coverage.skipped}</p>}
        <footer>{link("runs", "查看运行")}{link("coverage", "检查覆盖")}</footer>
      </article>
      <article><h3><Layers3 size={16} aria-hidden="true" />发现与证据</h3>
        <p className="spr-metric"><strong>{data.findings.total}</strong> 项发现 · {data.evidence.total} 份证据</p>
        <p>待审阅 {data.findings.pending_review} 项 · 缺关联证据 {data.findings.without_evidence} 项</p>
        <footer>{link("findings", "审阅发现")}{link("evidence", "查看证据")}</footer>
      </article>
      <article><h3><BookOpen size={16} aria-hidden="true" />报告交付</h3>
        <p className="spr-metric"><strong>{data.reports.total}</strong> 份报告</p>
        <p>{data.reports.completed_runs_without_run_report > 0
          ? data.reports.completed_runs_without_run_report + " 次已完成运行尚无单次报告"
          : data.reports.total ? "含 " + data.reports.project_wide + " 份项目总报" : "当前项目暂无已生成的报告"}</p>
        <footer>{link("reports", data.reports.total ? "阅读项目报告" : "进入报告页")}</footer>
      </article>
    </div>}
  </section>;
}

export function ProjectReview({ project, active, go, failure }: { project: Row; active: boolean; go: Navigate; failure: (fault: unknown) => void }) {
  const [state, setState] = useState<ReviewState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const projectId = String(project.id);
  useEffect(() => {
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function refresh() {
      try {
        const data = await loadReviewSummary(projectId, abort.signal);
        if (abort.signal.aborted) return;
        setState({ status: "ready", data });
        timer = setTimeout(refresh, active ? 2500 : 7000);
      } catch (fault) {
        if (abort.signal.aborted) return;
        if (fault instanceof ApiRequestError && [401, 403, 404].includes(fault.status)) failure(fault);
        setState({ status: "unavailable", message: fault instanceof Error ? fault.message : "项目审阅摘要读取失败。" });
      }
    }
    void refresh();
    return () => { abort.abort(); clearTimeout(timer); };
  }, [projectId, active, attempt, failure]);
  return <ProjectReviewBoard project={project} state={state} go={go} retry={() => {
    setState({ status: "loading" });
    setAttempt(previous => previous + 1);
  }} />;
}
