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
    message = "操作已完成。",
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
      setNotice("已复制。");
    } catch {
      setError("复制失败，请手动选择并复制。");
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
          {loading ? "正在读取…" : `${items.length} 条记录`}
        </span>
        {resourceFields[page] && (
          <button className="primary" onClick={() => setCreating(true)}>
            <Plus size={16} />
            {page === "settings"
              ? "连接模型"
              : page === "credentials"
                ? "添加凭据"
                : "新建"}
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
                "邀请已创建。",
              );
              if (result) setInvite(result.token);
            }}
          >
            <Plus size={16} />
            {busy ? "创建中…" : "邀请成员"}
          </button>
        )}
      </div>
      {invite && (
        <div className="notice">
          邀请令牌，请交给需要加入的成员。
          <code className="invite-token">{invite}</code>
          <button className="secondary" onClick={() => copy(invite)}>
            复制令牌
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
          <Empty>正在读取记录…</Empty>
        </section>
      ) : !items.length ? (
        <section className="panel">
          <Empty>
            {page === "memories"
              ? "任务交付后会生成候选经验，通过独立证据评估后启用。"
              : page === "credentials"
                ? "添加 HTTP 服务所需的凭据，然后在自定义能力中选择。"
                : "添加第一条记录，建立蜂巢的工作条件。"}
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
                        {item.has_api_key ? "已保存 API Key" : "未设置 API Key"}
                      </span>
                    </>
                  )}
                  {page === "goals" && (
                    <span>
                      {item.interval_seconds
                        ? `每 ${item.interval_seconds} 秒`
                        : `事件 ${item.event_type}`}{" "}
                      · {item.enabled ? "持续工作" : "已暂停"}
                    </span>
                  )}
                  {page === "workflows" && (
                    <span>
                      {item.steps?.length} 个步骤 · 版本 {item.version} ·{" "}
                      {item.scope === "team" ? "团队共享" : "私有流程"}
                    </span>
                  )}
                  {page === "memories" && (
                    <span>
                      成功 {item.successes || 0} · 失败 {item.failures || 0} ·{" "}
                      {item.scope === "private" ? "私有经验" : "团队经验"}
                    </span>
                  )}
                  {page === "grants" && (
                    <>
                      <span>
                        {item.daily_tokens == null
                          ? "每日 Token 不限额"
                          : `每日预算 ${number(item.daily_tokens)} Token`}
                      </span>
                      <span>
                        今日已用{" "}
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
                          ? `到期 ${date(item.expires_at)}`
                          : "未设置到期时间"}
                      </span>
                    </>
                  )}
                  {page === "team" && (
                    <span>
                      {item.role === "admin" ? "管理员" : "成员"}
                      {item.user_id === user.user_id ? " · 自己" : ""}
                    </span>
                  )}
                  {page === "credentials" && (
                    <>
                      <span>请求头已加密保存</span>
                      <code className="resource-id">{item.id}</code>
                    </>
                  )}
                  {page === "capabilities" && (
                    <span>
                      {item.executor_kind === "python"
                        ? "隔离 Python"
                        : "HTTP 接口"}{" "}
                      · {item.scope === "team" ? "团队共享" : "私有能力"}
                    </span>
                  )}
                </div>
                {page === "capabilities" && !!item.evaluations?.length && (
                  <details className="validation-results">
                    <summary>
                      验证结果 ·{" "}
                      {
                        item.evaluations.filter(
                          (result: Entity) => result.passed,
                        ).length
                      }{" "}
                      / {item.evaluations.length} 通过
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
                        编辑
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
                            "已创建目标任务，可在全部任务中查看。",
                          )
                        }
                      >
                        <Play size={14} />
                        立即执行
                      </button>
                      <button
                        className="text-button"
                        disabled={busy}
                        onClick={() =>
                          action(
                            `/goals/${item.id}`,
                            { enabled: !item.enabled },
                            "PATCH",
                            item.enabled ? "目标已暂停。" : "目标已启用。",
                          )
                        }
                      >
                        {item.enabled ? "暂停" : "启用"}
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
                            `撤销授权「${item.name}」？使用此授权的任务将无法继续执行工具。`,
                          )
                        )
                          action(`/grants/${item.id}/revoke`);
                      }}
                    >
                      撤销授权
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
                          登记验证
                        </button>
                        {item.status === "active" &&
                          item.scope === "private" && (
                            <button
                              className="text-button"
                              disabled={busy}
                              onClick={() => {
                                if (
                                  window.confirm("将这条经验共享给团队成员？")
                                )
                                  action(
                                    `/memories/${item.id}/share`,
                                    {},
                                    "POST",
                                    "经验已共享给团队。",
                                  );
                              }}
                            >
                              共享给团队
                            </button>
                          )}
                        <button
                          className="text-button danger"
                          disabled={busy}
                          onClick={() => {
                            if (
                              window.confirm(
                                "撤销这条经验？它将不再用于后续任务。",
                              )
                            )
                              action(`/memories/${item.id}/revoke`);
                          }}
                        >
                          撤销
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
                          运行验证
                        </button>
                        <button
                          className="text-button danger"
                          disabled={busy}
                          onClick={() => {
                            if (window.confirm(`撤销能力「${item.name}」？`))
                              action(`/capabilities/${item.id}/revoke`);
                          }}
                        >
                          撤销
                        </button>
                      </>
                    )}
                  {page === "credentials" && (
                    <>
                      <button
                        className="text-button"
                        onClick={() => copy(item.id)}
                      >
                        复制凭据 ID
                      </button>
                      {writable && (
                        <button
                          className="text-button danger"
                          disabled={busy}
                          onClick={() => {
                            if (
                              window.confirm(
                                `删除凭据「${item.name}」？引用它的 HTTP 能力将无法继续使用该凭据。`,
                              )
                            )
                              action(
                                `/credentials/${item.id}`,
                                {},
                                "DELETE",
                                "凭据已删除。",
                              );
                          }}
                        >
                          删除凭据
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
                              `将「${item.name || item.email}」移出团队？该成员的登录会话会立即失效。`,
                            )
                          )
                            action(
                              `/members/${item.user_id}`,
                              {},
                              "DELETE",
                              "成员已移出团队。",
                            );
                        }}
                      >
                        移出团队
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
            setNotice("已保存。");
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
              `验证已登记，当前状态：${statuses[result.status] || result.status}。`,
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
            throw new Error(`${field.label} 格式不正确，请检查 JSON。`);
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
        throw new Error("HTTP 请求头必须是对象，且每个值都必须是字符串。");
      if (page === "capabilities") {
        if (
          !data.configuration ||
          Array.isArray(data.configuration) ||
          typeof data.configuration !== "object"
        )
          throw new Error("执行配置必须是 JSON 对象。");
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
      title={`${item ? "编辑" : "新建"}${page === "capabilities" ? "能力" : navigation.find((item) => item.id === page)?.label}`}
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
                          <option value="http">HTTP 接口</option>
                          <option value="python">隔离 Python</option>
                        </>
                      ) : field.type === "scope" ? (
                        <>
                          <option value="private">仅自己</option>
                          <option value="team">团队共享</option>
                        </>
                      ) : (
                        <>
                          <option value="">
                            {field.type === "credential"
                              ? "不使用服务凭据"
                              : "请选择"}
                          </option>
                          {field.type === "provider" && (
                            <option value="auto">自动选择可用模型</option>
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
                    ? "已保存密钥；留空保留原密钥，填写新值可替换。"
                    : "留空继续使用无密钥连接。"}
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
          {busy ? "正在保存…" : "保存"}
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
      title={page === "memories" ? "登记经验验证" : `验证能力 · ${item.name}`}
      close={close}
      busy={busy}
    >
      <form onSubmit={submit} aria-busy={busy}>
        {page === "memories" ? (
          <>
            <p className="muted form-intro">
              使用独立验证的产物作为证据。产物 ID 可在任务详情的产物区找到。
            </p>
            <label>
              验证结论
              <select name="passed">
                <option value="true">通过</option>
                <option value="false">未通过</option>
              </select>
            </label>
            <label>
              证据产物 ID
              <textarea
                name="evidence"
                required
                rows={3}
                placeholder="多个 ID 用逗号或换行分隔"
              />
            </label>
            <label>
              验证说明
              <textarea name="note" rows={3} />
            </label>
          </>
        ) : (
          <>
            <p className="muted form-intro">
              在所选任务的工作目录内运行配置中的验证用例，使用该任务的工具授权与服务凭据。
            </p>
            <label>
              验证任务
              <select name="task_id" required>
                <option value="">选择具备相应工具授权的任务</option>
                {tasks.map((task) => (
                  <option key={task.id} value={task.id}>
                    {task.title}
                  </option>
                ))}
              </select>
            </label>
            {!item.test_cases?.length && (
              <p className="notice">
                这个能力没有验证用例。请创建包含 input 与 expected
                用例的能力后再验证。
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
          {busy ? "验证中…" : page === "memories" ? "登记验证" : "运行验证"}
          <Check size={16} />
        </button>
      </form>
    </Modal>
  );
}
