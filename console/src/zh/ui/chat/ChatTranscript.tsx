import { Fragment, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { isWorking, type ChatMessage } from '../../api/conversation';
import { useUi } from '../../state/stores';
import { Icon } from '../../../ui/Icon';
import type { Conversation } from './useConversation';

const states: Record<string, string> = {
  running: '正在处理', pending: '待领取', queued: '排队中', streaming: '正在回复', waiting_task: '蜂群协作中',
  waiting_tools: '正在调用工具', waiting_children: '等待工蜂交付', completed: '已完成', failed: '未完成',
  cancelled: '已取消', paused: '已暂停', blocked: '需要处理', interrupted: '回复中断', stopped: '已停止',
};
const names: Record<string, string> = {
  'assistant.delegate': '委托蜂群', 'web.search': '搜索网页', 'web.read': '阅读网页', 'files.write': '写入文件',
  'files.read': '读取文件', 'knowledge.search': '检索知识库', 'image.ocr': '识别图片', 'files.list': '查看文件',
};
const stamp = (value: string) => new Date(value).toLocaleTimeString('zh-CN', {hour: '2-digit', minute: '2-digit'});

/** Render plain text and a small safe Markdown subset. No HTML injection, images or automatic URL fetches. */
function Inline({text}: {text: string}) {
  const parts = text.split(/(\*\*[^*\n]{1,500}\*\*|`[^`\n]{1,500}`|\[[^\]\n]{1,180}\]\(https?:\/\/[^)\s]{1,2000}\))/g);
  return parts.map((part, i) => {
    if (i % 2 === 0) return part;
    if (part.startsWith('**')) return <strong key={i}>{part.slice(2, -2)}</strong>;
    if (part.startsWith('`')) return <code key={i}>{part.slice(1, -1)}</code>;
    const pivot = part.indexOf('](');
    return <a key={i} href={part.slice(pivot + 2, -1)} rel="noopener noreferrer" target="_blank">{part.slice(1, pivot)}</a>;
  });
}

