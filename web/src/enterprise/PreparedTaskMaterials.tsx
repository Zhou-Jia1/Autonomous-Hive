import { useEffect, useRef, useState } from "react";
import { RequestError } from "./api";
import { beginTaskMaterialAttempt, confirmTaskMaterialUpload, createTaskMaterialReadGate, definitiveTaskMaterialFailure, downloadTaskMaterial, fetchTaskMaterials, finishTaskMaterialAttempt, parseTaskMaterials, pendingTaskMaterialAttempt, reconcileTaskMaterialAttempt, taskMaterialDigest, uploadTaskMaterial, validateTaskMaterialFile } from "./prepared-task-materials-model";
import type { TaskMaterial } from "./prepared-task-materials-model";

export interface PreparedTaskMaterialsProps { owner: string; taskId: string; disabled: boolean; onBusyChange?: (busy: boolean) => void }
const wrap = { overflowWrap: "anywhere" as const, minWidth: 0, maxWidth: "100%" };

export function TaskMaterialList({ materials, disabled, onDownload, onCopy }: { materials: readonly TaskMaterial[]; disabled: boolean; onDownload?: (material: TaskMaterial) => void; onCopy?: (value: string) => void }) {
  return <div style={wrap}>{materials.map(material => <article className="tb-notice" key={material.id} style={wrap}>
    <p><strong>{material.name}</strong> · {material.bytes} 字节</p>
    <p>材料ID：<code>{material.id}</code> <button type="button" disabled={disabled} onClick={() => onCopy?.(material.id)}>复制材料ID</button></p>
    <p>SHA-256：<code>{material.sha256}</code> <button type="button" disabled={disabled} onClick={() => onCopy?.(material.sha256)}>复制SHA</button></p>
    <button type="button" disabled={disabled} onClick={() => onDownload?.(material)}>下载核对原件</button>
  </article>)}</div>;
}

