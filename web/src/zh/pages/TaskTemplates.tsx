import { useEffect, useState } from "react";
import { Copy, Layers3, Play, Plus, Settings2, Trash2 } from "lucide-react";
import { api, finishTaskInputs, post } from "../api";
import type { Entity } from "../api";
import { Modal } from "../components/ui";
import { TaskInputs } from "../components/TaskInputs";
import { modes } from "../config";

export function TaskTemplates({
  revision,
  refresh,
  user,
  openTask,
}: {
  revision: number;
  refresh: () => void;
  user: Entity;
  openTask: (id: string) => void;
}) {
  const [items, setItems] = useState<Entity[]>([]);
  const [editing, setEditing] = useState<Entity | null | undefined>(undefined);
  const [running, setRunning] = useState<Entity | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api<Entity[]>("/templates")
      .then((items) => {
        if (live) setItems(items);
      })
      .catch((error) => {
        if (live) setError(error.message);
      });
    return () => {
      live = false;
    };
  }, [revision]);
  return (
    <div className="task-templates">
      <section className="template-intro">
        <Layers3 size={32} />
        <div>
          <h2>把成熟方法变成可复用的任务</h2>
          <p>
            定义目标、参数、验收和输出契约。每次运行选择自己的授权与模型，工蜂仍按任务需要动态协作。
          </p>
        </div>
        <button className="primary" onClick={() => setEditing(null)}>
          <Plus size={16} />
          新建模板
        </button>
      </section>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="template-grid">
        {items.map((item) => {
          const editable =
            item.owner_id === user.user_id ||
            (item.scope === "team" && user.role === "admin");
          return (
            <article className="template-card" key={item.id}>
              <div className="template-card-top">
                <Layers3 size={23} />
                <span>
                  版本 {item.version} ·{" "}
                  {item.scope === "team" ? "团队共享" : "私有"}
                </span>
              </div>
              <h3>{item.name}</h3>
              <p>{item.description || item.prompt}</p>
              <div className="template-card-meta">
                <span>{modes[item.mode as keyof typeof modes]}</span>
                <span>
                  {Object.keys(item.input_schema?.properties || {}).length}{" "}
                  个参数
                </span>
                <span>{item.acceptance?.length || 0} 项验收</span>
              </div>
              <div className="template-card-actions">
                <button className="primary" onClick={() => setRunning(item)}>
                  <Play size={14} />
                  使用模板
                </button>
                <button
                  className="icon-button"
                  aria-label={`复制模板 ${item.name}`}
                  onClick={() =>
                    setEditing({
                      ...item,
                      id: undefined,
                      name: `${item.name} · 副本`,
                      scope: "private",
                    })
                  }
                >
                  <Copy size={15} />
                </button>
                {editable && (
                  <>
                    <button
                      className="icon-button"
                      aria-label={`编辑模板 ${item.name}`}
                      onClick={() => setEditing(item)}
                    >
                      <Settings2 size={15} />
                    </button>
                    <button
                      className="icon-button danger"
                      aria-label={`删除模板 ${item.name}`}
                      onClick={async () => {
                        if (
                          !window.confirm(
                            `删除模板「${item.name}」？已创建任务会保留其版本。`,
                          )
                        )
                          return;
                        try {
                          await api(`/templates/${item.id}`, {
                            method: "DELETE",
                          });
                          refresh();
                        } catch (error) {
                          setError((error as Error).message);
                        }
                      }}
                    >
                      <Trash2 size={15} />
                    </button>
                  </>
                )}
              </div>
            </article>
          );
        })}
      </div>
      {!items.length && (
        <div className="content-empty">
          <Layers3 size={36} />
          <h3>模板由你的工作方法定义</h3>
          <p>创建参数化目标，或在任务详情中选择“保存为模板”。</p>
        </div>
      )}
      {editing !== undefined && (
        <TemplateForm
          item={editing}
          close={() => setEditing(undefined)}
          done={() => {
            setEditing(undefined);
            refresh();
          }}
        />
      )}
      {running && (
        <TemplateRunner
          item={running}
          close={() => setRunning(null)}
          done={(task) => {
            setRunning(null);
            refresh();
            openTask(task.id);
          }}
        />
      )}
    </div>
  );
}

