import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { RUNTIME_DIR } from "../kite/config";
import type { EodReport, SpecialStock } from "../eod/types";

/**
 * The nightly scan on Kotak's data against the desk's own scan on Kite's, for the same session
 * (Kotak move, P2, 2026-12-22). Pure: two reports in, a verdict out. scripts/kotak-eod-dryrun.mjs
 * runs Kotak's side and writes both files.
 *
 * What would make the desk trade differently on Kotak, in the order it matters:
 *   1. The confirmed levels themselves (pivot + strike + side) - what the strategies arm on.
 *   2. The option OI per strike - Kotak's OI in the same units as Kite's, and the same number.
 *   3. The day's high / low / close - the pivots come from them.
 *   4. The expiry and ATM strike the chain was read on, and the ADR.
 */

export interface EodCompare {
  basedOn: { kite: string; kotak: string };
  kiteVerified: boolean;
  stats: { kite: EodReport["stats"]; kotak: EodReport["stats"] };
  stocks: { both: number; onlyKite: string[]; onlyKotak: string[] };
  /** Of the stocks in both. */
  ohlc: { same: number; differ: { symbol: string; kite: string; kotak: string }[] };
  chainOn: { sameExpiry: number; sameAtm: number; differ: { symbol: string; kite: string; kotak: string }[] };
  oi: {
    /** Call and put sides counted separately, strikes in both chains. */
    sides: number;
    same: number;
    within1pct: number;
    /** Median Kotak / Kite over sides where both are > 0. 1 = same units. */
    medianRatio: number | null;
    worst: { symbol: string; strike: number; side: "CE" | "PE"; kite: number; kotak: number }[];
  };
  levels: {
    kite: number;
    kotak: number;
    same: number;
    onlyKite: { symbol: string; level: string }[];
    onlyKotak: { symbol: string; level: string }[];
  };
  qualified: { both: number; onlyKite: string[]; onlyKotak: string[] };
  adr: { compared: number; medianAbsDiffPct: number | null };
  summary: string[];
}

const SHOW = 15;

export function compareEodReports(kite: EodReport, kotak: EodReport): EodCompare {
  const kiteBy = new Map(kite.stocks.map((s) => [s.symbol, s] as const));
  const kotakBy = new Map(kotak.stocks.map((s) => [s.symbol, s] as const));
  const both = [...kiteBy.keys()].filter((symbol) => kotakBy.has(symbol)).sort();
  const onlyKite = [...kiteBy.keys()].filter((symbol) => !kotakBy.has(symbol)).sort();
  const onlyKotak = [...kotakBy.keys()].filter((symbol) => !kiteBy.has(symbol)).sort();

  const ohlc: EodCompare["ohlc"] = { same: 0, differ: [] };
  const chainOn: EodCompare["chainOn"] = { sameExpiry: 0, sameAtm: 0, differ: [] };
  const ratios: number[] = [];
  const oiDiffs: (EodCompare["oi"]["worst"][number] & { rel: number })[] = [];
  const oi = { sides: 0, same: 0, within1pct: 0 };
  const levels: EodCompare["levels"] = { kite: 0, kotak: 0, same: 0, onlyKite: [], onlyKotak: [] };
  const qualified: EodCompare["qualified"] = { both: 0, onlyKite: [], onlyKotak: [] };
  const adrDiffs: number[] = [];

  for (const symbol of both) {
    const a = kiteBy.get(symbol) as SpecialStock;
    const b = kotakBy.get(symbol) as SpecialStock;

    const ohlcOf = (s: SpecialStock) => `${s.session.date} H ${s.session.high} L ${s.session.low} C ${s.session.close}`;
    const sameOhlc =
      a.session.date === b.session.date &&
      near(a.session.high, b.session.high) &&
      near(a.session.low, b.session.low) &&
      near(a.session.close, b.session.close);
    if (sameOhlc) ohlc.same += 1;
    else ohlc.differ.push({ symbol, kite: ohlcOf(a), kotak: ohlcOf(b) });

    if (a.expiry === b.expiry) chainOn.sameExpiry += 1;
    if (a.atmStrike === b.atmStrike) chainOn.sameAtm += 1;
    if (a.expiry !== b.expiry || a.atmStrike !== b.atmStrike) {
      chainOn.differ.push({ symbol, kite: `${a.expiry} ATM ${a.atmStrike}`, kotak: `${b.expiry} ATM ${b.atmStrike}` });
    }

    if (a.expiry === b.expiry) {
      const kotakStrikes = new Map(b.chain.map((row) => [row.strike, row] as const));
      for (const row of a.chain) {
        const other = kotakStrikes.get(row.strike);
        if (!other) continue;
        for (const [side, x, y] of [["CE", row.callOi, other.callOi], ["PE", row.putOi, other.putOi]] as const) {
          oi.sides += 1;
          if (x === y) oi.same += 1;
          const rel = x === y ? 0 : Math.abs(y - x) / Math.max(Math.abs(x), 1);
          if (rel <= 0.01) oi.within1pct += 1;
          if (x > 0 && y > 0) ratios.push(y / x);
          if (rel > 0.01) oiDiffs.push({ symbol, strike: row.strike, side, kite: x, kotak: y, rel });
        }
      }
    }

    const keyOf = (l: SpecialStock["levels"][number]) => `${l.kind} ${l.pivot} @ ${l.strike}`;
    const kiteLevels = new Set(a.levels.map(keyOf));
    const kotakLevels = new Set(b.levels.map(keyOf));
    levels.kite += kiteLevels.size;
    levels.kotak += kotakLevels.size;
    for (const level of kiteLevels) {
      if (kotakLevels.has(level)) levels.same += 1;
      else levels.onlyKite.push({ symbol, level });
    }
    for (const level of kotakLevels) if (!kiteLevels.has(level)) levels.onlyKotak.push({ symbol, level });

    const qa = a.levels.length > 0;
    const qb = b.levels.length > 0;
    if (qa && qb) qualified.both += 1;
    else if (qa) qualified.onlyKite.push(symbol);
    else if (qb) qualified.onlyKotak.push(symbol);

    if (a.adr && b.adr) adrDiffs.push(Math.abs(a.adr.pct - b.adr.pct));
  }

  oiDiffs.sort((x, y) => y.rel - x.rel);
  const result: Omit<EodCompare, "summary"> = {
    basedOn: { kite: kite.basedOn, kotak: kotak.basedOn },
    kiteVerified: kite.verifiedAt != null,
    stats: { kite: kite.stats, kotak: kotak.stats },
    stocks: { both: both.length, onlyKite, onlyKotak },
    ohlc,
    chainOn,
    oi: { ...oi, medianRatio: median(ratios), worst: oiDiffs.slice(0, SHOW).map(({ rel: _rel, ...rest }) => rest) },
    levels,
    qualified,
    adr: { compared: adrDiffs.length, medianAbsDiffPct: median(adrDiffs) },
  };
  return { ...result, summary: summarise(result) };
}

