import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { RUNTIME_DIR } from "@/lib/kite/config";
import { dailyCandles, intradayCandles, type Candle } from "@/lib/kite/history";
import { kotakCandles } from "./history";
import { loadKotakMaster } from "./instruments";
import { ensureKotakSession } from "./session";

/**
 * Kotak's candles against Kite's for the same stocks (Kotak Neo move, Stage 2, 2026-12-22):
 * a year of daily candles and a week of 5-minute ones, the two series the desk reads
 * (pivots, ADR, levels, the sector chain; the engine's warm-up). Read-only.
 *
 * It also checks the 5-minute candles' alignment: a broker that stamps a candle with its end
 * rather than its start would match Kite only when shifted by five minutes.
 */

const DAY_MS = 86_400_000;
const IST_OFFSET_MS = 5.5 * 3_600_000;
const FIVE_MIN = 300_000;
const PAISE = 0.05 + 1e-9;

function istDay(ms: number): string {
  return new Date(ms + IST_OFFSET_MS).toISOString().slice(0, 10);
}

export interface SeriesCompare {
  symbols: number;
  matched: number;
  onlyKite: number;
  onlyKotak: number;
  /** Open, high, low and close all within five paise. */
  ohlcSame: number;
  closeSame: number;
  /** Volume within 1% of Kite's. */
  volumeSame: number;
  /** 5-minute only: candles matched after shifting Kotak's stamps by -5 / +5 minutes. */
  shiftedMatches?: { minus5: number; plus5: number };
  worst: { symbol: string; at: string; kite: string; kotak: string }[];
}

export function emptyCompare(): SeriesCompare {
  return { symbols: 0, matched: 0, onlyKite: 0, onlyKotak: 0, ohlcSame: 0, closeSame: 0, volumeSame: 0, worst: [] };
}

function fmt(c: Candle): string {
  return `${c.o}/${c.h}/${c.l}/${c.c} v${c.v}`;
}

/**
 * Adds one stock's two series to `into`. Daily candles are matched by IST date, intraday by
 * start time. `before` drops candles still forming (today's, during the session).
 */
export function compareSeries(
  into: SeriesCompare,
  symbol: string,
  kite: Candle[],
  kotak: Candle[],
  kind: "day" | "5min",
  before: number
): void {
  const keyOf = (c: Candle) => (kind === "day" ? istDay(c.t) : String(c.t));
  const done = (c: Candle) => (kind === "day" ? istDay(c.t) < istDay(before) : c.t + FIVE_MIN <= before);
  const k = new Map(kite.filter(done).map((c) => [keyOf(c), c]));
  const z = new Map(kotak.filter(done).map((c) => [keyOf(c), c]));
  into.symbols += 1;

  for (const [key, a] of k) {
    const b = z.get(key);
    if (!b) {
      into.onlyKite += 1;
      continue;
    }
    into.matched += 1;
    const close = Math.abs(a.c - b.c) <= PAISE;
    const ohlc = close && Math.abs(a.o - b.o) <= PAISE && Math.abs(a.h - b.h) <= PAISE && Math.abs(a.l - b.l) <= PAISE;
    if (close) into.closeSame += 1;
    if (ohlc) into.ohlcSame += 1;
    if (a.v === b.v || (a.v > 0 && Math.abs(a.v - b.v) / a.v <= 0.01)) into.volumeSame += 1;
    if (!ohlc) {
      into.worst.push({ symbol, at: kind === "day" ? key : new Date(a.t + IST_OFFSET_MS).toISOString().slice(0, 16), kite: fmt(a), kotak: fmt(b) });
      if (into.worst.length > 15) into.worst.length = 15;
    }
  }
  for (const key of z.keys()) if (!k.has(key)) into.onlyKotak += 1;

  if (kind === "5min") {
    const shifted = (into.shiftedMatches ??= { minus5: 0, plus5: 0 });
    for (const b of z.values()) {
      const before5 = k.get(String(b.t - FIVE_MIN));
      const after5 = k.get(String(b.t + FIVE_MIN));
      if (before5 && Math.abs(before5.c - b.c) <= PAISE && Math.abs(before5.o - b.o) <= PAISE) shifted.minus5 += 1;
      if (after5 && Math.abs(after5.c - b.c) <= PAISE && Math.abs(after5.o - b.o) <= PAISE) shifted.plus5 += 1;
    }
  }
}

