/**
 * Implied volatility and Greeks for the NIFTY option chain replay (2026-12-18).
 *
 * The method trading platforms use, so the numbers sit close to what they show:
 *   - the underlying is the synthetic future F of the minute, from put-call parity on the strikes
 *     nearest the money (F = K + (C - P) e^{rT}); it carries the market's own carry, so no dividend
 *     or futures-basis guess is needed
 *   - Black-76 on F; the price is the minute's last traded price (the close of its 1-minute bar)
 *   - time to expiry in minutes, to 15:30 IST on the expiry day, over a 365-day year
 *   - a flat risk-free rate RATE (it only discounts; for a weekly option it moves IV by hundredths)
 *
 * Greeks are per the underlying (the spot implied by F): Delta, Gamma per 1 point, Vega per 1 IV
 * point, Theta per calendar day in rupees per unit. IV is in percent (12.4 = 12.4%).
 */

export const RATE = 0.065;
const MINUTES_A_YEAR = 365 * 24 * 60;

export function normPdf(x: number): number {
  return Math.exp(-0.5 * x * x) / Math.sqrt(2 * Math.PI);
}

/** Standard normal CDF (Abramowitz-Stegun 7.1.26 on erf; error below 1.5e-7). */
export function normCdf(x: number): number {
  const z = Math.abs(x) / Math.SQRT2;
  const t = 1 / (1 + 0.3275911 * z);
  const y =
    1 - ((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-z * z);
  return x >= 0 ? 0.5 * (1 + y) : 0.5 * (1 - y);
}

/** Years from the minute to 15:30 IST on the expiry day; never below one minute. */
export function yearsToExpiry(date: string, minute: number, expiry: string): number {
  const day = (Date.parse(`${expiry}T00:00:00Z`) - Date.parse(`${date}T00:00:00Z`)) / 86_400_000;
  // The bar of `minute` (0 = 09:15) closes at 09:16 + minute; expiry is 15:30 = minute 375 from 09:15.
  const left = day * 24 * 60 + (375 - (minute + 1));
  return Math.max(1, left) / MINUTES_A_YEAR;
}

/** Black-76 price of a call or put on the future F. */
export function black76(type: "CE" | "PE", F: number, K: number, T: number, sigma: number, r = RATE): number {
  const df = Math.exp(-r * T);
  if (sigma <= 0 || T <= 0) return df * Math.max(0, type === "CE" ? F - K : K - F);
  const s = sigma * Math.sqrt(T);
  const d1 = (Math.log(F / K) + 0.5 * s * s) / s;
  const d2 = d1 - s;
  return type === "CE" ? df * (F * normCdf(d1) - K * normCdf(d2)) : df * (K * normCdf(-d2) - F * normCdf(-d1));
}

/**
 * The volatility (a fraction, 0.124) that prices the option at `price`, or null when the price is
 * at or below what it is worth with no time value (a stale or tiny price has no IV to read).
 */
export function impliedVol(type: "CE" | "PE", price: number, F: number, K: number, T: number, r = RATE): number | null {
  if (!(price > 0) || !(F > 0) || !(K > 0) || !(T > 0)) return null;
  const floor = black76(type, F, K, T, 0, r);
  if (price <= floor + 1e-9) return null;
  let lo = 1e-4;
  let hi = 5;
  if (price >= black76(type, F, K, T, hi, r)) return null;
  for (let i = 0; i < 80; i += 1) {
    const mid = 0.5 * (lo + hi);
    if (black76(type, F, K, T, mid, r) > price) hi = mid;
    else lo = mid;
    if (hi - lo < 1e-7) break;
  }
  return 0.5 * (lo + hi);
}

export interface Greeks {
  delta: number;
  gamma: number;
  /** Rupees per unit per calendar day (negative for a bought option). */
  theta: number;
  /** Rupees per unit for 1 point of IV. */
  vega: number;
}

/** Greeks at volatility `sigma` (a fraction), per the spot implied by F (S = F e^{-rT}). */
export function greeks(type: "CE" | "PE", F: number, K: number, T: number, sigma: number, r = RATE): Greeks {
  const S = F * Math.exp(-r * T);
  const sq = Math.sqrt(T);
  const d1 = (Math.log(F / K) + 0.5 * sigma * sigma * T) / (sigma * sq);
  const d2 = d1 - sigma * sq;
  const pdf = normPdf(d1);
  const disc = K * Math.exp(-r * T);
  const decay = (-S * pdf * sigma) / (2 * sq);
  return {
    delta: type === "CE" ? normCdf(d1) : normCdf(d1) - 1,
    gamma: pdf / (S * sigma * sq),
    theta: (type === "CE" ? decay - r * disc * normCdf(d2) : decay + r * disc * normCdf(-d2)) / 365,
    vega: (S * pdf * sq) / 100,
  };
}

/**
 * The minute's synthetic future: F = K + (C - P) e^{rT} on up to `n` strikes nearest the spot that
 * have both a call and a put price, the median of them. Falls back to spot carried at RATE.
 */
export function syntheticForward(
  pairs: { strike: number; ce: number | null; pe: number | null }[],
  spot: number,
  T: number,
  n = 3,
  r = RATE
): number {
  const both = pairs
    .filter((p) => p.ce != null && p.pe != null && p.ce > 0 && p.pe > 0)
    .sort((a, b) => Math.abs(a.strike - spot) - Math.abs(b.strike - spot))
    .slice(0, n)
    .map((p) => p.strike + ((p.ce as number) - (p.pe as number)) * Math.exp(r * T))
    .sort((a, b) => a - b);
  if (!both.length) return spot * Math.exp(r * T);
  return both[Math.floor(both.length / 2)];
}
