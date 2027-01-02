import { useEffect, useRef, useState } from 'react';
import type { MemoryOverview, Preference } from '../../api/conversation';
import { Icon } from '../../../ui/Icon';
import { failure, type Conversation } from './useConversation';

export function MemoryPanel({chat, initial}: {chat: Conversation; initial: string}) {
  const id = chat.selected?.assistant_id || chat.directory?.assistant_id;
  const [data, setData] = useState<MemoryOverview>({items: [], suggestions: []});
  const [content, setContent] = useState(initial);
  const [edit, setEdit] = useState<Preference>();
  const [remove, setRemove] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(!!id);
  const editField = useRef<HTMLTextAreaElement>(null);
  const loadRevision = useRef(0);
  const attempt = useRef({value: '', key: crypto.randomUUID()});
  useEffect(() => {
    if (!id) return;
    const revision = ++loadRevision.current;
    setLoading(true);
    chat.api.memories().then(m => { if (revision === loadRevision.current) setData(m); })
      .catch(e => { if (revision === loadRevision.current) setError(failure(e)); })
      .finally(() => { if (revision === loadRevision.current) setLoading(false); });
    return () => { loadRevision.current++; };
  }, [id, chat.api]);

  async function loadMore() {
    if (data.next_offset == null || busy || loading) return;
    const revision = ++loadRevision.current;
    setBusy(true); setError('');
    try {
      const next = await chat.api.memories(data.next_offset);
      if (revision === loadRevision.current) setData(current => {
        const all = new Map(current.items.map(m => [m.id, m]));
        for (const item of next.items) all.set(item.id, item);
        return { ...next, items: [...all.values()] };
      });
    } catch (e) { if (revision === loadRevision.current) setError(failure(e)); }
    finally { setBusy(false); }
  }

  async function save(value: string, method: 'create' | 'edit' | 'forget', memory?: Preference) {
    const text = value.trim();
    if (busy || (method !== 'forget' && !text)) return;
    setBusy(true);
    setError('');
    try {
      if (method === 'forget' && memory) await chat.api.forget(memory);
      else if (method === 'edit' && memory) await chat.api.edit(memory, text);
      else {
        const assistant = id || (await chat.ensureSession()).assistant_id;
        if (attempt.current.value !== text) attempt.current = {value: text, key: crypto.randomUUID()};
        await chat.api.remember(assistant, text, attempt.current.key);
        attempt.current = {value: '', key: crypto.randomUUID()};
      }
      setContent(''); setRemove(''); setEdit(undefined);
      const revision = ++loadRevision.current;
      setLoading(false);
      const next = await chat.api.memories();
      if (revision === loadRevision.current) setData(next);
      if (chat.selected) await chat.refresh(chat.selected.id);
    } catch (e) { setError(failure(e)); }
    finally { setBusy(false); }
  }
  const disabled = loading || busy || chat.busy;
  return <section className="hc-scroll hc-preferences" aria-label="长期记忆与工作习惯">
    <h3>我的工作习惯</h3>
    <p>仅当前账号可用，新对话也会沿用。也可以直接说“记住，先给结论”。</p>
    <div className="hc-editor">
      <textarea ref={editField} value={content} disabled={busy} rows={2} maxLength={32000}
        placeholder="添加一条偏好，避免填写密码或密钥" aria-label="记忆内容" onChange={e => setContent(e.target.value)} />
      <div>
        {edit && <button disabled={disabled} onClick={() => {setEdit(undefined); setContent('');}}>取消</button>}
        <button className="hc-apply" disabled={disabled || !content.trim() || (!id && !!chat.setup)}
          onClick={() => void save(content, edit ? 'edit' : 'create', edit)}>
          {edit ? '保存修改' : '记住'}</button>
      </div>
    </div>
    {error && <p className="hc-alert" role="alert">{error}</p>}
    {loading ? <p>正在读取偏好…</p> : data.items.map(m =>
      <div key={m.id} className="hc-memo">
        <span>{m.content}</span>
        {remove === m.id ? <>
          <button disabled={disabled} onClick={() => setRemove('')}>取消</button>
          <button className="hc-danger" disabled={disabled} onClick={() => void save('', 'forget', m)}>确认忘记</button>
        </> : <>
          <button disabled={disabled} onClick={() => {setEdit(m); setContent(m.content); editField.current?.focus();}}>编辑</button>
          <button disabled={disabled} onClick={() => setRemove(m.id)}>忘记</button>
        </>}
      </div>)}
    {data.next_offset != null && <button className="hc-apply" disabled={disabled} onClick={() => void loadMore()}>更多记忆</button>}
    {data.suggestions.length > 0 && <h3>重复出现的偏好</h3>}
    {data.suggestions.map(m => <div className="hc-memo" key={m.content}>
      <span>{m.content}<small> 最近提到 {m.count} 次</small></span>
      <button disabled={disabled} onClick={() => void save(m.content, 'create')}>采纳</button>
    </div>)}
    {data.learning && <div className="hc-learning">
      <Icon name="layers" size={15} />
      <span>观察到 {data.learning.observed} 种工作方法，{data.learning.verified} 种有验证记录，已采用 {data.learning.adopted} 种。</span>
    </div>}
  </section>;
}
