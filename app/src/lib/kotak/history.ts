import { Gate } from "@/lib/kite/gate";
import type { Candle } from "@/lib/kite/history";
import { requireKotakConfig } from "./config";
import { KotakError, kotakRequest } from "./http";
import type { KotakSession } from "./session";

/**
 * Kotak's candle history (Kotak Neo move, Stage 2, 2026-12-22), in the desk's own Candle shape
 * (lib/kite/history.ts) so a series from either broker reads the same.
 *
 *   GET {baseUrl}/market-data/1.0/historical/details
 *       ?neosymbol=nse_cm|2885&fromdate=YYYY-MM-DD&todate=YYYY-MM-DD&interval=5min|D
 *   Authorization: the consumer key alone.
 *
 * What it does not have, against Kite: open interest (the column is there, empty - "Phase 1"),
 * and expired contracts. Each request is capped by interval - 30 days of 1/3/5-minute candles,
 * 180 of daily - so a year of daily candles is three requests, joined here. About one request a
 * second is all Kotak takes before long 429 lockouts (reported by API users), so every
 * request goes through one 1.1 s gate, background work behind anything a person is waiting on.
 */

export type KotakInterval = "1min" | "3min" | "5min" | "10min" | "15min" | "30min" | "60min" | "D" | "W";

/** Longest span one request may ask for, in days (Kotak's table). */
export const MAX_SPAN_DAYS: Record<KotakInterval, number> = {
  "1min": 30,
  "3min": 30,
  "5min": 30,
  "10min": 60,
  "15min": 60,
  "30min": 90,
  "60min": 90,
  D: 180,
  W: 180,
};

const DAY_MS = 86_400_000;
const IST_OFFSET_MS = 5.5 * 3_600_000;

const ref = globalThis as typeof globalThis & { __kotakHistoryGate?: Gate };
export const kotakHistoryGate = (ref.__kotakHistoryGate ??= new Gate(1_100));

function istDay(ms: number): string {
  return new Date(ms + IST_OFFSET_MS).toISOString().slice(0, 10);
}

/** [from, to] IST dates, split into spans Kotak accepts, oldest first. Both ends inclusive. */
export function spans(fromMs: number, toMs: number, interval: KotakInterval): [string, string][] {
  const max = MAX_SPAN_DAYS[interval];
  const out: [string, string][] = [];
  let start = Date.parse(`${istDay(fromMs)}T00:00:00Z`);
  const end = Date.parse(`${istDay(toMs)}T00:00:00Z`);
  while (start <= end) {
    // `max` days inclusive of both ends.
    const stop = Math.min(end, start + (max - 1) * DAY_MS);
    out.push([new Date(start).toISOString().slice(0, 10), new Date(stop).toISOString().slice(0, 10)]);
    start = stop + DAY_MS;
  }
  return out;
}

/** "2026-08-20T09:15:00+0530" (no colon in the offset) to epoch ms. */
export function parseStamp(raw: unknown): number {
  if (typeof raw !== "string") return NaN;
  const fixed = raw.trim().replace(/([+-])(\d{2})(\d{2})$/, "$1$2:$3");
  return Date.parse(fixed);
}

type Row = [string, number, number, number, number, number, number?];

export function toCandles(rows: unknown): Candle[] {
  if (!Array.isArray(rows)) return [];
  const out: Candle[] = [];
  for (const row of rows as Row[]) {
    if (!Array.isArray(row) || row.length < 6) continue;
    const t = parseStamp(row[0]);
    const [o, h, l, c, v] = row.slice(1, 6).map(Number);
    if (!Number.isFinite(t) || ![o, h, l, c].every((x) => Number.isFinite(x) && x > 0)) continue;
    out.push({ t, o, h, l, c, v: Number.isFinite(v) ? v : 0 });
  }
  return out;
}

export function historyUrl(baseUrl: string, key: string, from: string, to: string, interval: KotakInterval): string {
  // The pipe may go literally; everything else in the key is digits and letters.
  return (
    `${baseUrl}/market-data/1.0/historical/details?neosymbol=${encodeURIComponent(key).replace(/%7C/gi, "|")}` +
    `&fromdate=${from}&todate=${to}&interval=${interval}`
  );
}

/**
 * Candles for one instrument (`nse_cm|2885`), oldest first, de-duplicated across the spans.
 * A span with no data ("No Data") is an empty span, not a failure.
 */
export async function kotakCandles(
  session: KotakSession,
  key: string,
  interval: KotakInterval,
  fromMs: number,
  toMs: number,
  opts?: { background?: boolean }
): Promise<Candle[]> {
  const consumerKey = requireKotakConfig().consumerKey;
  const byTime = new Map<number, Candle>();
  for (const [from, to] of spans(fromMs, toMs, interval)) {
    let rows: unknown = [];
    try {
      const reply = await kotakHistoryGate.run(
        () =>
          kotakRequest<{ data?: { candles?: unknown } }>({
            url: historyUrl(session.baseUrl, key, from, to, interval),
            headers: { Authorization: consumerKey, "Content-Type": "application/json" },
            timeoutMs: 20_000,
          }),
        { background: opts?.background }
      );
      rows = reply.body?.data?.candles ?? [];
    } catch (err) {
      if (err instanceof KotakError && (err.code === "5203" || /no data/i.test(err.message))) continue;
      throw err;
    }
    for (const candle of toCandles(rows)) byTime.set(candle.t, candle);
  }
  return [...byTime.values()].sort((a, b) => a.t - b.t);
}

/**
 * Kite stamps a 5-minute bar with its start (09:15 for 09:15-09:20), and the desk's bars,
 * EMAs and ATR assume that. If Kotak stamps with the end instead, the series has a bar at 15:30
 * and none at 09:15: then every bar is moved back by one interval. Decided from the series itself
 * (the history check measures it too: scripts/kotak-history-compare.mjs).
 */
export function startStamped(candles: Candle[], intervalMin: number): Candle[] {
  let atOpen = false;
  let atClose = false;
  for (const c of candles) {
    const ist = new Date(c.t + 5.5 * 3_600_000);
    const minutes = ist.getUTCHours() * 60 + ist.getUTCMinutes();
    if (minutes === 9 * 60 + 15) atOpen = true;
    if (minutes === 15 * 60 + 30) atClose = true;
  }
  if (atOpen || !atClose) return candles;
  return candles.map((c) => ({ ...c, t: c.t - intervalMin * 60_000 }));
}
