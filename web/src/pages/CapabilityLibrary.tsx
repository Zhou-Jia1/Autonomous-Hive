import { countLabel } from '../count';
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
  builtin: "Built-in",
  mcp: "MCP",
  custom: "Custom",
};
const availability: Record<string, string> = {
  ready: "Runnable",
  candidate: "Pending verification",
  revoked: "Revoked",
  dependency_missing: "Runtime required",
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
          <span className="eyebrow">Hive capabilities</span>
          <h2>Discover tools as you work</h2>
          <p>
            Workers find tools for file operations, external services and more. Connect a service or verify a new method to make it available.
          </p>
          <div className="capability-totals">
            <span>
              <strong>{items.filter((item) => item.available).length}</strong>{" "}
              Ready to run
            </span>
            <span>
              <strong>
                {items.filter((item) => item.source === "custom").length}
              </strong>{" "}
              Custom tools
            </span>
            <span>
              <strong>
                {items.filter((item) => item.source === "mcp").length}
              </strong>{" "}
              MCP tools
            </span>
          </div>
        </div>
        <div className="capability-entrypoints">
          <button className="primary" onClick={() => setEditing(null)}>
            <Plus size={16} />
            New capability
          </button>
          <button className="secondary" onClick={() => setImporting("openapi")}>
            <Layers3 size={16} />Import OpenAPI
          </button>
          <button className="secondary" onClick={() => setImporting("package")}>
            <Upload size={16} />
            Import bundle
          </button>
          <button className="text-button" onClick={openMCP}>
            <Plug size={16} />
            Connect MCP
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
            aria-label="Search capabilities"
            placeholder="Search capabilities, tools or services…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
        <select
          aria-label="Source"
          value={source}
          onChange={(event) => setSource(event.target.value)}
        >
          <option value="">All sources</option>
          {Object.entries(sourceLabels).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </select>
        <select
          aria-label="Status"
          value={state}
          onChange={(event) => setState(event.target.value)}
        >
          <option value="">All statuses</option>
          {Object.entries(availability).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </select>
      </div>
      <div className="capability-categories" role="group" aria-label="Category">
        <button
          aria-pressed={!category}
          className={!category ? "active" : ""}
          onClick={() => setCategory("")}
        >
          All capabilities <small>{items.length}</small>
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
          {loading ? "Loading capabilities…" : `Found ${countLabel(filtered.length, 'capability', 'capabilities')}`}
        </span>
        {items.some((item) => item.source === "custom") && (
          <button className="text-button" disabled={busy} onClick={exportAll}>
            <Download size={14} />
            Export custom bundle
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
                  <span>{item.scope === "team" ? "Team" : "Only me"}</span>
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
                    ? `${countLabel(item.usage.calls, 'call')} · ${item.usage.completed} completed`
                    : "No calls yet"}
                </span>
                <button
                  className="text-button"
                  aria-label={`View ${item.title}`}
                  onClick={() => setSelected(item.name)}
                >
                  View details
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
          <h3>No matching capabilities</h3>
          <p>Change your search or add tools with MCP, OpenAPI or a custom capability.</p>
          <button
            className="secondary"
            onClick={() => {
              setQuery("");
              setCategory("");
              setSource("");
              setState("");
            }}
          >
            Clear filters
          </button>
        </div>
      )}
      <p className="field-hint">
        Only granted capabilities are available to workers. Custom tools must pass verification. Calls, receipts and outcomes are recorded.
        {catalogue.usage_window}.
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
              "Candidate saved. Verify again after configuration changes. Select permitted tools under Grants.",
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
                ? "Verification passed. Capability enabled."
                : "Verification failed. Check the results and update the configuration.",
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
              `Imported ${countLabel(count, 'candidate')}. Add test cases and verify each one before making it available to workers.`,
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
          {item.read_only && <span>Read-only</span>}
        </div>
        {item.requirements.map((entry: Entity) => (
          <p className={entry.ready ? "field-hint" : "notice"} key={entry.name}>
            {entry.ready ? "Ready" : "Setup required"} · {entry.name}
          </p>
        ))}
        <details open>
          <summary>Input contract</summary>
          <JsonBlock value={item.input_schema} />
        </details>
        {item.output_schema && (
          <details>
            <summary>Output contract</summary>
            <JsonBlock value={item.output_schema} />
          </details>
        )}
        {item.source === "custom" && (
          <>
            <details>
              <summary>Execution settings</summary>
              <JsonBlock value={item.configuration} />
            </details>
            <details>
              <summary>Test cases and results</summary>
              <JsonBlock
                value={{
                  test_cases: item.test_cases,
                  evaluations: item.evaluations,
                }}
              />
            </details>
            <details>
              <summary>Recent calls (up to 20)</summary>
              {operations.length ? (
                operations.map((operation) => (
                  <p key={operation.id}>
                    {date(operation.created_at)} · {operation.status}
                    <br />
                    {operation.receipt?.summary || operation.error}
                  </p>
                ))
              ) : (
                <p className="field-hint">No calls visible to this account.</p>
              )}
            </details>
            <p className="field-hint">
              Exports omit credential references but include custom code and test data. Check who can receive them.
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
                Edit capability
              </button>
              <button className="secondary" onClick={evaluate}>
                Run verification
              </button>
              {item.status !== "revoked" && (
                <button
                  className="text-button danger"
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    try {
                      await post(`/capabilities/${item.id}/revoke`);
                      onNotice("Capability revoked.");
                      refresh();
                      close();
                    } catch (error) {
                      setError((error as Error).message);
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  Revoke capability
                </button>
              )}
            </>
          )}
          {item.source === "custom" && (
            <button className="secondary" disabled={busy} onClick={exportOne}>
              <Download size={14} />
              Export capability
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
              Configure MCP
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
            "A bundle must have version 1 and an array of 1–300 capabilities.",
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
          ? "Enter a valid JSON document."
          : (error as Error).message,
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title={kind === "openapi" ? "Import capabilities from OpenAPI" : "Import bundle"}
      close={close}
      busy={busy}
    >
      <div className="capability-import">
        <p className="field-hint">
          {kind === "openapi"
            ? "Upload or paste an OpenAPI 3.0 or 3.1 JSON document. Preview flags unsupported endpoints. Import does not contact the service."
            : "Import a bundle from another Hive instance. Each candidate requires separate verification."}
        </p>
        <label className="upload-inline secondary">
          Choose JSON file
          <input
            type="file"
            accept=".json,application/json"
            onChange={async (event) => {
              const file = event.target.files?.[0];
              if (!file) return;
              if (file.size > (kind === "openapi" ? 2000000 : 5000000)) {
                setError("File exceeds the size limit.");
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
                Name prefix
                <input
                  value={prefix}
                  onChange={(event) => {
                    setPrefix(event.target.value);
                    clear();
                  }}
                />
              </label>
              <label>
                Visibility
                <select
                  value={scope}
                  onChange={(event) => {
                    setScope(event.target.value);
                    clear();
                  }}
                >
                  <option value="private">Only me</option>
                  <option value="team">Team</option>
                </select>
              </label>
            </div>
            <label>
              Base URL (optional)
              <input
                type="url"
                value={base}
                placeholder="Leave blank to use the document’s servers"
                onChange={(event) => {
                  setBase(event.target.value);
                  clear();
                }}
              />
            </label>
            <label>
              Credential (optional)
              <select
                value={credential}
                onChange={(event) => {
                  setCredential(event.target.value);
                  clear();
                }}
              >
                <option value="">No credential</option>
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
          JSON document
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
          {busy ? "Processing…" : "Preview capabilities"}
        </button>
        {preview && (
          <div className="capability-import-preview">
            <h3>
              Select capabilities ({selected.length} / {preview.operations.length}
              )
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
              Import {countLabel(selected.length, 'candidate')}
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
