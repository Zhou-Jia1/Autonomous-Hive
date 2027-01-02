// Minimal accessible SVG charts (no external dependency). Each chart renders
// a hidden data table for screen readers.
const PALETTE = ["#3651d4", "#0b8f84", "#d97706", "#7c3aed", "#db2777", "#0891b2", "#65a30d", "#dc2626", "#475569"];
export const chartColor = (i: number) => PALETTE[i % PALETTE.length];

export interface Datum { label: string; value: number; color?: string }

function A11y({ title, data }: { title: string; data: Datum[] }) {
  return (
    <table className="sr-only"><caption>{title}</caption><tbody>{data.map((d) => <tr key={d.label}><th>{d.label}</th><td>{d.value}</td></tr>)}</tbody></table>
  );
}

export function Bars({ data, title, height = 180, format = (n: number) => n.toLocaleString("zh-CN"), horizontal }: { data: Datum[]; title: string; height?: number; format?: (n: number) => string; horizontal?: boolean }) {
  const max = Math.max(1, ...data.map((d) => d.value));
  if (horizontal) {
    return (
      <div className="col" style={{ gap: 6 }} aria-label={title}>
        <A11y title={title} data={data} />
        {data.map((d, i) => (
          <div key={d.label} className="row" style={{ gap: 8 }}>
            <span className="small truncate" style={{ width: 110 }} title={d.label}>{d.label}</span>
            <div className="grow" style={{ background: "var(--surface-3)", borderRadius: 4, height: 16 }}><div style={{ width: `${(d.value / max) * 100}%`, height: "100%", borderRadius: 4, background: d.color ?? chartColor(i) }} /></div>
            <span className="small num" style={{ width: 90 }}>{format(d.value)}</span>
          </div>
        ))}
      </div>
    );
  }
  const w = Math.max(320, data.length * 54);
  const bw = Math.min(36, (w - 40) / Math.max(1, data.length) - 12);
  return (
    <figure style={{ margin: 0 }} aria-label={title}>
      <A11y title={title} data={data} />
      <svg viewBox={`0 0 ${w} ${height + 34}`} width="100%" height={height + 34} role="img" aria-hidden>
        {[0, 0.5, 1].map((t) => <line key={t} x1={30} x2={w} y1={10 + height * (1 - t)} y2={10 + height * (1 - t)} stroke="var(--line)" />)}
        {data.map((d, i) => {
          const h = (d.value / max) * height;
          const x = 40 + i * ((w - 40) / data.length);
          return (
            <g key={d.label}>
              <rect x={x} y={10 + height - h} width={bw} height={h} rx={4} fill={d.color ?? chartColor(i)}><title>{`${d.label}：${format(d.value)}`}</title></rect>
              <text x={x + bw / 2} y={height + 26} textAnchor="middle" fontSize="11" fill="var(--text-3)">{d.label.length > 6 ? `${d.label.slice(0, 6)}…` : d.label}</text>
              <text x={x + bw / 2} y={6 + height - h} textAnchor="middle" fontSize="10.5" fill="var(--text-2)">{format(d.value)}</text>
            </g>
          );
        })}
      </svg>
    </figure>
  );
}

export function Line({ series, labels, title, height = 160, format = (n: number) => String(Math.round(n * 100) / 100) }: { series: Array<{ name: string; values: number[]; color?: string }>; labels: string[]; title: string; height?: number; format?: (n: number) => string }) {
  const all = series.flatMap((s) => s.values);
  const max = Math.max(...all, 1);
  const min = Math.min(...all, 0);
  const w = 600;
  const x = (i: number) => 30 + (i / Math.max(1, labels.length - 1)) * (w - 40);
  const y = (v: number) => 10 + (1 - (v - min) / (max - min || 1)) * height;
  return (
    <figure style={{ margin: 0 }} aria-label={title}>
      <A11y title={title} data={series[0]?.values.map((v, i) => ({ label: labels[i], value: v })) ?? []} />
      <svg viewBox={`0 0 ${w} ${height + 30}`} width="100%" height={height + 30} role="img" aria-hidden>
        {[0, 0.5, 1].map((t) => <g key={t}><line x1={30} x2={w} y1={10 + height * t} y2={10 + height * t} stroke="var(--line)" /><text x={2} y={14 + height * t} fontSize="10" fill="var(--text-3)">{format(max - (max - min) * t)}</text></g>)}
        {series.map((s, si) => (
          <g key={s.name}>
            <polyline fill="none" stroke={s.color ?? chartColor(si)} strokeWidth={2} points={s.values.map((v, i) => `${x(i)},${y(v)}`).join(" ")} />
            {s.values.map((v, i) => <circle key={i} cx={x(i)} cy={y(v)} r={2.5} fill={s.color ?? chartColor(si)}><title>{`${s.name} ${labels[i]}：${format(v)}`}</title></circle>)}
          </g>
        ))}
        {labels.map((l, i) => (i % Math.ceil(labels.length / 8) === 0 ? <text key={l + i} x={x(i)} y={height + 26} textAnchor="middle" fontSize="10.5" fill="var(--text-3)">{l}</text> : null))}
      </svg>
      {series.length > 1 && <div className="legend">{series.map((s, i) => <span key={s.name}><i style={{ background: s.color ?? chartColor(i) }} />{s.name}</span>)}</div>}
    </figure>
  );
}

