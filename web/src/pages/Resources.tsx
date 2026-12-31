import { countLabel } from '../count';
import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  Check,
  Command,
  Hexagon,
  KeyRound,
  Play,
  Plus,
  Sparkles,
  Users,
} from "lucide-react";
import { api, post, date, number } from "../api";
import type { Entity } from "../api";
import { statuses, navigation } from "../config";
import type { Page } from "../config";
import { Badge, Empty, Modal } from "../components/ui";
import { ProviderConnectionFields } from "../components/ProviderConnectionFields";
import { GrantToolPicker, RESEARCH_TOOLS } from "../components/ToolAccess";
import { resourceFields } from "./resource-fields";
import type { FieldDefinition } from "./resource-fields";

export function Resources({
  page,
  revision,
  refresh,
  user,
}: {
  page: Page;
  revision: number;
  refresh: () => void;
  user: Entity;
}) {
  const endpoint =
    page === "settings" ? "providers" : page === "team" ? "members" : page;
  const [items, setItems] = useState<Entity[]>([]);
  const [builtins, setBuiltins] = useState<Entity[]>([]);
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<Entity | null>(null);
  const [evaluating, setEvaluating] = useState<Entity | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [invite, setInvite] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let cancelled = false;
    api<any>(`/${endpoint}`)
      .then((data) => {
        if (!cancelled) {
          setItems(Array.isArray(data) ? data : data.custom || []);
          setBuiltins(data.builtin || []);
        }
      })
      .catch((error) => {
        if (!cancelled) setError(error.message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [endpoint, revision]);
  async function action(
    path: string,
    body: unknown = {},
    method = "POST",
    message = "Done.",
  ) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await api(path, {
        method,
        ...(method === "DELETE" ? {} : { body: JSON.stringify(body) }),
      });
      refresh();
      setNotice(message);
      return result;
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function copy(value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setNotice("Copied.");
    } catch {
      setError("Copy failed. Select and copy the text manually.");
    }
  }
  return (
    <>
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
      <div className="resource-toolbar">
        <span className="muted">
          {loading ? "Reading…" : `${countLabel(items.length, 'record')}`}
        </span>
        {resourceFields[page] && (
          <button className="primary" onClick={() => setCreating(true)}>
            <Plus size={16} />
            {page === "settings"
              ? "Connect model"
              : page === "credentials"
                ? "Add credential"
                : "New"}
          </button>
        )}
        {page === "team" && user.role === "admin" && (
          <button
            className="primary"
            disabled={busy}
            onClick={async () => {
              const result = await action(
                "/invitations",
                {},
                "POST",
                "Invitation created.",
              );
              if (result) setInvite(result.token);
            }}
          >
            <Plus size={16} />
            {busy ? "Creating…" : "Invite member"}
          </button>
        )}
      </div>
      {invite && (
        <div className="notice">
          Share this invite token with the person joining your team.
          <code className="invite-token">{invite}</code>
          <button className="secondary" onClick={() => copy(invite)}>
            Copy token
          </button>
        </div>
      )}
      {page === "capabilities" && (
        <div className="builtin-tools">
          {builtins.map((item) => (
            <div key={item.name}>
              <Command size={17} />
              <strong>{item.name}</strong>
              <span>{item.description}</span>
            </div>
          ))}
        </div>
      )}
      {loading ? (
        <section className="panel">
          <Empty>Loading records…</Empty>
        </section>
      ) : !items.length ? (
        <section className="panel">
          <Empty>
            {page === "memories"
              ? "Completed tasks can generate lessons. They become available after independent evidence review."
              : page === "credentials"
                ? "Add a credential for an HTTP service and select it in a custom capability."
                : "Add your first record to get started."}
          </Empty>
        </section>
      ) : (
        <div className="resource-grid">
          {items.map((item) => {
            const writable =
              item.owner_id === user.user_id ||
              (item.scope === "team" && user.role === "admin");
            return (
              <article className="resource-card" key={item.id || item.user_id}>
                <div className="section-heading">
                  <span className="resource-symbol">
                    {["grants", "credentials"].includes(page) ? (
                      <KeyRound />
                    ) : page === "memories" ? (
                      <Sparkles />
                    ) : page === "team" ? (
                      <Users />
                    ) : (
                      <Hexagon />
                    )}
                  </span>
                  {item.status && <Badge value={item.status} />}
                  {page === "grants" && (
                    <Badge value={item.revoked ? "revoked" : "active"} />
                  )}
                </div>
                <h2>{item.name || item.problem?.slice(0, 80) || item.email}</h2>
                <p>
                  {item.objective ||
                    item.description ||
                    item.solution ||
                    item.model ||
                    item.email ||
                    (item.tools || []).join(" · ")}
                </p>
                <div className="resource-meta">
                  {page === "settings" && (
                    <>
                      <span>{item.base_url}</span>
                      <span>
                        {item.has_api_key ? "API key saved" : "No API key"}
                      </span>
                    </>
                  )}
                  {page === "goals" && (
                    <span>
                      {item.interval_seconds
                        ? `Every ${item.interval_seconds} s`
                        : `Event ${item.event_type}`}{" "}
                      · {item.enabled ? "Ongoing" : "Paused"}
                    </span>
                  )}
                  {page === "workflows" && (
                    <span>
                      {countLabel(item.steps?.length, 'step')} · Version {item.version} ·{" "}
                      {item.scope === "team" ? "Team" : "Private workflow"}
                    </span>
                  )}
                  {page === "memories" && (
                    <span>
                      Succeeded {item.successes || 0} · Failed {item.failures || 0} ·{" "}
                      {item.scope === "private" ? "Private lesson" : "Team lesson"}
                    </span>
                  )}
                  {page === "grants" && (
                    <>
                      <span>
                        {item.daily_tokens == null
                          ? "Unlimited daily tokens"
                          : `Daily budget ${number(item.daily_tokens)} Token`}
                      </span>
                      <span>
                        Used today{" "}
                        {number(
                          item.daily_day ===
                            new Date().toISOString().slice(0, 10)
                            ? item.daily_used
                            : 0,
                        )}{" "}
                        Token
                      </span>
                      <span>
                        {item.expires_at
                          ? `Expires ${date(item.expires_at)}`
                          : "No expiration"}
                      </span>
                    </>
                  )}
                  {page === "team" && (
                    <span>
                      {item.role === "admin" ? "Administrator" : "Member"}
                      {item.user_id === user.user_id ? " · Only me" : ""}
                    </span>
                  )}
                  {page === "credentials" && (
                    <>
                      <span>Headers encrypted</span>
                      <code className="resource-id">{item.id}</code>
                    </>
                  )}
                  {page === "capabilities" && (
                    <span>
                      {item.executor_kind === "python"
                        ? "Isolated Python"
                        : "HTTP API"}{" "}
                      · {item.scope === "team" ? "Team" : "Private capability"}
                    </span>
                  )}
                </div>
                {page === "capabilities" && !!item.evaluations?.length && (
                  <details className="validation-results">
                    <summary>
                      Test result ·{" "}
                      {
                        item.evaluations.filter(
                          (result: Entity) => result.passed,
                        ).length
                      }{" "}
                      / {item.evaluations.length} Passed
                    </summary>
                    <pre>{JSON.stringify(item.evaluations, null, 2)}</pre>
                  </details>
                )}
                <div className="resource-actions">
                  {writable &&
                    ["settings", "grants", "workflows"].includes(page) && (
                      <button
                        className="text-button"
                        disabled={busy}
                        onClick={() => setEditing(item)}
                      >
                        Edit
                      </button>
                    )}
                  {writable && page === "goals" && (
                    <>
                      <button
                        className="secondary"
                        disabled={busy || !item.enabled}
                        onClick={() =>
                          action(
                            `/goals/${item.id}/trigger`,
                            {},
                            "POST",
                            "Task created. Find it under All tasks.",
                          )
                        }
                      >
                        <Play size={14} />
                        Run now
                      </button>
                      <button
                        className="text-button"
                        disabled={busy}
                        onClick={() =>
                          action(
                            `/goals/${item.id}`,
                            { enabled: !item.enabled },
                            "PATCH",
                            item.enabled ? "Goal paused." : "Goal enabled.",
                          )
                        }
                      >
                        {item.enabled ? "Pause" : "Enable"}
                      </button>
                    </>
                  )}
                  {writable && page === "grants" && !item.revoked && (
                    <button
                      className="text-button danger"
                      disabled={busy}
                      onClick={() => {
                        if (
                          window.confirm(
                            `Revoke grant “${item.name}”? Tasks using this grant will no longer be able to run tools.`,
                          )
                        )
                          action(`/grants/${item.id}/revoke`);
                      }}
                    >
                      Revoke
                    </button>
                  )}
                  {writable &&
                    page === "memories" &&
                    item.status !== "revoked" && (
                      <>
                        <button
                          className="text-button"
                          disabled={busy}
                          onClick={() => setEvaluating(item)}
                        >
                          <Check size={14} />
                          Log verification
                        </button>
                        {item.status === "active" &&
                          item.scope === "private" && (
                            <button
                              className="text-button"
                              disabled={busy}
                              onClick={() => {
                                if (
                                  window.confirm("Share this lesson with your team?")
                                )
                                  action(
                                    `/memories/${item.id}/share`,
                                    {},
                                    "POST",
                                    "Lesson shared with the team.",
                                  );
                              }}
                            >
                              Share with team
                            </button>
                          )}
                        <button
                          className="text-button danger"
                          disabled={busy}
                          onClick={() => {
                            if (
                              window.confirm(
                                "Revoke this lesson? Future tasks will no longer use it.",
                              )
                            )
                              action(`/memories/${item.id}/revoke`);
                          }}
                        >
                          Revoke
                        </button>
                      </>
                    )}
                  {writable &&
                    page === "capabilities" &&
                    item.status !== "revoked" && (
                      <>
                        <button
                          className="text-button"
                          disabled={busy}
                          onClick={() => setEvaluating(item)}
                        >
                          Run verification
                        </button>
                        <button
                          className="text-button danger"
                          disabled={busy}
                          onClick={() => {
                            if (window.confirm(`Revoke capability “${item.name}”?`))
                              action(`/capabilities/${item.id}/revoke`);
                          }}
                        >
                          Revoke
                        </button>
                      </>
                    )}
                  {page === "credentials" && (
                    <>
                      <button
                        className="text-button"
                        onClick={() => copy(item.id)}
                      >
                        Copy credential ID
                      </button>
                      {writable && (
                        <button
                          className="text-button danger"
                          disabled={busy}
                          onClick={() => {
                            if (
                              window.confirm(
                                `Delete credential “${item.name}”? HTTP capabilities that refer to it will lose access.`,
                              )
                            )
                              action(
                                `/credentials/${item.id}`,
                                {},
                                "DELETE",
                                "Credential deleted.",
                              );
                          }}
                        >
                          Delete credential
                        </button>
                      )}
                    </>
                  )}
                  {page === "team" &&
                    user.role === "admin" &&
                    item.user_id !== user.user_id && (
                      <button
                        className="text-button danger"
                        disabled={busy}
                        onClick={() => {
                          if (
                            window.confirm(
                              `Remove “${item.name || item.email}” from the team? Their sessions will end immediately.`,
                            )
                          )
                            action(
                              `/members/${item.user_id}`,
                              {},
                              "DELETE",
                              "Member removed.",
                            );
                        }}
                      >
                        Remove member
                      </button>
                    )}
                </div>
              </article>
            );
          })}
        </div>
      )}
      {(creating || editing) && (
        <ResourceForm
          page={page}
          endpoint={endpoint}
          item={editing}
          close={() => {
            setCreating(false);
            setEditing(null);
          }}
          done={() => {
            setCreating(false);
            setEditing(null);
            setError("");
            setNotice("Saved.");
            refresh();
          }}
        />
      )}
      {evaluating && (
        <EvaluationForm
          page={page}
          item={evaluating}
          close={() => setEvaluating(null)}
          done={(result) => {
            setEvaluating(null);
            setNotice(
              `Verification recorded. Status: ${statuses[result.status] || result.status}.`,
            );
            refresh();
          }}
        />
      )}
    </>
  );
}

export function ResourceForm({
  page,
  endpoint,
  item,
  close,
  done,
}: {
  page: Page;
  endpoint: string;
  item: Entity | null;
  close: () => void;
  done: () => void;
}) {
  const httpConfiguration = '{"url":"https://example.com/api","method":"POST"}';
  const pythonConfiguration = JSON.stringify({
    code: "import json\nprint(json.dumps({}))",
  });
  const [configuration, setConfiguration] = useState(
    item?.configuration
      ? JSON.stringify(item.configuration, null, 2)
      : httpConfiguration,
  );
  const formRef = useRef<HTMLFormElement>(null);
  const [connectionRevision, setConnectionRevision] = useState(0);
  const [providers, setProviders] = useState<Entity[]>([]);
  const [grants, setGrants] = useState<Entity[]>([]);
  const [credentials, setCredentials] = useState<Entity[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (page === "goals")
      Promise.all([api<Entity[]>("/providers"), api<Entity[]>("/grants")])
        .then(([p, g]) => {
          setProviders(p);
          setGrants(
            g.filter(
              (item) =>
                !item.revoked &&
                (!item.expires_at || item.expires_at > Date.now() / 1000),
            ),
          );
        })
        .catch((error) => setError(error.message));
    if (page === "capabilities")
      api<Entity[]>("/credentials")
        .then(setCredentials)
        .catch((error) => setError(error.message));
  }, [page]);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      const data: Entity = Object.fromEntries(
        new FormData(event.currentTarget),
      );
      for (const field of resourceFields[page]) {
        if (field.type === "number")
          data[field.name] =
            data[field.name] === "" && !field.required
              ? null
              : Number(data[field.name]);
        if (field.type === "checkbox")
          data[field.name] = data[field.name] === "on";
        if (field.type === "json") {
          try {
            data[field.name] = JSON.parse(data[field.name]);
          } catch {
            throw new Error(`${field.label} is invalid. Check the JSON.`);
          }
        }
      }
      if (page === "grants") {
        data.tools = data.tools
          .split(",")
          .map((value: string) => value.trim())
          .filter(Boolean);
        data.domains = data.domains
          .split(",")
          .map((value: string) => value.trim())
          .filter(Boolean);
        data.credential_ids = data.credential_ids
          .split(",")
          .map((value: string) => value.trim())
          .filter(Boolean);
        data.expires_at = data.expires_at
          ? new Date(data.expires_at).getTime() / 1000
          : null;
      }
      if (page === "goals" && !data.event_type) delete data.event_type;
      if (page === "goals" && data.provider_id === "auto")
        data.provider_id = null;
      if (page === "settings" && item && !data.api_key) delete data.api_key;
      if (
        page === "credentials" &&
        (!data.headers ||
          Array.isArray(data.headers) ||
          typeof data.headers !== "object" ||
          !Object.values(data.headers).every(
            (value) => typeof value === "string",
          ))
      )
        throw new Error("HTTP headers must be a JSON object with string values.");
      if (page === "capabilities") {
        if (
          !data.configuration ||
          Array.isArray(data.configuration) ||
          typeof data.configuration !== "object"
        )
          throw new Error("Execution settings must be a JSON object.");
        if (data.credential_id && data.kind === "http")
          data.configuration.credential_id = data.credential_id;
        else if (data.kind === "http") delete data.configuration.credential_id;
        delete data.credential_id;
      }
      await api(`/${endpoint}${item ? `/${item.id}` : ""}`, {
        method: item ? "PATCH" : "POST",
        body: JSON.stringify(data),
      });
      done();
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function initial(field: FieldDefinition): string {
    if (field.type === "password") return "";
    const value =
      field.name === "kind"
        ? item?.executor_kind || item?.kind
        : field.name === "credential_id"
          ? item?.configuration?.credential_id
          : item?.[field.name];
    if (field.type === "provider" && value == null) return "auto";
    if (value === undefined) return field.initial || "";
    if (value === null) return "";
    if (field.type === "json") return JSON.stringify(value, null, 2);
    if (
      field.name === "tools" ||
      field.name === "domains" ||
      field.name === "credential_ids"
    )
      return value.join(",");
    if (field.type === "datetime-local") {
      const date = new Date(value * 1000);
      return new Date(date.getTime() - date.getTimezoneOffset() * 60000)
        .toISOString()
        .slice(0, 16);
    }
    return String(value);
  }
  return (
    <Modal
      title={`${item ? "Edit" : "New"}${page === "capabilities" ? "Tools" : navigation.find((item) => item.id === page)?.label}`}
      close={close}
      busy={busy}
    >
      <form
        ref={formRef}
        onSubmit={submit}
        aria-busy={busy}
        onChange={() => setConnectionRevision((value) => value + 1)}
      >
        {resourceFields[page].map((field) =>
          page === "grants" && field.name === "tools" ? (
            <GrantToolPicker
              key="grant-tools"
              initial={item?.tools || RESEARCH_TOOLS}
            />
          ) : page === "settings" && field.name === "base_url" ? (
            <ProviderConnectionFields
              key="connection"
              item={item}
              form={formRef}
              revision={connectionRevision}
              saving={busy}
            />
          ) : page === "settings" &&
            ["model", "api_key"].includes(field.name) ? null : (
            <label
              key={field.name}
              className={
                field.type === "checkbox" ? "checkbox-field" : undefined
              }
            >
              {field.type === "checkbox" ? (
                <>
                  <input
                    name={field.name}
                    type="checkbox"
                    defaultChecked={initial(field) === "true"}
                  />
                  {field.label}
                </>
              ) : (
                <>
                  {field.label}
                  {["textarea", "json"].includes(field.type || "") ? (
                    <textarea
                      name={field.name}
                      defaultValue={
                        field.name === "configuration"
                          ? undefined
                          : initial(field)
                      }
                      value={
                        field.name === "configuration"
                          ? configuration
                          : undefined
                      }
                      onChange={
                        field.name === "configuration"
                          ? (event) => setConfiguration(event.target.value)
                          : undefined
                      }
                      rows={field.type === "json" ? 5 : 3}
                      required={field.required}
                      className={field.type === "json" ? "code-input" : ""}
                      spellCheck={field.type !== "json"}
                      autoComplete={page === "credentials" ? "off" : undefined}
                    />
                  ) : [
                      "provider",
                      "grant",
                      "kind",
                      "scope",
                      "credential",
                    ].includes(field.type || "") ? (
                    <select
                      name={field.name}
                      defaultValue={
                        initial(field) ||
                        (field.type === "kind"
                          ? "http"
                          : field.type === "scope"
                            ? "private"
                            : "")
                      }
                      onChange={
                        field.type === "kind"
                          ? (event) =>
                              setConfiguration((previous) =>
                                previous === httpConfiguration ||
                                previous === pythonConfiguration
                                  ? event.target.value === "python"
                                    ? pythonConfiguration
                                    : httpConfiguration
                                  : previous,
                              )
                          : undefined
                      }
                      required={field.required}
                    >
                      {field.type === "kind" ? (
                        <>
                          <option value="http">HTTP API</option>
                          <option value="python">Isolated Python</option>
                        </>
                      ) : field.type === "scope" ? (
                        <>
                          <option value="private">Only me</option>
                          <option value="team">Team</option>
                        </>
                      ) : (
                        <>
                          <option value="">
                            {field.type === "credential"
                              ? "No credential"
                              : "Select"}
                          </option>
                          {field.type === "provider" && (
                            <option value="auto">Choose an available model</option>
                          )}
                          {(field.type === "provider"
                            ? providers
                            : field.type === "grant"
                              ? grants
                              : credentials
                          ).map((option) => (
                            <option key={option.id} value={option.id}>
                              {option.name}
                            </option>
                          ))}
                        </>
                      )}
                    </select>
                  ) : (
                    <input
                      name={field.name}
                      type={field.type || "text"}
                      defaultValue={initial(field)}
                      required={field.required}
                      min={field.min}
                      max={field.max}
                      autoComplete={
                        field.type === "password" ? "new-password" : undefined
                      }
                    />
                  )}
                </>
              )}
              {field.hint && <span className="field-hint">{field.hint}</span>}
              {field.name === "api_key" && item && (
                <span className="field-hint">
                  {item.has_api_key
                    ? "A key is saved. Leave blank to keep it or enter a new key to replace it."
                    : "Leave blank to keep using this connection without a key."}
                </span>
              )}
            </label>
          ),
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button className="primary" disabled={busy}>
          {busy ? "Saving…" : "Save"}
          <Check size={16} />
        </button>
      </form>
    </Modal>
  );
}

export function EvaluationForm({
  page,
  item,
  close,
  done,
}: {
  page: Page;
  item: Entity;
  close: () => void;
  done: (result: Entity) => void;
}) {
  const [tasks, setTasks] = useState<Entity[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (page === "capabilities")
      api<Entity[]>("/tasks")
        .then(setTasks)
        .catch((error) => setError(error.message));
  }, [page]);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    const form = Object.fromEntries(new FormData(event.currentTarget));
    const body =
      page === "memories"
        ? {
            passed: form.passed === "true",
            evidence: String(form.evidence)
              .split(/[,，\n]/)
              .map((value) => value.trim())
              .filter(Boolean),
            note: form.note,
          }
        : { task_id: form.task_id };
    try {
      done(await post(`/${page}/${item.id}/evaluate`, body));
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title={page === "memories" ? "Record lesson verification" : `Verify capability · ${item.name}`}
      close={close}
      busy={busy}
    >
      <form onSubmit={submit} aria-busy={busy}>
        {page === "memories" ? (
          <>
            <p className="muted form-intro">
              Use independently verified artifacts as evidence. Find their IDs in the task’s artifacts section.
            </p>
            <label>
              Verification result
              <select name="passed">
                <option value="true">Passed</option>
                <option value="false">Rejected</option>
              </select>
            </label>
            <label>
              Evidence artifact IDs
              <textarea
                name="evidence"
                required
                rows={3}
                placeholder="Separate IDs with commas or new lines"
              />
            </label>
            <label>
              Verification notes
              <textarea name="note" rows={3} />
            </label>
          </>
        ) : (
          <>
            <p className="muted form-intro">
              Run the configured tests in the selected task’s workspace using its tool grant and service credentials.
            </p>
            <label>
              Test task
              <select name="task_id" required>
                <option value="">Choose a task with the required tool grant</option>
                {tasks.map((task) => (
                  <option key={task.id} value={task.id}>
                    {task.title}
                  </option>
                ))}
              </select>
            </label>
            {!item.test_cases?.length && (
              <p className="notice">
                This capability has no tests. Add cases with input and expected values before verifying.
              </p>
            )}
          </>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button
          className="primary"
          disabled={
            busy ||
            (page === "capabilities" &&
              (!tasks.length || !item.test_cases?.length))
          }
        >
          {busy ? "Verifying…" : page === "memories" ? "Log verification" : "Run verification"}
          <Check size={16} />
        </button>
      </form>
    </Modal>
  );
}
