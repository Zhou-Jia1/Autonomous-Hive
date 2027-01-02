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
        if (!res.ok) throw new Error(res.status===401 ? '登录已失效，请先返回工作空间登录，再刷新报告。' : res.status===404 || res.status===403 ? '该任务不存在，或当前账户无权阅读此报告。' : `读取报告失败（HTTP ${res.status}）`);
        return res.json() as Promise<ReportTask>;
      }).then(t=>{ if (!abort.signal.aborted) { setTask(t); document.title=`${t.title} · 任务报告`; } })
      .catch(e=>{ if (!abort.signal.aborted) setError(e instanceof Error ? e.message : '无法读取报告。'); });
    return ()=>abort.abort();
  },[taskId,reload]);
  return <main className="report-app">
    <nav className="report-navigation" aria-label="报告导航"><a href="/console/">← 返回蜂巢</a>
      <a href="report.html">全部报告</a>
      {task?.mode === 'colony' && <a href={replayUrl(task.id)}>任务复盘</a>}
      {taskId && <a href={`/legacy/?task=${encodeURIComponent(taskId)}`}>任务详情 ↗</a>}
      <button className="report-button" onClick={()=>setReload(n=>n+1)}>刷新报告</button></nav>
    {error ? <div className="report-empty" role="alert"><h1>报告暂时无法打开</h1><p>{error}</p></div>
      : task ? <TaskReport key={task.id} task={task} fullPage/>
      : <p className="report-empty" role="status">正在读取报告…</p>}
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
      if (!response.ok) throw new Error(response.status===401 ? '请先返回工作空间登录，再刷新报告中心。' : `无法读取报告列表（HTTP ${response.status}）`);
      return response.json() as Promise<CompletedTask[]>;
    }).then(data=>{ if (!abort.signal.aborted) setTasks(data.filter(t=>!t.parent_id && t.status==='completed').sort((a,b)=>(b.updated_at ?? '').localeCompare(a.updated_at ?? ''))); })
      .catch(e=>{ if (!abort.signal.aborted) setError(e instanceof Error ? e.message : '读取报告列表失败。'); });
    return ()=>abort.abort();
  },[]);
  const filtered = tasks?.filter(t=>`${t.title} ${t.last_summary ?? ''}`.toLowerCase().includes(query.toLowerCase()));
  return <main className="report-app report-library"><nav className="report-navigation"><a href="/console/">← 返回蜂巢</a><a href="/legacy/">任务管理</a>
    <a href="report.html?demo=replay">查看复盘示例</a></nav>
    <header><p className="report-kicker">HIVE · 交付归档</p><h1>报告中心</h1><p>集中阅读已完成任务的报告，查看参考来源，并导出交付文件。</p></header>
    <label className="report-search">搜索报告<input type="search" placeholder="输入任务标题或摘要" value={query} onChange={e=>setQuery(e.target.value)}/></label>
    {error ? <p className="report-empty" role="alert">{error}</p> : !filtered ? <p role="status">正在读取报告列表…</p> : <>
      <p className="report-library-count">共 {filtered.length} 份已完成任务报告</p>
      {filtered.map(task=><article className="report-library-card" key={task.id}><div><h2><a href={`report.html?task=${encodeURIComponent(task.id)}`}>{task.title}</a></h2>
        <p>{task.last_summary}</p><small>{task.updated_at ? new Date(task.updated_at).toLocaleString('zh-CN') : ''}</small></div>
        <div className="report-actions">
          {task.mode === 'colony' && <a className="report-button" href={replayUrl(task.id)}>任务复盘</a>}
          <a className="report-button report-primary" href={`report.html?task=${encodeURIComponent(task.id)}`}>查看报告 →</a>
        </div></article>)}
      {!filtered.length && <p className="report-empty">{query ? '没有匹配的报告。' : '尚无已完成任务。任务完成后将在此归档。'}</p>}
    </>}
  </main>;
}

function ReportPage() {
  const params = new URLSearchParams(location.search);
  const taskId = params.get('task');
  if (params.get('replay') || params.get('demo') === 'replay') {
    return <Suspense fallback={<p className="report-empty" role="status">正在打开复盘…</p>}>
      <ReplayRoute params={params}/>
    </Suspense>;
  }
  return taskId ? <ReportReader taskId={taskId}/> : <ReportLibrary/>;
}

document.body.classList.add('report-page');
createRoot(document.getElementById('root')!).render(<StrictMode><ReportPage/></StrictMode>);
