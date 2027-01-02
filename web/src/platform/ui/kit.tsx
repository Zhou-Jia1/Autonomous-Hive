// Shared UI kit: buttons, fields, overlays, data states, tables and formatting.
import { useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";
import { AlertCircle, CheckCircle2, ChevronDown, ChevronUp, Inbox, Info, Loader2, Lock, RefreshCw, ShieldOff, TriangleAlert, X } from "lucide-react";
import { dec } from "../core/decimal.ts";
import type { FieldDef, Option, Tone } from "../core/types.ts";
import type { ApiClientError } from "../api/client.ts";
import { dismissToast, useToasts } from "../api/hooks.ts";

export function Button({ children, kind = "default", size, icon, loading, className = "", ...rest }: React.ButtonHTMLAttributes<HTMLButtonElement> & { kind?: "default" | "primary" | "danger" | "ghost" | "ai" | "danger-solid"; size?: "sm" | "lg"; icon?: ReactNode; loading?: boolean }) {
  const cls = ["btn", kind === "danger-solid" ? "danger solid" : kind !== "default" ? kind : "", size ?? "", !children ? "icon" : "", className].filter(Boolean).join(" ");
  return (
    <button type="button" className={cls} disabled={rest.disabled || loading} aria-busy={loading || undefined} {...rest}>
      {loading ? <Loader2 size={14} className="spin" /> : icon}
      {children}
    </button>
  );
}

export function Tag({ tone = "neutral", children, plain, title }: { tone?: Tone | "sim" | "ai" | "live" | "outline"; children: ReactNode; plain?: boolean; title?: string }) {
  return <span className={`tag ${tone}${plain ? " plain" : ""}`} title={title}>{children}</span>;
}

export function SimTag({ label = "契约模拟" }: { label?: string }) {
  return <Tag tone="sim" plain title="数据来自浏览器内的契约模拟服务，不是正式后端">{label}</Tag>;
}

export function Spinner({ size = 16 }: { size?: number }) {
  return <Loader2 size={size} className="spin" style={{ animation: "spin .9s linear infinite" }} />;
}

export function Skeleton({ rows = 5, height = 16 }: { rows?: number; height?: number }) {
  return (
    <div className="col" style={{ padding: 16 }} aria-busy="true" aria-label="加载中">
      {Array.from({ length: rows }, (_, i) => <div key={i} className="skeleton" style={{ height, width: `${70 + ((i * 37) % 30)}%` }} />)}
    </div>
  );
}

export function Empty({ title = "暂无数据", children, action }: { title?: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="state">
      <div className="ico"><Inbox size={22} /></div>
      <h4>{title}</h4>
      {children && <p>{children}</p>}
      {action}
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: ApiClientError | Error; onRetry?: () => void }) {
  const e = error as ApiClientError;
  if (e.status === 403) return <Denied message={e.message} />;
  if (e.status === 404 && e.code === "NOT_FOUND") return <div className="state"><div className="ico"><Inbox size={22} /></div><h4>记录不存在或无权访问</h4><p>{e.message}</p></div>;
  const timeout = e.code === "TIMEOUT";
  return (
    <div className="state error" role="alert">
      <div className="ico"><AlertCircle size={22} /></div>
      <h4>{timeout ? "请求超时" : e.code === "OFFLINE" ? "网络不可用" : e.code === "NOT_IMPLEMENTED_BY_BACKEND" ? "后端尚未实现该接口" : "加载失败"}</h4>
      <p>{e.message}{e.requestId ? `（请求号 ${e.requestId}）` : ""}</p>
      {onRetry && <Button icon={<RefreshCw size={14} />} onClick={onRetry}>重试</Button>}
    </div>
  );
}

export function Denied({ message }: { message?: string }) {
  return (
    <div className="state denied" role="alert">
      <div className="ico"><ShieldOff size={22} /></div>
      <h4>无访问权限</h4>
      <p>{message ?? "当前身份与岗位没有访问此内容的权限。"}可在右上角切换到有权限的岗位，或向安全管理员申请授权。</p>
    </div>
  );
}

/** Standard loading / error / empty wrapper. */
export function Load<T>({ q, children, empty, rows }: { q: { data: T | undefined; error: ApiClientError | null; loading: boolean; reload: () => void }; children: (d: T) => ReactNode; empty?: (d: T) => boolean; rows?: number }) {
  if (q.error) return <ErrorState error={q.error} onRetry={q.reload} />;
  if (q.data === undefined) return <Skeleton rows={rows} />;
  if (empty?.(q.data)) return <Empty />;
  return <>{children(q.data)}</>;
}

export function Modal({ title, onClose, children, footer, size, busy }: { title: ReactNode; onClose: () => void; children: ReactNode; footer?: ReactNode; size?: "wide" | "xwide"; busy?: boolean }) {
  const ref = useRef<HTMLElement>(null);
  const id = useId();
  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    const first = ref.current?.querySelector<HTMLElement>("input, select, textarea, button:not([aria-label='关闭'])");
    first?.focus();
    return () => { if (prev?.isConnected) prev.focus(); };
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!ref.current || [...document.querySelectorAll(".overlay > .modal")].at(-1) !== ref.current) return;
      if (e.key === "Escape" && !busy) onClose();
      if (e.key === "Tab" && ref.current) {
        const nodes = [...ref.current.querySelectorAll<HTMLElement>("button, input, select, textarea, a[href], [tabindex]:not([tabindex='-1'])")].filter((n) => !n.hasAttribute("disabled"));
        if (!nodes.length) return;
        const [a, b] = [nodes[0], nodes[nodes.length - 1]];
        if (e.shiftKey && document.activeElement === a) { e.preventDefault(); b.focus(); }
        else if (!e.shiftKey && document.activeElement === b) { e.preventDefault(); a.focus(); }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("keydown", onKey); };
  }, [onClose, busy]);
  return (
    <div className="overlay" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <section ref={ref} className={`modal ${size ?? ""}`} role="dialog" aria-modal="true" aria-labelledby={id}>
        <div className="hd"><h3 id={id}>{title}</h3><Button kind="ghost" aria-label="关闭" icon={<X size={16} />} onClick={onClose} disabled={busy} /></div>
        <div className="bd">{children}</div>
        {footer && <div className="ft">{footer}</div>}
      </section>
    </div>
  );
}

