import { countLabel } from '../count';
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
          ? "Enter an API URL first."
          : "Enter or select a model to test.",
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
            ? `Found ${countLabel(result.models.length, 'model')}. Select one to test it.`
            : "No models returned. Enter a model ID manually to test it.",
        });
      } else {
        setFeedback({
          ok: true,
          message: `Test passed · ${result.latency_ms} ms · ${result.usage_reported === false ? "estimated " : ""}${countLabel(result.tokens, 'token')} · Structured output verified`,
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
        API base URL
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
        Model ID
        <input
          name="model"
          required
          value={model}
          onChange={(event) => setModel(event.target.value)}
          placeholder="Type an ID or select a model from the list"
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
              ? "A key is saved. Leave this blank to use it for discovery and testing."
              : "Leave blank for keyless connections."}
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
          {pending === "models" ? "Listing…" : "List models"}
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
          {pending === "test" ? "Testing…" : "Test model"}
        </button>
      </div>
      <p className="field-hint">
        You can fetch the list without a model ID. Testing sends a small request that may incur a charge.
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
            Search models
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Filter by name"
            />
          </label>
          <label>
            Select a model ({filtered.length} / {models.length})
            <select
              value={filtered.some(({ id }) => id === model) ? model : ""}
              onChange={(event) => {
                if (event.target.value) setModel(event.target.value);
              }}
            >
              <option value="">
                {filtered.length ? "Select to fill in the model ID" : "No matching models"}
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
