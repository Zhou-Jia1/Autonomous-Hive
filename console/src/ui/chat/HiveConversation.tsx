import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { MODE_LABELS, type ChatMode } from '../../api/conversation';
import { useUi } from '../../state/stores';
import { Icon, type IconName } from '../Icon';
import { ChatTranscript } from './ChatTranscript';
import { MemoryPanel } from './MemoryPanel';
import { useConversation, type Conversation } from './useConversation';
import '../../styles/hive-chat.css';

type View = 'chat' | 'history' | 'memory' | 'options';
const demo = import.meta.env.MODE === 'offline';
const hint: Record<ChatMode, string> = {
  auto: 'Reply here or involve the swarm.', direct: 'Chat only, without tools or delegation.', swarm: 'Run a task with tools and independent review.',
};

function Tool({name, label, onClick, on, disabled, children}: {
  name: IconName; label: string; onClick: () => void; on?: boolean; disabled?: boolean; children?: ReactNode;
}) {
  return <button type="button" className="hc-icon" title={label} aria-label={label} aria-pressed={on}
    disabled={disabled} onClick={onClick}><Icon name={name} size={16} />{children}</button>;
}

function History({chat, back}: {chat: Conversation; back: () => void}) {
  const list = chat.directory;
  return <div className="hc-scroll hc-history">
    {!list?.sessions.length && <p>Send a message to start a conversation.</p>}
    {list?.sessions.map(s => <button className="hc-session" key={s.id} aria-current={s.id === chat.selected?.id}
      disabled={chat.busy} onClick={() => {chat.choose(s); back();}}>
      <Icon name="talk" size={16} />
      <span>{s.title}</span>
      <time>{new Date(s.updated_at).toLocaleString('en-US', {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'})}</time>
    </button>)}
    {list?.next_offset != null && <button className="hc-older" disabled={chat.loading}
      onClick={() => void chat.load(list.next_offset!)}>Earlier conversations</button>}
  </div>;
}

function Options({chat, back}: {chat: Conversation; back: () => void}) {
  const open = useUi(s => s.open);
  return <div className="hc-scroll hc-options">
    <h3>How should Hive work?</h3>
    {(Object.keys(MODE_LABELS) as ChatMode[]).map(mode => <button key={mode}
      aria-pressed={chat.draft.mode === mode} disabled={chat.busy}
      onClick={() => {chat.change({mode}); back();}}>
      <b>{MODE_LABELS[mode]}</b><span>{hint[mode]}</span>
      {mode === chat.draft.mode && <Icon name="check" size={16} />}
    </button>)}
    {demo ? <p>Scripted example only. No network, model, files or billing. Reload to clear your demo chats and preferences.</p> : <>
    <h3>Next message only</h3>
    <div className="hc-bindings hc-limits">
      <label>Token limit<input inputMode="numeric" disabled={chat.busy} placeholder="Optional" maxLength={9}
        value={chat.draft.tokenLimit} onChange={e => chat.change({tokenLimit:e.target.value.trim()})}/></label>
      <label>Spend limit<input inputMode="decimal" disabled={chat.busy} placeholder="Optional" maxLength={28}
        value={chat.draft.costLimit} onChange={e => chat.change({costLimit:e.target.value.trim()})}/></label>
      <label>Currency<input disabled={chat.busy} maxLength={3} value={chat.draft.currency}
        onChange={e => chat.change({currency:e.target.value.toUpperCase()})}/></label>
    </div>
    <p>One budget covers the reply, workers and reviews. Spend uses configured rates. Missing or incompatible prices stop dispatch.</p>
    <div className="hc-bindings">
      <label>Model<select disabled={!!chat.selected || chat.busy} value={chat.providerId} onChange={e => chat.setProvider(e.target.value)}>
        {!chat.connection && <option value={chat.providerId}>Unavailable</option>}
        {chat.directory?.routing_available && <option value="@policy">Routing policy · my models</option>}
        {chat.directory?.providers.map(p => <option key={p.id} value={p.id}>{p.name} · {p.model}</option>)}
      </select></label>
      <label>Grant<select disabled={!!chat.selected || chat.busy} value={chat.grantId} onChange={e => chat.setGrant(e.target.value)}>
        {!chat.permission && <option value={chat.grantId}>Unavailable</option>}
        {chat.directory?.grants.map(g => <option key={g.id} value={g.id}>{g.name}</option>)}
      </select></label>
    </div>
    <p>{chat.providerId === '@policy' ? 'Hive can choose among your enabled models for each call. Chat context may go to different providers.' :
        'Pinned model. Hive will not switch providers.'} {chat.selected && 'Start a new chat to change the model or grant.'}
      <button onClick={() => open('setup')}>Settings</button>
    </p>
    </>}
  </div>;
}

function Comb({running}: {running: boolean}) {
  return <svg className={'hc-comb' + (running ? ' working' : '')} width="27" height="27" viewBox="0 0 32 32" aria-hidden="true">
    <path d="M16 1.6 28.6 8.8V23.2L16 30.4 3.4 23.2V8.8Z" fill="none" stroke="currentColor" strokeWidth="1.45"/>
    {[[16,10.4],[11.2,18.9],[20.8,18.9]].map(([x,y]) =>
      <path key={x} transform={`translate(${x} ${y})`} d="M0-4.6 4-2.3V2.3L0 4.6-4 2.3V-2.3Z" fill="currentColor" />)}
  </svg>;
}

export function HiveConversation({base, hidden}: {base: string; hidden: boolean}) {
  const [expanded, setExpanded] = useState(false);
  const [view, setView] = useState<View>('chat');
  const [memory, setMemory] = useState('');
  const [unread, setUnread] = useState(false);
  const overlay = useUi(s => s.overlay);
  const mobileTab = useUi(s => s.mobileTab);
  const inspect = useUi(s => s.selected);
  const open = useUi(s => s.open);
  const chat = useConversation(base, expanded && !hidden, overlay === 'setup');
  const field = useRef<HTMLTextAreaElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const area = useRef<HTMLDivElement>(null);
  const working = chat.jobs.length > 0;
  const hadWork = useRef(false);
  const focus = () => requestAnimationFrame(() => field.current?.focus({preventScroll: true}));
  const show = (page: View = 'chat', text = '') => {
    setExpanded(true); setView(page); setMemory(text); setUnread(false);
    if (page === 'history') void chat.load();
    if (page === 'chat') focus();
  };
  const fold = () => { setExpanded(false); setView('chat'); field.current?.blur(); };
  const submit = () => {
    if (chat.busy || !chat.draft.text.trim()) return;
    show();
    void chat.send();
  };
  useEffect(() => {
    if (hadWork.current && !working && !expanded) setUnread(true);
    hadWork.current = working;
  }, [expanded, working]);
  useLayoutEffect(() => {
    if (!field.current) return;
    field.current.style.height = 'auto';
    field.current.style.height = Math.min(94, field.current.scrollHeight) + 'px';
  }, [chat.draft.text, expanded, view, hidden]);
  useEffect(() => {
    if (!expanded || overlay) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.isComposing || e.keyCode === 229) return;
      e.stopPropagation();
      if (view === 'chat') fold();
      else show();
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [expanded, view, overlay]);

  const title = {chat: 'Hive Chat', history: 'History', memory: 'Memory', options: 'Chat settings'}[view];
  const isBusy = chat.busy || chat.loading;
  const canSend = chat.draft.text.trim() && chat.directory && !chat.setup && !isBusy;
  const inactive = hidden || !!mobileTab || (!!inspect && window.innerWidth <= 900);
  const activePage = expanded && view !== 'chat';
  const unavailable = chat.setup || chat.error;

  return <div className="hc-zone" hidden={inactive}>
    <div className={'hc-window' + (expanded ? ' expanded' : '')} ref={area}
      role="region" aria-label="Hive Chat">
      {expanded && <>
        <header className="hc-header">
          {view !== 'chat' && <Tool name="talk" label="Back to chat" onClick={() => show()} />}
          <b>{title}{demo && ' · Demo'}</b>
          <span className="hc-subtitle" title={chat.selected?.title}>
            {chat.reconnecting ? 'Reconnecting…' : chat.selected?.title || chat.connection?.model}
          </span>
          <Tool name="history" label="History" on={view === 'history'} onClick={() => show(view === 'history' ? 'chat' : 'history')} />
          <Tool name="memory" label="Memory" on={view === 'memory'} onClick={() => show(view === 'memory' ? 'chat' : 'memory')} />
          <Tool name="plus" label="New chat" disabled={isBusy} onClick={() => {chat.choose(); show();}} />
          <Tool name="minus" label="Minimize" onClick={fold} />
        </header>
        {view === 'chat' && <ChatTranscript key={chat.selected?.id || 'empty'} chat={chat}
          remember={text => show('memory', text)} fill={text => {chat.change({text}); focus();}}>
          <button title={hint[chat.draft.mode]} onClick={() => show('options')} aria-label="Choose mode">
            <Icon name="sliders" size={13} />{MODE_LABELS[chat.draft.mode]}
            {chat.draft.tokenLimit && ' · ' + chat.draft.tokenLimit + ' tokens'}
            {chat.draft.costLimit && ' · ' + chat.draft.costLimit + ' ' + chat.draft.currency}
            <Icon name="chevronDown" size={12} />
          </button>
        </ChatTranscript>}
        {view === 'memory' && <MemoryPanel chat={chat} initial={memory} />}
        {view === 'history' && <History chat={chat} back={() => show()} />}
        {view === 'options' && <Options chat={chat} back={() => show()} />}
        {unavailable && <div className="hc-warning" role="alert"><Icon name="alert" size={14} /><span>{unavailable}</span>
          {chat.setup ? <button onClick={() => open('setup')}>Settings</button>
            : <button disabled={chat.busy} onClick={() => void chat.retry()}>Refresh</button>}
        </div>}
        {activePage && <button className="hc-back" onClick={() => show()}>Back to chat</button>}
      </>}
      {!activePage && <>
        {expanded && chat.draft.files.length > 0 && <div className="hc-files">
          {chat.draft.files.map(({file}, i) => <button key={i} title={'Remove ' + file.name} disabled={chat.busy}
            onClick={() => chat.change({files: chat.draft.files.filter((_, k) => k !== i)})}>
            <span>{file.name}</span><Icon name="close" size={12} />
          </button>)}
        </div>}
        <div className="hc-compose">
          <button type="button" aria-expanded={expanded} title={expanded ? 'Minimize' : 'Open Hive Chat'}
            aria-label={expanded ? 'Minimize Hive Chat' : 'Open Hive Chat'} className="hc-mark" onClick={() => expanded ? fold() : show()}>
            <Comb running={working || !!chat.pending} />{!expanded && <span>{unread ? 'New reply' : working ? 'Working' : 'Hive'}</span>}
            {unread && <i />}
          </button>
          <textarea rows={1} value={chat.draft.text} ref={field} maxLength={30000}
            aria-label="Message Hive" placeholder={unread ? 'Read the latest reply' : working ? 'Follow up…' : 'Ask Hive or give the swarm a job…'}
            onFocus={() => {if (!expanded) show();}} readOnly={chat.busy}
            onChange={e => chat.change({text: e.target.value})}
            onKeyDown={e => {
              if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return;
              e.preventDefault();
              if (!e.repeat) submit();
            }} />
          <input hidden type="file" multiple ref={input} onChange={e => {
            const files = Array.from(e.target.files || []).map(file => ({file}));
            e.target.value = '';
            if (!files.length) return;
            if (files.length + chat.draft.files.length > 20) chat.setError('Attach up to 20 files per message.');
            else chat.change({files: [...chat.draft.files, ...files]});
            show();
          }} />
          {!demo && <Tool name="clip" label="Attach files" disabled={chat.busy} onClick={() => {show(); input.current?.click();}} />}
          <button className="hc-send" title="Send message" aria-label="Send message" disabled={!canSend} onClick={submit}>
            <Icon name="arrowUp" size={19} />
          </button>
        </div>
      </>}
    </div>
  </div>;
}
