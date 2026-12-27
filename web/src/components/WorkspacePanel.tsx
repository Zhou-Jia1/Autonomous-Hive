import { useEffect, useRef, useState } from "react";
import { Download, FileText, Package, Paperclip, Upload } from "lucide-react";
import { api, ApiRequestError } from "../api";
import type { Entity } from "../api";
import { Modal } from "./ui";
import { createLegacyTaskReadGate } from "../pages/legacy-task-read-state";
import type { LegacyTaskReadGate, LegacyTaskReadToken } from "../pages/legacy-task-read-state";

const fileUrl = (file: Entity) =>
  `/api/tasks/${file.task_id}/files/${file.path.split("/").map(encodeURIComponent).join("/")}`;

export function WorkspacePanel({
  task,
  revision,
  refresh,
  readGate,
  onReadDenied,
}: {
  task: Entity;
  revision: number;
  refresh: () => void;
  readGate?: LegacyTaskReadGate;
  onReadDenied?: (cause: unknown) => void;
}) {
  const [materials, setMaterials] = useState<Entity[]>([]);
  const [listing, setListing] = useState<Entity>({ files: [] });
  const [preview, setPreview] = useState<Entity | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [inputs, setInputs] = useState(false);
  const [universe, setUniverse] = useState(true);
  const denied = useRef(onReadDenied); denied.current = onReadDenied;
  const localGate = useRef<LegacyTaskReadGate | null>(null);
  if (!localGate.current) localGate.current = createLegacyTaskReadGate(cause => {
    setMaterials([]); setListing({files:[]}); setPreview(null); setError((cause as Error).message);
    denied.current?.(cause);
  });
  const gate=readGate ?? localGate.current;
  useEffect(()=>()=>{ if(!readGate)gate.invalidate(); },[gate,readGate,task.id]);
  useEffect(() => {
    const token=gate.begin("workspace");
    gate.watch(token,Promise.all([
      api<Entity[]>(`/tasks/${encodeURIComponent(task.id)}/materials`,{signal:token.signal}),
      api(
        `/tasks/${task.id}/workspace?include_inputs=${inputs}&universe=${universe}`,
        {signal:token.signal},
      ),
    ]).then(([materials,listing])=>{
      if(!Array.isArray(materials)||!listing||!Array.isArray(listing.files))throw new ApiRequestError("文件列表读取结果不完整，旧资料已隐藏。",200);
      return [materials,listing] as [Entity[],Entity];
    }),{rootMissing:true})
      .then(([materials, listing]) => {
        if (token.isCurrent()) {
          setMaterials(materials);
          setListing(listing);
          setError("");
        }
      })
      .catch((error) => {
        if (token.isCurrent()) setError(error.message);
      }).finally(()=>token.finish());
    return () => {
      token.cancel();
    };
  }, [gate,task.id, revision, inputs, universe]);
  return (
    <section className="panel workspace-panel">
      <div className="section-heading">
        <h2>
          <Paperclip size={18} />
          资料与交付文件
        </h2>
        <span className="muted">
          {universe ? "按当前任务宇宙聚合" : "当前工蜂工作区"}
        </span>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="workspace-inputs">
        <div>
          <h3>
            原始附件 <small>{materials.length}</small>
          </h3>
          <p className="field-hint">
            原件独立保存；工蜂可复制到自己的工作区处理。
          </p>
        </div>
        {!["completed", "cancelled", "failed"].includes(task.status) && (
          <label className={`secondary upload-inline ${busy ? "busy" : ""}`}>
            <Upload size={14} />
            {busy ? "上传中…" : "补充附件"}
            <input
              type="file"
              multiple
              disabled={busy}
              aria-label="补充任务附件"
              onChange={async (event) => {
                const files = Array.from(event.target.files || []);
                event.target.value = "";
                setBusy(true);
                setError("");
                try {
                  for (const file of files) {
                    const data = new FormData();
                    data.append("file", file);
                    await api(`/tasks/${task.id}/materials`, {
                      method: "POST",
                      body: data,
                    });
                  }
                  refresh();
                } catch (error) {
                  setError((error as Error).message);
                } finally {
                  setBusy(false);
                }
              }}
            />
          </label>
        )}
      </div>
      <div className="material-list">
        {materials.map((material) => (
          <a
            key={material.id}
            href={`/api/materials/${material.id}/download`}
            download
          >
            <Paperclip size={15} />
            <span>
              {material.name}
              <small>
                {(material.bytes / 1024).toFixed(1)} KB · SHA-256{" "}
                {material.sha256.slice(0, 10)}
              </small>
            </span>
            <Download size={14} />
          </a>
        ))}
        {!materials.length && <p className="field-hint">尚未添加附件。</p>}
      </div>
      <div className="workspace-file-heading">
        <h3>
          工作文件 <small>{listing.files.length}</small>
        </h3>
        <label className="checkbox-field">
          <input
            type="checkbox"
            checked={!universe}
            onChange={(event) => setUniverse(!event.target.checked)}
          />
          仅显示当前工蜂
        </label>
        <label className="checkbox-field">
          <input
            type="checkbox"
            checked={inputs}
            onChange={(event) => setInputs(event.target.checked)}
          />
          显示附件副本
        </label>
        {!!listing.files.length && (
          <a
            className="text-button"
            href={`/api/tasks/${task.id}/deliverables.zip?universe=${universe}`}
            download
          >
            <Package size={14} />
            打包下载
          </a>
        )}
      </div>
      <p className="field-hint">
        工作文件包含中间结果；是否通过验收，请查看下方结构化产物状态。
      </p>
      <div className="workspace-file-list">
        {listing.files.map((file: Entity) => (
          <div key={`${file.task_id}:${file.path}`}>
            <FileText size={17} />
            <span>
              <strong>{file.path}</strong>
              <small>
                {file.task_title} · {(file.bytes / 1024).toFixed(1)} KB
              </small>
            </span>
            <button
              className="text-button"
              aria-label={`预览 ${file.path}`}
              onClick={() => setPreview(file)}
            >
              预览
            </button>
            <a
              className="icon-button"
              aria-label={`下载 ${file.path}`}
              href={fileUrl(file)}
              download
            >
              <Download size={15} />
            </a>
          </div>
        ))}
        {!listing.files.length && (
          <p className="field-hint">
            工蜂生成报告、表格或代码文件后会在这里出现。
          </p>
        )}
      </div>
      {listing.truncated && (
        <p className="notice">
          当前文件列表已截断，请进入具体工蜂查看更多文件。
        </p>
      )}
      {preview && <FilePreview file={preview} close={() => setPreview(null)} readGate={gate}/>}
    </section>
  );
}

