import { countLabel } from '../count';
import { useEffect, useState } from "react";
import { Check, Plug, Plus, RefreshCw, Settings2, Trash2 } from "lucide-react";
import { api, date, post } from "../api";
import type { Entity } from "../api";
import { Modal } from "../components/ui";

const stages: Record<string, string> = {
  worker: "Autonomous workers",
  workflow: "Workflow steps",
  verifier: "Reviewer",
  diagnostic: "Diagnostic worker",
};
const modes: Record<string, string> = {
  orchestrated: "Orchestrated",
  hybrid: "Hybrid",
  hive: "Hive",
  colony: "Colony",
};
const transports: Record<string, string> = {
  streamable_http: "HTTP",
  sse: "SSE",
  stdio: "STDIO",
};

export function MCPSettings({
  revision,
  refresh,
  user,
}: {
  revision: number;
  refresh: () => void;
  user: Entity;
}) {
  const [servers, setServers] = useState<Entity[]>([]);
  const [editing, setEditing] = useState<Entity | null | undefined>(undefined);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  useEffect(() => {
    let live = true;
    api<Entity[]>("/mcp/servers")
      .then((items) => {
        if (live) setServers(items);
      })
      .catch((error) => {
        if (live) setError(error.message);
      });
    return () => {
      live = false;
    };
  }, [revision]);

  async function action(
    server: Entity,
    body?: Entity,
    discover = false,
    remove = false,
  ) {
    setBusy(server.id);
    setError("");
    setNotice("");
    try {
      const result = discover
        ? await post(`/mcp/servers/${server.id}/discover`)
        : await api(
            `/mcp/servers/${server.id}${remove ? "" : `?version=${server.version}`}`,
            {
              method: remove ? "DELETE" : "PATCH",
              ...(remove ? {} : { body: JSON.stringify(body) }),
            },
          );
      setServers((items) =>
        remove
          ? items.filter((item) => item.id !== server.id)
          : items.map((item) => (item.id === server.id ? result : item)),
      );
      setNotice(
        discover
          ? `Test passed. Found ${countLabel(result.tools.length, 'tool')}. Select the tools workers may use under Grants.`
          : remove
            ? "MCP server deleted."
            : "MCP settings updated.",
      );
      refresh();
    } catch (error) {
      setError((error as Error).message);
      refresh();
    } finally {
      setBusy("");
    }
  }
  return (
    <>
      <div className="mcp-intro">
        <Plug size={23} />
        <div>
          <strong>External tools for your workers</strong>
          <p>
            Connect a server, test it and select discovered tools under Grants. Narrow access further in each worker’s details.
          </p>
        </div>
      </div>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="success">
          {notice}
        </p>
      )}
      <div className="mcp-grid">
        <button className="mcp-add" onClick={() => setEditing(null)}>
          <Plus size={30} />
          <strong>Add MCP server</strong>
          <span>Streamable HTTP · SSE · STDIO</span>
        </button>
        {servers.map((server) => {
          const editable =
            server.owner_id === user.user_id ||
            (user.role === "admin" && server.scope === "team");
          const allowed = (tool: Entity) =>
            server.allowed_tools == null ||
            server.allowed_tools.includes(tool.name);
          return (
            <article
              className={`mcp-card ${!server.enabled ? "disabled" : ""}`}
              key={server.id}
            >
              <div className="mcp-card-heading">
                <div>
                  <Plug size={18} />
                  <h2>{server.name}</h2>
                  <span className="transport-tag">
                    {transports[server.transport]}
                  </span>
                </div>
                <button
                  role="switch"
                  aria-label={`Enable ${server.name}`}
                  aria-checked={server.enabled}
                  className={`toggle-switch ${server.enabled ? "on" : ""}`}
                  disabled={!editable || !!busy}
                  onClick={() => action(server, { enabled: !server.enabled })}
                >
                  <span />
                </button>
              </div>
              <div className="mcp-tool-count">
                <strong>{server.tools?.length || 0}</strong>  tools discovered{" "}
                <span className={`mcp-health ${server.discovery_status}`}>
                  {server.discovery_status === "ready"
                    ? "Last test passed"
                    : server.discovery_status === "error"
                      ? "Needs attention"
                      : "Not tested"}
                </span>
              </div>
              <p className="mcp-endpoint">
                {server.transport === "stdio"
                  ? `${server.command || ""} ${(server.args || []).join(" ")}`
                  : server.url}
              </p>
              {server.retrieval && (
                <p className="field-hint">
                  Web routing · Priority {server.retrieval.priority ?? 100}
                  {server.retrieval.search_tool ? ` · Search ${server.retrieval.search_tool}` : ""}
                  {server.retrieval.read_tool ? ` · Read ${server.retrieval.read_tool}` : ""}
                </p>
              )}
              <div className="mcp-scope">
                <small>Execution mode</small>
                <div>
                  {Object.entries(modes).map(([mode, label]) => (
                    <label key={mode}>
                      <input
                        type="checkbox"
                        checked={server.modes.includes(mode)}
                        disabled={!editable || !!busy}
                        onChange={(event) =>
                          action(server, {
                            modes: event.target.checked
                              ? [...server.modes, mode]
                              : server.modes.filter(
                                  (value: string) => value !== mode,
                                ),
                          })
                        }
                      />
                      {label}
                    </label>
                  ))}
                </div>
              </div>
              <div className="mcp-scope">
                <small>Available to these worker stages</small>
                <div>
                  {Object.entries(stages).map(([stage, label]) => (
                    <label key={stage}>
                      <input
                        type="checkbox"
                        checked={server.stages.includes(stage)}
                        disabled={!editable || !!busy}
                        onChange={(event) =>
                          action(server, {
                            stages: event.target.checked
                              ? [...server.stages, stage]
                              : server.stages.filter(
                                  (value: string) => value !== stage,
                                ),
                          })
                        }
                      />
                      {label}
                    </label>
                  ))}
                </div>
              </div>
              {server.tools?.length > 0 && (
                <details className="mcp-tool-list">
                  <summary>Tools and access</summary>
                  {server.tools.map((tool: Entity) => (
                    <label key={tool.name}>
                      <input
                        type="checkbox"
                        checked={allowed(tool)}
                        disabled={!editable || !!busy}
                        onChange={(event) =>
                          action(server, {
                            allowed_tools: event.target.checked
                              ? [
                                  ...server.tools
                                    .filter(allowed)
                                    .map((item: Entity) => item.name),
                                  tool.name,
                                ]
                              : server.tools
                                  .filter(allowed)
                                  .map((item: Entity) => item.name)
                                  .filter((name: string) => name !== tool.name),
                          })
                        }
                      />
                      <span>
                        <strong>{tool.name}</strong>
                        <small>{tool.description}</small>
                      </span>
                    </label>
                  ))}
                </details>
              )}
              {server.last_error && (
                <p className="error">{server.last_error}</p>
              )}
              <div className="mcp-card-footer">
                <small>
                  {server.last_checked_at
                    ? `Last checked ${date(server.last_checked_at)}`
                    : server.transport === "stdio"
                      ? "STDIO requires Docker and an image with the server installed"
                      : "Supports private and shared connections"}
                </small>
                {editable && (
                  <div>
                    <button
                      className="text-button"
                      disabled={!!busy}
                      onClick={() => action(server, undefined, true)}
                    >
                      <RefreshCw size={14} />
                      {busy === server.id ? "Processing…" : "Test and discover"}
                    </button>
                    <button
                      className="icon-button"
                      aria-label={`Edit ${server.name}`}
                      disabled={!!busy}
                      onClick={() => setEditing(server)}
                    >
                      <Settings2 size={16} />
                    </button>
                    <button
                      className="icon-button danger"
                      aria-label={`Delete ${server.name}`}
                      disabled={!!busy}
                      onClick={() => {
                        if (
                          window.confirm(
                            `Delete MCP server “${server.name}”? Existing call receipts will be retained.`,
                          )
                        )
                          action(server, undefined, false, true);
                      }}
                    >
                      <Trash2 size={16} />
                    </button>
                  </div>
                )}
              </div>
            </article>
          );
        })}
      </div>
      {editing !== undefined && (
        <MCPForm
          item={editing}
          close={() => setEditing(undefined)}
          done={() => {
            setEditing(undefined);
            setNotice("Connection saved. Select “Test and discover” to list tools.");
            refresh();
          }}
        />
      )}
    </>
  );
}

