import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, GitBranch, LoaderCircle, Workflow } from "lucide-react";
import { api } from "../zh/api";
import { errorText, id, timestamp } from "./api";
import type { Row } from "./api";
import { Content, Modal, Status } from "./components";

export function TaskTree({ tasks, failure }: { tasks: Row[]; failure: (fault: unknown) => void }) {
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set()), [inspect, setInspect] = useState("");
  const { roots, children } = useMemo(() => {
    const ids = new Set(tasks.map(task => task.id)), children = new Map<string, Row[]>();
    const roots: Row[] = [];
    for (const task of tasks) {
      if (task.parent_id && ids.has(task.parent_id)) children.set(task.parent_id, [...(children.get(task.parent_id) || []), task]);
      else roots.push(task);
    }
    return { roots, children };
  }, [tasks]);
  const seen = new Set<string>();
  function nodes(rows: Row[], depth = 0) {
    return rows.map(task => {
      if (seen.has(task.id)) return null; seen.add(task.id);
      const branch = children.get(task.id) || [], open = !collapsed.has(task.id);
      return <li key={task.id} role="treeitem" aria-level={depth + 1} aria-expanded={branch.length ? open : undefined} aria-selected={inspect === task.id}><div className="as-task-tree-node"><button className="as-icon as-task-toggle" aria-label={`${open ? "折叠" : "展开"}${task.title || "子任务"}`} disabled={!branch.length} onClick={() => setCollapsed(previous => { const result = new Set(previous); if (result.has(task.id)) result.delete(task.id); else result.add(task.id); return result; })}>{branch.length ? open ? <ChevronDown size={12} /> : <ChevronRight size={12} /> : <span />}</button><button className="as-task-node-main" onClick={() => setInspect(task.id)}><span className="as-worker-icon">{depth ? <GitBranch size={14} /> : <Workflow size={14} />}</span><span><strong>{task.title || task.goal || "蜂巢任务"}</strong><small>{task.worker_name || task.assigned_to || task.role || (depth ? "子任务 / 工蜂" : "根任务")}{task.parent_id ? ` · 上级 ${String(task.parent_id).slice(0, 7)}` : ""}</small><Status value={task.status} /></span></button></div>{open && branch.length > 0 && depth < 20 && <ul role="group">{nodes(branch, depth + 1)}</ul>}</li>;
    });
  }
  return <><div className="as-task-tree-caption"><GitBranch size={13} /><span>按实际父子任务组织 · 点击查看证据与回执</span></div><ul className="as-task-tree" role="tree" aria-label="工蜂协作任务树">{nodes(roots)}</ul>{inspect && <TaskInspector key={inspect} taskId={inspect} close={() => setInspect("")} select={setInspect} failure={failure} />}</>;
}

function TaskInspector({ taskId, close, select, failure }: { taskId: string; close: () => void; select: (id: string) => void; failure: (fault: unknown) => void }) {
  const [task, setTask] = useState<Row | null>(null), [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController(); let pending = false;
    const update = async () => {
      if (pending) return; pending = true;
      try { const data = await api(`/tasks/${id(taskId)}`, { signal: controller.signal }); if (!controller.signal.aborted) { setTask(data); setError(""); } }
      catch (fault) { if (!controller.signal.aborted) { setTask(null); setError((fault as Error).message); failure(fault); } }
      finally { pending = false; }
    };
    void update(); const timer = setInterval(() => { void update(); }, 5000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [taskId, failure]);
  return <Modal title={task?.title || "任务与工蜂详情"} close={close} wide><div className="as-task-inspector">{error ? <p role="alert" className="as-notice as-notice-error">{error}</p> : !task ? <div className="as-loading"><LoaderCircle size={19} className="as-spin" />读取实际任务记录…</div> : <>
    <div className="as-row"><Status value={task.status} /><small className="as-muted">{timestamp(task.updated_at || task.created_at)}</small><a href={`/legacy/index.html?task=${id(task.id)}`}>在任务工作空间打开 ↗</a></div><h3>工作目标</h3><Content text={task.goal || task.title || ""} />{(task.last_summary || task.result?.summary) && <><h3>最新工作摘要</h3><Content text={task.last_summary || task.result.summary} /></>}{task.error && <p className="as-notice as-notice-error">{errorText(task.error)}</p>}
    <dl className="as-metadata"><dt>任务编号</dt><dd>{task.id}</dd><dt>根任务</dt><dd>{task.root_id || task.id}</dd><dt>上级任务</dt><dd>{task.parent_id || "根任务"}</dd><dt>Token 用量</dt><dd>{typeof task.tokens_used === "number" ? task.tokens_used.toLocaleString("zh-CN") : "服务未返回"}</dd><dt>实际执行者</dt><dd>{task.worker_name || task.assigned_to || task.role || "由运行时分配"}</dd></dl>
    <h3>分工与子任务</h3>{(task.children || []).length ? <div className="as-inspector-children">{task.children.map((child: Row) => <button key={child.id} onClick={() => select(child.id)}><GitBranch size={14} /><span>{child.title}</span><Status value={child.status} /></button>)}</div> : <p className="as-muted">当前没有子任务。</p>}
    <h3>工具操作与正式回执</h3>{(task.operations || []).length ? task.operations.map((operation: Row) => <details className="as-inspector-operation" key={operation.id}><summary><strong>{operation.tool || operation.tool_name || operation.name || "工具操作"}</strong><Status value={operation.status} /><small>{timestamp(operation.updated_at || operation.created_at)}</small></summary><pre>{JSON.stringify(operation, null, 2)}</pre></details>) : <p className="as-muted">当前没有登记的工具操作。</p>}
    <h3>实际成果</h3>{(task.artifacts || []).length ? task.artifacts.map((artifact: Row) => <section className="as-inspector-artifact" key={artifact.id}><div className="as-row"><strong>{artifact.name || artifact.title || "任务成果"}</strong><Status value={artifact.status} /></div><Content text={artifact.output?.content || artifact.summary || (typeof artifact.output === "string" ? artifact.output : JSON.stringify(artifact.output || {}, null, 2))} />{artifact.evidence?.length > 0 && <p className="as-muted">证据：{artifact.evidence.join("、")}</p>}</section>) : <p className="as-muted">当前没有成果记录。</p>}
  </>}</div></Modal>;
}