export function TemplateForm({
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
    description: item?.description || "",
    prompt: item?.prompt || "",
    mode: item?.mode || "hybrid",
    scope: item?.scope || "private",
  });
  const [input, setInput] = useState(
    JSON.stringify(
      item?.input_schema || {
        type: "object",
        properties: { subject: { type: "string", title: "任务主题" } },
        required: ["subject"],
        additionalProperties: false,
      },
      null,
      2,
    ),
  );
  const [output, setOutput] = useState(
    JSON.stringify(item?.output_schema || { type: "object" }, null, 2),
  );
  const [acceptance, setAcceptance] = useState(
    (item?.acceptance || []).join("\n"),
  );
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  return (
    <Modal
      title={item?.id ? "编辑任务模板" : "新建任务模板"}
      close={close}
      busy={busy}
    >
      <form
        onSubmit={async (event) => {
          event.preventDefault();
          setBusy(true);
          setError("");
          try {
            const body = {
              ...fields,
              input_schema: JSON.parse(input),
              output_schema: JSON.parse(output),
              acceptance: acceptance.split("\n").filter(Boolean),
            };
            await api(
              `/templates${item?.id ? `/${item.id}?version=${item.version}` : ""}`,
              {
                method: item?.id ? "PATCH" : "POST",
                body: JSON.stringify(body),
              },
            );
            done();
          } catch (error) {
            setError(
              error instanceof SyntaxError
                ? "参数或输出契约的 JSON 格式不正确。"
                : (error as Error).message,
            );
          } finally {
            setBusy(false);
          }
        }}
      >
        <label>
          模板名称
          <input
            value={fields.name}
            required
            maxLength={200}
            onChange={(event) =>
              setFields({ ...fields, name: event.target.value })
            }
          />
        </label>
        <label>
          用途说明
          <textarea
            value={fields.description}
            onChange={(event) =>
              setFields({ ...fields, description: event.target.value })
            }
          />
        </label>
        <label>
          目标模板
          <textarea
            rows={5}
            value={fields.prompt}
            required
            onChange={(event) =>
              setFields({ ...fields, prompt: event.target.value })
            }
            placeholder="例如：围绕 {{subject}} 完成分析，并引用证据。"
          />
          <span className="field-hint">
            使用 {"{{参数名}}"} 引用参数，也支持嵌套路径 {"{{customer.name}}"}。
          </span>
        </label>
        <div className="form-grid">
          <label>
            执行模式
            <select
              value={fields.mode}
              onChange={(event) =>
                setFields({ ...fields, mode: event.target.value })
              }
            >
              {Object.entries(modes).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label>
            可见范围
            <select
              value={fields.scope}
              onChange={(event) =>
                setFields({ ...fields, scope: event.target.value })
              }
            >
              <option value="private">仅自己</option>
              <option value="team">团队共享</option>
            </select>
          </label>
        </div>
        <label>
          参数 JSON Schema
          <textarea
            className="code-input"
            rows={7}
            value={input}
            onChange={(event) => setInput(event.target.value)}
            required
          />
        </label>
        <label>
          验收条件（每行一项）
          <textarea
            value={acceptance}
            onChange={(event) => setAcceptance(event.target.value)}
          />
        </label>
        <label>
          输出 JSON Schema
          <textarea
            className="code-input"
            rows={3}
            value={output}
            onChange={(event) => setOutput(event.target.value)}
            required
          />
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button className="primary" disabled={busy}>
          {busy ? "保存中…" : "保存模板"}
        </button>
      </form>
    </Modal>
  );
}

