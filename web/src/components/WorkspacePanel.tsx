import { countLabel } from '../count';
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
      if(!Array.isArray(materials)||!listing||!Array.isArray(listing.files))throw new ApiRequestError("The file list is incomplete. Older entries are hidden.",200);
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
          Files and deliverables
        </h2>
        <span className="muted">
          {universe ? "Across this task and its workers" : "This worker’s workspace"}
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
            Original attachments <small>{materials.length}</small>
          </h3>
          <p className="field-hint">
            Originals are stored separately. Workers can copy them into their own workspaces.
          </p>
        </div>
        {!["completed", "cancelled", "failed"].includes(task.status) && (
          <label className={`secondary upload-inline ${busy ? "busy" : ""}`}>
            <Upload size={14} />
            {busy ? "Uploading…" : "Add files"}
            <input
              type="file"
              multiple
              disabled={busy}
              aria-label="Add task attachments"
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
        {!materials.length && <p className="field-hint">No attachments yet.</p>}
      </div>
      <div className="workspace-file-heading">
        <h3>
          Working files <small>{listing.files.length}</small>
        </h3>
        <label className="checkbox-field">
          <input
            type="checkbox"
            checked={!universe}
            onChange={(event) => setUniverse(!event.target.checked)}
          />
          This worker only
        </label>
        <label className="checkbox-field">
          <input
            type="checkbox"
            checked={inputs}
            onChange={(event) => setInputs(event.target.checked)}
          />
          Show attachment copies
        </label>
        {!!listing.files.length && (
          <a
            className="text-button"
            href={`/api/tasks/${task.id}/deliverables.zip?universe=${universe}`}
            download
          >
            <Package size={14} />
            Download ZIP
          </a>
        )}
      </div>
      <p className="field-hint">
        Working files include drafts. Check the structured artifacts below for acceptance status.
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
              aria-label={`Preview ${file.path}`}
              onClick={() => setPreview(file)}
            >
              Preview
            </button>
            <a
              className="icon-button"
              aria-label={`Download ${file.path}`}
              href={fileUrl(file)}
              download
            >
              <Download size={15} />
            </a>
          </div>
        ))}
        {!listing.files.length && (
          <p className="field-hint">
            Reports, spreadsheets and code will appear here as workers create them.
          </p>
        )}
      </div>
      {listing.truncated && (
        <p className="notice">
          File list truncated. Select a worker to see more.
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
      if(!value||typeof value.kind !== "string")throw new ApiRequestError("Incomplete file preview.",200);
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
        {!data && !error && <p className="muted">Reading file…</p>}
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
              Rows {offset + 1}–{offset + data.rows.length} /{" "}
              {data.total_rows}
            </small>
          </div>
        ) : data?.kind === "binary" ? (
          <p>{data.message}</p>
        ) : (
          data && (
            <>
              <pre>{data.text || "No readable text on this page."}</pre>
              <small>
                {data.total_pages
                  ? `Page ${page} of ${data.total_pages}`
                  : `${offset}–${data.next_offset} / ${countLabel(data.total_characters, 'character')}`}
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
              Back to start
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
              Read more
            </button>
          )}
          <a className="secondary" href={fileUrl(file)} download>
            <Download size={14} />
            Download original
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
              View citations {index + 1}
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
            Download source
          </a>
        </Modal>
      )}
    </>
  );
}
