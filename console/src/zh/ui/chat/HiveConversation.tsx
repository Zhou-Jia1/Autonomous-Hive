import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { MODE_LABELS, type ChatMode } from '../../api/conversation';
import { useUi } from '../../state/stores';
import { Icon, type IconName } from '../../../ui/Icon';
import { ChatTranscript } from './ChatTranscript';
import { MemoryPanel } from './MemoryPanel';
import { useConversation, type Conversation } from './useConversation';
import '../../styles/hive-chat.css';

type View = 'chat' | 'history' | 'memory' | 'options';
const hint: Record<ChatMode, string> = {
  auto: '简单问题直接答，复杂工作交给蜂群', direct: '只在当前对话中处理，不委托后台', swarm: '交给蜂群分解、协作与复核',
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
    {!list?.sessions.length && <p>还没有对话。发出第一条消息后，可以在这里接着聊。</p>}
    {list?.sessions.map(s => <button className="hc-session" key={s.id} aria-current={s.id === chat.selected?.id}
      disabled={chat.busy} onClick={() => {chat.choose(s); back();}}>
      <Icon name="talk" size={16} />
      <span>{s.title}</span>
      <time>{new Date(s.updated_at).toLocaleString('zh-CN', {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'})}</time>
    </button>)}
    {list?.next_offset != null && <button className="hc-older" disabled={chat.loading}
      onClick={() => void chat.load(list.next_offset!)}>更早的对话</button>}
  </div>;
}

function Options({chat, back}: {chat: Conversation; back: () => void}) {
  const open = useUi(s => s.open);
  return <div className="hc-scroll hc-options">
    <h3>协作方式</h3>
    {(Object.keys(MODE_LABELS) as ChatMode[]).map(mode => <button key={mode}
      aria-pressed={chat.draft.mode === mode} disabled={chat.busy}
      onClick={() => {chat.change({mode}); back();}}>
      <b>{MODE_LABELS[mode]}</b><span>{hint[mode]}</span>
      {mode === chat.draft.mode && <Icon name="check" size={16} />}
    </button>)}
    <div className="hc-bindings">
      <label>模型<select disabled={!!chat.selected || chat.busy} value={chat.providerId} onChange={e => chat.setProvider(e.target.value)}>
        {!chat.connection && <option value={chat.providerId}>不可用</option>}
        {chat.directory?.providers.map(p => <option key={p.id} value={p.id}>{p.name} · {p.model}</option>)}
      </select></label>
      <label>授权<select disabled={!!chat.selected || chat.busy} value={chat.grantId} onChange={e => chat.setGrant(e.target.value)}>
        {!chat.permission && <option value={chat.grantId}>不可用</option>}
        {chat.directory?.grants.map(g => <option key={g.id} value={g.id}>{g.name}</option>)}
      </select></label>
    </div>
    <p>{chat.selected ? '模型和授权随对话保存。新对话可以重新选择。' : '使用已配置的模型和工作权限。'}
      <button onClick={() => open('setup')}>系统设置</button>
    </p>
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

  const title = {chat: '蜂巢对话', history: '历史对话', memory: '长期记忆', options: '对话设置'}[view];
  const isBusy = chat.busy || chat.loading;
  const canSend = chat.draft.text.trim() && chat.directory && !chat.setup && !isBusy;
  const inactive = hidden || !!mobileTab || (!!inspect && window.innerWidth <= 900);
  const activePage = expanded && view !== 'chat';
  const unavailable = chat.setup || chat.error;

  return <div className="hc-zone" hidden={inactive}>
    <div className={'hc-window' + (expanded ? ' expanded' : '')} ref={area}
      role="region" aria-label="蜂巢实时对话">
      {expanded && <>
        <header className="hc-header">
          {view !== 'chat' && <Tool name="talk" label="返回对话" onClick={() => show()} />}
          <b>{title}</b>
          <span className="hc-subtitle" title={chat.selected?.title}>
            {chat.reconnecting ? '正在重新连接…' : chat.selected?.title || chat.connection?.model}
          </span>
          <Tool name="history" label="历史对话" on={view === 'history'} onClick={() => show(view === 'history' ? 'chat' : 'history')} />
          <Tool name="memory" label="长期记忆" on={view === 'memory'} onClick={() => show(view === 'memory' ? 'chat' : 'memory')} />
          <Tool name="plus" label="新对话" disabled={isBusy} onClick={() => {chat.choose(); show();}} />
          {chat.selected && <a className="hc-icon hc-full" href={'/assistant/?session=' + encodeURIComponent(chat.selected.id)}
            title="在完整工作空间打开" aria-label="在完整工作空间打开" target="_blank" rel="noopener noreferrer"><Icon name="expand" size={15} /></a>}
          <Tool name="minus" label="收起对话" onClick={fold} />
        </header>
        {view === 'chat' && <ChatTranscript key={chat.selected?.id || 'empty'} chat={chat}
          remember={text => show('memory', text)} fill={text => {chat.change({text}); focus();}}>
          <button title={hint[chat.draft.mode]} onClick={() => show('options')} aria-label="选择协作方式">
            <Icon name="sliders" size={13} />{MODE_LABELS[chat.draft.mode]}<Icon name="chevronDown" size={12} />
          </button>
        </ChatTranscript>}
        {view === 'memory' && <MemoryPanel chat={chat} initial={memory} />}
        {view === 'history' && <History chat={chat} back={() => show()} />}
        {view === 'options' && <Options chat={chat} back={() => show()} />}
        {unavailable && <div className="hc-warning" role="alert"><Icon name="alert" size={14} /><span>{unavailable}</span>
          {chat.setup ? <button onClick={() => open('setup')}>系统设置</button>
            : <button disabled={chat.busy} onClick={() => void chat.retry()}>刷新</button>}
        </div>}
        {activePage && <button className="hc-back" onClick={() => show()}>回到对话</button>}
      </>}
      {!activePage && <>
        {expanded && chat.draft.files.length > 0 && <div className="hc-files">
          {chat.draft.files.map(({file}, i) => <button key={i} title={'移除 ' + file.name} disabled={chat.busy}
            onClick={() => chat.change({files: chat.draft.files.filter((_, k) => k !== i)})}>
            <span>{file.name}</span><Icon name="close" size={12} />
          </button>)}
        </div>}
        <div className="hc-compose">
          <button type="button" aria-expanded={expanded} title={expanded ? '收起对话' : '展开蜂巢对话'}
            aria-label={expanded ? '收起蜂巢对话' : '展开蜂巢对话'} className="hc-mark" onClick={() => expanded ? fold() : show()}>
            <Comb running={working || !!chat.pending} />{!expanded && <span>{unread ? '新回复' : working ? '工作中' : '蜂巢'}</span>}
            {unread && <i />}
          </button>
          <textarea rows={1} value={chat.draft.text} ref={field} maxLength={100000}
            aria-label="给蜂巢发消息" placeholder={unread ? '查看蜂巢的新回复' : working ? '继续追问或补充要求…' : '问蜂巢，或交给蜂群一起做…'}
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
            if (files.length + chat.draft.files.length > 100) chat.setError('每条消息最多附带 100 个文件。');
            else chat.change({files: [...chat.draft.files, ...files]});
            show();
          }} />
          <Tool name="clip" label="添加附件" disabled={chat.busy} onClick={() => {show(); input.current?.click();}} />
          <button className="hc-send" title="发送消息" aria-label="发送消息" disabled={!canSend} onClick={submit}>
            <Icon name="arrowUp" size={19} />
          </button>
        </div>
      </>}
    </div>
  </div>;
}