function TemplateRunner({
  item,
  close,
  done,
}: {
  item: Entity;
  close: () => void;
  done: (task: Entity) => void;
}) {
  const properties: Entity = item.input_schema?.properties || {};
  const [values, setValues] = useState<Entity>(
    Object.fromEntries(
      Object.entries(properties).map(([name, raw]) => {
        const field = raw as Entity;
        return [name, field.default ?? (field.type === "boolean" ? false : "")];
      }),
    ),
  );
  const [providers, setProviders] = useState<Entity[]>([]),
    [grants, setGrants] = useState<Entity[]>([]),
    [sources, setSources] = useState<Entity[]>([]);
  const [grant, setGrant] = useState(""),
    [provider, setProvider] = useState("auto");
  const [files, setFiles] = useState<File[]>([]),
    [selectedSources, setSelectedSources] = useState<string[] | null>(null);
  const [preview, setPreview] = useState<Entity | null>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    Promise.all([
      api<Entity[]>("/providers"),
      api<Entity[]>("/grants"),
      api<Entity[]>("/knowledge/sources"),
    ])
      .then(([providers, grants, sources]) => {
        setProviders(providers);
        setGrants(
          grants.filter(
            (grant) =>
              !grant.revoked &&
              (!grant.expires_at || grant.expires_at > Date.now() / 1000),
          ),
        );
        setSources(sources);
      })
      .catch((error) => setError(error.message));
  }, []);
  function parameters() {
    const parameters: Entity = {};
    for (const [name, raw] of Object.entries(properties)) {
      const field = raw as Entity,
        value = values[name];
      if (value === "" && !item.input_schema.required?.includes(name)) continue;
      parameters[name] = ["integer", "number"].includes(field.type)
        ? Number(value)
        : ["array", "object"].includes(field.type)
          ? typeof value === "string"
            ? JSON.parse(value)
            : value
          : value;
    }
    return parameters;
  }
  return (
    <Modal title={`使用模板 · ${item.name}`} close={close} busy={busy}>
      <form
        onSubmit={async (event) => {
          event.preventDefault();
          setBusy(true);
          setError("");
          try {
            const task = await post(`/templates/${item.id}/launch`, {
              parameters: parameters(),
              expected_version: item.version,
              settings: {
                grant_id: grant,
                provider_id: provider === "auto" ? null : provider,
                knowledge_source_ids: selectedSources,
                start_paused: files.length > 0,
              },
            });
            done(await finishTaskInputs(task, files));
          } catch (error) {
            setError((error as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <p className="field-hint">
          运行会保留模板版本 {item.version}，修改模板不会改变已创建任务。
        </p>
        {Object.entries(properties).map(([name, raw]) => {
          const field = raw as Entity;
          return (
            <label
              className={
                field.type === "boolean" ? "checkbox-field" : undefined
              }
              key={name}
            >
              {field.type === "boolean" ? (
                <>
                  <input
                    type="checkbox"
                    checked={Boolean(values[name])}
                    onChange={(event) => {
                      setValues({ ...values, [name]: event.target.checked });
                      setPreview(null);
                    }}
                  />
                  {field.title || name}
                </>
              ) : (
                <>
                  {field.title || name}
                  {field.enum ? (
                    <select
                      value={values[name]}
                      required={item.input_schema.required?.includes(name)}
                      onChange={(event) => {
                        setValues({ ...values, [name]: event.target.value });
                        setPreview(null);
                      }}
                    >
                      <option value="">请选择</option>
                      {field.enum.map((value: unknown) => (
                        <option key={String(value)} value={String(value)}>
                          {String(value)}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <textarea
                      rows={
                        field.type === "object" || field.type === "array"
                          ? 4
                          : 2
                      }
                      value={
                        typeof values[name] === "object"
                          ? JSON.stringify(values[name])
                          : values[name]
                      }
                      required={item.input_schema.required?.includes(name)}
                      onChange={(event) => {
                        setValues({ ...values, [name]: event.target.value });
                        setPreview(null);
                      }}
                    />
                  )}
                </>
              )}
              {field.description && (
                <small className="field-hint">{field.description}</small>
              )}
            </label>
          );
        })}
        <div className="form-grid">
          <label>
            执行授权
            <select
              value={grant}
              required
              onChange={(event) => setGrant(event.target.value)}
            >
              <option value="">请选择授权</option>
              {grants.map((grant) => (
                <option key={grant.id} value={grant.id}>
                  {grant.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            模型服务
            <select
              value={provider}
              onChange={(event) => setProvider(event.target.value)}
            >
              <option value="auto">自动选择可用模型</option>
              {providers
                .filter((provider) => provider.enabled !== false)
                .map((provider) => (
                  <option key={provider.id} value={provider.id}>
                    {provider.name}
                  </option>
                ))}
            </select>
          </label>
        </div>
        <TaskInputs
          files={files}
          setFiles={setFiles}
          sources={sources}
          selected={selectedSources}
          setSelected={setSelectedSources}
        />
        <button
          type="button"
          className="secondary"
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            setError("");
            try {
              setPreview(
                await post(`/templates/${item.id}/preview`, {
                  parameters: parameters(),
                }),
              );
            } catch (error) {
              setError((error as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          预览任务目标
        </button>
        {preview && (
          <pre className="template-preview">
            {preview.draft.goal}
            {"\n\n"}
            {preview.draft.acceptance.join("\n")}
          </pre>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button className="primary" disabled={busy || !grant}>
          {busy ? "准备任务中…" : "创建并运行任务"}
        </button>
      </form>
    </Modal>
  );
}
