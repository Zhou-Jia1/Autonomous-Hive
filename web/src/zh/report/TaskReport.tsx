import { useRef, useState } from 'react';
import { ReportContent } from './Content';
import { currentReports, downloadName, preferredReport, reportMarkdown, reportTitle } from './model';
import type { ReportTask } from './model';
import reportCss from '../../report/report.css?inline';
import '../../report/report.css';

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
  completed:'已完成', queued:'排队中', running:'执行中', blocked:'需要关注', paused:'已暂停',
  failed:'失败', cancelled:'已取消', waiting_children:'等待子任务', waiting_dependencies:'等待依赖', sleeping:'等待中',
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
    const html = `<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer"><title>${escapeHtml(title)}</title><style>${reportCss}</style></head><body class="report-export">${copy.outerHTML}</body></html>`;
    download(html,'text/html;charset=utf-8',downloadName(title,'html'));
  };

  return <section className={`task-report ${fullPage ? 'report-full' : 'report-embedded'}`} aria-label="任务报告">
    <header className="report-toolbar">
      <div><h2>任务报告</h2><p>正文阅读 · 来源追溯 · 文件导出</p></div>
      <div className="report-actions">
        {!fullPage && <a className="report-button report-primary" href={reportUrl(task.id)} target="_blank" rel="noopener">查看完整报告 ↗</a>}
        {artifact && <>
          <button className="report-button" onClick={()=>download(reportMarkdown(task,artifact),'text/markdown;charset=utf-8',downloadName(title,'md'))}>下载 Markdown</button>
          <button className="report-button" onClick={exportHtml}>下载网页版</button>
          {fullPage && <button className="report-button" onClick={()=>{ setRaw(false); setTimeout(()=>window.print(),0); }}>打印 / 保存 PDF</button>}
        </>}
      </div>
    </header>
    {reports.length>1 && <label className="report-version">报告版本
      <select value={artifact?.id ?? ''} onChange={e=>setSelected(e.target.value)}>
        {reports.map(a=><option key={a.id} value={a.id}>{a.id===task.verified_artifact ? '最终报告' : a.status==='verified' ? '已验证成果' : '待验证草稿'} · {a.created_at ? new Date(a.created_at).toLocaleString('zh-CN') : a.id}</option>)}
      </select>
    </label>}
    {!artifact ? <div className="report-empty" role="status"><h3>尚无可阅读的报告</h3>
      <p>当前任务状态：{TASK_STATUS[task.status] ?? task.status}。报告会在工蜂提交结构化成果后显示。</p>
      <p>工作文件与中间回执仍可在任务详情中查看。</p></div> : <>
      {artifact.status !== 'verified' && <p className="report-draft" role="status">这是待验证草稿，尚未通过独立验证；请勿将它视为最终交付。</p>}
      <div className="report-view-tabs" role="tablist" aria-label="报告显示方式">
        <button role="tab" aria-selected={!raw} onClick={()=>setRaw(false)}>阅读报告</button>
        <button role="tab" aria-selected={raw} onClick={()=>setRaw(true)}>原始数据</button>
      </div>
      <article className="report-paper" ref={article} aria-label="报告正文" hidden={raw}>
        <div className="report-kicker">HIVE · 任务交付</div>
        <h1>{title}</h1>
        <div className="report-meta"><span className={artifact.status==='verified' ? 'report-verified' : 'report-pending'}>{artifact.status==='verified' ? '已验证成果' : '待验证草稿'}</span>
          <span>任务：{task.title}</span><span>{artifact.created_at ? new Date(artifact.created_at).toLocaleString('zh-CN') : ''}</span></div>
        {artifact.summary && <div className="report-summary"><h2>成果摘要</h2><p>{artifact.summary}</p></div>}
        <div className="report-content"><ReportContent output={artifact.output} schema={artifact.schema} artifactId={artifact.id}/></div>
        <footer className="report-provenance"><p>任务 ID：<code>{task.id}</code></p><p>成果 ID：<code>{artifact.id}</code></p>
          {!!artifact.evidence?.length && <details><summary>关联证据（{artifact.evidence.length} 项）</summary><ul>{artifact.evidence.map((id,i)=><li key={i}><code>{id}</code></li>)}</ul></details>}
        </footer>
      </article>
      {raw && <div className="report-raw"><button className="report-button" onClick={()=>download(JSON.stringify(artifact.output,null,2),'application/json;charset=utf-8',downloadName(title,'json'))}>下载原始 JSON</button><pre>{JSON.stringify(artifact.output,null,2)}</pre></div>}
    </>}
  </section>;
}
