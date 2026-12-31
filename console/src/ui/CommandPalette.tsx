import { countLabel } from '../i18n/en';
import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import type { Caste } from '../protocol/schema';
import { useHub } from '../state/hub';
import { useHive, useUi } from '../state/stores';
import { CASTE_META } from './format';
import { Icon, type IconName } from './Icon';
import { stage, toggleFullscreen } from './stageApi';
import { toggleSound } from './TopBar';
import { HiveApi } from '../api/hiveApi';
import { addFiles, MissionFiles, type UploadProgress } from '../api/missionFiles';

const fileSize = (bytes: number) => bytes>=1_000_000 ? `${(bytes/1_000_000).toFixed(1)} MB` : `${Math.max(0.1,bytes/1000).toFixed(1)} KB`;

const EXAMPLES = [
  "Investigate why checkout latency doubled after Tuesday’s deploy",
  "Summarize open security advisories that affect our services",
  "Draft a rollout plan for the new search ranking model",
  "Compare vendor quotes for log storage and recommend one",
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
    catch (err) { setError(err instanceof Error ? err.message : 'Could not attach files.'); }
  };

  const submit = async () => {
    if (!objective || isCmd || busyRef.current || !connected) return;
    busyRef.current=true;
    setBusy(true);
    setError('');
    try {
      if (files.length) {
        if (info?.api===undefined) throw new Error('Connect to a running Hive server to upload files.');
        submission.current ??= new MissionFiles(api,objective,[...files]);
        await submission.current.run(setProgress);
        ui.toast(`Objective and ${countLabel(files.length, 'attachment')} submitted`,'ok');
        busyRef.current=false;
        close();
      } else {
        const res = await hub.command({ type: 'objective.submit', text: objective, priority: 'high' }, info?.kind === 'mock' ? 'Simulation started' : 'Objective sent to the orchestrator');
        if (res.ok) {
          if (simPaused && info?.kind === 'mock') ui.setSimPaused(false);
          busyRef.current = false;
          close();
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not submit the objective. Try again.');
      if (submission.current && !submission.current.taskId) submission.current=null;
    } finally { busyRef.current=false; setBusy(false); }
  };

  const discardStaging = async () => {
    if (busyRef.current) return;
    busyRef.current=true; setBusy(true);
    try {
      await submission.current?.cancel();
      submission.current=null; setProgress(null); setError('');
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not cancel the staged task.'); }
    finally { busyRef.current=false; setBusy(false); }
  };

  const commands: Item[] = useMemo(() => {
    const spawn = (['scout', 'forager', 'builder', 'guard', 'keeper'] as Caste[]).map<Item>((c) => ({
      id: `spawn-${c}`,
      icon: 'plus',
      label: `Spawn ${CASTE_META[c].one.toLowerCase()}`,
      hint: CASTE_META[c].role,
      run: () => void hub.command({ type: 'agent.spawn', caste: c }, `Spawned ${CASTE_META[c].one}`).then(close),
    }));
    const list: Item[] = [
      ...spawn,
      { id: 'fit', icon: 'fit', label: "Fit colony in view", hint: '0', run: () => (stage.renderer?.fit(), close()) },
      {
        id: 'director',
        icon: 'director',
        label: settings.director ? "Turn auto director off" : "Turn auto director on",
        hint: 'D',
        run: () => (ui.setSetting('director', !settings.director), close()),
      },
      { id: 'studio', icon: 'sliders', label: "Open studio", hint: 'T', run: () => ui.open('studio') },
      {
        id: 'theme',
        icon: 'layers',
        label: settings.theme === 'night' ? "Switch to day theme" : "Switch to night theme",
        run: () => (ui.setSetting('theme', settings.theme === 'night' ? 'day' : 'night'), close()),
      },
      { id: 'sound', icon: settings.sound ? 'soundOff' : 'soundOn', label: settings.sound ? "Mute sonification" : "Enable sonification", hint: 'M', run: () => (void toggleSound(), close()) },
      { id: 'chrome', icon: 'eyeOff', label: "Hide interface (clean view)", hint: 'H', run: () => (ui.setChrome(false), close()) },
      { id: 'fullscreen', icon: 'expand', label: "Toggle full screen", hint: 'F', run: () => (toggleFullscreen(), close()) },
      { id: 'help', icon: 'help', label: "Keyboard shortcuts", hint: '?', run: () => ui.open('help') },
    ];
    if (info?.canPause) {
      list.splice(5, 0, {
        id: 'pause',
        icon: simPaused ? 'play' : 'pause',
        label: simPaused ? "Resume simulation" : "Pause simulation",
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
          ? [{ id: 'submit', icon: 'spark' as IconName, label: `Send objective: “${objective}”`, hint: 'Enter', run: submit }]
          : []),
        ...EXAMPLES.filter((e) => !term || e.toLowerCase().includes(term)).map<Item>((e, i) => ({
          id: `ex-${i}`,
          icon: 'bolt',
          label: e,
          hint: "Use",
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
      <div className={`palette ${files.length ? 'has-attachments' : ''} ${dragging ? 'drop-active' : ''}`} role="dialog" aria-modal="true" aria-label="Command palette" aria-busy={busy}
        onDragOver={e=>{ if(info?.api!==undefined && !isCmd && !busy && !pending && e.dataTransfer.types.includes('Files')) {e.preventDefault();e.dataTransfer.dropEffect='copy';setDragging(true);} }}
        onDragLeave={e=>{ if(!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false); }}
        onDrop={e=>{e.preventDefault();setDragging(false);if(info?.api!==undefined && !isCmd) chooseFiles(Array.from(e.dataTransfer.files));}}>
        {info?.kind === 'mock' && <div className="palette-note">Local simulation · Use sample text. No model or external tools will run.</div>}
        <div className="palette-input">
          <Icon name={isCmd ? 'command' : 'spark'} />
          <input
            ref={inputRef}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={onKey}
            placeholder="Describe an objective for the colony… or type &gt; for commands"
            aria-label="Objective or command"
            aria-controls="palette-list"
            aria-activedescendant={items[idx] ? `pi-${items[idx].id}` : undefined}
            maxLength={info?.kind === 'mock' ? 200 : 240}
            disabled={busy || pending}
          />
          {busy && <span className="spinner" aria-label="Sending" />}
        </div>
        {info?.api!==undefined && !isCmd && <div className="palette-attachments">
          <div className="attachment-head">
            <button className="btn ghost" type="button" onClick={()=>fileRef.current?.click()} disabled={busy || pending}><Icon name="upload" size={15}/>Attach files</button>
            <span className="dim small">{files.length ? `${countLabel(files.length, 'file')} · ${fileSize(files.reduce((n,f)=>n+f.size,0))}` : 'or drop files here'}</span>
            <input ref={fileRef} type="file" multiple hidden aria-label="Choose task attachments" disabled={busy || pending} onChange={e=>{chooseFiles(Array.from(e.target.files ?? []));e.target.value='';}}/>
          </div>
          <p className="dim small attachment-hint">Documents, spreadsheets, images and more. Up to 20 files, 100 MB each and 200 MB total.</p>
          {files.length>0 && <ul className="attachment-files" aria-label="Pending attachments">{files.map((file,index)=><li key={`${file.name}-${file.size}-${file.lastModified}`}>
            <span className="attachment-name" title={file.name}>{file.name}</span><span className="dim small">{fileSize(file.size)}</span>
            <button className="mini-btn" type="button" aria-label={`Remove attachment: ${file.name}`} disabled={busy || pending} onClick={()=>setFiles(current=>current.filter((_,i)=>i!==index))}><Icon name="close" size={13}/></button>
          </li>)}</ul>}
          {dragging && <p className="attachment-drop-note">Drop to attach files</p>}
        </div>}
        {error && <div className="palette-note attachment-error" role="alert">{error}</div>}
        {progress && busy && <div className="palette-note attachment-progress" role="status" aria-live="polite">
          {progress.phase==='preparing' ? 'Preparing task…' : progress.phase==='starting' ? 'Files ready. Starting task…' : progress.phase==='done' ? 'Task submitted' : `Uploading: ${progress.name} (completed ${progress.completed}/${progress.total})`}
        </div>}
        {pending && !busy && <div className="palette-note attachment-staging">
          <span>{submission.current?.phase==='starting' ? 'Files uploaded. The task start is unconfirmed. Retry to check its status.' : 'Upload incomplete. The staged task has not started. Retry to keep the uploaded files.'}</span>
          <a href={`/legacy/?task=${encodeURIComponent(submission.current!.taskId!)}`} target="_blank" rel="noopener">View staged task ↗</a>
          <button className="mini-btn text" onClick={()=>void discardStaging()}>Cancel staging and edit</button>
        </div>}
        {!connected && !isCmd && <div className="palette-note warn">Not connected — objectives cannot be sent right now.</div>}
        <ul className="palette-list" id="palette-list" role="listbox" ref={listRef}>
          {!isCmd && !term && <li className="palette-group">Try one of these</li>}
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
          {isCmd && !items.length && <li className="empty">No matching commands</li>}
        </ul>
        {!isCmd && <div className="palette-submit"><button className="btn primary" type="button" disabled={busy || !connected || !objective} onClick={()=>void submit()}>
          <Icon name={busy ? 'upload' : 'spark'} size={15}/>{busy ? 'Submitting…' : pending ? 'Retry submission' : files.length ? 'Upload and start' : info?.kind === 'mock' ? (simPaused ? 'Resume and simulate' : 'Simulate') : 'Run'}
        </button></div>}
        <div className="palette-foot dim small">
          <span>
            <kbd>↑</kbd>
            <kbd>↓</kbd> Select
          </span>
          <span>
            <kbd>Enter</kbd> Run
          </span>
          <span>
            <kbd>&gt;</kbd> Commands
          </span>
          <span>
            <kbd>Esc</kbd> Close
          </span>
        </div>
      </div>
    </div>
  );
}
