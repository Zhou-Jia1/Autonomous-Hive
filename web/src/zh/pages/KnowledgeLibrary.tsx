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
  queued: "等待解析",
  processing: "正在解析",
  ready: "可检索",
  failed: "解析失败",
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
          <h2>让资料成为可引用的知识</h2>
          <p>
            导入文档后，蜂巢会提取正文并建立检索索引。工蜂按任务范围取用片段，保留文件、页码和来源引用。
          </p>
          <div className="knowledge-counts">
            <span>{sources.length} 份资料</span>
            <span>
              {sources.filter((source) => source.status === "ready").length}{" "}
              份可检索
            </span>
            <span>
              {sources.reduce(
                (count, source) => count + (source.chunk_count || 0),
                0,
              )}{" "}
              个正文片段
            </span>
          </div>
        </div>
        <div className="knowledge-upload">
          <select
            aria-label="知识资料可见范围"
            value={scope}
            onChange={(event) => setScope(event.target.value)}
          >
            <option value="private">仅自己</option>
            <option value="team">团队共享</option>
          </select>
          <label className={`primary upload-inline ${busy ? "busy" : ""}`}>
            <Upload size={15} />
            {busy ? "处理中…" : "导入知识资料"}
            <input
              type="file"
              multiple
              disabled={busy}
              accept=".pdf,.docx,.txt,.md,.csv,.xlsx,.json"
              aria-label="导入知识资料"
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
                  setNotice(`已接收 ${files.length} 份资料，正在排队解析。`);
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
            aria-label="检索知识正文"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="输入关键词，检索已解析资料的正文…"
            required
          />
        </label>
        <button className="primary" disabled={busy || !query.trim()}>
          检索资料
        </button>
        {matches !== null && (
          <button
            type="button"
            className="text-button"
            onClick={() => setMatches(null)}
          >
            返回资料列表
          </button>
        )}
      </form>
      {matches !== null ? (
        <div className="knowledge-results">
          <p className="field-hint">
            基于关键词索引检索，返回 {matches.length}{" "}
            个片段。点击片段查看引用，来源权限以当前状态为准。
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
              未找到匹配片段，请调整关键词或等待资料解析完成。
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
                    {source.chunk_count || 0} 个片段 ·{" "}
                    {source.scope === "team" ? "团队共享" : "私有"}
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
                    aria-label={`下载知识资料 ${source.name}`}
                  >
                    <Download size={16} />
                  </a>
                  {editable && (
                    <>
                      <button
                        className="icon-button"
                        disabled={busy || source.status === "processing"}
                        aria-label={`切换共享 ${source.name}`}
                        title={
                          source.scope === "team" ? "转为私有" : "共享到团队"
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
                        aria-label={`重新解析 ${source.name}`}
                        onClick={() =>
                          action(`/knowledge/sources/${source.id}/retry`)
                        }
                      >
                        <RefreshCw size={16} />
                      </button>
                      <button
                        className="icon-button danger"
                        disabled={busy}
                        aria-label={`删除知识资料 ${source.name}`}
                        onClick={() => {
                          if (
                            window.confirm(
                              `删除资料「${source.name}」及其检索索引？`,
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
              <h3>从一份资料开始</h3>
              <p>
                支持 PDF、Word、文本、Markdown、CSV、Excel 和 JSON。单份最多 20
                MB。
              </p>
            </div>
          )}
        </div>
      )}
      <p className="field-hint">
        资料解析由运行中的 Worker 完成，失败可重试。扫描 PDF 需要 OCR
        能力；当前检索为词项索引。团队共享任务只使用已共享资料。
      </p>
      {selected && (
        <Modal title={selected.name} close={() => setSelected(null)}>
          <div className="knowledge-citation">
            <p>{selected.label}</p>
            <pre>{selected.text}</pre>
            <code>{selected.citation}</code>
            <p className="field-hint">正文摘要 SHA-256：{selected.sha256}</p>
            <a
              className="secondary"
              href={`/api/knowledge/sources/${selected.source_id}/download`}
              download
            >
              <Download size={14} />
              下载来源文件
            </a>
          </div>
        </Modal>
      )}
    </div>
  );
}