function summarise(c: Omit<EodCompare, "summary">): string[] {
  const pct = (n: number, d: number) => (d > 0 ? `${Math.round((n / d) * 1000) / 10}%` : "-");
  const list = (items: string[]) => (items.length ? ` (${items.slice(0, SHOW).join(", ")}${items.length > SHOW ? ", ..." : ""})` : "");
  const lines: string[] = [];

  lines.push(
    c.basedOn.kite === c.basedOn.kotak
      ? `Session ${c.basedOn.kite}; Kite's report ${c.kiteVerified ? "verified (final candles)" : "provisional (evening candles)"}`
      : `SESSIONS DIFFER: Kite ${c.basedOn.kite}, Kotak ${c.basedOn.kotak} - nothing below is like for like`
  );
  lines.push(
    `Scan: Kite ${c.stats.kite.scanned} scanned / ${c.stats.kite.qualified} qualified / ${c.stats.kite.oiLevelsFound} OI levels / ${c.stats.kite.failed.length} failed; ` +
      `Kotak ${c.stats.kotak.scanned} / ${c.stats.kotak.qualified} / ${c.stats.kotak.oiLevelsFound} / ${c.stats.kotak.failed.length}` +
      `; Kotak took ${Math.round(c.stats.kotak.durationMs / 1000)}s`
  );
  if (c.stats.kotak.failed.length) lines.push(`- failed on Kotak: ${list(c.stats.kotak.failed).slice(2, -1)}`);
  lines.push(
    `Stocks in both: ${c.stocks.both}; only Kite ${c.stocks.onlyKite.length}${list(c.stocks.onlyKite)}; ` +
      `only Kotak ${c.stocks.onlyKotak.length}${list(c.stocks.onlyKotak)}`
  );
  lines.push(
    `CONFIRMED LEVELS: ${c.levels.same} the same; Kite ${c.levels.kite}, Kotak ${c.levels.kotak} ` +
      `(${pct(c.levels.same, Math.max(c.levels.kite, c.levels.kotak))} agree); ` +
      `only Kite ${c.levels.onlyKite.length}, only Kotak ${c.levels.onlyKotak.length}`
  );
  lines.push(
    `Qualified stocks: ${c.qualified.both} in both; only Kite ${c.qualified.onlyKite.length}${list(c.qualified.onlyKite)}; ` +
      `only Kotak ${c.qualified.onlyKotak.length}${list(c.qualified.onlyKotak)}`
  );
  lines.push(
    `Option OI: ${c.oi.sides} strike sides; same ${pct(c.oi.same, c.oi.sides)}, within 1% ${pct(c.oi.within1pct, c.oi.sides)}; ` +
      `median Kotak/Kite ${c.oi.medianRatio == null ? "-" : c.oi.medianRatio.toFixed(3)}` +
      (c.oi.medianRatio != null && Math.abs(c.oi.medianRatio - 1) > 0.05 ? " - UNITS DIFFER, the 500-lot minimum would be wrong" : "")
  );
  lines.push(`Day high/low/close: same for ${c.ohlc.same} of ${c.stocks.both}${c.ohlc.differ.length ? `; differ: ${c.ohlc.differ.length}` : ""}`);
  lines.push(
    `Chain read on: same expiry ${c.chainOn.sameExpiry}, same ATM strike ${c.chainOn.sameAtm} of ${c.stocks.both}` +
      (c.adr.medianAbsDiffPct != null ? `; ADR median difference ${c.adr.medianAbsDiffPct.toFixed(3)} pp over ${c.adr.compared}` : "")
  );
  return lines;
}

/** Writes the comparison (and Kotak's report beside it) under RUNTIME_DIR/kotak. Returns the comparison's path. */
export async function saveEodDryRun(kotakReport: EodReport, compare: EodCompare | null): Promise<{ report: string; compare: string | null }> {
  const dir = path.resolve(process.cwd(), RUNTIME_DIR, "kotak");
  await mkdir(dir, { recursive: true });
  const report = path.join(dir, `eod-dryrun-${kotakReport.basedOn}.json`);
  await writeFile(report, JSON.stringify(kotakReport, null, 2));
  let comparePath: string | null = null;
  if (compare) {
    comparePath = path.join(dir, `eod-compare-${kotakReport.basedOn}.json`);
    await writeFile(comparePath, JSON.stringify(compare, null, 2));
  }
  return { report, compare: comparePath };
}

function near(a: number, b: number): boolean {
  return Math.abs(a - b) < 0.005;
}

function median(values: number[]): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((x, y) => x - y);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}