function MCPForm({
  item,
  close,
  done,
}: {
  item: Entity | null;
  close: () => void;
  done: () => void;
}) {
  const [fields, setFields] = useState<Entity>({
    name: item?.name || "",
    transport: item?.transport || "streamable_http",
    url: item?.url || "",
    command: item?.command || "",
    image: item?.image || "",
    enabled: item?.enabled ?? true,
    scope: item?.scope || "private",
    timeout_seconds: item?.timeout_seconds || 60,
    allow_private_network: item?.allow_private_network || false,
    modes: item?.modes || Object.keys(modes),
    stages: item?.stages || Object.keys(stages),
    retrieval: item?.retrieval || null,
  });
  const [args, setArgs] = useState(JSON.stringify(item?.args || [], null, 2));
  const [headers, setHeaders] = useState("");
  const [env, setEnv] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  function set(key: string, value: unknown) {
    setFields((previous) => ({ ...previous, [key]: value }));
  }
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const body = {
        ...fields,
        url: fields.url || null,
        command: fields.command || null,
        image: fields.image || null,
        timeout_seconds: Number(fields.timeout_seconds),
        args: JSON.parse(args),
        retrieval: fields.retrieval
          ? {
              search_tool: fields.retrieval.search_tool?.trim() || null,
              read_tool: fields.retrieval.read_tool?.trim() || null,
              priority: Number(fields.retrieval.priority ?? 100),
            }
          : null,
        ...(headers.trim() ? { headers: JSON.parse(headers) } : {}),
        ...(env.trim() ? { env: JSON.parse(env) } : {}),
      };
      await api(
        `/mcp/servers${item ? `/${item.id}?version=${item.version}` : ""}`,
        { method: item ? "PATCH" : "POST", body: JSON.stringify(body) },
      );
      done();
    } catch (error) {
      setError(
        error instanceof SyntaxError
          ? "Invalid JSON in arguments, headers or environment variables."
          : (error as Error).message,
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title={item ? "Edit MCP server" : "Add MCP server"}
      close={close}
      busy={busy}
    >
      <form onSubmit={submit}>
        <label className="checkbox-field">
          <input
            type="checkbox"
            checked={!!fields.retrieval}
            onChange={(event) => set("retrieval", event.target.checked
              ? { search_tool: "search", read_tool: "read_page", priority: 100 }
              : null)}
          />
          Use this server for web search and reading
        </label>
        {fields.retrieval && (
          <fieldset className="retrieval-config">
            <legend>Structured retrieval</legend>
            <label>
              Search tool name
              <input value={fields.retrieval.search_tool || ""}
                placeholder="search"
                onChange={(event) => set("retrieval", { ...fields.retrieval, search_tool: event.target.value })} />
            </label>
            <label>
              Reader tool name
              <input value={fields.retrieval.read_tool || ""}
                placeholder="read_page"
                onChange={(event) => set("retrieval", { ...fields.retrieval, read_tool: event.target.value })} />
            </label>
            <label>
              Routing priority (lower first)
              <input type="number" min="0" max="10000"
                value={fields.retrieval.priority ?? 100}
                onChange={(event) => set("retrieval", { ...fields.retrieval, priority: event.target.value })} />
            </label>
            <p className="field-hint">
              Tools must return structuredContent with a results array for searches or the full content string for reading. Test the connection, then select tools under Grants. Local servers need private network access. Worker and parent MCP scopes apply. Failures fall back to other permitted routes.
            </p>
          </fieldset>
        )}
        <label>
          Server name
          <input
            required
            value={fields.name}
            onChange={(event) => set("name", event.target.value)}
            placeholder="e.g. Browser, knowledge base, data service"
          />
        </label>
        <label>
          Transport
          <select
            value={fields.transport}
            onChange={(event) => set("transport", event.target.value)}
          >
            <option value="streamable_http">Streamable HTTP</option>
            <option value="sse">SSE</option>
            <option value="stdio">STDIO (isolated container)</option>
          </select>
        </label>
        {fields.transport === "stdio" ? (
          <>
            <p className="notice">
              STDIO runs in a Docker container without network access. Install the server in the image. Each worker mounts only its task workspace.
            </p>
            <label>
              Command
              <input
                required
                value={fields.command}
                onChange={(event) => set("command", event.target.value)}
                placeholder="e.g. node or python"
              />
            </label>
            <label>
              Arguments (JSON)
              <textarea
                className="code-input"
                value={args}
                onChange={(event) => setArgs(event.target.value)}
                rows={3}
              />
            </label>
            <label>
              Container image (optional)
              <input
                value={fields.image}
                onChange={(event) => set("image", event.target.value)}
                placeholder="Use the deployment default"
              />
            </label>
            <label>
              Environment (JSON)
              <textarea
                className="code-input"
                autoComplete="off"
                value={env}
                onChange={(event) => setEnv(event.target.value)}
                placeholder={'{"API_KEY":"..."}'}
                rows={3}
              />
            </label>
          </>
        ) : (
          <>
            <label>
              Server URL
              <input
                required
                type="url"
                value={fields.url}
                onChange={(event) => set("url", event.target.value)}
                placeholder={
                  fields.transport === "sse"
                    ? "https://example.com/sse"
                    : "https://example.com/mcp"
                }
              />
            </label>
            <label>
              Auth headers (JSON)
              <textarea
                className="code-input"
                autoComplete="off"
                value={headers}
                onChange={(event) => setHeaders(event.target.value)}
                placeholder={'{"Authorization":"Bearer ..."}'}
                rows={3}
              />
            </label>
            <label className="checkbox-field">
              <input
                type="checkbox"
                checked={fields.allow_private_network}
                onChange={(event) =>
                  set("allow_private_network", event.target.checked)
                }
              />
              Allow this connection to access a private network
              <span className="field-hint">
                The task grant must also allow access to the private network.
              </span>
            </label>
          </>
        )}
        <p className="field-hint">
          {item?.has_secrets
            ? "Sensitive settings are encrypted. Leave blank to keep them or enter {} to clear a setting."
            : "Headers and environment variables are encrypted. Workers and list views never receive plaintext."}
        </p>
        <div className="form-grid">
          <label>
            Timeout (seconds)
            <input
              type="number"
              min={1}
              max={300}
              required
              value={fields.timeout_seconds}
              onChange={(event) => set("timeout_seconds", event.target.value)}
            />
          </label>
          <label>
            Visibility
            <select
              value={fields.scope}
              onChange={(event) => set("scope", event.target.value)}
            >
              <option value="private">Only me</option>
              <option value="team">Team</option>
            </select>
          </label>
        </div>
        <label className="checkbox-field">
          <input
            type="checkbox"
            checked={fields.enabled}
            onChange={(event) => set("enabled", event.target.checked)}
          />
          Enable this MCP server
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button className="primary" disabled={busy}>
          {busy ? "Saving…" : "Save connection"}
          <Check size={16} />
        </button>
      </form>
    </Modal>
  );
}