export function Drawer({ title, onClose, children, footer, wide, actions }: { title: ReactNode; onClose: () => void; children: ReactNode; footer?: ReactNode; wide?: boolean; actions?: ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <>
      <div className="drawer-wrap" onClick={onClose} />
      <aside className={`drawer${wide ? " wide" : ""}`} role="dialog" aria-modal="true" aria-label={typeof title === "string" ? title : "详情"}>
        <div className="hd"><div className="grow">{typeof title === "string" ? <h3>{title}</h3> : title}</div>{actions}<Button kind="ghost" aria-label="关闭" icon={<X size={16} />} onClick={onClose} /></div>
        <div className="bd">{children}</div>
        {footer && <div className="ft">{footer}</div>}
      </aside>
    </>
  );
}

/** Confirmation with optional mandatory reason; used for sensitive/irreversible actions. */
export function Confirm({ title, message, reason, reasonLabel = "原因", danger, confirmLabel = "确认", onConfirm, onClose, extra, validationKey }: { title: string; message?: ReactNode; reason?: boolean; reasonLabel?: string; danger?: boolean; confirmLabel?: string; onConfirm: (reason: string) => Promise<unknown> | void; onClose: () => void; extra?: ReactNode; validationKey?: string }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => setError(""), [validationKey]);
  const submit = async () => {
    if (reason && !text.trim()) { setError("请填写" + reasonLabel); return; }
    setBusy(true);
    try { await onConfirm(text.trim()); onClose(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  return (
    <Modal title={title} onClose={onClose} busy={busy} footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button kind={danger ? "danger-solid" : "primary"} loading={busy} onClick={submit}>{confirmLabel}</Button></>}>
      <div className="col gap-3">
        {message && <div className="callout warn"><TriangleAlert size={16} /><div className="grow">{message}</div></div>}
        {extra}
        {reason && <div className="field"><label>{reasonLabel} <span className="req">*</span></label><textarea aria-label={reasonLabel} aria-invalid={!!error && !text.trim()} className={`textarea${error && !text.trim() ? " invalid" : ""}`} value={text} onChange={(e) => { setText(e.target.value); setError(""); }} placeholder="将记录到审计日志" autoFocus /></div>}
        {error && <div className="field"><span className="err">{error}</span></div>}
      </div>
    </Modal>
  );
}

export function Tabs<T extends string>({ value, onChange, items }: { value: T; onChange: (v: T) => void; items: Array<{ id: T; label: ReactNode; count?: number; hidden?: boolean }> }) {
  return (
    <div className="tabs" role="tablist">
      {items.filter((i) => !i.hidden).map((i) => (
        <button key={i.id} role="tab" aria-selected={value === i.id} className={value === i.id ? "on" : ""} onClick={() => onChange(i.id)}>
          {i.label}{i.count !== undefined && <span className="pill">{i.count}</span>}
        </button>
      ))}
    </div>
  );
}

export function Toasts() {
  const list = useToasts();
  const icons = { success: <CheckCircle2 size={18} color="var(--success)" />, error: <AlertCircle size={18} color="var(--danger)" />, warning: <TriangleAlert size={18} color="var(--warning)" />, info: <Info size={18} color="var(--info)" />, pending: <Loader2 size={18} className="spin" color="var(--progress)" /> };
  return (
    <div className="toasts" aria-live="polite">
      {list.map((t) => (
        <div key={t.id} className={`toast ${t.kind}`} role={t.kind === "error" ? "alert" : "status"}>
          {icons[t.kind]}
          <div className="grow"><div className="t">{t.title}</div>{t.detail && <div className="d">{t.detail}</div>}{t.requestId && <div className="d xs mono">请求号 {t.requestId}</div>}</div>
          <button className="btn ghost icon sm" aria-label="关闭通知" onClick={() => dismissToast(t.id)}><X size={14} /></button>
        </div>
      ))}
    </div>
  );
}

export function Avatar({ name, color, size }: { name: string; color?: string; size?: "lg" }) {
  return <span className={`avatar${size ? ` ${size}` : ""}`} style={{ background: color ?? "#5b6b8c" }} aria-hidden>{name.slice(-2)}</span>;
}

export function Stat({ label, value, sub, tone, icon, onClick }: { label: ReactNode; value: ReactNode; sub?: ReactNode; tone?: Tone; icon?: ReactNode; onClick?: () => void }) {
  return (
    <div className={`card stat${onClick ? " clickable" : ""}`} onClick={onClick} role={onClick ? "button" : undefined} tabIndex={onClick ? 0 : undefined} onKeyDown={(e) => { if (onClick && e.key === "Enter") onClick(); }}>
      <div className="label">{icon}{label}</div>
      <div className="value" style={tone ? { color: `var(--${tone})` } : undefined}>{value}</div>
      {sub && <div className="delta muted">{sub}</div>}
    </div>
  );
}

export function Progress({ value, tone }: { value: number; tone?: "success" | "warning" | "danger" }) {
  return <div className={`progress-bar ${tone ?? ""}`} role="progressbar" aria-valuenow={Math.round(value)} aria-valuemin={0} aria-valuemax={100}><span style={{ width: `${Math.max(0, Math.min(100, value))}%` }} /></div>;
}

export function Dropdown({ label, children, align = "left", kind }: { label: ReactNode; children: (close: () => void) => ReactNode; align?: "left" | "right"; kind?: "ghost" | "primary" }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, [open]);
  return (
    <div ref={ref} style={{ position: "relative", display: "inline-block" }}>
      <Button kind={kind} aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((o) => !o)}>{label}<ChevronDown size={14} /></Button>
      {open && <div className="menu" role="menu" style={{ [align]: 0, top: "calc(100% + 4px)" }}>{children(() => setOpen(false))}</div>}
    </div>
  );
}

