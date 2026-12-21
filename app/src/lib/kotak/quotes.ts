import { Gate } from "@/lib/kite/gate";
import { requireKotakConfig } from "./config";
import { KotakError, kotakRequest } from "./http";
import type { KotakSession } from "./session";

/**
 * Kotak REST quotes: GET {baseUrl}/script-details/1.0/quotes/neosymbol/<seg>|<token>,.../all
 *
 * - 50 instruments per call (backend cap; Kite allowed 500).
 * - Rate: Kotak's pages say 10 req/s (the SDK doc says 25); a community measurement found it
 *   refuses on concurrency rather than rate. So calls go one at a time through a gate at
 *   ~8/s - well inside both figures.
 * - Needs only the consumer key and the session's baseUrl, not the trade token.
 * - Every field arrives as a string. `ohlc.close` is the PREVIOUS session's close (same as Kite).
 * - `lstup_time` is the last UPDATE time, not the last trade time (Kite gave last_trade_time). It
 *   is usually epoch seconds, but Kotak sometimes sends a JavaScript Date string, and a 1900
 *   placeholder (negative epoch) for never-updated contracts; all three are handled here.
 */

export const KOTAK_QUOTE_BATCH = 50;
const quoteGate = new Gate(125);

export interface KotakQuote {
  /** "<segment>|<token>", the key it was asked for. */
  key: string;
  ltp: number | null;
  bid: number | null;
  ask: number | null;
  bidQty: number | null;
  askQty: number | null;
  /** Open interest in units (contracts x lot). Null for cash equities / missing. */
  oi: number | null;
  /** Units traded today. */
  volume: number | null;
  open: number | null;
  high: number | null;
  low: number | null;
  /** Previous session's close. */
  prevClose: number | null;
  /** Epoch ms of Kotak's last update for this instrument; null when it never updated. */
  updatedAt: number | null;
  at: number;
}

export interface QuoteBatchResult {
  quotes: Map<string, KotakQuote>;
  /** Batches Kotak refused or that failed, with Kotak's message. */
  failures: { keys: string[]; kind: string; message: string }[];
  calls: number;
}

interface RawLevel {
  price?: string;
  quantity?: string;
}
interface RawQuote {
  exchange_token?: string;
  exchange?: string;
  ltp?: string;
  open_int?: string;
  last_volume?: string;
  lstup_time?: string | number;
  ohlc?: { open?: string; high?: string; low?: string; close?: string };
  depth?: { buy?: RawLevel[]; sell?: RawLevel[] };
}

export async function fetchKotakQuotes(session: KotakSession, keys: string[]): Promise<QuoteBatchResult> {
  const consumerKey = requireKotakConfig().consumerKey;
  const unique = [...new Set(keys)];
  const quotes = new Map<string, KotakQuote>();
  const failures: QuoteBatchResult["failures"] = [];
  let calls = 0;

  for (let start = 0; start < unique.length; start += KOTAK_QUOTE_BATCH) {
    const batch = unique.slice(start, start + KOTAK_QUOTE_BATCH);
    calls += 1;
    try {
      const reply = await quoteGate.run(() =>
        kotakRequest<RawQuote[]>({
          url: quoteUrl(session.baseUrl, batch),
          headers: { Authorization: consumerKey, "Content-Type": "application/json" },
        })
      );
      const at = Date.now();
      const rows = Array.isArray(reply.body) ? reply.body : [];
      for (const raw of rows) {
        const quote = parseKotakQuote(raw, at);
        if (quote) quotes.set(quote.key, quote);
      }
    } catch (err) {
      const kind = err instanceof KotakError ? err.kind : "error";
      failures.push({ keys: batch, kind, message: err instanceof Error ? err.message : String(err) });
      if (err instanceof KotakError && (err.kind === "session" || err.kind === "ip")) throw err;
    }
  }
  return { quotes, failures, calls };
}

/** Same encoding as Kotak's SDK: everything escaped except `|` and `,` (spaces in index names -> %20). */
export function quoteUrl(baseUrl: string, keys: string[]): string {
  const joined = encodeURIComponent(keys.join(",")).replace(/%7C/gi, "|").replace(/%2C/gi, ",");
  return `${baseUrl}/script-details/1.0/quotes/neosymbol/${joined}/all`;
}

export function parseKotakQuote(raw: RawQuote, at = Date.now()): KotakQuote | null {
  if (!raw || typeof raw !== "object" || !raw.exchange_token || !raw.exchange) return null;
  return {
    key: `${raw.exchange}|${raw.exchange_token}`,
    ltp: num(raw.ltp),
    bid: positive(raw.depth?.buy?.[0]?.price),
    ask: positive(raw.depth?.sell?.[0]?.price),
    bidQty: num(raw.depth?.buy?.[0]?.quantity),
    askQty: num(raw.depth?.sell?.[0]?.quantity),
    oi: num(raw.open_int),
    volume: num(raw.last_volume),
    open: num(raw.ohlc?.open),
    high: num(raw.ohlc?.high),
    low: num(raw.ohlc?.low),
    prevClose: num(raw.ohlc?.close),
    updatedAt: kotakUpdateTime(raw.lstup_time),
    at,
  };
}

const JS_DATE = /^\w{3} (\w{3}) (\d{2}) (\d{4}) (\d{2}):(\d{2}):(\d{2}) GMT([+-])(\d{2})(\d{2})/;
const MONTH: Record<string, number> = {
  Jan: 0, Feb: 1, Mar: 2, Apr: 3, May: 4, Jun: 5, Jul: 6, Aug: 7, Sep: 8, Oct: 9, Nov: 10, Dec: 11,
};

/** lstup_time in any of Kotak's three shapes -> epoch ms, or null for "never updated"/unknown. */
export function kotakUpdateTime(raw: unknown): number | null {
  if (raw == null) return null;
  const text = String(raw).trim();
  if (/^-?\d+$/.test(text)) {
    const seconds = Number(text);
    return seconds > 0 ? seconds * 1000 : null;
  }
  const m = JS_DATE.exec(text);
  if (!m || MONTH[m[1]] === undefined) return null;
  const local = Date.UTC(Number(m[3]), MONTH[m[1]], Number(m[2]), Number(m[4]), Number(m[5]), Number(m[6]));
  const offset = (Number(m[8]) * 60 + Number(m[9])) * 60_000 * (m[7] === "-" ? -1 : 1);
  const epoch = local - offset;
  return epoch > 0 ? epoch : null;
}

function num(raw: unknown): number | null {
  if (raw == null || raw === "") return null;
  const value = Number(raw);
  return Number.isFinite(value) ? value : null;
}

function positive(raw: unknown): number | null {
  const value = num(raw);
  return value != null && value > 0 ? value : null;
}
