import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { AudioLines, Download, Image, LoaderCircle, Play, RefreshCw, Settings2, Square, Upload, Video } from "lucide-react";
import { ApiRequestError } from "../zh/api";
import { errorText, id, mutate, readStorage, request, timestamp, writeStorage } from "./api";
import type { Row } from "./api";
import { Content, Empty, Modal, Status } from "./components";

const kinds = ["image.generate", "audio.transcribe", "audio.speak", "video.generate"];
const titles: Record<string, string> = { "image.generate": "生成图片", "audio.transcribe": "音频转文字", "audio.speak": "文字转语音", "video.generate": "生成视频" };
const icons = { "image.generate": Image, "audio.transcribe": AudioLines, "audio.speak": AudioLines, "video.generate": Video };
type Pending = { key: string; body: Row };

function assetUrl(asset: Row) {
  try {
    const url = new URL(asset.download_url || `/api/platform/v1/ai/media/assets/${id(asset.id)}/content`, location.origin);
    if (url.origin === location.origin && url.pathname.startsWith("/api/platform/v1/ai/media/assets/")) return url.href;
  } catch { /* An invalid or external asset reference cannot become an embedded resource. */ }
}

export function MediaPanel({ sessionId, owner, providers, failure }: { sessionId: string; owner: string; providers: Row[]; failure: (fault: unknown) => void }) {
  const storage = `hive-assistant-media:${owner}:${sessionId}`;
  const [catalog, setCatalog] = useState<Row>({ scenarios: [] }), [jobs, setJobs] = useState<Row[]>([]), [loading, setLoading] = useState(true), [busy, setBusy] = useState(false);
  const [kind, setKind] = useState("image.generate"), [prompt, setPrompt] = useState(""), [audio, setAudio] = useState<Row | null>(null), [error, setError] = useState("");
  const [settings, setSettings] = useState<Row | null>(null), [pending, setPending] = useState<Pending | null>(() => readStorage<Pending | null>(storage, null));
  const alive = useRef(true), uploading = useRef(false), submitting = useRef(false);
  const pendingRef = useRef(pending); pendingRef.current = pending;
  const [assetError, setAssetError] = useState("");
  const load = useCallback(async (signal?: AbortSignal) => {
    const [capabilities, history] = await Promise.all([request(`/media/capabilities?session_id=${id(sessionId)}`, { signal }), request(`/media/jobs?session_id=${id(sessionId)}`, { signal })]);
    if (signal?.aborted || !alive.current) return;
    setCatalog(capabilities); setJobs(history.items || []);
    return history.items || [];
  }, [sessionId]);
  useEffect(() => {
    alive.current = true; const controller = new AbortController(); let timer: ReturnType<typeof setTimeout> | undefined, polling = false;
    const restored = readStorage<Pending | null>(storage, null);
    setJobs([]); setError(""); setLoading(true); setAudio(null); setPending(restored); if (restored?.body.kind) setKind(restored.body.kind);
    const tick = async () => {
      if (controller.signal.aborted || polling) return;
      polling = true;
      try {
        const rows = await load(controller.signal) as Row[] | undefined;
        if (!controller.signal.aborted && rows) {
          for (const job of rows.filter(row => ["prepared", "waiting_provider"].includes(row.status))) {
            const fresh = await mutate(`/media/jobs/${id(job.id)}/refresh`);
            if (!controller.signal.aborted) setJobs(previous => previous.map(row => row.id === job.id ? fresh : row));
          }
        }
      } catch (fault) {
        if (controller.signal.aborted) return;
        if (fault instanceof ApiRequestError && [401, 403].includes(fault.status)) { setJobs([]); setAudio(null); setSettings(null); setAssetError(""); controller.abort(); }
        setError((fault as Error).message); failure(fault);
      } finally {
        polling = false;
        if (!controller.signal.aborted) { setLoading(false); timer = setTimeout(() => { void tick(); }, 5000); }
      }
    };
    if (sessionId) void tick(); else setLoading(false);
    return () => { alive.current = false; controller.abort(); clearTimeout(timer); };
  }, [load, sessionId, storage, failure]);

  async function action(work: () => Promise<unknown>) {
    if (busy) return; setBusy(true); setError("");
    try { await work(); if (alive.current) await load(); }
    catch (fault) { if (alive.current) { setError((fault as Error).message); failure(fault); } }
    finally { if (alive.current) setBusy(false); }
  }
  async function upload(file: File | undefined) {
    if (!file || !sessionId || uploading.current) return;
    if (catalog.limits?.upload_bytes && file.size > catalog.limits.upload_bytes) { setError(`音频文件超过 ${Math.floor(catalog.limits.upload_bytes / 1024 / 1024)} MB 限制。`); return; }
    uploading.current = true;
    await action(async () => {
      const asset = await request(`/media/uploads?session_id=${id(sessionId)}&name=${id(file.name)}`, { method: "POST", body: file, headers: { "Content-Type": file.type || "application/octet-stream", "Idempotency-Key": crypto.randomUUID() } });
      if (alive.current) setAudio(asset);
    });
    uploading.current = false;
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (submitting.current || busy) return;
    const data = new FormData(event.currentTarget), body: Row = { session_id: sessionId, kind };
    if (kind === "audio.transcribe") { if (!audio?.id && !pending) return; body.input_asset_id = audio?.id; if (prompt.trim()) body.prompt = prompt.trim(); }
    else body.prompt = prompt.trim();
    if (kind === "audio.speak" && data.get("voice")) body.voice = data.get("voice");
    if (kind === "image.generate" && data.get("size")) body.size = data.get("size");
    if (kind === "video.generate") { body.seconds = Number(data.get("seconds") || 6); body.aspect_ratio = data.get("aspect_ratio") || "16:9"; }
    const submission = pending || { key: crypto.randomUUID(), body };
    setPending(submission); pendingRef.current = submission; writeStorage(storage, submission); submitting.current = true;
    await action(async () => {
      try {
        const job = await mutate("/media/jobs", submission.body, "POST", submission.key);
        writeStorage(storage, null);
        if (alive.current) { setPending(null); setJobs(previous => [job, ...previous.filter(item => item.id !== job.id)]); setPrompt(""); setAudio(null); }
      } catch (fault) {
        if (fault instanceof ApiRequestError && fault.status < 500 && ![408, 429].includes(fault.status)) { writeStorage(storage, null); if (alive.current) setPending(null); }
        throw fault;
      }
    });
    submitting.current = false;
  }
  const capability = (catalog.scenarios || []).find((row: Row) => row.kind === kind) || {};
  const unresolved = jobs.some(job => job.kind === (pending?.body.kind || kind) && job.status === "unknown");
  return <div className="as-media-panel"><div className="as-section-heading"><h3>图片、音频与视频</h3><button className="as-icon" aria-label="设置媒体模型连接" title="媒体连接" disabled={busy || !sessionId} onClick={() => { void action(async () => setSettings(await request(`/media/settings?session_id=${id(sessionId)}`))); }}><Settings2 size={15} /></button></div>
    {!sessionId ? <Empty icon={<Image size={28} />} title="选择会话后制作媒体">生成的内容与音频转写会保留在当前会话中。</Empty> : loading ? <div className="as-loading"><LoaderCircle className="as-spin" size={17} />读取媒体能力…</div> : <>
      {pending && <p className="as-notice">上次请求的回执尚未确认。重试将使用相同请求，不会自动重新生成。</p>}
      {unresolved && <p className="as-notice as-notice-error">这类媒体有一项请求结果未知。请先核对原请求与供应商回执，避免重复生成。</p>}
      <form className="as-media-form" onSubmit={event => { void submit(event); }}><label>制作内容<select value={kind} aria-label="媒体类型" disabled={busy || !!pending} onChange={event => { setKind(event.target.value); setAudio(null); }}>
        {kinds.map(value => <option key={value} value={value}>{titles[value]}</option>)}
      </select></label><div className="as-media-provider"><span>{capability.ready ? <><i />{capability.model || "已连接模型"}</> : "当前不可用"}</span><small>{capability.protocol || ""}</small></div>
      {!capability.ready && <p className="as-notice">{capability.reason || "此会话尚未配置对应媒体模型。可通过右上角设置选择已有模型连接。"}</p>}
      {kind === "audio.transcribe" && <label className="as-audio-upload"><Upload size={16} /><span>{audio ? audio.name || "音频已上传" : "选择需要转写的音频"}</span><input type="file" accept="audio/*" disabled={busy || !!pending || !capability.ready} onChange={event => { void upload(event.target.files?.[0]); event.currentTarget.value = ""; }} />{audio && <small>已保存</small>}</label>}
      <label>{kind === "audio.transcribe" ? "转写说明，可选" : kind === "audio.speak" ? "朗读内容" : "描述想生成的内容"}<textarea rows={kind === "audio.transcribe" ? 2 : 4} value={pending ? String(pending.body.prompt || "") : prompt} disabled={busy || !!pending || !capability.ready} required={kind !== "audio.transcribe" && !pending} onChange={event => setPrompt(event.target.value)} placeholder={kind === "image.generate" ? "描述主体、场景、风格和用途…" : kind === "video.generate" ? "描述画面、动作、镜头和节奏…" : ""} /></label>
      {kind === "audio.speak" && <label>音色，可选<input name="voice" placeholder="使用连接的默认音色" disabled={busy || !!pending || !capability.ready} /></label>}
      {kind === "image.generate" && <label>图片尺寸，可选<input name="size" placeholder="例如 1024x1024，留空使用模型默认值" disabled={busy || !!pending || !capability.ready} /></label>}
      {kind === "video.generate" && <div className="as-form-grid"><label>时长（秒）<input name="seconds" type="number" min={3} max={15} defaultValue={6} disabled={busy || !!pending || !capability.ready} /></label><label>画面比例<select name="aspect_ratio" disabled={busy || !!pending || !capability.ready}><option value="16:9">横向 16:9</option><option value="9:16">纵向 9:16</option></select></label></div>}
      <button className="as-primary" disabled={busy || (!pending && (!capability.ready || unresolved || (kind === "audio.transcribe" ? !audio : !prompt.trim())))} type="submit">{busy ? <LoaderCircle size={14} className="as-spin" /> : <Play size={13} />}{busy ? "正在提交…" : pending ? "核对同一请求" : titles[kind]}</button></form>
      <div className="as-section-heading as-media-history"><h3>媒体与转写记录</h3><small>{jobs.length} 项</small></div>
      {!jobs.length && <Empty icon={<AudioLines size={25} />} title="还没有媒体任务">生成结果、转写文本与实际执行状态会显示在这里。</Empty>}
      {jobs.map(job => { const Icon = icons[job.kind as keyof typeof icons] || Image; return <article key={job.id} className="as-media-job"><div className="as-row"><Icon size={16} /><strong>{titles[job.kind] || job.kind}</strong><Status value={job.status} /></div><small>{timestamp(job.created_at)}{job.model ? ` · ${job.model}` : ""}</small>{job.text && <Content text={job.text} />}{job.error && <p className="as-notice as-notice-error">{errorText(job.error)}</p>}{(job.assets || []).map((asset: Row) => { const href = assetUrl(asset); if (!href) return null; return <div className="as-media-asset" key={asset.id}>{String(asset.content_type).startsWith("image/") ? <img src={href} alt={asset.name || "生成图片"} loading="lazy" onError={() => setAssetError("媒体暂时无法读取，请刷新记录并检查访问权限。")} /> : String(asset.content_type).startsWith("audio/") ? <audio src={href} controls preload="metadata" /> : String(asset.content_type).startsWith("video/") ? <video src={href} controls preload="metadata" /> : null}<a href={href} target="_blank" rel="noreferrer" download={asset.name}><Download size={11} />{asset.name || "下载媒体"}</a></div>; })}<div className="as-output-actions">{["prepared", "waiting_provider"].includes(job.status) && <button disabled={busy} onClick={() => { void action(() => mutate(`/media/jobs/${id(job.id)}/refresh`)); }}><RefreshCw size={11} />刷新实际进度</button>}{["prepared", "running", "waiting_provider"].includes(job.status) && <button disabled={busy} onClick={() => { void action(() => mutate(`/media/jobs/${id(job.id)}/cancel`)); }}><Square size={10} />停止本地跟进</button>}</div>{["running", "waiting_provider"].includes(job.status) && <p className="as-media-note">持续核对供应商进度；停止本地跟进不会保证取消已提交的供应商请求。</p>}</article>; })}
    </>}{error && <p role="alert" className="as-notice as-notice-error">{error}</p>}{assetError && <p className="as-notice as-notice-error">{assetError}</p>}
    {settings && <Modal title="媒体模型连接" close={() => { if (!busy) setSettings(null); }}><form className="as-form" onSubmit={event => { event.preventDefault(); const data = new FormData(event.currentTarget), mappings: Row = {}; for (const value of kinds) if (data.get(value)) mappings[value] = { provider_id: data.get(value), protocol: value === "video.generate" ? "gemini-interactions" : "openai" }; void action(async () => { await mutate(`/media/settings?session_id=${id(sessionId)}`, { session_id: sessionId, version: settings.version, providers: mappings }, "PUT"); setSettings(null); }); }}><p className="as-notice">从当前可见的模型连接中选择。模型和凭据保留在服务端；会话设置不会改变正在执行的请求。</p>{kinds.map(value => <label key={value}>{titles[value]}<select name={value} defaultValue={settings.providers?.[value]?.provider_id || ""}><option value="">使用会话或助理的默认连接</option>{providers.filter(provider => provider.enabled !== false).map(provider => <option key={provider.id} value={provider.id}>{provider.name} · {provider.model}</option>)}</select><small className="as-muted">{value === "video.generate" ? "使用 Gemini Interactions 协议" : "使用 OpenAI 兼容媒体协议"}</small></label>)}<button className="as-primary" disabled={busy}>保存媒体连接</button></form></Modal>}
  </div>;
}