function FilePreview({ file, close, readGate }: { file: Entity; close: () => void; readGate: LegacyTaskReadGate }) {
  const [data, setData] = useState<Entity | null>(null);
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState(1);
  const [error, setError] = useState("");
  useEffect(() => {
    const token=readGate.begin("preview");
    setData(null);
    setError("");
    readGate.watch(token,api(
      `/tasks/${file.task_id}/preview?path=${encodeURIComponent(file.path)}&offset=${offset}&page=${page}`,
      {signal:token.signal},
    ).then(value=>{
      if(!value||typeof value.kind !== "string")throw new ApiRequestError("文件预览返回格式不完整。",200);
      return value;
    }))
      .then((data) => {
        if (token.isCurrent()) setData(data);
      })
      .catch((error) => {
        if (token.isCurrent()) setError(error.message);
      }).finally(()=>token.finish());
    return () => {
      token.cancel();
    };
  }, [file, offset, page,readGate]);
  const more =
    data?.kind === "table"
      ? offset + data.rows.length < data.total_rows
      : data?.total_pages
        ? data.next_page <= data.total_pages
        : data && data.next_offset < data.total_characters;
  return (
    <Modal title={file.name} close={close}>
      <div className="file-preview">
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {!data && !error && <p className="muted">正在读取文件…</p>}
        {data?.kind === "table" ? (
          <div className="preview-table">
            <table>
              <thead>
                <tr>
                  {data.columns.map((column: string, index: number) => (
                    <th key={index}>{column}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.rows.map((row: unknown[], index: number) => (
                  <tr key={index}>
                    {row.map((value, index) => (
                      <td key={index}>{value == null ? "" : String(value)}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
            <small>
              数据行 {offset + 1}–{offset + data.rows.length} /{" "}
              {data.total_rows}
            </small>
          </div>
        ) : data?.kind === "binary" ? (
          <p>{data.message}</p>
        ) : (
          data && (
            <>
              <pre>{data.text || "此页未提取到可读文字。"}</pre>
              <small>
                {data.total_pages
                  ? `第 ${page} 页起 · 共 ${data.total_pages} 页`
                  : `${offset}–${data.next_offset} / ${data.total_characters} 字符`}
              </small>
            </>
          )
        )}
        <div className="preview-actions">
          {(offset > 0 || page > 1) && (
            <button
              className="secondary"
              onClick={() => {
                setOffset(0);
                setPage(1);
              }}
            >
              返回开头
            </button>
          )}
          {more && (
            <button
              className="secondary"
              onClick={() =>
                data?.total_pages
                  ? setPage(data.next_page)
                  : setOffset(
                      data?.kind === "table"
                        ? offset + data.rows.length
                        : data?.next_offset,
                    )
              }
            >
              继续读取
            </button>
          )}
          <a className="secondary" href={fileUrl(file)} download>
            <Download size={14} />
            下载原文件
          </a>
        </div>
      </div>
    </Modal>
  );
}

export function CitedOutput({ value, readGate }: { value: unknown; readGate?: LegacyTaskReadGate }) {
  const text = JSON.stringify(value ?? null, null, 2);
  const citations = Array.from(
    new Set(text.match(/knowledge:[a-f0-9]{32,64}#\d+/g) || []),
  ).slice(0, 20);
  const [selected, setSelected] = useState<Entity | null>(null);
  const [error, setError] = useState("");
  const request=useRef<LegacyTaskReadToken | null>(null);
  useEffect(()=>()=>request.current?.cancel(),[readGate,value]);
  return (
    <>
      <pre>{text}</pre>
      {!!citations.length && (
        <div className="citation-links">
          {citations.map((citation, index) => (
            <button
              className="text-button"
              key={citation}
              onClick={async () => {
                request.current?.cancel();
                const token=readGate?.begin("citation");request.current=token ?? null;
                setError("");setSelected(null);
                const [source, ordinal] = citation.slice(10).split("#");
                try {
                  const reading=api(`/knowledge/citations/${source}/${ordinal}`,{signal:token?.signal});
                  const data=await (token&&readGate ? readGate.watch(token,reading) : reading);
                  if(!token||token.isCurrent())setSelected(data);
                } catch (error) {
                  if(!token||token.isCurrent())setError((error as Error).message);
                } finally {token?.finish();}
              }}
            >
              查看知识引用 {index + 1}
            </button>
          ))}
        </div>
      )}
      {error && <p className="error">{error}</p>}
      {selected && (
        <Modal title={selected.name} close={() => setSelected(null)}>
          <p className="field-hint">
            {selected.label} · {selected.citation}
          </p>
          <pre className="knowledge-excerpt">{selected.text}</pre>
          <a
            className="secondary"
            href={`/api/knowledge/sources/${selected.source_id}/download`}
            download
          >
            下载来源文件
          </a>
        </Modal>
      )}
    </>
  );
}
