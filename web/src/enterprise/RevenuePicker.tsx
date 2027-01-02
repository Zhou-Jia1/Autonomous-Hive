import { useEffect, useRef, useState } from "react";
import { enterprise } from "./api";
import type { BusinessRecord } from "./api";
import { revenueEntryPage, revenueRecordPage } from "./revenue-api";
import {
  canonicalSourceOptions,
  revenueSourceAllowed,
  fullReadable,
} from "./revenue-model";
import { permitted } from "./permission-model";
import type { RevenueEntry } from "./revenue-model";

export function RevenueRecordPicker({
  objectKey,
  label,
  value,
  initialId,
  refreshToken,
  required = true,
  referenceOnly = false,
  onChange,
}: {
  objectKey: string;
  label: string;
  value: BusinessRecord | null;
  initialId?: string;
  refreshToken?: unknown;
  required?: boolean;
  referenceOnly?: boolean;
  onChange: (value: BusinessRecord | null) => void;
}) {
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<{ items: BusinessRecord[]; total: number }>({
    items: [],
    total: 0,
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const changeRef = useRef(onChange);
  changeRef.current = onChange;
  useEffect(() => {
    const abort = new AbortController();
    setLoading(true);
    const timer = setTimeout(() => {
      revenueRecordPage(objectKey, search.trim(), offset, abort.signal)
        .then((next) => {
          if (!abort.signal.aborted) {
            setPage(next);
            setError("");
          }
        })
        .catch((cause) => {
          if (!abort.signal.aborted) {
            setPage({ items: [], total: 0 });
            setError((cause as Error).message);
          }
        })
        .finally(() => {
          if (!abort.signal.aborted) setLoading(false);
        });
    }, 200);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [objectKey, search, offset]);
  useEffect(() => {
    if (!initialId) return;
    let active = true;
    enterprise<BusinessRecord>(`/records/${encodeURIComponent(initialId)}`)
      .then((item) => {
        if (active && item.object_key === objectKey) changeRef.current(item);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
    // An initial formal reference is loaded once; subsequent selection stays explicit.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialId]);
  useEffect(() => {
    if (!value?.id) return;
    let active = true;
    enterprise<BusinessRecord>(`/records/${encodeURIComponent(value.id)}`)
      .then((item) => {
        if (active)
          changeRef.current(item.object_key === objectKey ? item : null);
      })
      .catch((cause) => {
        if (active) {
          changeRef.current(null);
          setError(`所选来源无法重新核验：${(cause as Error).message}`);
        }
      });
    return () => {
      active = false;
    };
  }, [value?.id, objectKey, page, refreshToken]);
  const items = canonicalSourceOptions(page.items, value);
  const sourceAllowed = (item: BusinessRecord) =>
    referenceOnly
      ? fullReadable(item) && permitted(item, "read")
      : revenueSourceAllowed(item);
  return (
    <div className="revenue-picker">
      <label>
        查找{label}
        <input
          type="search"
          aria-label={`查找${label}`}
          placeholder="按标题或业务字段搜索"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            setOffset(0);
          }}
        />
      </label>
      <label>
        选择{label}
        <select
          required={required}
          aria-label={`选择${label}`}
          value={value?.id || ""}
          onChange={(event) =>
            onChange(
              items.find((item) => item.id === event.target.value) || null,
            )
          }
        >
          <option value="">请选择已批准的{label}</option>
          {items.map((item) => (
            <option
              key={item.id}
              value={item.id}
              disabled={
                !sourceAllowed(item) ||
                item.status !== "approved" ||
                !!item.active_process_id
              }
            >
              {item.title} · v{item.version}
              {!sourceAllowed(item) ? " · 权限不足" : ""}
            </option>
          ))}
        </select>
      </label>
      <div className="revenue-pagination">
        <span>
          {loading
            ? "正在查找…"
            : `共 ${page.total} 条 · ${offset + 1}–${Math.min(offset + page.items.length, page.total)}`}
        </span>
        <button
          type="button"
          className="ent-button"
          disabled={loading || offset === 0}
          onClick={() => setOffset(Math.max(0, offset - 20))}
        >
          上一页
        </button>
        <button
          type="button"
          className="ent-button"
          disabled={loading || offset + 20 >= page.total}
          onClick={() => setOffset(offset + 20)}
        >
          下一页
        </button>
      </div>
      {error && (
        <p className="ent-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

export function AcceptancePicker({
  value,
  onChange,
  required = true,
}: {
  value: RevenueEntry | null;
  onChange: (entry: RevenueEntry | null) => void;
  required?: boolean;
}) {
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<{ items: RevenueEntry[]; total: number }>({
    items: [],
    total: 0,
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    const abort = new AbortController();
    setLoading(true);
    const timer = setTimeout(() => {
      revenueEntryPage("acceptance", search.trim(), offset, abort.signal)
        .then((next) => {
          if (!abort.signal.aborted) {
            setPage(next);
            setError("");
          }
        })
        .catch((cause) => {
          if (!abort.signal.aborted) {
            setPage({ items: [], total: 0 });
            setError((cause as Error).message);
          }
        })
        .finally(() => {
          if (!abort.signal.aborted) setLoading(false);
        });
    }, 200);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [search, offset]);
  const items =
    value && !page.items.some((item) => item.id === value.id)
      ? [value, ...page.items]
      : page.items;
  return (
    <div className="revenue-picker">
      <label>
        查找有效交付验收
        <input
          type="search"
          aria-label="查找有效交付验收"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            setOffset(0);
          }}
          placeholder="输入验收或业务记录编号"
        />
      </label>
      <label>
        选择有效交付验收
        <select
          required={required}
          aria-label="选择有效交付验收"
          value={value?.id || ""}
          onChange={(event) =>
            onChange(
              items.find((item) => item.id === event.target.value) || null,
            )
          }
        >
          <option value="">请选择有权查看的有效验收</option>
          {items.map((item) => (
            <option key={item.id} value={item.id} disabled={!item.active}>
              {item.id} · 交付 {item.deliverable_id} · {item.accepted_date}
            </option>
          ))}
        </select>
      </label>
      <div className="revenue-pagination">
        <span>{loading ? "正在查找…" : `共 ${page.total} 条`}</span>
        <button
          type="button"
          className="ent-button"
          disabled={loading || offset === 0}
          onClick={() => setOffset(Math.max(0, offset - 20))}
        >
          上一页
        </button>
        <button
          type="button"
          className="ent-button"
          disabled={loading || offset + 20 >= page.total}
          onClick={() => setOffset(offset + 20)}
        >
          下一页
        </button>
      </div>
      {error && (
        <p className="ent-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
