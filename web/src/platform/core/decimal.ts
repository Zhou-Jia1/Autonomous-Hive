// Exact fixed-point decimal arithmetic for money, quantities and rates.
// Values travel as canonical strings ("1234.5600") so they survive JSON without
// binary floating point drift. Internal scale is 8 places; callers round
// explicitly to the business precision (money 2, quantity 4, rate 6).

const SCALE = 8;
const FACTOR = 10n ** BigInt(SCALE);

export type Dec = string;
export type DecInput = Dec | number | bigint | null | undefined;
export type Rounding = "half_up" | "half_even" | "down";

const PATTERN = /^[+-]?(\d+)(\.(\d+))?$/;

function toScaled(value: DecInput): bigint {
  if (value === null || value === undefined || value === "") return 0n;
  if (typeof value === "bigint") return value * FACTOR;
  let text = typeof value === "number" ? numberText(value) : String(value).trim().replace(/,/g, "");
  const match = PATTERN.exec(text);
  if (!match) throw new DecimalError(`无效的数值：${String(value)}`);
  const negative = text.startsWith("-");
  const whole = match[1];
  const fraction = match[3] || "";
  const kept = (fraction + "0".repeat(SCALE)).slice(0, SCALE);
  let scaled = BigInt(whole) * FACTOR + BigInt(kept || "0");
  // Round half-up on the first discarded digit so parsing is deterministic.
  if (fraction.length > SCALE && Number(fraction[SCALE]) >= 5) scaled += 1n;
  text = "";
  return negative ? -scaled : scaled;
}

function numberText(value: number): string {
  if (!Number.isFinite(value)) throw new DecimalError(`无效的数值：${value}`);
  // toFixed avoids exponent notation for the magnitudes used in business data.
  return Math.abs(value) < 1e21 ? value.toFixed(SCALE) : String(value);
}

function fromScaled(value: bigint): Dec {
  const negative = value < 0n;
  const abs = negative ? -value : value;
  const whole = abs / FACTOR;
  const fraction = (abs % FACTOR).toString().padStart(SCALE, "0").replace(/0+$/, "");
  const text = fraction ? `${whole}.${fraction}` : `${whole}`;
  return negative && text !== "0" ? `-${text}` : text;
}

export class DecimalError extends Error {}

function roundScaled(value: bigint, places: number, mode: Rounding): bigint {
  if (places >= SCALE) return value;
  const unit = 10n ** BigInt(SCALE - places);
  const negative = value < 0n;
  const abs = negative ? -value : value;
  let quotient = abs / unit;
  const remainder = abs % unit;
  if (mode !== "down") {
    const twice = remainder * 2n;
    if (twice > unit || (twice === unit && (mode === "half_up" || quotient % 2n === 1n))) quotient += 1n;
  }
  const result = quotient * unit;
  return negative ? -result : result;
}

export const dec = {
  parse(value: DecInput): Dec {
    return fromScaled(toScaled(value));
  },
  valid(value: unknown): boolean {
    if (value === null || value === undefined || value === "") return false;
    if (typeof value === "number") return Number.isFinite(value);
    return PATTERN.test(String(value).trim().replace(/,/g, ""));
  },
  add(...values: DecInput[]): Dec {
    return fromScaled(values.reduce<bigint>((sum, item) => sum + toScaled(item), 0n));
  },
  sub(a: DecInput, b: DecInput): Dec {
    return fromScaled(toScaled(a) - toScaled(b));
  },
  mul(a: DecInput, b: DecInput, places = SCALE, mode: Rounding = "half_up"): Dec {
    const raw = (toScaled(a) * toScaled(b));
    // raw has scale 2*SCALE; bring back to SCALE with rounding.
    const back = roundDiv(raw, FACTOR);
    return fromScaled(roundScaled(back, places, mode));
  },
  div(a: DecInput, b: DecInput, places = SCALE, mode: Rounding = "half_up"): Dec {
    const divisor = toScaled(b);
    if (divisor === 0n) throw new DecimalError("除数不能为零");
    const back = roundDiv(toScaled(a) * FACTOR, divisor);
    return fromScaled(roundScaled(back, places, mode));
  },
  round(value: DecInput, places = 2, mode: Rounding = "half_up"): Dec {
    return fromScaled(roundScaled(toScaled(value), places, mode));
  },
  cmp(a: DecInput, b: DecInput): -1 | 0 | 1 {
    const left = toScaled(a);
    const right = toScaled(b);
    return left === right ? 0 : left < right ? -1 : 1;
  },
  eq(a: DecInput, b: DecInput): boolean {
    return toScaled(a) === toScaled(b);
  },
  gt(a: DecInput, b: DecInput): boolean {
    return toScaled(a) > toScaled(b);
  },
  gte(a: DecInput, b: DecInput): boolean {
    return toScaled(a) >= toScaled(b);
  },
  lt(a: DecInput, b: DecInput): boolean {
    return toScaled(a) < toScaled(b);
  },
  lte(a: DecInput, b: DecInput): boolean {
    return toScaled(a) <= toScaled(b);
  },
  isZero(value: DecInput): boolean {
    return toScaled(value) === 0n;
  },
  neg(value: DecInput): Dec {
    return fromScaled(-toScaled(value));
  },
  abs(value: DecInput): Dec {
    const scaled = toScaled(value);
    return fromScaled(scaled < 0n ? -scaled : scaled);
  },
  min(a: DecInput, b: DecInput): Dec {
    return dec.lte(a, b) ? dec.parse(a) : dec.parse(b);
  },
  max(a: DecInput, b: DecInput): Dec {
    return dec.gte(a, b) ? dec.parse(a) : dec.parse(b);
  },
  sum<T>(items: T[], pick: (item: T) => DecInput): Dec {
    return fromScaled(items.reduce<bigint>((sum, item) => sum + toScaled(pick(item)), 0n));
  },
  toNumber(value: DecInput): number {
    return Number(dec.parse(value));
  },
  fixed(value: DecInput, places = 2): string {
    const rounded = dec.round(value, places);
    const [whole, fraction = ""] = rounded.replace("-", "").split(".");
    const sign = rounded.startsWith("-") ? "-" : "";
    return places > 0 ? `${sign}${whole}.${fraction.padEnd(places, "0")}` : `${sign}${whole}`;
  },
  format(value: DecInput, places = 2, currency?: string): string {
    const fixed = dec.fixed(value, places);
    const negative = fixed.startsWith("-");
    const [whole, fraction] = fixed.replace("-", "").split(".");
    const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    const symbol = currency ? (CURRENCY_SYMBOL[currency] ?? `${currency} `) : "";
    return `${negative ? "-" : ""}${symbol}${grouped}${fraction !== undefined ? `.${fraction}` : ""}`;
  },
};

function roundDiv(numerator: bigint, denominator: bigint): bigint {
  const negative = (numerator < 0n) !== (denominator < 0n);
  const n = numerator < 0n ? -numerator : numerator;
  const d = denominator < 0n ? -denominator : denominator;
  let q = n / d;
  if ((n % d) * 2n >= d) q += 1n;
  return negative ? -q : q;
}

export const CURRENCY_SYMBOL: Record<string, string> = { CNY: "¥", USD: "$", EUR: "€", HKD: "HK$", JPY: "JP¥" };

/** Precision rules shared by UI validation, mock services and contract docs. */
export const PRECISION = { money: 2, quantity: 4, rate: 6, price: 4, percent: 2 } as const;
