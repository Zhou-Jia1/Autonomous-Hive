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
          <h2>Reuse a proven method</h2>
          <p>
            Define objectives, parameters, acceptance criteria and the output contract. Select a grant and model for each run. Workers collaborate as needed.
          </p>
        </div>
        <button className="primary" onClick={() => setEditing(null)}>
          <Plus size={16} />
          New template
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
                  Version {item.version} ·{" "}
                  {item.scope === "team" ? "Team" : "Private"}
                </span>
              </div>
              <h3>{item.name}</h3>
              <p>{item.description || item.prompt}</p>
              <div className="template-card-meta">
                <span>{modes[item.mode as keyof typeof modes]}</span>
                <span>
                  {Object.keys(item.input_schema?.properties || {}).length}{" "}
                   parameters
                </span>
                <span>{item.acceptance?.length || 0} criteria</span>
              </div>
              <div className="template-card-actions">
                <button className="primary" onClick={() => setRunning(item)}>
                  <Play size={14} />
                  Use template
                </button>
                <button
                  className="icon-button"
                  aria-label={`Duplicate ${item.name}`}
                  onClick={() =>
                    setEditing({
                      ...item,
                      id: undefined,
                      name: `${item.name} · Copy`,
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
                      aria-label={`Edit template ${item.name}`}
                      onClick={() => setEditing(item)}
                    >
                      <Settings2 size={15} />
                    </button>
                    <button
                      className="icon-button danger"
                      aria-label={`Delete template ${item.name}`}
                      onClick={async () => {
                        if (
                          !window.confirm(
                            `Delete template “${item.name}”? Existing tasks keep their version.`,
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
          <h3>Build a library of reusable tasks</h3>
          <p>Create a parameterized objective or choose “Save as template” in task details.</p>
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
        properties: { subject: { type: "string", title: "Task topic" } },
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
      title={item?.id ? "Edit task template" : "New task template"}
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
                ? "Invalid JSON for the parameters or output contract."
                : (error as Error).message,
            );
          } finally {
            setBusy(false);
          }
        }}
      >
        <label>
          Template name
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
          Purpose
          <textarea
            value={fields.description}
            onChange={(event) =>
              setFields({ ...fields, description: event.target.value })
            }
          />
        </label>
        <label>
          Objective template
          <textarea
            rows={5}
            value={fields.prompt}
            required
            onChange={(event) =>
              setFields({ ...fields, prompt: event.target.value })
            }
            placeholder="e.g. Analyze &#123;&#123;subject&#125;&#125; and cite supporting evidence."
          />
          <span className="field-hint">
            Use {"{{parameter}}"} to insert a parameter. Nested paths are supported. {"{{customer.name}}"}.
          </span>
        </label>
        <div className="form-grid">
          <label>
            Execution mode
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
            Visibility
            <select
              value={fields.scope}
              onChange={(event) =>
                setFields({ ...fields, scope: event.target.value })
              }
            >
              <option value="private">Only me</option>
              <option value="team">Team</option>
            </select>
          </label>
        </div>
        <label>
          Parameter JSON Schema
          <textarea
            className="code-input"
            rows={7}
            value={input}
            onChange={(event) => setInput(event.target.value)}
            required
          />
        </label>
        <label>
          Acceptance criteria (one per line)
          <textarea
            value={acceptance}
            onChange={(event) => setAcceptance(event.target.value)}
          />
        </label>
        <label>
          Output JSON Schema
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
          {busy ? "Saving…" : "Save template"}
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
    <Modal title={`Use template · ${item.name}`} close={close} busy={busy}>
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
          This run keeps template version {item.version}. Later edits will not affect existing tasks.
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
                      <option value="">Select</option>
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
            Authorizations
            <select
              value={grant}
              required
              onChange={(event) => setGrant(event.target.value)}
            >
              <option value="">Choose a grant</option>
              {grants.map((grant) => (
                <option key={grant.id} value={grant.id}>
                  {grant.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Model provider
            <select
              value={provider}
              onChange={(event) => setProvider(event.target.value)}
            >
              <option value="auto">Choose an available model</option>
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
          Preview objective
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
          {busy ? "Preparing task…" : "Create and run"}
        </button>
      </form>
    </Modal>
  );
}
