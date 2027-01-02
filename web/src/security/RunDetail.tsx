import { useEffect, useState } from "react";
import { Play, RotateCcw, Square, Workflow } from "lucide-react";
import { api } from "../zh/api";
import { TaskTree } from "../assistant/TaskTree";
import { id, request } from "./api";
import { Data, Empty, Notice, Panel, Status } from "./components";
import { activeRun, checkLabel, items, stamp, statusLabel, text } from "./model";
import type { Row } from "./model";

function taskRows(task: Row): Row[] { return [task, ...items(task.children).flatMap(child => taskRows(child))]; }
export function RunDetail({ run, busy, action, failure }: { run: Row; busy: boolean; action: (run: Row, verb: string) => void; failure: (fault: unknown) => void }) {
  const [detail, setDetail] = useState<Row | null>(null), [tasks, setTasks] = useState<Row[]>([]), [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController(); setDetail(null); setTasks([]); setError("");
    const load = async () => {
      try {
        const response = await request(`/runs/${id(run.id)}`, { signal: controller.signal });
        if (controller.signal.aborted) return;
        const data = response.run || response; setDetail(response);
        if (items(response.tasks).length) setTasks(items(response.tasks));
        else if (data.task_id) {
          const task = await api(`/tasks/${id(data.task_id)}`, { signal: controller.signal });
          if (!controller.signal.aborted) setTasks(taskRows(task));
        }
      } catch (fault) { if (!controller.signal.aborted) { setError((fault as Error).message); failure(fault); } }
    };
    void load(); return () => controller.abort();
  }, [run.id, run.version, run.updated_at, failure]);
  const record = detail?.run || detail || run;
  return <div className="sc-run-detail"><div className="sc-run-title"><Workflow size={20} /><div><h3>{record.goal || record.title || "安全测试运行"}</h3><small>{run.id} · {stamp(record.created_at)}</small></div><Status value={record.status} /></div><div className="sc-actions sc-run-actions">{activeRun(record) && record.status !== "cancel_requested" && <button disabled={busy} onClick={() => action(record, "stop")}><Square size={13} />停止运行</button>}{["blocked", "paused", "interrupted", "cancelled", "failed", "stopped"].includes(record.status) && <button disabled={busy} onClick={() => action(record, "resume")}><Play size={13} />恢复运行</button>}<button disabled={busy || activeRun(record)} onClick={() => action(record, "retest")}><RotateCcw size={13} />创建复测运行</button></div>{error && <Notice error>{error}</Notice>}{(record.error || record.blocked_reason) && <Notice error>{text(record.error || record.blocked_reason)}</Notice>}<div className="sc-run-facts"><span>方式 <strong>{statusLabel(record.execution || record.mode)}</strong></span><span>代际 <strong>{text(record.generation)}</strong></span><span>检查 <strong>{(record.checks || record.check_ids || record.allowed_checks || []).map(checkLabel).join("、") || "由运行契约限定"}</strong></span></div><Panel title="任务与工蜂协作" extra={<span className="sc-muted">实际父子任务 · 点击查看详情</span>}>
    {tasks.length ? <div className="sc-shared-tree"><TaskTree tasks={tasks} failure={failure} /></div> : <Empty title={detail ? "暂无可读取的工蜂任务" : "正在读取任务记录"}>{record.task_id ? `已绑定任务 ${record.task_id}。任务详情尚未返回时，不能推断执行完成。` : "任务由真实运行时创建后呈现。"}</Empty>}
  </Panel><details className="sc-json-details"><summary>完整运行与执行回执</summary><Data row={detail || run} /></details></div>;
}