export function Donut({ data, title, size = 150, center }: { data: Datum[]; title: string; size?: number; center?: string }) {
  const total = data.reduce((s, d) => s + d.value, 0) || 1;
  let acc = 0;
  const r = size / 2 - 12;
  const c = 2 * Math.PI * r;
  return (
    <div className="row" style={{ gap: 16, flexWrap: "wrap" }} aria-label={title}>
      <A11y title={title} data={data} />
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} role="img" aria-hidden>
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--surface-3)" strokeWidth={18} />
        {data.map((d, i) => {
          const len = (d.value / total) * c;
          const el = <circle key={d.label} cx={size / 2} cy={size / 2} r={r} fill="none" stroke={d.color ?? chartColor(i)} strokeWidth={18} strokeDasharray={`${len} ${c - len}`} strokeDashoffset={-acc} transform={`rotate(-90 ${size / 2} ${size / 2})`}><title>{`${d.label}：${d.value}`}</title></circle>;
          acc += len;
          return el;
        })}
        <text x="50%" y="50%" textAnchor="middle" dominantBaseline="central" fontSize="18" fontWeight="650" fill="var(--text)">{center ?? total}</text>
      </svg>
      <div className="legend" style={{ flexDirection: "column", gap: 4 }}>{data.map((d, i) => <span key={d.label}><i style={{ background: d.color ?? chartColor(i) }} />{d.label} <b>{d.value}</b></span>)}</div>
    </div>
  );
}

export function Spark({ values, color = "var(--primary)", width = 120, height = 32 }: { values: number[]; color?: string; width?: number; height?: number }) {
  if (!values.length) return null;
  const max = Math.max(...values);
  const min = Math.min(...values);
  const pts = values.map((v, i) => `${(i / Math.max(1, values.length - 1)) * width},${height - 2 - ((v - min) / (max - min || 1)) * (height - 4)}`).join(" ");
  return <svg width={width} height={height} aria-hidden><polyline fill="none" stroke={color} strokeWidth={1.8} points={pts} /></svg>;
}

export function Gauge({ value, label, size = 120, color = "var(--accent)" }: { value: number; label: string; size?: number; color?: string }) {
  const r = size / 2 - 10;
  const c = Math.PI * r;
  const v = Math.max(0, Math.min(100, value));
  return (
    <svg width={size} height={size / 2 + 22} viewBox={`0 0 ${size} ${size / 2 + 22}`} role="img" aria-label={`${label} ${v}%`}>
      <path d={`M10 ${size / 2} A ${r} ${r} 0 0 1 ${size - 10} ${size / 2}`} fill="none" stroke="var(--surface-3)" strokeWidth={12} strokeLinecap="round" />
      <path d={`M10 ${size / 2} A ${r} ${r} 0 0 1 ${size - 10} ${size / 2}`} fill="none" stroke={color} strokeWidth={12} strokeLinecap="round" strokeDasharray={`${(v / 100) * c} ${c}`} />
      <text x="50%" y={size / 2 - 4} textAnchor="middle" fontSize="18" fontWeight="650" fill="currentColor">{Math.round(v)}%</text>
      <text x="50%" y={size / 2 + 16} textAnchor="middle" fontSize="11" fill="var(--text-3)">{label}</text>
    </svg>
  );
}