export function Switch({ on, onChange, label, disabled, showLabel = false }: { on: boolean; onChange: (v: boolean) => void; label?: string; disabled?: boolean; showLabel?: boolean }) {
  const btn = <button type="button" role="switch" aria-checked={on} aria-label={label} disabled={disabled} className={`switch${on ? " on" : ""}`} onClick={() => onChange(!on)} />;
  if (!label || !showLabel) return btn;
  return <span className="row small" style={{ gap: 8, opacity: disabled ? 0.7 : 1 }}>{btn}<span aria-hidden="true" onClick={() => !disabled && onChange(!on)} style={{ cursor: disabled ? "default" : "pointer" }}>{label}</span></span>;
}

export function SortHead({ label, field, sort, order, onSort, className }: { label: ReactNode; field: string; sort?: string; order?: "asc" | "desc"; onSort: (f: string) => void; className?: string }) {
  const active = sort === field;
  return (
    <th className={`sortable ${className ?? ""}`} onClick={() => onSort(field)} aria-sort={active ? (order === "asc" ? "ascending" : "descending") : "none"} scope="col">
      <span className="row" style={{ gap: 4, display: "inline-flex" }}>{label}{active && (order === "asc" ? <ChevronUp size={12} /> : <ChevronDown size={12} />)}</span>
    </th>
  );
}

