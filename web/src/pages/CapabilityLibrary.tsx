import { useEffect, useState } from "react";
import {
  ArrowUpRight,
  Box,
  Check,
  Code2,
  Database,
  Download,
  FileText,
  FolderOpen,
  Globe,
  Layers3,
  Plug,
  Plus,
  Search,
  Sparkles,
  Upload,
  Wrench,
} from "lucide-react";
import { api, date, post } from "../api";
import type { Entity } from "../api";
import { Modal } from "../components/ui";
import { JsonBlock } from "../components/NodeInspector";
import { EvaluationForm, ResourceForm } from "./Resources";

const sourceLabels: Record<string, string> = {
  builtin: "内置",
  mcp: "MCP",
  custom: "自定义",
};
const availability: Record<string, string> = {
  ready: "可执行",
  candidate: "待验证",
  revoked: "已撤销",
  dependency_missing: "需要执行环境",
};
const icons: Record<string, typeof Box> = {
  research: Globe,
  files: FolderOpen,
  data: Database,
  documents: FileText,
  integration: Plug,
  development: Code2,
  discovery: Sparkles,
  mcp: Plug,
};

function download(value: unknown, name: string) {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }),
  );
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function CapabilityLibrary({
  revision,
  refresh,
  user,
  openMCP,
}: {
  revision: number;
  refresh: () => void;
  user: Entity;
  openMCP: () => void;
}) {
  const [catalogue, setCatalogue] = useState<Entity>({
    items: [],
    categories: [],
  });
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [source, setSource] = useState("");
  const [state, setState] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [editing, setEditing] = useState<Entity | null | undefined>(undefined);
  const [evaluating, setEvaluating] = useState<Entity | null>(null);
  const [importing, setImporting] = useState<"openapi" | "package" | null>(
    null,
  );
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let live = true;
    api("/capabilities/catalog")
      .then((data) => {
        if (live) {
          setCatalogue(data);
          setError("");
        }
      })
      .catch((error) => {
        if (live) setError(error.message);
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [revision]);
  const items: Entity[] = catalogue.items;
  const filtered = items.filter(
    (item) =>
      (!category || item.category === category) &&
      (!source || item.source === source) &&
      (!state || item.availability === state) &&
      (!query ||
        `${item.title} ${item.name} ${item.summary || ""} ${item.description} ${item.category}`
          .toLowerCase()
          .includes(query.toLowerCase())),
  );
  const detail = items.find((item) => item.name === selected);
  async function exportAll() {
    setBusy(true);
    setError("");
    try {
      const packages = await Promise.all(
        items
          .filter((item) => item.source === "custom")
          .map((item) => api(`/capabilities/${item.id}/export`)),
      );
      download(
        {
          version: 1,
          capabilities: packages.flatMap((item) => item.capabilities),
        },
        "hive-capabilities.json",
      );
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="capability-library">
      <section className="capability-intro">
        <div>
          <span className="eyebrow">蜂巢能力网络</span>
          <h2>按任务发现，按需扩展</h2>
          <p>
            从文件处理到业务系统，让工蜂找到合适的工具。接入新的服务和验证过的方法后，能力会持续进入这张网络。
          </p>
          <div className="capability-totals">
            <span>
              <strong>{items.filter((item) => item.available).length}</strong>{" "}
              可执行能力
            </span>
            <span>
              <strong>
                {items.filter((item) => item.source === "custom").length}
              </strong>{" "}
              自定义能力
            </span>
            <span>
              <strong>
                {items.filter((item) => item.source === "mcp").length}
              </strong>{" "}
              MCP 工具
            </span>
          </div>
        </div>
        <div className="capability-entrypoints">
          <button className="primary" onClick={() => setEditing(null)}>
            <Plus size={16} />
            新建能力
          </button>
          <button className="secondary" onClick={() => setImporting("openapi")}>
            <Layers3 size={16} />从 OpenAPI 扩展
          </button>
          <button className="secondary" onClick={() => setImporting("package")}>
            <Upload size={16} />
            导入能力包
          </button>
          <button className="text-button" onClick={openMCP}>
            <Plug size={16} />
            连接 MCP 服务
            <ArrowUpRight size={13} />
          </button>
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
      <div className="capability-filters">
        <label className="capability-search">
          <Search size={17} />
          <input
            aria-label="搜索能力"
            placeholder="搜索能力、工具名称或服务…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
        <select
          aria-label="能力来源"
          value={source}
          onChange={(event) => setSource(event.target.value)}
        >
          <option value="">全部来源</option>
          {Object.entries(sourceLabels).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </select>
        <select
          aria-label="能力状态"
          value={state}
          onChange={(event) => setState(event.target.value)}
        >
          <option value="">全部状态</option>
          {Object.entries(availability).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </select>
      </div>
      <div className="capability-categories" role="group" aria-label="能力分类">
        <button
          aria-pressed={!category}
          className={!category ? "active" : ""}
          onClick={() => setCategory("")}
        >
          全部能力 <small>{items.length}</small>
        </button>
        {catalogue.categories.map((item: Entity) => {
          const count = items.filter(
            (tool) => tool.category === item.id,
          ).length;
          return (
            <button
              key={item.id}
              aria-pressed={category === item.id}
              className={category === item.id ? "active" : ""}
              onClick={() => setCategory(item.id)}
            >
              {item.label}
              <small>{count}</small>
            </button>
          );
        })}
      </div>
      <div className="capability-results-heading">
        <span>
          {loading ? "正在读取能力网络…" : `找到 ${filtered.length} 项能力`}
        </span>
        {items.some((item) => item.source === "custom") && (
          <button className="text-button" disabled={busy} onClick={exportAll}>
            <Download size={14} />
            导出自定义能力包
          </button>
        )}
      </div>
      <div className="capability-grid">
        {filtered.map((item) => {
          const Icon = icons[item.category] || Wrench;
          return (
            <article
              className="capability-card"
              key={`${item.source}:${item.id || item.name}`}
            >
              <div className="capability-card-top">
                <span className={`capability-icon category-${item.category}`}>
                  <Icon size={21} />
                </span>
                <span className={`capability-state ${item.availability}`}>
                  {availability[item.availability] || item.availability}
                </span>
              </div>
              <h3>{item.title}</h3>
              <code>{item.name}</code>
              <p>{item.summary || item.description}</p>
              <div className="capability-card-tags">
                <span>{sourceLabels[item.source]}</span>
                {item.scope && (
                  <span>{item.scope === "team" ? "团队共享" : "仅自己"}</span>
                )}
                {item.requirements
                  .filter((entry: Entity) => !entry.ready)
                  .map((entry: Entity) => (
                    <span key={entry.name}>{entry.name}</span>
                  ))}
              </div>
              <footer>
                <span>
                  {item.usage.calls
                    ? `${item.usage.calls} 次调用 · ${item.usage.completed} 次完成`
                    : "尚无调用记录"}
                </span>
                <button
                  className="text-button"
                  aria-label={`查看 ${item.title}`}
                  onClick={() => setSelected(item.name)}
                >
                  查看详情
                  <ArrowUpRight size={13} />
                </button>
              </footer>
            </article>
          );
        })}
      </div>
      {!loading && !filtered.length && (
        <div className="capability-empty">
          <Search size={30} />
          <h3>没有匹配的能力</h3>
          <p>调整关键词，或从 MCP、OpenAPI 和自定义能力接入所需工具。</p>
          <button
            className="secondary"
            onClick={() => {
              setQuery("");
              setCategory("");
              setSource("");
              setState("");
            }}
          >
            清除筛选
          </button>
        </div>
      )}
      <p className="field-hint">
        工蜂只会使用长期授权允许的能力。自定义能力通过真实验证后开放；工具调用、回执和成功记录持续保留。
        {catalogue.usage_window}。
      </p>
      {detail && (
        <CapabilityDetail
          item={detail}
          user={user}
          close={() => setSelected(null)}
          edit={() => {
            setSelected(null);
            setEditing(detail);
          }}
          evaluate={() => {
            setSelected(null);
            setEvaluating(detail);
          }}
          refresh={refresh}
          openMCP={openMCP}
          onNotice={setNotice}
        />
      )}
      {editing !== undefined && (
        <ResourceForm
          page="capabilities"
          endpoint="capabilities"
          item={editing}
          close={() => setEditing(undefined)}
          done={() => {
            setEditing(undefined);
            setNotice(
              "候选能力已保存，配置改变后需要重新验证。请在长期授权中选择允许使用的工具。",
            );
            refresh();
          }}
        />
      )}
      {evaluating && (
        <EvaluationForm
          page="capabilities"
          item={evaluating}
          close={() => setEvaluating(null)}
          done={(result) => {
            setEvaluating(null);
            setNotice(
              result.status === "active"
                ? "验证通过，能力已启用。"
                : "验证未通过，请查看结果后调整配置。",
            );
            refresh();
          }}
        />
      )}
      {importing && (
        <CapabilityImport
          kind={importing}
          close={() => setImporting(null)}
          done={(count) => {
            setImporting(null);
            setNotice(
              `已导入 ${count} 项候选能力。添加验证用例并运行验证后，才能向工蜂开放。`,
            );
            refresh();
          }}
        />
      )}
    </div>
  );
}

function CapabilityDetail({
  item,
  user,
  close,
  edit,
  evaluate,
  refresh,
  openMCP,
  onNotice,
}: {
  item: Entity;
  user: Entity;
  close: () => void;
  edit: () => void;
  evaluate: () => void;
  refresh: () => void;
  openMCP: () => void;
  onNotice: (message: string) => void;
}) {
  const [operations, setOperations] = useState<Entity[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const writable =
    item.source === "custom" &&
    (item.owner_id === user.user_id ||
      (item.scope === "team" && user.role === "admin"));
  useEffect(() => {
    let live = true;
    if (item.source === "custom")
      api<Entity[]>(`/capabilities/${item.id}/usage`)
        .then((data) => {
          if (live) setOperations(data);
        })
        .catch((error) => {
          if (live) setError(error.message);
        });
    return () => {
      live = false;
    };
  }, [item.id, item.source]);
  async function exportOne() {
    setBusy(true);
    try {
      download(
        await api(`/capabilities/${item.id}/export`),
        `${item.name}.json`,
      );
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal title={item.title} close={close} busy={busy}>
      <div className="capability-detail">
        <code>{item.name}</code>
        <p>{item.description}</p>
        <div className="capability-card-tags">
          <span>{sourceLabels[item.source]}</span>
          <span>{availability[item.availability]}</span>
          {item.read_only && <span>只读</span>}
        </div>
        {item.requirements.map((entry: Entity) => (
          <p className={entry.ready ? "field-hint" : "notice"} key={entry.name}>
            {entry.ready ? "已就绪" : "需要配置"} · {entry.name}
          </p>
        ))}
        <details open>
          <summary>输入契约</summary>
          <JsonBlock value={item.input_schema} />
        </details>
        {item.output_schema && (
          <details>
            <summary>输出契约</summary>
            <JsonBlock value={item.output_schema} />
          </details>
        )}
        {item.source === "custom" && (
          <>
            <details>
              <summary>执行配置</summary>
              <JsonBlock value={item.configuration} />
            </details>
            <details>
              <summary>验证用例与结果</summary>
              <JsonBlock
                value={{
                  test_cases: item.test_cases,
                  evaluations: item.evaluations,
                }}
              />
            </details>
            <details>
              <summary>近期调用记录（最多 20 条）</summary>
              {operations.length ? (
                operations.map((operation) => (
                  <p key={operation.id}>
                    {date(operation.created_at)} · {operation.status}
                    <br />
                    {operation.receipt?.summary || operation.error}
                  </p>
                ))
              ) : (
                <p className="field-hint">尚无当前身份可见的调用记录。</p>
              )}
            </details>
            <p className="field-hint">
              导出会去掉独立凭据引用。自定义代码和验证数据会保留，请按共享范围选择接收方。
            </p>
          </>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="capability-detail-actions">
          {writable && (
            <>
              <button className="primary" onClick={edit}>
                编辑能力
              </button>
              <button className="secondary" onClick={evaluate}>
                运行验证
              </button>
              {item.status !== "revoked" && (
                <button
                  className="text-button danger"
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    try {
                      await post(`/capabilities/${item.id}/revoke`);
                      onNotice("能力已撤销。");
                      refresh();
                      close();
                    } catch (error) {
                      setError((error as Error).message);
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  撤销能力
                </button>
              )}
            </>
          )}
          {item.source === "custom" && (
            <button className="secondary" disabled={busy} onClick={exportOne}>
              <Download size={14} />
              导出能力
            </button>
          )}
          {item.source === "mcp" && (
            <button
              className="secondary"
              onClick={() => {
                close();
                openMCP();
              }}
            >
              设置 MCP 服务
            </button>
          )}
        </div>
      </div>
    </Modal>
  );
}

function CapabilityImport({
  kind,
  close,
  done,
}: {
  kind: "openapi" | "package";
  close: () => void;
  done: (count: number) => void;
}) {
  const [text, setText] = useState("");
  const [prefix, setPrefix] = useState("service");
  const [base, setBase] = useState("");
  const [credential, setCredential] = useState("");
  const [credentials, setCredentials] = useState<Entity[]>([]);
  const [scope, setScope] = useState("private");
  const [preview, setPreview] = useState<Entity | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (kind === "openapi")
      api<Entity[]>("/credentials")
        .then(setCredentials)
        .catch((error) => setError(error.message));
  }, [kind]);
  function clear() {
    setPreview(null);
    setSelected([]);
  }
  async function inspect() {
    setError("");
    setBusy(true);
    clear();
    try {
      const document = JSON.parse(text);
      let result: Entity;
      if (kind === "openapi")
        result = await post("/capabilities/openapi/preview", {
          document,
          prefix,
          base_url: base || null,
          credential_id: credential || null,
          scope,
        });
      else {
        if (
          document.version !== 1 ||
          !Array.isArray(document.capabilities) ||
          !document.capabilities.length ||
          document.capabilities.length > 300
        )
          throw new Error(
            "能力包需要 version: 1 和 1 至 300 项 capabilities 数组。",
          );
        result = {
          operations: document.capabilities.map((candidate: Entity) => ({
            candidate,
          })),
          warnings: [],
        };
      }
      setPreview(result);
      setSelected(
        result.operations.map((entry: Entity) => entry.candidate.name),
      );
    } catch (error) {
      setError(
        error instanceof SyntaxError
          ? "请提供有效的 JSON 文档。"
          : (error as Error).message,
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title={kind === "openapi" ? "从 OpenAPI 扩展能力" : "导入能力包"}
      close={close}
      busy={busy}
    >
      <div className="capability-import">
        <p className="field-hint">
          {kind === "openapi"
            ? "上传 OpenAPI 3.0 / 3.1 JSON 或粘贴内容。预览会标明不支持的接口；导入时不会调用服务。"
            : "导入其他蜂巢导出的能力包。所有项目作为候选导入，独立验证后启用。"}
        </p>
        <label>
          选择 JSON 文件
          <input
            type="file"
            accept=".json,application/json"
            onChange={async (event) => {
              const file = event.target.files?.[0];
              if (!file) return;
              if (file.size > (kind === "openapi" ? 2000000 : 5000000)) {
                setError("文件超过允许的大小。");
                return;
              }
              setText(await file.text());
              clear();
            }}
          />
        </label>
        {kind === "openapi" && (
          <>
            <div className="form-grid">
              <label>
                能力名称前缀
                <input
                  value={prefix}
                  onChange={(event) => {
                    setPrefix(event.target.value);
                    clear();
                  }}
                />
              </label>
              <label>
                可见范围
                <select
                  value={scope}
                  onChange={(event) => {
                    setScope(event.target.value);
                    clear();
                  }}
                >
                  <option value="private">仅自己</option>
                  <option value="team">团队共享</option>
                </select>
              </label>
            </div>
            <label>
              服务基础地址（可选）
              <input
                type="url"
                value={base}
                placeholder="留空使用文档 servers 地址"
                onChange={(event) => {
                  setBase(event.target.value);
                  clear();
                }}
              />
            </label>
            <label>
              服务凭据（可选）
              <select
                value={credential}
                onChange={(event) => {
                  setCredential(event.target.value);
                  clear();
                }}
              >
                <option value="">不使用服务凭据</option>
                {credentials.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </select>
            </label>
          </>
        )}
        <label>
          JSON 文档
          <textarea
            className="code-input"
            rows={9}
            value={text}
            onChange={(event) => {
              setText(event.target.value);
              clear();
            }}
            placeholder={
              kind === "openapi"
                ? '{"openapi":"3.1.0","info":...,"servers":...,"paths":...}'
                : '{"version":1,"capabilities":[...]}'
            }
          />
        </label>
        <button
          className="secondary"
          disabled={busy || !text.trim()}
          onClick={inspect}
        >
          <Search size={15} />
          {busy ? "处理中…" : "预览能力"}
        </button>
        {preview && (
          <div className="capability-import-preview">
            <h3>
              选择要导入的能力（{selected.length} / {preview.operations.length}
              ）
            </h3>
            {preview.operations.map((entry: Entity, index: number) => (
              <label
                className="checkbox-field"
                key={`${entry.candidate.name}:${index}`}
              >
                <input
                  type="checkbox"
                  checked={selected.includes(entry.candidate.name)}
                  onChange={(event) =>
                    setSelected(
                      event.target.checked
                        ? [...selected, entry.candidate.name]
                        : selected.filter(
                            (name) => name !== entry.candidate.name,
                          ),
                    )
                  }
                />
                <span>
                  <strong>{entry.candidate.name}</strong>
                  <small>
                    {entry.operation || entry.candidate.description}
                  </small>
                </span>
              </label>
            ))}
            {preview.warnings.map((warning: Entity, index: number) => (
              <p className="notice" key={index}>
                {warning.operation}
                <br />
                {warning.reason}
              </p>
            ))}
            <button
              className="primary"
              disabled={busy || !selected.length}
              onClick={async () => {
                setBusy(true);
                setError("");
                try {
                  const result = await post("/capabilities/import", {
                    version: 1,
                    capabilities: preview.operations
                      .filter((entry: Entity) =>
                        selected.includes(entry.candidate.name),
                      )
                      .map((entry: Entity) => entry.candidate),
                  });
                  done(result.items.length);
                } catch (error) {
                  setError((error as Error).message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              <Check size={16} />
              导入 {selected.length} 项候选能力
            </button>
          </div>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </div>
    </Modal>
  );
}
