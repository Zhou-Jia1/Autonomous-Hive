import { useEffect, useRef, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { mergePage } from './model';
import type { Lang, Page } from './model';
import { ReplayShell } from './ReplayShell';
import { Evaluation } from './Evaluation';

function errorText(status: number, zh: boolean) {
  if (status === 401) return zh ? '请登录蜂巢后重新打开任务复盘。' : 'Sign in to Hive and reopen the replay.';
  if (status === 403 || status === 404) return zh ? '找不到任务，或当前账户没有查看权限。' : 'Mission not found or unavailable to this account.';
  if (status === 409) return zh ? '任务版本或访问身份已变化，请刷新复盘。' : 'The mission or account changed. Refresh the replay.';
  if (status === 200) return zh ? '复盘数据与当前版本不兼容，请刷新。' : 'Replay format mismatch. Refresh the page.';
  return zh ? '读取失败，请检查服务连接后重试。' : 'Could not read the replay. Check the connection and retry.';
}

export function MissionReplay({ taskId, initial, language = 'zh' }: {
  taskId: string; initial?: number; language?: Lang;
}) {
  const [lang,setLang] = useState<Lang>(language);
  const [page,setPage] = useState<Page>();
  const [error,setError] = useState<number>();
  const [pending,setPending] = useState(true);
  const request = useRef<AbortController | null>(null);
  const zh = lang === 'zh';
  const encoded = encodeURIComponent(taskId);
  async function read(part?: Page) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    if (!part) setPage(undefined);
    setPending(true); setError(undefined);
    const params = new URLSearchParams({ limit: '60' });
    if (part && part.next_after !== null) {
      params.set('after',String(part.next_after)); params.set('through',String(part.through)); params.set('snapshot',part.snapshot);
    }
    let status = 0;
    try {
      const res = await fetch('/api/tasks/' + encoded + '/replay?' + params, {
        signal: controller.signal, credentials: 'same-origin', cache: 'no-store',
      });
      status = res.status;
      if (!res.ok) throw new Error('http');
      const next = mergePage(await res.json(), taskId, part);
      if (!controller.signal.aborted) setPage(next);
    } catch {
      if (controller.signal.aborted) return;
      // Never leave an earlier account's frames visible on access loss or contract drift.
      setPage(undefined); setError(status);
    } finally {
      if (!controller.signal.aborted) setPending(false);
    }
  }

  useEffect(() => {
    void read();
    const discard = () => { request.current?.abort(); setPage(undefined); };
    const restore = (e: PageTransitionEvent) => { if (e.persisted) void read(); };
    window.addEventListener('pagehide',discard);
    window.addEventListener('pageshow',restore);
    return () => {
      request.current?.abort();
      window.removeEventListener('pagehide',discard);
      window.removeEventListener('pageshow',restore);
    };
  },[taskId]);

  return <ReplayShell data={page} lang={lang} setLang={setLang} sample={false}
    partial={!!page?.next_after} initial={initial}
    actions={<>
      <a href="/console/">{zh ? '返回大屏' : 'Console'}</a>
      <a href={'/legacy/?task='+encoded}>{zh ? '任务详情' : 'Task'}</a>
      {page?.task.status === 'completed' && <a href={'report.html?task='+encoded}>{zh ? '查看报告' : 'Report'}</a>}
      <button disabled={pending} onClick={() => void read()}><RefreshCw/>{zh ? '刷新复盘' : 'Refresh'}</button>
    </>}>
    {pending && !page && <div className="hr-empty" role="status">{zh ? '正在读取黑板记录…' : 'Reading the blackboard…'}</div>}
    {error !== undefined && <div role="alert" className="hr-empty">{errorText(error,zh)} <button onClick={() => void read()}>{zh ? '重试' : 'Retry'}</button></div>}
    {page && <>
      <Evaluation key={page.snapshot} id={page.task.id} zh={zh} version={page.snapshot}/>
      {(page.skipped > 0 || page.earlier > 0 || page.next_after !== null) &&
        <div className="hr-notice" role="status">
          {!!page.earlier && <span>{zh ? '已排除旧目标或旧规则的记录' : 'Prior goal or policy excluded'} · {page.earlier}</span>}
          {!!page.skipped && <span>{zh ? '未通过来源核对，已跳过' : 'Unverifiable records omitted'} · {page.skipped}</span>}
          {page.next_after !== null && <button disabled={pending} onClick={() => void read(page)}>
            {pending ? zh ? '读取中…' : 'Loading…' : zh ? '加载后续步骤' : 'Load more steps'}
          </button>}
        </div>}
      {!page.frames.length && <div className="hr-empty">
        {page.task.mode !== 'colony'
          ? zh ? '该任务没有使用蜂群模式，请在任务详情中查看运行记录。' : 'This task did not use colony mode. See its task details.'
          : zh ? '当前版本暂无可核对的工蜂记录。' : 'No verifiable contributions for this version yet.'}
        <a href="report.html?demo=replay">{zh ? '查看演练示例' : 'Try an example'}</a>
      </div>}
    </>}
  </ReplayShell>;
}