export function Pager({ offset, limit, total, onChange }: { offset: number; limit: number; total: number; onChange: (offset: number, limit: number) => void }) {
  const page = Math.floor(offset / limit) + 1;
  const pages = Math.max(1, Math.ceil(total / limit));
  return (
    <div className="pager">
      <span>共 {total} 条{total ? `，第 ${offset + 1}–${Math.min(total, offset + limit)} 条` : ""}</span>
      <div className="row">
        <select className="select sm" style={{ width: 92 }} aria-label="每页条数" value={limit} onChange={(e) => onChange(0, Number(e.target.value))}>{[10, 20, 50, 100].map((n) => <option key={n} value={n}>{n} 条/页</option>)}</select>
        <Button size="sm" disabled={page <= 1} onClick={() => onChange(offset - limit, limit)}>上一页</Button>
        <span>{page} / {pages}</span>
        <Button size="sm" disabled={page >= pages} onClick={() => onChange(offset + limit, limit)}>下一页</Button>
      </div>
    </div>
  );
}

export function LockHint({ title }: { title: string }) {
  return <span className="lock" title={title}><Lock size={12} /></span>;
}

// ---------------------------------------------------------------- formatting
export function optionLabel(options: Option[] | undefined, v: unknown): string {
  return options?.find((o) => o.value === v)?.label ?? String(v ?? "");
}
export function optionTone(options: Option[] | undefined, v: unknown): Tone | undefined {
  return options?.find((o) => o.value === v)?.tone;
}

export function fmtDate(v: unknown, withTime = false): string {
  if (!v) return "—";
  const d = new Date(String(v));
  if (Number.isNaN(d.getTime())) return String(v);
  return withTime ? d.toLocaleString("zh-CN", { hour12: false, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : String(v).slice(0, 10);
}

export function fmtMoney(v: unknown, currency = "CNY"): string {
  if (v === null || v === undefined || v === "") return "—";
  if (v === "***") return "***";
  try { return dec.format(String(v), 2, currency === "CNY" ? undefined : currency); } catch { return String(v); }
}

export function FieldValue({ field, value, title, currency }: { field: FieldDef; value: unknown; title?: string; currency?: string }) {
  if (value === null || value === undefined || value === "") return <span className="muted">—</span>;
  if (typeof value === "string" && /^\*+$|\*{3,}/.test(value) && field.sensitive) return <span className="masked" title="已按字段权限脱敏">{value}</span>;
  switch (field.type) {
    case "money": return <span className="num">{fmtMoney(value, currency)}</span>;
    case "qty": case "rate": return <span className="num">{dec.valid(value) ? dec.format(String(value), field.type === "rate" ? 4 : 2) : String(value)}</span>;
    case "percent": return <span className="num">{String(value)}%</span>;
    case "bool": return <span>{value ? "是" : "否"}</span>;
    case "date": return <span className="nowrap">{fmtDate(value)}</span>;
    case "datetime": return <span className="nowrap">{fmtDate(value, true)}</span>;
    case "enum": { const tone = optionTone(field.options, value); return tone ? <Tag tone={tone}>{optionLabel(field.options, value)}</Tag> : <span>{optionLabel(field.options, value)}</span>; }
    case "multi": case "tags": return <span className="chips">{(Array.isArray(value) ? value : [value]).map((x) => <span key={String(x)} className="pill">{field.options ? optionLabel(field.options, x) : String(x)}</span>)}</span>;
    case "rating": return <span aria-label={`${value} 分`} style={{ color: "#e3a008" }}>{"★".repeat(Number(value))}<span className="muted">{"★".repeat(Math.max(0, 5 - Number(value)))}</span></span>;
    case "ref": case "user": case "dept": case "company": return <span>{title ?? String(value)}</span>;
    case "json": return <pre className="xs muted" style={{ maxHeight: 160, overflow: "auto" }}>{JSON.stringify(value, null, 2)}</pre>;
    case "color": return <span className="row"><span style={{ width: 14, height: 14, borderRadius: 4, background: String(value) }} />{String(value)}</span>;
    case "url": return <a href={String(value)} target="_blank" rel="noreferrer">{String(value)}</a>;
    default: return <span>{String(value)}</span>;
  }
}