export function describeCompare(name: string, c: SeriesCompare): string[] {
  const pct = (a: number, b: number) => (b ? `${((a / b) * 100).toFixed(1)}%` : "-");
  const lines = [
    `${name}: ${c.symbols} stocks, ${c.matched} candles on both (only Kite ${c.onlyKite}, only Kotak ${c.onlyKotak})`,
    `    OHLC same ${pct(c.ohlcSame, c.matched)}, close same ${pct(c.closeSame, c.matched)}, volume within 1% ${pct(c.volumeSame, c.matched)}`,
  ];
  if (c.shiftedMatches) {
    lines.push(`    alignment: matches if Kotak's stamps moved -5 min ${c.shiftedMatches.minus5}, +5 min ${c.shiftedMatches.plus5} (both near 0 = aligned)`);
  }
  for (const w of c.worst.slice(0, 5)) lines.push(`    e.g. ${w.symbol} ${w.at}: Kite ${w.kite} | Kotak ${w.kotak}`);
  return lines;
}

export interface HistoryCompareReport {
  ranAt: string;
  daily: SeriesCompare;
  intraday: SeriesCompare;
  failures: { symbol: string; side: "kite" | "kotak"; message: string }[];
  kotakSeconds: number;
  summary: string[];
}

export async function runHistoryCompare(opts: { limit?: number; say?: (line: string) => void }): Promise<HistoryCompareReport> {
  const say = opts.say ?? (() => {});
  const session = await ensureKotakSession();
  const master = await loadKotakMaster(session);
  let symbols = Object.keys(master.equities).sort();
  if (opts.limit) symbols = symbols.slice(0, opts.limit);

  const now = Date.now();
  const daily = emptyCompare();
  const intraday = emptyCompare();
  const failures: HistoryCompareReport["failures"] = [];
  let kotakMs = 0;

  for (const [i, symbol] of symbols.entries()) {
    const key = `nse_cm|${master.equities[symbol].token}`;
    let kd: Candle[] = [], ki: Candle[] = [], zd: Candle[] = [], zi: Candle[] = [];
    try {
      [kd, ki] = await Promise.all([dailyCandles(symbol), intradayCandles(symbol)]);
    } catch (err) {
      failures.push({ symbol, side: "kite", message: err instanceof Error ? err.message : String(err) });
      continue;
    }
    try {
      const t0 = Date.now();
      zd = await kotakCandles(session, key, "D", now - 365 * DAY_MS, now);
      zi = await kotakCandles(session, key, "5min", now - 7 * DAY_MS, now);
      kotakMs += Date.now() - t0;
    } catch (err) {
      failures.push({ symbol, side: "kotak", message: err instanceof Error ? err.message : String(err) });
      continue;
    }
    compareSeries(daily, symbol, kd, zd, "day", now);
    compareSeries(intraday, symbol, ki, zi, "5min", now);
    if ((i + 1) % 20 === 0) say(`  ${i + 1}/${symbols.length} stocks...`);
  }

  const summary = [
    ...describeCompare("DAILY (1 year)", daily),
    ...describeCompare("5-MINUTE (1 week)", intraday),
    `FAILURES: ${failures.length}${failures.length ? ` - e.g. ${failures.slice(0, 3).map((f) => `${f.symbol} (${f.side}): ${f.message}`).join("; ")}` : ""}`,
    `Kotak time: ${(kotakMs / 1000).toFixed(0)} s for ${symbols.length} stocks (4 Kotak requests each, one every 1.1 s)`,
  ];
  return {
    ranAt: new Date(now + IST_OFFSET_MS).toISOString().slice(0, 16).replace("T", " "),
    daily,
    intraday,
    failures,
    kotakSeconds: Math.round(kotakMs / 1000),
    summary,
  };
}

export async function saveHistoryCompare(report: HistoryCompareReport): Promise<string> {
  const file = path.resolve(process.cwd(), RUNTIME_DIR, "kotak", `history-compare-${report.ranAt.replace(" ", "-").replace(":", "")}.json`);
  await mkdir(path.dirname(file), { recursive: true });
  await writeFile(file, JSON.stringify(report, null, 2));
  return file;
}
