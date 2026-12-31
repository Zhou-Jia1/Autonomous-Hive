import { useRef, useState } from 'react';
import { ReportContent } from './Content';
import { currentReports, downloadName, preferredReport, reportMarkdown, reportTitle } from './model';
import type { ReportTask } from './model';
import reportCss from './report.css?inline';
import './report.css';

export function reportUrl(taskId?: string): string {
  const base = location.pathname.startsWith('/legacy') ? '/legacy/' : '/';
  return `${base}report.html${taskId ? `?task=${encodeURIComponent(taskId)}` : ''}`;
}

function download(text: string, type: string, name: string) {
  const url = URL.createObjectURL(new Blob([text],{type}));
  const link = document.createElement('a');
  link.href = url; link.download = name; link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

function escapeHtml(text: string) {
  return text.replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]!));
}

const TASK_STATUS: Record<string,string> = {
  completed:'Completed', queued:'Queued', running:'Running', blocked:'Attention', paused:'Paused',
  failed:'Failed', cancelled:'Cancelled', waiting_children:'Waiting for subtasks', waiting_dependencies:'Waiting for dependencies', sleeping:'Waiting',
};

export function TaskReport({ task, fullPage=false }: { task: ReportTask; fullPage?: boolean }) {
  const [selected,setSelected] = useState<string | null>(null);
  const [raw,setRaw] = useState(false);
  const article = useRef<HTMLElement>(null);
  const reports = currentReports(task);
  const artifact = reports.find(a=>a.id===selected) ?? preferredReport(task);
  const title = artifact ? reportTitle(task,artifact) : task.title;

  const exportHtml = () => {
    if (!article.current) return;
    const copy = article.current.cloneNode(true) as HTMLElement;
    copy.removeAttribute('hidden');
    const html = `<!doctype html><html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer"><title>${escapeHtml(title)}</title><style>${reportCss}</style></head><body class="report-export">${copy.outerHTML}</body></html>`;
    download(html,'text/html;charset=utf-8',downloadName(title,'html'));
  };

  return <section className={`task-report ${fullPage ? 'report-full' : 'report-embedded'}`} aria-label="Task report">
    <header className="report-toolbar">
      <div><h2>Task report</h2><p>Read, check sources and export</p></div>
      <div className="report-actions">
        {!fullPage && <a className="report-button report-primary" href={reportUrl(task.id)} target="_blank" rel="noopener">Full report ↗</a>}
        {artifact && <>
          <button className="report-button" onClick={()=>download(reportMarkdown(task,artifact),'text/markdown;charset=utf-8',downloadName(title,'md'))}>Download Markdown</button>
          <button className="report-button" onClick={exportHtml}>Download HTML</button>
          {fullPage && <button className="report-button" onClick={()=>{ setRaw(false); setTimeout(()=>window.print(),0); }}>Print / Save PDF</button>}
        </>}
      </div>
    </header>
    {reports.length>1 && <label className="report-version">Report version
      <select value={artifact?.id ?? ''} onChange={e=>setSelected(e.target.value)}>
        {reports.map(a=><option key={a.id} value={a.id}>{a.id===task.verified_artifact ? 'Final report' : a.status==='verified' ? 'Verified result' : 'Unverified draft'} · {a.created_at ? new Date(a.created_at).toLocaleString('en-US') : a.id}</option>)}
      </select>
    </label>}
    {!artifact ? <div className="report-empty" role="status"><h3>No report yet</h3>
      <p>Task status: {TASK_STATUS[task.status] ?? task.status}. The report appears when a worker submits a structured result.</p>
      <p>Working files and intermediate receipts remain available in task details.</p></div> : <>
      {artifact.status !== 'verified' && <p className="report-draft" role="status">This draft is awaiting independent verification. It may change before delivery.</p>}
      <div className="report-view-tabs" role="tablist" aria-label="Report view">
        <button role="tab" aria-selected={!raw} onClick={()=>setRaw(false)}>Read report</button>
        <button role="tab" aria-selected={raw} onClick={()=>setRaw(true)}>Raw data</button>
      </div>
      <article className="report-paper" ref={article} aria-label="Report body" hidden={raw}>
        <div className="report-kicker">HIVE · DELIVERABLE</div>
        <h1>{title}</h1>
        <div className="report-meta"><span className={artifact.status==='verified' ? 'report-verified' : 'report-pending'}>{artifact.status==='verified' ? 'Verified result' : 'Unverified draft'}</span>
          <span>Task: {task.title}</span><span>{artifact.created_at ? new Date(artifact.created_at).toLocaleString('en-US') : ''}</span></div>
        {artifact.summary && <div className="report-summary"><h2>Result summary</h2><p>{artifact.summary}</p></div>}
        <div className="report-content"><ReportContent output={artifact.output} schema={artifact.schema} artifactId={artifact.id}/></div>
        <footer className="report-provenance"><p>Task ID: <code>{task.id}</code></p><p>Artifact ID: <code>{artifact.id}</code></p>
          {!!artifact.evidence?.length && <details><summary>Evidence ({artifact.evidence.length})</summary><ul>{artifact.evidence.map((id,i)=><li key={i}><code>{id}</code></li>)}</ul></details>}
        </footer>
      </article>
      {raw && <div className="report-raw"><button className="report-button" onClick={()=>download(JSON.stringify(artifact.output,null,2),'application/json;charset=utf-8',downloadName(title,'json'))}>Download raw JSON</button><pre>{JSON.stringify(artifact.output,null,2)}</pre></div>}
    </>}
  </section>;
}
