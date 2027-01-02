// Code 128 (subset B) barcode encoder rendered as SVG.
const PATTERNS = "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 113222 123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 212123 212321 232121 111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 113123 113321 133121 313121 211331 231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 114131 311141 411131 211412 211214 211232 2331112".split(" ");

export function code128(text: string): { modules: number[]; error: string | null } {
  if (!text) return { modules: [], error: "内容为空" };
  if (![...text].every((c) => c.charCodeAt(0) >= 32 && c.charCodeAt(0) <= 126)) return { modules: [], error: "Code128-B 仅支持 ASCII 可打印字符（中文请使用二维码，需后端生成）" };
  const values = [104, ...[...text].map((c) => c.charCodeAt(0) - 32)];
  const checksum = values.reduce((sum, v, i) => sum + v * (i === 0 ? 1 : i), 0) % 103;
  const all = [...values, checksum, 106];
  const modules = all.flatMap((v) => PATTERNS[v].split("").map(Number));
  return { modules, error: null };
}

export function Barcode({ value, height = 48, moduleWidth = 1.6, showText = true }: { value: string; height?: number; moduleWidth?: number; showText?: boolean }) {
  const { modules, error } = code128(value);
  if (error) return <span className="xs" style={{ color: "var(--danger)" }}>{error}</span>;
  const quiet = 10;
  const width = (modules.reduce((s, m) => s + m, 0) + quiet * 2) * moduleWidth;
  let x = quiet * moduleWidth;
  const bars: Array<{ x: number; w: number }> = [];
  modules.forEach((m, i) => { if (i % 2 === 0) bars.push({ x, w: m * moduleWidth }); x += m * moduleWidth; });
  return (
    <svg width={width} height={height + (showText ? 14 : 0)} viewBox={`0 0 ${width} ${height + (showText ? 14 : 0)}`} role="img" aria-label={`条码 ${value}`} style={{ background: "#fff" }}>
      {bars.map((b, i) => <rect key={i} x={b.x} y={0} width={b.w} height={height} fill="#000" />)}
      {showText && <text x={width / 2} y={height + 11} textAnchor="middle" fontSize="11" fontFamily="monospace" fill="#000">{value}</text>}
    </svg>
  );
}
