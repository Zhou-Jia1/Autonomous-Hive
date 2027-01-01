import { lazy, StrictMode, Suspense, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { TaskReport } from './TaskReport';
import type { ReportTask } from './model';

const ReplayRoute = lazy(() => import('../replay/route'));
const replayUrl = (id: string) => 'report.html?replay=' + encodeURIComponent(id);

function ReportReader({taskId}: {taskId: string}) {
  const [task,setTask] = useState<ReportTask | null>(null);
  const [error,setError] = useState('');
  const [reload,setReload] = useState(0);
  useEffect(()=>{
    const abort = new AbortController();
    setTask(null); setError('');
    fetch(`/api/tasks/${encodeURIComponent(taskId)}`,{ credentials:'same-origin', signal:abort.signal })
      .then(async res=>{
        if (!res.ok) throw new Error(res.status===401 ? 'Your session expired. Sign in to the workspace, then refresh this report.' : res.status===404 || res.status===403 ? 'This task is unavailable or you do not have access to its report.' : `Could not load report (HTTP ${res.status})`);
        return res.json() as Promise<ReportTask>;
      }).then(t=>{ if (!abort.signal.aborted) { setTask(t); document.title=`${t.title} · Task report`; } })
      .catch(e=>{ if (!abort.signal.aborted) setError(e instanceof Error ? e.message : 'Could not load report.'); });
    return ()=>abort.abort();
  },[taskId,reload]);
  return <main className="report-app">
    <nav className="report-navigation" aria-label="Report navigation"><a href="/console/">← Back to Hive</a>
      <a href="report.html">All reports</a>
      {task && !task.parent_id && !task.execution_engine && task.chat_phase !== 'dialog' &&
        <a href={replayUrl(task.id)}>{task.mode === 'colony' ? 'Mission replay' : 'Evaluate run'}</a>}
      {taskId && <a href={`/legacy/?task=${encodeURIComponent(taskId)}`}>Task details ↗</a>}
      <button className="report-button" onClick={()=>setReload(n=>n+1)}>Refresh report</button></nav>
    {error ? <div className="report-empty" role="alert"><h1>Report unavailable</h1><p>{error}</p></div>
      : task ? <TaskReport key={task.id} task={task} fullPage/>
      : <p className="report-empty" role="status">Loading report…</p>}
  </main>;
}

interface CompletedTask extends ReportTask { parent_id?: string | null; updated_at?: string; last_summary?: string }

function ReportLibrary() {
  const [tasks,setTasks] = useState<CompletedTask[] | null>(null);
  const [error,setError] = useState('');
  const [query,setQuery] = useState('');
  useEffect(()=>{
    const abort = new AbortController();
    fetch('/api/tasks',{credentials:'same-origin',signal:abort.signal}).then(async response=>{
      if (!response.ok) throw new Error(response.status===401 ? 'Sign in to the workspace, then refresh the report center.' : `Could not load reports (HTTP ${response.status})`);
      return response.json() as Promise<CompletedTask[]>;
    }).then(data=>{ if (!abort.signal.aborted) setTasks(data.filter(t=>!t.parent_id && t.status==='completed' && t.chat_phase!=='dialog').sort((a,b)=>(b.updated_at ?? '').localeCompare(a.updated_at ?? ''))); })
      .catch(e=>{ if (!abort.signal.aborted) setError(e instanceof Error ? e.message : 'Could not load reports.'); });
    return ()=>abort.abort();
  },[]);
  const filtered = tasks?.filter(t=>`${t.title} ${t.last_summary ?? ''}`.toLowerCase().includes(query.toLowerCase()));
  return <main className="report-app report-library"><nav className="report-navigation"><a href="/console/">← Back to Hive</a><a href="/legacy/">Tasks</a>
    <a href="report.html?demo=replay">Explore a sample replay</a></nav>
    <header><p className="report-kicker">HIVE · REPORT ARCHIVE</p><h1>Reports</h1><p>Read completed reports, check sources and export deliverables.</p></header>
    <label className="report-search">Search reports<input type="search" placeholder="Search by title or summary" value={query} onChange={e=>setQuery(e.target.value)}/></label>
    {error ? <p className="report-empty" role="alert">{error}</p> : !filtered ? <p role="status">Loading reports…</p> : <>
      <p className="report-library-count">{filtered.length} completed {filtered.length === 1 ? 'report' : 'reports'}</p>
      {filtered.map(task=><article className="report-library-card" key={task.id}><div><h2><a href={`report.html?task=${encodeURIComponent(task.id)}`}>{task.title}</a></h2>
        <p>{task.last_summary}</p><small>{task.updated_at ? new Date(task.updated_at).toLocaleString('en-US') : ''}</small></div>
        <div className="report-actions">
          {!task.execution_engine && <a className="report-button" href={replayUrl(task.id)}>{task.mode === 'colony' ? 'Mission replay' : 'Evaluate run'}</a>}
          <a className="report-button report-primary" href={`report.html?task=${encodeURIComponent(task.id)}`}>Read report →</a>
        </div></article>)}
      {!filtered.length && <p className="report-empty">{query ? 'No matching reports.' : 'No completed tasks yet. Their reports will appear here.'}</p>}
    </>}
  </main>;
}

function ReportPage() {
  const params = new URLSearchParams(location.search);
  const taskId = params.get('task');
  if (params.get('replay') || params.get('demo') === 'replay') {
    return <Suspense fallback={<p className="report-empty" role="status">Opening replay…</p>}>
      <ReplayRoute params={params}/>
    </Suspense>;
  }
  return taskId ? <ReportReader taskId={taskId}/> : <ReportLibrary/>;
}

document.body.classList.add('report-page');
createRoot(document.getElementById('root')!).render(<StrictMode><ReportPage/></StrictMode>);