function MaterialsForRoot({ owner, taskId, disabled, onBusyChange }: PreparedTaskMaterialsProps) {
  const alive = useRef(true), sending = useRef(false), callback = useRef(onBusyChange); callback.current = onBusyChange;
  const [materials, setMaterials] = useState<TaskMaterial[]>([]), [ready, setReady] = useState(false), [loading, setLoading] = useState(true), [working, setWorking] = useState(false);
  const [pending, setPending] = useState(() => pendingTaskMaterialAttempt(owner, taskId));
  const [error, setError] = useState(""), [notice, setNotice] = useState(""), [file, setFile] = useState<File | null>(null), [fileKey, setFileKey] = useState(0);
  const [reads] = useState(() => createTaskMaterialReadGate(() => { setMaterials([]); setReady(false); setLoading(false); setFile(null); setFileKey(key => key + 1); setNotice(""); setError("当前不能读取任务附件，请重新核验当前身份与授权。"); }));
  const blocked = !ready || loading || working || !!pending;
  useEffect(() => { callback.current?.(blocked); }, [blocked]);
  useEffect(() => {
    alive.current = true; void load();
    return () => { alive.current = false; reads.invalidate(); callback.current?.(false); };
  }, []);

  async function load() {
    if (sending.current) return;
    const read = reads.begin("list"); setLoading(true); setReady(false); setMaterials([]); setError(""); setNotice("");
    try {
      const rows = parseTaskMaterials(await reads.watch(read, fetchTaskMaterials(taskId, read.signal)), taskId);
      if (!alive.current || !read.isCurrent()) return;
      setMaterials(rows); setReady(true);
      const unknown = pendingTaskMaterialAttempt(owner, taskId);
      if (unknown) {
        const check = reconcileTaskMaterialAttempt(unknown, rows);
        if (check.status === "confirmed") { finishTaskMaterialAttempt(unknown); setPending(null); setNotice("已在当前任务列表核对到唯一新增且字节/SHA一致的材料。没有再次上传。"); }
        else { setPending(unknown); setNotice(check.status === "ambiguous" ? "发现多个可能匹配项，结果仍不确定；请核对现有原件，暂不能新上传。" : "尚未找到可唯一确认的新增原件；旧请求可能仍在处理，暂不能新上传，请稍后重新核验。"); }
      }
    } catch (cause) { if (alive.current && read.isCurrent()) setError((cause as Error).message); }
    finally { if (alive.current && read.isCurrent()) setLoading(false); }
  }
  async function upload() {
    if (!file || disabled || sending.current || !ready || pendingTaskMaterialAttempt(owner, taskId)) return;
    sending.current = true; setWorking(true); setError(""); setNotice("");
    let attempt: ReturnType<typeof beginTaskMaterialAttempt> | null = null;
    const read = reads.begin("upload-authority");
    try {
      validateTaskMaterialFile(file); const sha = await taskMaterialDigest(file);
      if (!alive.current || !read.isCurrent()) return;
      attempt = beginTaskMaterialAttempt(owner, taskId, file, sha, materials); setPending(attempt);
      const material = confirmTaskMaterialUpload(attempt, await uploadTaskMaterial(taskId, file));
      finishTaskMaterialAttempt(attempt);
      if (!alive.current) return;
      setPending(null);
      // A current GET denial must not be undone by a later mutation acknowledgement.
      if (!read.isCurrent()) return;
      setMaterials(rows => [...rows.filter(row => row.id !== material.id), material]); setFile(null); setFileKey(key => key + 1); setNotice("服务器已确认原件ID、字节与SHA；文件仅属于当前任务，没有自动采用或执行。");
    } catch (cause) {
      if (attempt && definitiveTaskMaterialFailure(cause)) finishTaskMaterialAttempt(attempt);
      if (!alive.current) return;
      setPending(pendingTaskMaterialAttempt(owner, taskId));
      if (cause instanceof RequestError && [401, 403].includes(cause.status)) reads.clear();
      else if (read.isCurrent()) setError(attempt && !definitiveTaskMaterialFailure(cause) ? "上传回应未确认。请先重新核验列表，不能重复提交同份文件。" : (cause as Error).message);
    } finally { sending.current = false; if (alive.current) setWorking(false); }
  }
  async function download(material: TaskMaterial) {
    const read = reads.begin("download"); setWorking(true); setError("");
    try {
      const blob = await reads.watch(read, downloadTaskMaterial(material, read.signal));
      if (!alive.current || !read.isCurrent()) return;
      const url = URL.createObjectURL(blob), link = document.createElement("a"); link.href = url; link.download = material.name; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (cause) { if (alive.current && read.isCurrent()) setError((cause as Error).message); }
    finally { if (alive.current) setWorking(false); }
  }
  async function copy(value: string) {
    try { await navigator.clipboard.writeText(value); if (alive.current) setNotice("已复制当前服务器材料标识。"); }
    catch { if (alive.current) setError("浏览器未允许复制，可选择上方文本手动复制。"); }
  }
  return <section className="tb-section" style={wrap} aria-label="当前准备任务附件">
    <h4>任务附件</h4><p className="tb-help">仅上传至当前准备任务。材料不代表官方证明，不会自动复制到其他任务或自动开始执行。上传及待核验期间不能采用或发起。</p>
    <button type="button" disabled={working || loading} onClick={() => void load()}>{loading ? "正在核验任务附件…" : "重新核验任务附件"}</button>
    {error && <p role="alert" style={wrap}>{error}</p>}{notice && <p role="status" style={wrap}>{notice}</p>}
    {pending && <p className="tb-notice" role="status">本任务有上传结果待核验。关闭此办理窗口可保留，返回同一身份与任务后继续核对。刷新或关闭浏览器会丢失本地核对标记，请先核对已有附件；不要重复上传。</p>}
    {ready && !materials.length && <p>当前已加载列表中没有附件。</p>}
    {ready && <TaskMaterialList materials={materials} disabled={working || loading} onDownload={material => void download(material)} onCopy={value => void copy(value)}/>}
    <div className="tb-map-control" style={wrap}><label>选择任务原件 <input key={fileKey} type="file" style={{ maxWidth: "100%" }} disabled={disabled || blocked || !ready} onChange={event => { setFile(event.target.files?.[0] ?? null); setError(""); }}/></label>
      <button type="button" disabled={disabled || blocked || !ready || !file} onClick={() => void upload()}>{working ? "正在核对文件…" : "上传到当前任务"}</button></div>
  </section>;
}

/** A keyed child removes all prior-root snapshots during the switching render. */
export function PreparedTaskMaterials(props: PreparedTaskMaterialsProps) {
  if (!props.owner || !props.taskId) return null;
  return <MaterialsForRoot key={JSON.stringify([props.owner, props.taskId])} {...props}/>;
}
