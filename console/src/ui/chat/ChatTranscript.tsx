import { Fragment, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { isWorking, type ChatMessage } from '../../api/conversation';
import { useUi } from '../../state/stores';
import { Icon } from '../Icon';
import type { Conversation } from './useConversation';

const states: Record<string, string> = {
  running: 'Working', pending: 'Available', queued: 'Queued', streaming: 'Replying', waiting_task: 'Swarm working',
  waiting_tools: 'Using tools', waiting_children: 'Waiting for workers', completed: 'Complete', failed: 'Failed',
  cancelled: 'Cancelled', paused: 'Paused', blocked: 'Needs attention', interrupted: 'Interrupted', stopped: 'Stopped',
};
const names: Record<string, string> = {
  'assistant.delegate': 'Delegate', 'web.search': 'Web search', 'web.read': 'Read page', 'files.write': 'Write file',
  'files.read': 'Read file', 'knowledge.search': 'Search knowledge', 'image.ocr': 'Read image', 'files.list': 'List files',
};
const stamp = (value: string) => new Date(value).toLocaleTimeString('en-US', {hour: '2-digit', minute: '2-digit'});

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

function SwarmProgress({message}: {message: ChatMessage}) {
  const s = message.swarm;
  if (!s) return null;
  const state = states[s.status] ?? 'Pending';
  return <details className="hc-progress" onToggle={e => {
    if (e.currentTarget.open) e.currentTarget.scrollIntoView({block: 'nearest'});
  }}>
    <summary><Icon name="layers" size={14} />Swarm
      <span>{s.total ? `${s.done}/${s.total} complete` : state}</span>
      <Icon name="chevronDown" size={13} />
    </summary>
    {s.workers.map(w => <div key={w.id} className="hc-worker">
      <i className={w.review ? 'review' : ''} />
      <span>{w.title}</span>
      <small>{states[w.status] ?? 'Pending'}</small>
    </div>)}
    {import.meta.env.MODE !== 'offline' && <a href={'/legacy/?task=' + encodeURIComponent(s.id)} target="_blank" rel="noopener noreferrer">
      Open task ↗
    </a>}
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
  return <article className={'hc-message ' + (user ? 'mine' : 'answer')} aria-label={user ? 'You' : 'Hive reply'}>
    {!user && <div className="hc-byline">
      <Icon name="memory" size={15} /><b>Hive</b><time dateTime={m.created_at}>{stamp(m.created_at)}</time>
      {working && <span className="hc-working">{action ? names[action.name] || action.name : states[m.status]}<i /></span>}
      {working && <button className="hc-stop" disabled={chat.busy}
        onClick={() => m.swarm && !stopping ? setStopping(true) : stop()}>
        <Icon name="stop" size={13} />{stopping ? 'Stop swarm?' : 'Stop'}
      </button>}
      {working && stopping && <button onClick={() => setStopping(false)}>Cancel</button>}
    </div>}
    {!!m.attachment_count && <small><Icon name="clip" size={12} /> {m.attachment_count} attachments</small>}
    {m.content && (user ? <div className="hc-body">{m.content}</div> : <Reply text={m.content} />)}
    {m.memory_action && <small className="hc-learned"><Icon name="memory" size={12} />
      {m.memory_action === 'sensitive' ? 'Preference withheld' : m.memory_action === 'known' ? 'Already saved' : 'Saved to memory'}
    </small>}
    {m.tools?.some(t => !m.swarm || t.name !== 'assistant.delegate') && <div className="hc-steps">
      {[...new Set(m.tools.filter(t => !m.swarm || t.name !== 'assistant.delegate').map(t => names[t.name] || t.name))].map(name => <span key={name}>{name}</span>)}
    </div>}
    <SwarmProgress message={m} />
    {m.budget && (m.budget.tokens.limit !== null || m.budget.cost || m.budget.tokens.used > 0) &&
      <small className="hc-meter">
        {m.budget.tokens.used.toLocaleString()}{m.budget.tokens.limit !== null && ' / ' + m.budget.tokens.limit.toLocaleString()} tokens
        {m.budget.tokens.reserved > 0 && ' · ' + m.budget.tokens.reserved.toLocaleString() + ' held'}
        {m.budget.cost && <> · Est. {m.budget.cost.used} / {m.budget.cost.limit} {m.budget.cost.currency}
          {m.budget.cost.reserved !== '0' && ' · ' + m.budget.cost.reserved + ' held'}
          {m.budget.cost.overrun !== '0' && ' · ' + m.budget.cost.overrun + ' over'}</>}
      </small>}
    {(m.error || (!working && !m.content && !user)) && <div className="hc-errorline">
      {m.error || 'No reply is available.'}
      {m.swarm?.blocked_reason !== 'external_write' && ['interrupted', 'stopped'].includes(m.status) &&
        <button disabled={chat.busy} onClick={() => void chat.control(m.turn_id, 'resume')}>Resume</button>}
    </div>}
    {canUse && <div className="hc-tools">
      <button title="Copy message" onClick={() => void navigator.clipboard.writeText(m.content)
        .then(() => toast('Copied')).catch(() => toast('Select the text to copy it', 'warn'))}><Icon name="copy" size={13} />Copy</button>
      {user && !m.memory_action && <button onClick={() => remember(m.content)}><Icon name="memory" size={13} />Remember</button>}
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
    <div className="hc-scroll" ref={log} role="log" aria-label="Conversation" aria-live="polite" aria-relevant="additions"
      onScroll={e => {
        const el = e.currentTarget;
        sticky.current = el.scrollHeight - el.scrollTop - el.clientHeight < 50;
        setJump(!sticky.current);
      }}>
      {!!chat.thread?.next_before && <button className="hc-older" disabled={chat.busy}
        onClick={() => { if (log.current) paging.current = { first, height: log.current.scrollHeight }; void chat.older(); }}>Earlier messages</button>}
      {!chat.messages.length && !chat.pending && <div className="hc-empty">
        {chat.selected && !chat.thread ? 'Loading conversation…' : <>
          <strong>What can we do together?</strong>
          <p>Ask a question or give the swarm a job.</p>
          <div className="hc-examples">
            <button onClick={() => fill('Research ')}>Research</button>
            <button onClick={() => fill('Compare these options and explain the trade-offs: ')}>Compare</button>
            <button onClick={() => fill('Remember: lead with the conclusion, then the evidence.')}>Remember</button>
          </div>
        </>}
      </div>}
      {chat.messages.map(m => <Message key={m.id} message={m} chat={chat} remember={remember} />)}
      {chat.pending && <div className="hc-pending">Sending…</div>}
    </div>
    <div className="hc-bottom">
      {children}
      {jump ? <button className="hc-jump" onClick={() => {
        sticky.current = true;
        if (log.current) log.current.scrollTop = log.current.scrollHeight;
        setJump(false);
      }}>Latest <Icon name="chevronDown" size={13} /></button>
        : <span>{chat.reconnecting ? 'Reconnecting' : chat.jobs.length ? `${chat.jobs.length} active · keep chatting` : 'Enter sends · Shift + Enter for a new line'}</span>}
    </div>
  </>;
}
