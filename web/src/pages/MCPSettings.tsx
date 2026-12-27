import { useEffect, useState } from "react";
import { Check, Plug, Plus, RefreshCw, Settings2, Trash2 } from "lucide-react";
import { api, date, post } from "../api";
import type { Entity } from "../api";
import { Modal } from "../components/ui";

const stages: Record<string, string> = {
  worker: "自主工蜂",
  workflow: "流程步骤",
  verifier: "验收工蜂",
  diagnostic: "诊断工蜂",
};
const modes: Record<string, string> = {
  orchestrated: "编排",
  hybrid: "混合",
  hive: "蜂巢",
  colony: "蜂群",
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
          ? `测试通过，发现 ${result.tools.length} 个工具。请在长期授权中选择允许工蜂使用的工具。`
          : remove
            ? "MCP 服务已删除。"
            : "MCP 设置已更新。",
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
          <strong>外部工具，按工蜂授权使用</strong>
          <p>
            连接服务、测试并发现工具，再到长期授权中勾选。也可在工蜂详情中进一步收窄服务范围。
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
          <strong>添加 MCP</strong>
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
                  aria-label={`启用 ${server.name}`}
                  aria-checked={server.enabled}
                  className={`toggle-switch ${server.enabled ? "on" : ""}`}
                  disabled={!editable || !!busy}
                  onClick={() => action(server, { enabled: !server.enabled })}
                >
                  <span />
                </button>
              </div>
              <div className="mcp-tool-count">
                <strong>{server.tools?.length || 0}</strong> 个已发现工具{" "}
                <span className={`mcp-health ${server.discovery_status}`}>
                  {server.discovery_status === "ready"
                    ? "最近测试通过"
                    : server.discovery_status === "error"
                      ? "需要检查"
                      : "尚未测试"}
                </span>
              </div>
              <p className="mcp-endpoint">
                {server.transport === "stdio"
                  ? `${server.command || ""} ${(server.args || []).join(" ")}`
                  : server.url}
              </p>
              {server.retrieval && (
                <p className="field-hint">
                  联网路由 · 优先级 {server.retrieval.priority ?? 100}
                  {server.retrieval.search_tool ? ` · 搜索 ${server.retrieval.search_tool}` : ""}
                  {server.retrieval.read_tool ? ` · 阅读 ${server.retrieval.read_tool}` : ""}
                </p>
              )}
              <div className="mcp-scope">
                <small>执行模式</small>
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
                <small>向这些工蜂阶段开放</small>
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
                  <summary>工具目录与开放范围</summary>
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
                    ? `上次检查 ${date(server.last_checked_at)}`
                    : server.transport === "stdio"
                      ? "STDIO 需要 Docker 与预装服务镜像"
                      : "支持私有或团队共享连接"}
                </small>
                {editable && (
                  <div>
                    <button
                      className="text-button"
                      disabled={!!busy}
                      onClick={() => action(server, undefined, true)}
                    >
                      <RefreshCw size={14} />
                      {busy === server.id ? "处理中…" : "测试并获取工具"}
                    </button>
                    <button
                      className="icon-button"
                      aria-label={`编辑 ${server.name}`}
                      disabled={!!busy}
                      onClick={() => setEditing(server)}
                    >
                      <Settings2 size={16} />
                    </button>
                    <button
                      className="icon-button danger"
                      aria-label={`删除 ${server.name}`}
                      disabled={!!busy}
                      onClick={() => {
                        if (
                          window.confirm(
                            `删除 MCP 服务「${server.name}」？已有调用回执将保留。`,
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
            setNotice("连接已保存，点击“测试并获取工具”以发现工具。");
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
          ? "启动参数、请求头或环境变量的 JSON 格式不正确。"
          : (error as Error).message,
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title={item ? "编辑 MCP 服务" : "添加 MCP 服务"}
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
          将此服务接入工蜂的联网搜索与阅读
        </label>
        {fields.retrieval && (
          <fieldset className="retrieval-config">
            <legend>结构化检索路由</legend>
            <label>
              搜索工具名称
              <input value={fields.retrieval.search_tool || ""}
                placeholder="search"
                onChange={(event) => set("retrieval", { ...fields.retrieval, search_tool: event.target.value })} />
            </label>
            <label>
              正文阅读工具名称
              <input value={fields.retrieval.read_tool || ""}
                placeholder="read_page"
                onChange={(event) => set("retrieval", { ...fields.retrieval, read_tool: event.target.value })} />
            </label>
            <label>
              路由优先级（数值越小越优先）
              <input type="number" min="0" max="10000"
                value={fields.retrieval.priority ?? 100}
                onChange={(event) => set("retrieval", { ...fields.retrieval, priority: event.target.value })} />
            </label>
            <p className="field-hint">
              工具须返回 structuredContent：搜索提供 results 列表，阅读提供完整 content 正文。
              请先测试并发现工具，再在长期授权中勾选这些工具；本地服务还需要允许内网连接。
              工蜂和上级任务的 MCP 范围仍然生效。失败会自动尝试其他已授权入口。
            </p>
          </fieldset>
        )}
        <label>
          服务名称
          <input
            required
            value={fields.name}
            onChange={(event) => set("name", event.target.value)}
            placeholder="例如：浏览器、知识库、数据服务"
          />
        </label>
        <label>
          连接方式
          <select
            value={fields.transport}
            onChange={(event) => set("transport", event.target.value)}
          >
            <option value="streamable_http">Streamable HTTP</option>
            <option value="sse">SSE</option>
            <option value="stdio">STDIO（隔离容器）</option>
          </select>
        </label>
        {fields.transport === "stdio" ? (
          <>
            <p className="notice">
              STDIO 在无网络 Docker
              容器中运行，服务需要预装在镜像中；工蜂只挂载自己的任务工作区。
            </p>
            <label>
              启动命令
              <input
                required
                value={fields.command}
                onChange={(event) => set("command", event.target.value)}
                placeholder="例如 node 或 python"
              />
            </label>
            <label>
              启动参数 JSON
              <textarea
                className="code-input"
                value={args}
                onChange={(event) => setArgs(event.target.value)}
                rows={3}
              />
            </label>
            <label>
              执行镜像（可选）
              <input
                value={fields.image}
                onChange={(event) => set("image", event.target.value)}
                placeholder="使用部署环境配置的默认镜像"
              />
            </label>
            <label>
              环境变量 JSON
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
              服务地址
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
              认证请求头 JSON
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
              此连接需要访问内网
              <span className="field-hint">
                实际执行时，任务的长期授权也需要允许访问内网。
              </span>
            </label>
          </>
        )}
        <p className="field-hint">
          {item?.has_secrets
            ? "敏感配置已加密保存，留空保留，填写 {} 清空对应配置。"
            : "请求头与环境变量加密保存，不向工蜂或列表返回明文。"}
        </p>
        <div className="form-grid">
          <label>
            请求超时（秒）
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
            可见范围
            <select
              value={fields.scope}
              onChange={(event) => set("scope", event.target.value)}
            >
              <option value="private">仅自己</option>
              <option value="team">团队共享</option>
            </select>
          </label>
        </div>
        <label className="checkbox-field">
          <input
            type="checkbox"
            checked={fields.enabled}
            onChange={(event) => set("enabled", event.target.checked)}
          />
          启用此 MCP 服务
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button className="primary" disabled={busy}>
          {busy ? "保存中…" : "保存连接"}
          <Check size={16} />
        </button>
      </form>
    </Modal>
  );
}
