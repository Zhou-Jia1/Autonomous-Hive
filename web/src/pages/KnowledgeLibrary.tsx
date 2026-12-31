import { countLabel } from '../count';
import { useEffect, useState } from "react";
import {
  BookOpen,
  Download,
  FileText,
  RefreshCw,
  Search,
  Share2,
  Trash2,
  Upload,
} from "lucide-react";
import { api, date, post } from "../api";
import type { Entity } from "../api";
import { Modal } from "../components/ui";

const labels: Record<string, string> = {
  queued: "Queued for indexing",
  processing: "Processing",
  ready: "Searchable",
  failed: "Processing failed",
};

export function KnowledgeLibrary({
  revision,
  refresh,
  user,
}: {
  revision: number;
  refresh: () => void;
  user: Entity;
}) {
  const [sources, setSources] = useState<Entity[]>([]);
  const [query, setQuery] = useState("");
  const [matches, setMatches] = useState<Entity[] | null>(null);
  const [scope, setScope] = useState("private");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [selected, setSelected] = useState<Entity | null>(null);
  useEffect(() => {
    let live = true;
    api<Entity[]>("/knowledge/sources")
      .then((sources) => {
        if (live) setSources(sources);
      })
      .catch((error) => {
        if (live) setError(error.message);
      });
    return () => {
      live = false;
    };
  }, [revision]);
  async function action(path: string, method = "POST", body?: Entity) {
    setBusy(true);
    setError("");
    try {
      await api(path, {
        method,
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
      refresh();
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="knowledge-library">
      <section className="knowledge-intro">
        <BookOpen size={34} />
        <div>
          <h2>Turn documents into sources</h2>
          <p>
            Hive extracts and indexes text from uploaded files. Workers retrieve relevant passages within the task scope, with file and page references.
          </p>
          <div className="knowledge-counts">
            <span>{countLabel(sources.length, 'source')}</span>
            <span>
              {sources.filter((source) => source.status === "ready").length}{" "}
               searchable
            </span>
            <span>
              {sources.reduce(
                (count, source) => count + (source.chunk_count || 0),
                0,
              )}{" "}
               passages
            </span>
          </div>
        </div>
        <div className="knowledge-upload">
          <select
            aria-label="Source visibility"
            value={scope}
            onChange={(event) => setScope(event.target.value)}
          >
            <option value="private">Only me</option>
            <option value="team">Team</option>
          </select>
          <label className={`primary upload-inline ${busy ? "busy" : ""}`}>
            <Upload size={15} />
            {busy ? "Processing…" : "Import sources"}
            <input
              type="file"
              multiple
              disabled={busy}
              accept=".pdf,.docx,.txt,.md,.csv,.xlsx,.json"
              aria-label="Import sources"
              onChange={async (event) => {
                const files = Array.from(event.target.files || []);
                event.target.value = "";
                setBusy(true);
                setError("");
                setNotice("");
                try {
                  for (const file of files) {
                    const data = new FormData();
                    data.append("file", file);
                    data.append("scope", scope);
                    await api("/knowledge/sources", {
                      method: "POST",
                      body: data,
                    });
                  }
                  setNotice(`Received ${countLabel(files.length, 'source')} for processing.`);
                  refresh();
                } catch (error) {
                  setError((error as Error).message);
                } finally {
                  setBusy(false);
                }
              }}
            />
          </label>
        </div>
      </section>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="success" role="status">
          {notice}
        </p>
      )}
      <form
        className="knowledge-search"
        onSubmit={async (event) => {
          event.preventDefault();
          setBusy(true);
          setError("");
          try {
            setMatches(
              (await post("/knowledge/search", { query, limit: 10 })).matches,
            );
          } catch (error) {
            setError((error as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <label>
          <Search size={17} />
          <input
            aria-label="Search document text"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search indexed text by keyword…"
            required
          />
        </label>
        <button className="primary" disabled={busy || !query.trim()}>
          Search sources
        </button>
        {matches !== null && (
          <button
            type="button"
            className="text-button"
            onClick={() => setMatches(null)}
          >
            Back to sources
          </button>
        )}
      </form>
      {matches !== null ? (
        <div className="knowledge-results">
          <p className="field-hint">
            Keyword search returned {matches.length}{" "}
             passages. Select one to inspect its citation. Current source permissions apply.
          </p>
          {matches.map((match) => (
            <button
              className="knowledge-result"
              key={match.id}
              onClick={async () => {
                try {
                  setSelected(await api(`/knowledge/chunks/${match.id}`));
                } catch (error) {
                  setError((error as Error).message);
                }
              }}
            >
              <div>
                <FileText size={17} />
                <strong>{match.name}</strong>
                <small>{match.label}</small>
              </div>
              <p>{match.text}</p>
              <code>{match.citation}</code>
            </button>
          ))}
          {!matches.length && (
            <div className="content-empty">
              No passages found. Try different keywords or wait for indexing.
            </div>
          )}
        </div>
      ) : (
        <div className="knowledge-sources">
          {sources.map((source) => {
            const editable =
              source.owner_id === user.user_id ||
              (source.scope === "team" && user.role === "admin");
            return (
              <article className="knowledge-source" key={source.id}>
                <div className="source-symbol">
                  <FileText size={22} />
                </div>
                <div className="source-main">
                  <h3>{source.name}</h3>
                  <p>
                    {(source.bytes / 1024).toFixed(1)} KB ·{" "}
                    {countLabel(source.chunk_count || 0, 'passage')} ·{" "}
                    {source.scope === "team" ? "Team" : "Private"}
                  </p>
                  <small>
                    {date(source.created_at)} · SHA-256{" "}
                    {source.sha256?.slice(0, 12)}
                  </small>
                  {source.error && <p className="error">{source.error}</p>}
                </div>
                <span className={`knowledge-status ${source.status}`}>
                  {labels[source.status] || source.status}
                </span>
                <div className="source-actions">
                  <a
                    className="icon-button"
                    href={`/api/knowledge/sources/${source.id}/download`}
                    download
                    aria-label={`Download source ${source.name}`}
                  >
                    <Download size={16} />
                  </a>
                  {editable && (
                    <>
                      <button
                        className="icon-button"
                        disabled={busy || source.status === "processing"}
                        aria-label={`Change sharing ${source.name}`}
                        title={
                          source.scope === "team" ? "Make private" : "Share with team"
                        }
                        onClick={() =>
                          action(`/knowledge/sources/${source.id}`, "PATCH", {
                            scope: source.scope === "team" ? "private" : "team",
                          })
                        }
                      >
                        <Share2 size={16} />
                      </button>
                      <button
                        className="icon-button"
                        disabled={busy || source.status === "processing"}
                        aria-label={`Reprocess ${source.name}`}
                        onClick={() =>
                          action(`/knowledge/sources/${source.id}/retry`)
                        }
                      >
                        <RefreshCw size={16} />
                      </button>
                      <button
                        className="icon-button danger"
                        disabled={busy}
                        aria-label={`Delete source ${source.name}`}
                        onClick={() => {
                          if (
                            window.confirm(
                              `Delete “${source.name}” and its search index?`,
                            )
                          )
                            action(`/knowledge/sources/${source.id}`, "DELETE");
                        }}
                      >
                        <Trash2 size={16} />
                      </button>
                    </>
                  )}
                </div>
              </article>
            );
          })}
          {!sources.length && (
            <div className="content-empty">
              <BookOpen size={35} />
              <h3>Add your first source</h3>
              <p>
                PDF, Word, text, Markdown, CSV, Excel and JSON. Up to 20 MB per file.
              </p>
            </div>
          )}
        </div>
      )}
      <p className="field-hint">
        A running worker processes files. You can retry failures. Scanned PDFs require OCR. Search uses a term index. Shared tasks can only access shared sources.
      </p>
      {selected && (
        <Modal title={selected.name} close={() => setSelected(null)}>
          <div className="knowledge-citation">
            <p>{selected.label}</p>
            <pre>{selected.text}</pre>
            <code>{selected.citation}</code>
            <p className="field-hint">Text SHA-256: {selected.sha256}</p>
            <a
              className="secondary"
              href={`/api/knowledge/sources/${selected.source_id}/download`}
              download
            >
              <Download size={14} />
              Download source
            </a>
          </div>
        </Modal>
      )}
    </div>
  );
}
