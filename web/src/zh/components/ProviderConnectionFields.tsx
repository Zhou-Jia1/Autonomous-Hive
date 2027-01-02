import { useEffect, useRef, useState } from "react";
import type { RefObject } from "react";
import { FlaskConical, List, LoaderCircle } from "lucide-react";
import { post } from "../api";
import type { Entity } from "../api";

export function ProviderConnectionFields({
  item,
  form,
  revision,
  saving,
}: {
  item: Entity | null;
  form: RefObject<HTMLFormElement | null>;
  revision: number;
  saving: boolean;
}) {
  const [baseUrl, setBaseUrl] = useState(
    item?.base_url || "https://api.openai.com/v1",
  );
  const [model, setModel] = useState(item?.model || "");
  const [apiKey, setApiKey] = useState("");
  const [models, setModels] = useState<{ id: string }[]>([]);
  const [search, setSearch] = useState("");
  const [pending, setPending] = useState<"models" | "test" | null>(null);
  const [feedback, setFeedback] = useState<{
    ok: boolean;
    message: string;
  } | null>(null);
  const sequence = useRef(0);
  const controller = useRef<AbortController | null>(null);

  useEffect(() => {
    sequence.current++;
    controller.current?.abort();
    setPending(null);
    setFeedback(null);
  }, [revision]);
  useEffect(
    () => () => {
      sequence.current++;
      controller.current?.abort();
    },
    [],
  );

  function payload(kind: "models" | "test") {
    const values = new FormData(form.current!);
    const key = String(values.get("api_key") || "").trim();
    return {
      ...(item ? { provider_id: item.id } : {}),
      base_url: String(values.get("base_url") || "").trim(),
      ...(key || !item ? { api_key: key } : {}),
      timeout_seconds: Number(values.get("timeout_seconds") || 120),
      ...(kind === "test"
        ? {
            model: String(values.get("model") || "").trim(),
            max_output_tokens: Number(values.get("max_output_tokens") || 4096),
            output_token_parameter: String(
              values.get("output_token_parameter") || "max_tokens",
            ),
          }
        : {}),
    };
  }

  async function probe(kind: "models" | "test") {
    const values = payload(kind);
    if (!values.base_url || (kind === "test" && !values.model)) {
      setFeedback({
        ok: false,
        message: !values.base_url
          ? "请先填写 API 地址。"
          : "请先填写或选择要测试的模型。",
      });
      return;
    }
    controller.current?.abort();
    const request = ++sequence.current;
    const abort = new AbortController();
    controller.current = abort;
    const signature = JSON.stringify(values);
    setPending(kind);
    setFeedback(null);
    if (kind === "models") {
      setModels([]);
      setSearch("");
    }
    try {
      const result = await post<Entity>(`/providers/${kind}`, values, {
        signal: abort.signal,
      });
      if (
        request !== sequence.current ||
        signature !== JSON.stringify(payload(kind))
      )
        return;
      if (result.base_url) setBaseUrl(result.base_url);
      if (kind === "models") {
        setModels(result.models);
        setFeedback({
          ok: true,
          message: result.models.length
            ? `已获取 ${result.models.length} 个模型，选择后可测试是否可调用。`
            : "服务返回了空模型列表，可手动填写模型标识后测试。",
        });
      } else {
        setFeedback({
          ok: true,
          message: `测试通过 · ${result.latency_ms} ms · ${result.usage_reported === false ? "估算 " : ""}${result.tokens} Token · 结构化输出正常`,
        });
      }
    } catch (error) {
      if (request === sequence.current && !abort.signal.aborted)
        setFeedback({ ok: false, message: (error as Error).message });
    } finally {
      if (request === sequence.current) setPending(null);
    }
  }

  const filtered = models.filter(({ id }) =>
    id.toLowerCase().includes(search.toLowerCase()),
  );
  return (
    <div className="provider-connection-fields">
      <label>
        API 地址
        <input
          name="base_url"
          type="url"
          required
          value={baseUrl}
          onChange={(event) => {
            setBaseUrl(event.target.value);
            setModels([]);
          }}
        />
      </label>
      <label>
        模型标识
        <input
          name="model"
          required
          value={model}
          onChange={(event) => setModel(event.target.value)}
          placeholder="输入模型标识，或获取列表后选择"
        />
      </label>
      <label>
        API Key
        <input
          name="api_key"
          type="password"
          autoComplete="new-password"
          value={apiKey}
          onChange={(event) => {
            setApiKey(event.target.value);
            setModels([]);
          }}
        />
        {item && (
          <span className="field-hint">
            {item.has_api_key
              ? "已保存密钥；留空使用原密钥进行获取和测试。"
              : "无密钥连接可留空。"}
          </span>
        )}
      </label>
      <div className="provider-probe-actions" aria-busy={!!pending}>
        <button
          className="secondary"
          type="button"
          disabled={!!pending || saving}
          onClick={() => probe("models")}
        >
          {pending === "models" ? (
            <LoaderCircle size={16} className="spin" />
          ) : (
            <List size={16} />
          )}
          {pending === "models" ? "正在获取…" : "获取可用模型"}
        </button>
        <button
          className="secondary"
          type="button"
          disabled={!!pending || saving}
          onClick={() => probe("test")}
        >
          {pending === "test" ? (
            <LoaderCircle size={16} className="spin" />
          ) : (
            <FlaskConical size={16} />
          )}
          {pending === "test" ? "正在测试…" : "测试模型"}
        </button>
      </div>
      <p className="field-hint">
        获取列表无需填写模型。测试会发送一次小型模型请求，可能产生少量 Token
        费用。
      </p>
      {feedback && (
        <p
          className={
            feedback.ok
              ? "provider-probe-result success"
              : "provider-probe-result error"
          }
          role={feedback.ok ? "status" : "alert"}
        >
          {feedback.message}
        </p>
      )}
      {models.length > 0 && (
        <div className="provider-model-picker">
          <label>
            搜索可用模型
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="按模型名称筛选"
            />
          </label>
          <label>
            选择可用模型（{filtered.length} / {models.length}）
            <select
              value={filtered.some(({ id }) => id === model) ? model : ""}
              onChange={(event) => {
                if (event.target.value) setModel(event.target.value);
              }}
            >
              <option value="">
                {filtered.length ? "选择后填入模型标识" : "没有匹配的模型"}
              </option>
              {filtered.map(({ id }) => (
                <option key={id} value={id}>
                  {id}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}
    </div>
  );
}
