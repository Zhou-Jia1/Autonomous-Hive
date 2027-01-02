import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import type { Caste } from '../../protocol/schema';
import { useHub } from '../state/hub';
import { useHive, useUi } from '../state/stores';
import { CASTE_META } from './format';
import { Icon, type IconName } from '../../ui/Icon';
import { stage, toggleFullscreen } from './stageApi';
import { toggleSound } from './TopBar';
import { HiveApi } from '../api/hiveApi';
import { addFiles, MissionFiles, type UploadProgress } from '../api/missionFiles';

const fileSize = (bytes: number) => bytes>=1_000_000 ? `${(bytes/1_000_000).toFixed(1)} MB` : `${Math.max(0.1,bytes/1000).toFixed(1)} KB`;

const EXAMPLES = [
  "调查周二部署后结算服务延迟翻倍的原因",
  "汇总影响现有服务的未解决安全通告",
  "制定新搜索排序模型的上线方案",
  "比较日志存储供应商的报价并给出建议",
];

interface Item {
  id: string;
  icon: IconName;
  label: string;
  hint?: string;
  run: () => void | Promise<void>;
}

/** ⌘K-style palette: type an objective for the colony, or ">" for commands. */
export function CommandPalette() {
  const ui = useUi.getState();
  const hub = useHub();
  const info = useHive((s) => s.connection.info);
  const connected = useHive((s) => s.connection.status === 'open');
  const settings = useUi((s) => s.settings);
  const simPaused = useUi((s) => s.simPaused);
  const [q, setQ] = useState('');
  const objective = q.trim();
  const isCmd = objective.startsWith('>');
  const [idx, setIdx] = useState(0);
  const [busy, setBusy] = useState(false);
  const [files,setFiles] = useState<File[]>([]);
  const [error,setError] = useState('');
  const [progress,setProgress] = useState<UploadProgress | null>(null);
  const [dragging,setDragging] = useState(false);
  const api = useMemo(()=>new HiveApi(info?.api ?? ''),[info?.api]);
  const submission = useRef<MissionFiles | null>(null);
  const busyRef = useRef(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLUListElement>(null);

  useEffect(() => inputRef.current?.focus(), []);

  const close = () => { if (!busyRef.current) ui.open(null); };

  useEffect(()=>{
    if (!busy) return;
    const guard = (event: KeyboardEvent) => {
      if (event.key==='Escape' || ((event.ctrlKey || event.metaKey) && event.key.toLowerCase()==='k')) {
        event.preventDefault(); event.stopImmediatePropagation();
      }
    };
    window.addEventListener('keydown',guard,true);
    return ()=>window.removeEventListener('keydown',guard,true);
  },[busy]);

  const chooseFiles = (incoming: File[]) => {
    if (busyRef.current || submission.current) return;
    try { setFiles(addFiles(files,incoming)); setError(''); }
    catch (err) { setError(err instanceof Error ? err.message : '无法添加附件。'); }
  };

  const submit = async () => {
    if (!objective || isCmd || busyRef.current || !connected) return;
    busyRef.current=true;
    setBusy(true);
    setError('');
    try {
      if (files.length) {
        if (info?.api===undefined) throw new Error('请连接真实蜂巢后端后上传附件。');
        submission.current ??= new MissionFiles(api,objective,[...files]);
        await submission.current.run(setProgress);
        ui.toast(`目标与 ${files.length} 个附件已提交给蜂巢`,'ok');
        busyRef.current=false;
        close();
      } else {
        const res = await hub.command({ type: 'objective.submit', text: objective, priority: 'high' }, '目标已提交给蜂巢');
        if (res.ok) { busyRef.current=false; close(); }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '目标提交失败，请重试。');
      if (submission.current && !submission.current.taskId) submission.current=null;
    } finally { busyRef.current=false; setBusy(false); }
  };

  const discardStaging = async () => {
    if (busyRef.current) return;
    busyRef.current=true; setBusy(true);
    try {
      await submission.current?.cancel();
      submission.current=null; setProgress(null); setError('');
    } catch (err) { setError(err instanceof Error ? err.message : '无法取消暂存任务。'); }
    finally { busyRef.current=false; setBusy(false); }
  };

  const commands: Item[] = useMemo(() => {
    const spawn = (['scout', 'forager', 'builder', 'guard', 'keeper'] as Caste[]).map<Item>((c) => ({
      id: `spawn-${c}`,
      icon: 'plus',
      label: `孵化 ${CASTE_META[c].one.toLowerCase()}`,
      hint: CASTE_META[c].role,
      run: () => void hub.command({ type: 'agent.spawn', caste: c }, `已孵化${CASTE_META[c].one}`).then(close),
    }));
    const list: Item[] = [
      ...spawn,
      { id: 'fit', icon: 'fit', label: "显示完整蜂群", hint: '0', run: () => (stage.renderer?.fit(), close()) },
      {
        id: 'director',
        icon: 'director',
        label: settings.director ? "关闭自动运镜" : "开启自动运镜",
        hint: 'D',
        run: () => (ui.setSetting('director', !settings.director), close()),
      },
      { id: 'studio', icon: 'sliders', label: "打开视觉设置", hint: 'T', run: () => ui.open('studio') },
      {
        id: 'theme',
        icon: 'layers',
        label: settings.theme === 'night' ? "切换到日间主题" : "切换到夜间主题",
        run: () => (ui.setSetting('theme', settings.theme === 'night' ? 'day' : 'night'), close()),
      },
      { id: 'sound', icon: settings.sound ? 'soundOff' : 'soundOn', label: settings.sound ? "关闭提示音" : "开启提示音", hint: 'M', run: () => (void toggleSound(), close()) },
      { id: 'chrome', icon: 'eyeOff', label: "隐藏界面，进入纯净视图", hint: 'H', run: () => (ui.setChrome(false), close()) },
      { id: 'fullscreen', icon: 'expand', label: "切换全屏", hint: 'F', run: () => (toggleFullscreen(), close()) },
      { id: 'help', icon: 'help', label: "键盘快捷键", hint: '?', run: () => ui.open('help') },
    ];
    if (info?.canPause) {
      list.splice(5, 0, {
        id: 'pause',
        icon: simPaused ? 'play' : 'pause',
        label: simPaused ? "继续模拟" : "暂停模拟",
        hint: 'Space',
        run: () => (ui.setSimPaused(!simPaused), close()),
      });
    }
    return list;
  }, [settings.director, settings.theme, settings.sound, simPaused, info, hub]);

  const pending = !!submission.current?.taskId;
  const term = (isCmd ? objective.slice(1).trim() : objective).toLowerCase();
  const items: Item[] = isCmd
    ? commands.filter((c) => c.label.toLowerCase().includes(term))
    : [
        ...(objective
          ? [{ id: 'submit', icon: 'spark' as IconName, label: `提交目标：“${objective}”`, hint: 'Enter', run: submit }]
          : []),
        ...EXAMPLES.filter((e) => !term || e.toLowerCase().includes(term)).map<Item>((e, i) => ({
          id: `ex-${i}`,
          icon: 'bolt',
          label: e,
          hint: "使用",
          run: () => {
            setQ(e);
            inputRef.current?.focus();
          },
        })),
      ];

  useEffect(() => setIdx(0), [q]);
  useEffect(() => {
    listRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
  }, [idx]);

  const onKey = (e: ReactKeyboardEvent) => {
    if (busyRef.current || e.nativeEvent.isComposing || e.keyCode===229) return;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (items.length) setIdx((i) => Math.min(items.length - 1, i + 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setIdx((i) => Math.max(0, i - 1));
    } else if (e.key === 'Enter') {
      e.preventDefault();
      const it = items[idx];
      if (it) void it.run();
      else if (!isCmd) void submit();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      close();
    }
  };

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && close()}>
      <div className={`palette ${files.length ? 'has-attachments' : ''} ${dragging ? 'drop-active' : ''}`} role="dialog" aria-modal="true" aria-label="目标与命令" aria-busy={busy}
        onDragOver={e=>{ if(info?.api!==undefined && !isCmd && !busy && !pending && e.dataTransfer.types.includes('Files')) {e.preventDefault();e.dataTransfer.dropEffect='copy';setDragging(true);} }}
        onDragLeave={e=>{ if(!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false); }}
        onDrop={e=>{e.preventDefault();setDragging(false);if(info?.api!==undefined && !isCmd) chooseFiles(Array.from(e.dataTransfer.files));}}>
        <div className="palette-input">
          <Icon name={isCmd ? 'command' : 'spark'} />
          <input
            ref={inputRef}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={onKey}
            placeholder="描述希望蜂巢完成的目标，或输入 > 查找命令"
            aria-label="目标或命令"
            aria-controls="palette-list"
            aria-activedescendant={items[idx] ? `pi-${items[idx].id}` : undefined}
            maxLength={240}
            disabled={busy || pending}
          />
          {busy && <span className="spinner" aria-label="正在提交" />}
        </div>
        {info?.api!==undefined && !isCmd && <div className="palette-attachments">
          <div className="attachment-head">
            <button className="btn ghost" type="button" onClick={()=>fileRef.current?.click()} disabled={busy || pending}><Icon name="upload" size={15}/>添加附件</button>
            <span className="dim small">{files.length ? `${files.length} 个文件 · ${fileSize(files.reduce((n,f)=>n+f.size,0))}` : '也可将文件拖到这里'}</span>
            <input ref={fileRef} type="file" multiple hidden aria-label="选择任务附件" disabled={busy || pending} onChange={e=>{chooseFiles(Array.from(e.target.files ?? []));e.target.value='';}}/>
          </div>
          <p className="dim small attachment-hint">可上传文档、表格、图片等文件；单个不超过 100 MB，最多 20 个、合计 200 MB。</p>
          {files.length>0 && <ul className="attachment-files" aria-label="待提交附件">{files.map((file,index)=><li key={`${file.name}-${file.size}-${file.lastModified}`}>
            <span className="attachment-name" title={file.name}>{file.name}</span><span className="dim small">{fileSize(file.size)}</span>
            <button className="mini-btn" type="button" aria-label={`移除附件：${file.name}`} disabled={busy || pending} onClick={()=>setFiles(current=>current.filter((_,i)=>i!==index))}><Icon name="close" size={13}/></button>
          </li>)}</ul>}
          {dragging && <p className="attachment-drop-note">松开鼠标添加文件</p>}
        </div>}
        {error && <div className="palette-note attachment-error" role="alert">{error}</div>}
        {progress && busy && <div className="palette-note attachment-progress" role="status" aria-live="polite">
          {progress.phase==='preparing' ? '正在准备任务…' : progress.phase==='starting' ? '附件已就绪，正在启动任务…' : progress.phase==='done' ? '任务已提交' : `正在上传：${progress.name}（已完成 ${progress.completed}/${progress.total}）`}
        </div>}
        {pending && !busy && <div className="palette-note attachment-staging">
          <span>{submission.current?.phase==='starting' ? '附件已上传，任务启动状态尚未确认。可重试确认状态。' : '上传未完成，暂存任务尚未启动。重试会保留已上传文件。'}</span>
          <a href={`/legacy/?task=${encodeURIComponent(submission.current!.taskId!)}`} target="_blank" rel="noopener">查看暂存任务 ↗</a>
          <button className="mini-btn text" onClick={()=>void discardStaging()}>取消暂存任务并重新编辑</button>
        </div>}
        {!connected && !isCmd && <div className="palette-note warn">尚未连接，暂时无法提交目标。</div>}
        <ul className="palette-list" id="palette-list" role="listbox" ref={listRef}>
          {!isCmd && !term && <li className="palette-group">试试这些目标</li>}
          {items.map((it, i) => (
            <li
              key={it.id}
              id={`pi-${it.id}`}
              role="option"
              aria-selected={i === idx}
              className={i === idx ? 'on' : ''}
              onMouseEnter={() => setIdx(i)}
              aria-disabled={busy || pending}
              onClick={() => { if(!busyRef.current && !pending) void it.run(); }}
            >
              <Icon name={it.icon} size={16} />
              <span className="pl-label">{it.label}</span>
              {it.hint && <kbd>{it.hint}</kbd>}
            </li>
          ))}
          {isCmd && !items.length && <li className="empty">没有匹配的命令</li>}
        </ul>
        {!isCmd && <div className="palette-submit"><button className="btn primary" type="button" disabled={busy || !connected || !objective} onClick={()=>void submit()}>
          <Icon name={busy ? 'upload' : 'spark'} size={15}/>{busy ? '正在提交…' : pending ? '重试提交' : files.length ? '上传附件并开始' : '开始执行'}
        </button></div>}
        <div className="palette-foot dim small">
          <span>
            <kbd>↑</kbd>
            <kbd>↓</kbd>  选择
          </span>
          <span>
            <kbd>Enter</kbd>  执行
          </span>
          <span>
            <kbd>&gt;</kbd>  命令
          </span>
          <span>
            <kbd>Esc</kbd>  关闭
          </span>
        </div>
      </div>
    </div>
  );
}