function Reply({text}: {text: string}) {
  return <div className="hc-body">{text.split('```').map((part, index) =>
    index % 2 ? <pre key={index}><code>{part.replace(/^[\w+-]*\n/, '')}</code></pre> :
    <Fragment key={index}>{part.split('\n').map((line, i) => {
      const heading = /^#{1,5}\s+/.test(line);
      return <Fragment key={i}>{i > 0 && '\n'}{heading
        ? <strong><Inline text={line.replace(/^#{1,5}\s+/, '')} /></strong>
        : <Inline text={line.replace(/^[-*]\s+/, '• ')} />}</Fragment>;
    })}</Fragment>,
  )}</div>;
}

function SwarmProgress({message, sessionId}: {message: ChatMessage; sessionId?: string}) {
  const s = message.swarm;
  if (!s) return null;
  const state = states[s.status] ?? '等待更新';
  return <details className="hc-progress" onToggle={e => {
    if (e.currentTarget.open) e.currentTarget.scrollIntoView({block: 'nearest'});
  }}>
    <summary><Icon name="layers" size={14} />蜂群协作
      <span>{s.total ? `${s.done}/${s.total} 项已完成` : state}</span>
      <Icon name="chevronDown" size={13} />
    </summary>
    {s.workers.map(w => <div key={w.id} className="hc-worker">
      <i className={w.review ? 'review' : ''} />
      <span>{w.title}</span>
      <small>{states[w.status] ?? '等待更新'}</small>
    </div>)}
    <a href={'/assistant/?session=' + encodeURIComponent(sessionId || '')} target="_blank" rel="noopener noreferrer">
      查看执行记录 ↗
    </a>
  </details>;
}

function Message({message: m, chat, remember}: {
  message: ChatMessage; chat: Conversation; remember: (text: string) => void;
}) {
  const toast = useUi(s => s.toast);
  const working = isWorking(m);
  const user = m.role === 'user';
  const canUse = m.content && m.status !== 'restricted' && !working;
  const action = m.tools?.find(t => t.status === 'running');
  const stop = () => void chat.control(m.turn_id, 'stop');
  const [stopping, setStopping] = useState(false);
  return <article className={'hc-message ' + (user ? 'mine' : 'answer')} aria-label={user ? '我' : '蜂巢回复'}>
    {!user && <div className="hc-byline">
      <Icon name="memory" size={15} /><b>蜂巢</b><time dateTime={m.created_at}>{stamp(m.created_at)}</time>
      {working && <span className="hc-working">{action ? names[action.name] || action.name : states[m.status]}<i /></span>}
      {working && <button className="hc-stop" disabled={chat.busy}
        onClick={() => m.swarm && !stopping ? setStopping(true) : stop()}>
        <Icon name="stop" size={13} />{stopping ? '确认停止蜂群' : '停止'}
      </button>}
      {working && stopping && <button onClick={() => setStopping(false)}>取消</button>}
    </div>}
    {!!m.attachment_count && <small><Icon name="clip" size={12} /> {m.attachment_count} 个附件</small>}
    {m.content && (user ? <div className="hc-body">{m.content}</div> : <Reply text={m.content} />)}
    {m.memory_action && <small className="hc-learned"><Icon name="memory" size={12} />
      {m.memory_action === 'sensitive' ? '敏感内容未加入偏好' : m.memory_action === 'known' ? '已有这条偏好' : '已记住偏好'}
    </small>}
    {m.tools?.some(t => !m.swarm || t.name !== 'assistant.delegate') && <div className="hc-steps">
      {[...new Set(m.tools.filter(t => !m.swarm || t.name !== 'assistant.delegate').map(t => names[t.name] || t.name))].map(name => <span key={name}>{name}</span>)}
    </div>}
    <SwarmProgress message={m} sessionId={chat.selected?.id} />
    {(m.error || (!working && !m.content && !user)) && <div className="hc-errorline">
      {m.error || '暂未收到可显示的回复。'}
      {!m.swarm && ['failed', 'interrupted', 'stopped'].includes(m.status) &&
        <button disabled={chat.busy} onClick={() => void chat.control(m.turn_id, 'resume')}>继续回复</button>}
    </div>}
    {canUse && <div className="hc-tools">
      <button title="复制消息" onClick={() => void navigator.clipboard.writeText(m.content)
        .then(() => toast('消息已复制')).catch(() => toast('请手动选择文字复制', 'warn'))}><Icon name="copy" size={13} />复制</button>
      {user && !m.memory_action && <button onClick={() => remember(m.content)}><Icon name="memory" size={13} />记为偏好</button>}
    </div>}
  </article>;
}

export function ChatTranscript({chat, remember, fill, children}: {
  chat: Conversation; remember: (text: string) => void; fill: (text: string) => void;
  children: ReactNode;
}) {
  const log = useRef<HTMLDivElement>(null);
  const sticky = useRef(true);
  const paging = useRef<{first: number; height: number} | null>(null);
  const [jump, setJump] = useState(false);
  const first = chat.messages[0]?.sequence;
  const end = chat.messages.at(-1);
  useLayoutEffect(() => {
    const el = log.current;
    if (!el) return;
    if (paging.current && first < paging.current.first) {
      el.scrollTop += el.scrollHeight - paging.current.height;
      paging.current = null;
    } else if (paging.current && chat.busy) {
      // Streamed text can change the tail while the older page is in transit.
      paging.current.height = el.scrollHeight;
    } else if (sticky.current || chat.pending) el.scrollTop = el.scrollHeight;
    if (!chat.busy) paging.current = null;
  }, [first, end?.id, end?.content, end?.status, chat.busy, chat.pending, chat.messages.length]);
  return <>
    <div className="hc-scroll" ref={log} role="log" aria-label="蜂巢消息" aria-live="polite" aria-relevant="additions"
      onScroll={e => {
        const el = e.currentTarget;
        sticky.current = el.scrollHeight - el.scrollTop - el.clientHeight < 50;
        setJump(!sticky.current);
      }}>
      {!!chat.thread?.next_before && <button className="hc-older" disabled={chat.busy}
        onClick={() => { if (log.current) paging.current = { first, height: log.current.scrollHeight }; void chat.older(); }}>查看更早的消息</button>}
      {!chat.messages.length && !chat.pending && <div className="hc-empty">
        {chat.selected && !chat.thread ? '正在读取对话…' : <>
          <strong>今天想一起做什么？</strong>
          <p>直接提问，复杂工作可以交给蜂群并行处理。</p>
          <div className="hc-examples">
            <button onClick={() => fill('请帮我查一下')}>查资料</button>
            <button onClick={() => fill('请比较以下方案，列出优缺点和依据。')}>比较方案</button>
            <button onClick={() => fill('记住：以后请先给结论，再列出依据。')}>记住习惯</button>
          </div>
        </>}
      </div>}
      {chat.messages.map(m => <Message key={m.id} message={m} chat={chat} remember={remember} />)}
      {chat.pending && <div className="hc-pending">正在发送…</div>}
    </div>
    <div className="hc-bottom">
      {children}
      {jump ? <button className="hc-jump" onClick={() => {
        sticky.current = true;
        if (log.current) log.current.scrollTop = log.current.scrollHeight;
        setJump(false);
      }}>回到最新 <Icon name="chevronDown" size={13} /></button>
        : <span>{chat.reconnecting ? '自动恢复中' : chat.jobs.length ? `${chat.jobs.length} 项处理中，可继续发消息` : 'Enter 发送 · Shift + Enter 换行'}</span>}
    </div>
  </>;
}
